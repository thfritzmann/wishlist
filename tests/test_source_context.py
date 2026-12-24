"""Offline regression tests: model omissions must not remove source-owned notes."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_runtime
import wishlist_app as wa


class Response:
    def __init__(self, text):
        self.text = text

    def read(self):
        return json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": self.text}}]}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def page(url, name="Acme Camera", price=100, **extra):
    return {"url": url, "title": name, "price_value": price, "currency": "USD",
            "verification_state": "merchant", "availability": "In stock",
            "identifiers": {"gtin13": "1234567890123"}, **extra}


class SourceContextTests(unittest.TestCase):
    def setUp(self):
        self.block_network = patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden"))
        self.block_network.start()
        self.addCleanup(self.block_network.stop)

    def local(self, source, answer=None):
        def endpoint(request, **kwargs):
            payload = json.loads(request.data)
            user = payload["messages"][-1]["content"]
            markdown = user.split("<product_link_list>\n", 1)[1].split("\n</product_link_list>", 1)[0]
            entries = wa.extract_product_links(markdown)
            text = answer(entries) if answer else "".join(
                f"- [{row['name']}]({row['url']}) — $1.00 -> $1.00 delivered\n" for row in reversed(entries)
            )
            return Response(text)

        with patch.object(local_runtime, "open_request", side_effect=endpoint) as requests, \
             patch.object(wa, "preflight_product_pages", side_effect=lambda entries, *a, **k: [page(row["url"], row["name"]) for row in entries]), \
             patch.object(wa, "find_similar_products", return_value={'offers': [], 'research': {'stop_reason': 'mocked bounded search', 'shortfall': 10}}), \
             patch.object(wa, "find_exact_product_elsewhere", return_value={'same_product_options': [], 'checked_listings': 0, 'research': {'queries_used': 0, 'stop_reason': 'offline fixture'}}):
            output = wa.run_local_research("", "model", "http://localhost:1235/v1", "60646", "10.5", "Chicago", "pipeline", source)
        return output, requests.call_count

    def products(self, output):
        return [block for section in wa._l01_reference_document_sections(output)
                for block in wa._l01_reference_section_blocks(section["text"])[1]]

    def test_one_request_restores_title_section_context_and_omitted_note(self):
        source = "# My list\nOverall context.\n\n## Cameras — $999.00 total\nSection context.\n- [Camera](https://example.com/p/1)\n  - NOTE: keep red variant.\n"
        output, calls = self.local(source)
        self.assertEqual(calls, 1)
        for literal in ("# My list", "Overall context.", "Section context.", "NOTE: keep red variant."):
            self.assertEqual(output.count(literal), 1)
        self.assertNotIn("$999.00", output)
        self.assertIn("$100.00 ->", output)

    def test_real_batch_helpers_restore_omitted_notes_after_model_reordering(self):
        source = "## Products\nBatch context.\n" + "".join(
            f"- [Camera {i}](https://example.com/p/{i})\n  - NOTE-{i}: original requirement.\n" for i in range(1, 9)
        )
        output, calls = self.local(source)
        self.assertEqual(calls, 3)
        self.assertEqual(output.count("## Products"), 1)
        self.assertEqual(output.count("Batch context."), 1)
        for product in self.products(output):
            ident = product["entries"][0]["url"].rsplit("/", 1)[-1]
            self.assertIn(f"NOTE-{ident}:", product["text"])
        for i in range(1, 9):
            self.assertEqual(output.count(f"NOTE-{i}:"), 1)

    def test_duplicate_url_in_sections_keeps_distinct_notes_and_context(self):
        url = "https://example.com/p/1"
        source = f"## A\nContext A.\n- [First]({url})\n  - NOTE-A\n## B\nContext B.\n- [Second]({url})\n  - NOTE-B\n"
        output, calls = self.local(source)
        self.assertEqual(calls, 2)
        first, second = self.products(output)
        self.assertIn("NOTE-A", first["text"])
        self.assertNotIn("NOTE-B", first["text"])
        self.assertIn("NOTE-B", second["text"])
        self.assertNotIn("NOTE-A", second["text"])
        self.assertEqual(output.count(f"]({url})"), 2)

    def test_same_section_duplicate_url_uses_label_before_occurrence(self):
        url = "https://example.com/p/1"
        source = f"## A\n- [First]({url})\n  - NOTE-FIRST\n- [Second]({url})\n  - NOTE-SECOND\n"
        output, calls = self.local(source)
        first, second = self.products(output)
        self.assertIn("[First]", first["text"])
        self.assertIn("NOTE-FIRST", first["text"])
        self.assertNotIn("NOTE-SECOND", first["text"])
        self.assertIn("[Second]", second["text"])
        self.assertIn("NOTE-SECOND", second["text"])

    def test_plain_continuation_stays_beneath_its_original_when_sorted(self):
        source = "https://example.com/p/1\nPlain note for one.\n  - Child note one.\nhttps://example.com/p/2\nPlain note for two.\n"
        output, calls = self.local(source)
        one, two = self.products(output)
        self.assertIn("  Plain note for one.", one["text"])
        self.assertIn("  - Child note one.", one["text"])
        self.assertNotIn("Plain note for two.", one["text"])
        self.assertIn("  Plain note for two.", two["text"])

    def test_echoed_source_notes_are_restored_only_once(self):
        source = "## A\n- [Camera](https://example.com/p/1)\n  - NOTE-ONCE\n"
        output, _ = self.local(source, lambda rows: f"- [Camera]({rows[0]['url']})\n  - NOTE-ONCE\n")
        self.assertEqual(output.count("NOTE-ONCE"), 1)

    def test_notes_mentioning_same_product_are_not_mistaken_for_old_options(self):
        notes = ["Requirement: exact same product size and black color.",
                 "Need the same product as my existing camera."]
        source = "## A\n- [Camera](https://example.com/p/1)\n" + "".join(f"  - {note}\n" for note in notes)
        output, _ = self.local(source)
        for note in notes:
            self.assertEqual(output.count(note), 1)

    def test_historical_note_prices_do_not_set_sort_order_or_section_total(self):
        source = "## A\n- [One](https://example.com/p/1)\n  - Reference from last week: $1.00 -> $1.00 delivered\n- [Two](https://example.com/p/2)\n"
        raw = "- [One](https://example.com/p/1) — $100.00 -> $100.00 delivered\n- [Two](https://example.com/p/2) — $50.00 -> $50.00 delivered\n"
        output = wa.add_section_totals(wa.sort_section_products(wa.restore_source_context(raw, source)))
        self.assertIn("## A — $150.00 total", output)
        self.assertLess(output.index("[Two]"), output.index("[One]"))
        self.assertIn("Reference from last week: $1.00 -> $1.00 delivered", output)

    def test_missing_model_product_is_repaired_with_its_source_note(self):
        source = "## A\n- [One](https://example.com/p/1)\n  - NOTE-ONE\n- [Two](https://example.com/p/2)\n  - NOTE-TWO\n"
        output, _ = self.local(source, lambda rows: f"- [One]({rows[0]['url']})\n")
        self.assertEqual(len(self.products(output)), 2)
        self.assertIn("NOTE-TWO", self.products(output)[1]["text"])
        self.assertEqual(output.count("NOTE-TWO"), 1)

    def test_dropped_duplicate_does_not_steal_later_occurrence_new_options(self):
        url = "https://example.com/p/1"
        source = f"## A\n- [First]({url})\n  - NOTE-FIRST\n- [Second]({url})\n  - NOTE-SECOND\n"
        raw = f"## A\n- [Second]({url}) — $100.00 -> $100.00 delivered\n  - Same product from another source: [Fresh](https://other.example/fresh) — $50.00 -> $50.00 delivered\n"
        repaired = wa.restore_original_urls(raw, source)
        output = wa.restore_source_context(repaired, source)
        first, second = self.products(output)
        self.assertIn("NOTE-FIRST", first["text"])
        self.assertNotIn("other.example/fresh", first["text"])
        self.assertIn("NOTE-SECOND", second["text"])
        self.assertIn("other.example/fresh", second["text"])

    def test_old_source_price_and_option_subtrees_do_not_replace_fresh_research(self):
        original, fresh = "https://example.com/p/1", "https://other.example/products/fresh"
        source = f"## A\n- [Acme Camera]({original}) — $999.00 -> $999.00 delivered\n  - Requirement: red model.\n  - Same product from another source: [Stale](https://old.example/products/obsolete) — $1.00 -> $1.00 delivered\n    - Old option-only context.\n  - Cheaper alternative: [Stale](https://old.example/products/other)\n  - Final requirement.\n"
        answer = f"- [Acme Camera]({original}) — $1.00 -> $1.00 delivered\n  - Same product from another source: [Fresh]({fresh}) — $1.00 -> $1.00 delivered\n"
        evidence = wa.build_page_evidence(wa.extract_product_links(source), [page(original)], 0)
        with patch.object(wa, "fetch_product_page", side_effect=lambda url, zipcode: page(url, price=70) if url == fresh else self.fail("stale source option was fetched")), \
             patch.object(wa, "find_exact_product_elsewhere", return_value={'same_product_options': [], 'checked_listings': 0, 'research': {'queries_used': 0, 'stop_reason': 'offline fixture'}}), \
             patch.object(wa, "find_similar_products", return_value={
                 'offers': [{**page(fresh, name="Acme Camera red", price=70), 'quantity': 1,
                             'delivered_estimate': wa.delivered_estimate(fresh, 70, 0)}],
                 'research': {'stop_reason': 'mocked bounded search', 'shortfall': 9}}):
            output = wa.finalize_research_output(answer, source, evidence, 0, "")
        self.assertIn("$100.00 ->", output)
        self.assertIn("$70.00 ->", output)
        self.assertIn(f"]({fresh})", output)
        self.assertIn("Requirement: red model.", output)
        self.assertIn("Final requirement.", output)
        for stale in ("$999.00", "old.example", "Old option-only context."):
            self.assertNotIn(stale, output)

    def test_emphasized_old_option_labels_cannot_bypass_source_option_removal(self):
        for label in ("**Cheaper alternative:**", "**Cheaper alternative**:",
                      "*Cheaper alternative:*", "__Same product from another source:__",
                      "`Same product:`", "~~Cheaper alternative:~~"):
            with self.subTest(label=label):
                source = ("## A\n- [Camera](https://example.com/p/1)\n"
                          f"  - {label} [Old](https://old.example/obsolete) — $1.00 -> $1.00 delivered\n"
                          "    - Old offer-only details.\n  - Requirement: black.\n")
                output, _ = self.local(source)
                self.assertNotIn("old.example", output)
                self.assertNotIn("Old offer-only details.", output)
                self.assertNotIn("$1.00 -> $1.00", output)
                self.assertIn("Requirement: black.", output)

    def test_offer_like_constraints_without_url_or_delivered_price_are_preserved(self):
        notes = ("Same product: blue variant only", "**Same product:** black variant only",
                 "Cheaper alternative: must be red and cost less than $80.00")
        source = "## A\n- [Camera](https://example.com/p/1)\n" + "".join(f"  - {note}\n" for note in notes)
        output, _ = self.local(source)
        for note in notes:
            self.assertEqual(output.count(note), 1)

    def test_explicit_old_delivered_price_claim_without_link_is_not_restored(self):
        source = ("## A\n- [Camera](https://example.com/p/1)\n"
                  "  - **Cheaper alternative:** $1.00 -> $1.00 delivered\n"
                  "    - Old offer-only details.\n  - Requirement: black.\n")
        output, _ = self.local(source)
        self.assertNotIn("$1.00 -> $1.00", output)
        self.assertNotIn("Old offer-only details.", output)
        self.assertIn("Requirement: black.", output)

    def test_multiline_old_offer_subtrees_are_removed_but_constraint_subtrees_survive(self):
        for old_offer in ("[Old](https://old.example/obsolete) — $1.00 -> $1.00 delivered",
                          "[Old](https://old.example/obsolete)", "$1.00 -> $1.00 delivered"):
            with self.subTest(old_offer=old_offer):
                source = ("## A\n- [Camera](https://example.com/p/1)\n"
                          "  - **Cheaper alternative:**\n"
                          f"    {old_offer}\n    - Old offer-only details.\n"
                          "  - Same product: blue variant only\n    - Only blue fits.\n"
                          "  - Cheaper alternative: constraints\n    - Must cost less than $80.00.\n"
                          "  - Reference only:\n    https://reference.example/context\n")
                output, _ = self.local(source)
                for stale in ("old.example", "$1.00 -> $1.00", "Old offer-only details.", "**Cheaper alternative:**"):
                    self.assertNotIn(stale, output)
                for note in ("Same product: blue variant only", "Only blue fits.",
                             "Cheaper alternative: constraints", "Must cost less than $80.00.",
                             "Reference only:", "https://reference.example/context"):
                    self.assertEqual(output.count(note), 1)


if __name__ == "__main__":
    unittest.main()
