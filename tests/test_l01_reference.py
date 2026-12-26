"""Offline L01 reference tests. No models, retailers, or GUI are started."""

from __future__ import annotations

import inspect
import json
import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as wa
import local_runtime


RUN_SIGNATURE = inspect.signature(wa._run_chat_research)


def source_list(count, *, headed=False, start=1):
    rows = [f"https://example.com/p/{i}" for i in range(start, start + count)]
    if headed:
        return "## Products\n\n" + "".join(f"- [Product {i}]({url})\n" for i, url in enumerate(rows, start))
    return "\n".join(rows) + "\n"


def call_local(source, **kwargs):
    kwargs.setdefault("batch_max_products", 3)
    return wa.run_local_research(
        "", "model-a", "http://localhost:1235/v1/", "60646", "10.5",
        "Chicago", "pipeline", source, **kwargs,
    )


class LocalBatchingReferenceTests(unittest.TestCase):
    def setUp(self):
        self.no_network = patch.object(local_runtime, "open_request", side_effect=AssertionError("live request forbidden"))
        self.no_network.start()
        self.addCleanup(self.no_network.stop)
        self.similar_guard = patch.object(wa, "find_similar_products", return_value={"offers": [], "research": {"stop_reason": "mocked bounded search", "shortfall": 10}})
        self.similar_guard.start()
        self.addCleanup(self.similar_guard.stop)

    def render_batch(self, *args, **kwargs):
        bound = RUN_SIGNATURE.bind(*args, **kwargs)
        entries = wa.extract_product_links(bound.arguments["markdown"])
        heading = f"## {entries[0]['section']}\n\n" if entries[0]["section"] else ""
        output = heading + "".join(
            f"- [{entry['name'] or 'Product'}]({entry['url']}) — $10.00 -> $11.00 delivered\n"
            for entry in entries
        )
        return wa.add_section_totals(wa.sort_section_products(output)) if bound.arguments.get("finalize", True) else output

    def requested_markdown(self, mocked):
        return [RUN_SIGNATURE.bind(*call.args, **call.kwargs).arguments["markdown"] for call in mocked.call_args_list]

    def test_plain_and_headed_count_matrix(self):
        for headed in (False, True):
            for count in (1, 3, 4, 5, 8, 100):
                with self.subTest(headed=headed, count=count):
                    source = source_list(count, headed=headed)
                    with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
                        output = call_local(source)
                    batches = self.requested_markdown(run)
                    self.assertEqual(len(batches), math.ceil(count / 3))
                    sizes = [len(wa.extract_product_links(batch)) for batch in batches]
                    self.assertEqual(sizes, [3] * (count // 3) + ([count % 3] if count % 3 else []))
                    self.assertTrue(all(0 < size <= 3 for size in sizes))
                    expected_urls = [entry["url"] for entry in wa.extract_product_links(source)]
                    actual_urls = [entry["url"] for entry in wa.extract_product_links(output)]
                    self.assertCountEqual(actual_urls, expected_urls)
                    self.assertEqual(len(actual_urls), count)
                    self.assertIn(expected_urls[-1], output)
                    if count > 3:
                        self.assertTrue(all(call.kwargs["finalize"] is False for call in run.call_args_list))
                    if headed:
                        self.assertEqual(output.count("## Products"), 1)
                        self.assertEqual(output.count(f"${11 * count:,.2f} total"), 1)

    def test_configured_one_product_limit_has_no_old_single_section_bypass(self):
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            output = call_local(source_list(5, headed=True), batch_max_products=1)
        self.assertEqual(run.call_count, 5)
        self.assertEqual([len(wa.extract_product_links(s)) for s in self.requested_markdown(run)], [1] * 5)
        self.assertEqual(len(wa.extract_product_links(output)), 5)

    def test_one_request_contract_is_unchanged(self):
        with patch.object(wa, "_run_chat_research", return_value="ok") as run:
            output = call_local(source_list(1, headed=True))
        self.assertEqual(output, "ok")
        run.assert_called_once()
        self.assertNotIn("finalize", run.call_args.kwargs)
        self.assertEqual(run.call_args.kwargs["endpoint"], "http://localhost:1235/v1/chat/completions")

    def test_merge_does_not_repeat_finalization_or_option_research(self):
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run, \
             patch.object(wa, "finalize_research_output", side_effect=AssertionError("repeated full pipeline")), \
             patch.object(wa, "auto_fill_cheaper_options", side_effect=AssertionError("repeated option research")), \
             patch.object(wa, "repair_options", side_effect=AssertionError("repeated option validation")), \
             patch.object(wa, "sort_section_products", wraps=wa.sort_section_products) as sort, \
             patch.object(wa, "add_section_totals", wraps=wa.add_section_totals) as total:
            output = call_local(source_list(8, headed=True))
        self.assertEqual(run.call_count, 3)
        sort.assert_called_once()
        total.assert_called_once()
        self.assertIn("$88.00 total", output)

    def test_uneven_sections_sort_by_total_and_keep_one_heading_each(self):
        source = source_list(2, headed=True).replace("Products", "A")
        source += source_list(4, headed=True, start=3).replace("Products", "B")
        source += source_list(1, headed=True, start=7).replace("Products", "C")
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            output = call_local(source)
        self.assertEqual([len(wa.extract_product_links(s)) for s in self.requested_markdown(run)], [2, 3, 1, 1])
        # Totals: A $22, B $44, C $11; sections are ordered lowest to highest total.
        self.assertLess(output.index("## C"), output.index("## A"))
        self.assertLess(output.index("## A"), output.index("## B"))
        for title in "ABC":
            self.assertEqual(output.count(f"## {title}"), 1)
        self.assertEqual(len(wa.extract_product_links(output)), 7)

    def test_product_notes_travel_with_their_source_block(self):
        source = "## Products\n\nContext for every batch.\n\n" + "".join(
            f"- [Product {i}](https://example.com/p/{i})\n"
            f"  - note-{i}\n  - Same product from another source: [existing](https://other.example/{i})\n\n"
            for i in range(1, 6)
        )
        with patch.object(wa, "_run_chat_research", side_effect=lambda *a, **k: RUN_SIGNATURE.bind(*a, **k).arguments["markdown"]) as run:
            output = call_local(source)
        batches = self.requested_markdown(run)
        self.assertEqual(len(batches), 2)
        for i in range(1, 6):
            containing = [batch for batch in batches if f"https://example.com/p/{i})" in batch]
            self.assertEqual(len(containing), 1)
            self.assertIn(f"note-{i}", containing[0])
            self.assertIn(f"https://other.example/{i})", containing[0])
            self.assertEqual(output.count(f"note-{i}"), 1)
        self.assertEqual(output.count("Context for every batch."), 1)
        self.assertEqual(output.count("## Products"), 1)

    def test_raw_link_notes_stay_with_original_request(self):
        source = "".join(f"https://example.com/p/{i}\nnote-{i} without another link\n\n" for i in range(1, 6))
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            call_local(source)
        for batch in self.requested_markdown(run):
            for entry in wa.extract_product_links(batch):
                self.assertIn(f"note-{entry['url'].rsplit('/', 1)[-1]}", batch)

    def test_excluded_block_never_enters_model_or_final_sort(self):
        protected = "## need research\r\n- [Secret](https://example.com/skip) — $1.00 -> $1.00\r\n### Child\r\nDo not change.\r\n"
        source = source_list(4, headed=True) + protected + source_list(1, headed=True, start=5).replace("Products", "After")
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            output = call_local(source)
        self.assertIn(protected, output)
        self.assertTrue(all("example.com/skip" not in s for s in self.requested_markdown(run)))
        self.assertEqual(output.count("example.com/skip"), 1)
        self.assertLess(output.index("## Products"), output.index("## need research"))
        self.assertLess(output.index("## need research"), output.index("## After"))

    def test_same_url_in_distinct_sections_preserves_both_occurrences(self):
        source = "## A\n- [One](https://example.com/p/1)\n## B\n- [Again](https://example.com/p/1)\n"
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            output = call_local(source)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(output.count("](https://example.com/p/1)"), 2)

    def test_one_atomic_row_exceeding_limit_is_explicit_error(self):
        source = "- [One](https://example.com/p/1) and [Two](https://example.com/p/2)\n"
        with patch.object(wa, "_run_chat_research") as run:
            with self.assertRaisesRegex(ValueError, "One source row contains 2"):
                call_local(source, batch_max_products=1)
        run.assert_not_called()

    def test_invalid_limits_fail_before_a_model_call(self):
        for value in (0, -1, True, "3", 3.0):
            with self.subTest(limit=value), patch.object(wa, "_run_chat_research") as run:
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    call_local(source_list(5), batch_max_products=value)
                run.assert_not_called()

    def test_real_helper_repairs_each_batch_once_and_merge_only_formats(self):
        class FakeResponse:
            def __init__(self, body):
                self.body = body

            def read(self):
                return json.dumps(self.body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_endpoint(request, **kwargs):
            payload = json.loads(request.data)
            user = payload["messages"][-1]["content"]
            source = user.split("<product_link_list>\n", 1)[1].split("\n</product_link_list>", 1)[0]
            entries = wa.extract_product_links(source)
            self.assertLessEqual(len(entries), 3)
            output = "## Products\n" + "".join(
                f"- [{row['name'] or 'Product'}]({row['url']})\n" for row in entries
            )
            return FakeResponse({"choices": [{"finish_reason": "stop", "message": {"content": output}}]})

        def fake_pages(entries, *args, **kwargs):
            return [{"url": row["url"], "title": row["name"], "price_value": "10", "currency": "USD",
                     "verification_state": "merchant", "availability": "In stock",
                     "source": "Merchant page"} for row in entries]

        with patch.object(local_runtime, "open_request", side_effect=fake_endpoint) as endpoint, \
             patch.object(wa, "preflight_product_pages", side_effect=fake_pages) as preflight, \
             patch.object(wa, "find_similar_products", return_value={'offers': [], 'research': {'stop_reason': 'mocked bounded search', 'shortfall': 10}}) as similar, \
             patch.object(wa, "finalize_research_output", wraps=wa.finalize_research_output) as finalize, \
             patch.object(wa, "repair_options", wraps=wa.repair_options) as repair, \
             patch.object(wa, "sort_section_products", wraps=wa.sort_section_products) as sort, \
             patch.object(wa, "add_section_totals", wraps=wa.add_section_totals) as total:
            output = call_local(source_list(4, headed=True))
        self.assertEqual(endpoint.call_count, 2)
        self.assertEqual(preflight.call_count, 2)
        self.assertEqual(finalize.call_count, 2)
        repair.assert_not_called()  # The active workflow is similar-product verification.
        covered = {call.args[0] for call in similar.call_args_list}
        self.assertEqual(covered, {f"https://example.com/p/{i}" for i in range(1, 5)})
        for call in similar.call_args_list:
            self.assertEqual(call.kwargs["original_evidence"]["url"], call.args[0])
            self.assertEqual(call.kwargs["quantity"], 1)
        sort.assert_called_once()
        total.assert_called_once()
        self.assertEqual(len(wa.extract_product_links(output)), 4)
        self.assertEqual(output.count("## Products"), 1)

    def test_heading_link_is_context_rather_than_an_extra_product(self):
        source = "## [Linked heading](https://example.com/context)\n" + source_list(3)
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            call_local(source)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(len(wa.extract_product_links(self.requested_markdown(run)[0])), 3)

    def test_default_uses_existing_global_batch_limit(self):
        with patch.object(wa, "LOCAL_BATCH_MAX_PRODUCTS", 1), \
             patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            call_local(source_list(5, headed=True), batch_max_products=None)
        self.assertEqual(run.call_count, 5)

    def test_mixed_bullet_bare_markdown_and_csv_are_all_batched(self):
        source = (
            "## Products\n"
            "- [One](https://example.com/p/1)\n"
            "  - Same product from another source: [Option](https://other.example/1)\n"
            "https://example.com/p/2\n"
            "[Three](<https://example.com/p/3>)\n"
            "Four,https://example.com/p/4\n"
            "- [Five](https://example.com/p/5) and https://example.com/p/6 ([EWG record](https://ewg.org/reference))\n"
        )
        expected = [f"https://example.com/p/{i}" for i in range(1, 7)]
        self.assertEqual(wa.source_product_urls(source), expected)
        with patch.object(wa, "_run_chat_research", side_effect=self.render_batch) as run:
            output = call_local(source)
        self.assertEqual([len(wa.extract_product_links(s)) for s in self.requested_markdown(run)], [3, 3])
        self.assertCountEqual(wa.source_product_urls(output), expected)
        self.assertNotIn("https://other.example/1", wa.source_product_urls(output))
        self.assertNotIn("https://ewg.org/reference", wa.source_product_urls(output))

    def test_mixed_parser_keeps_plain_notes_and_excludes_nested_option_links(self):
        source = (
            "https://example.com/p/1\n"
            "  - Same product from another source: [Option](https://other.example/1)\n"
            "  supporting page https://other.example/note\n"
            "- [Two](https://example.com/p/2)\n"
            '"Three","https://example.com/p/3"\n'
            "## need research\nhttps://example.com/skip\n"
        )
        self.assertEqual(wa.source_product_urls(source), [f"https://example.com/p/{i}" for i in range(1, 4)])


if __name__ == "__main__":
    unittest.main()
