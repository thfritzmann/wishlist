"""No-network regressions for original evidence through model and merge repairs."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_runtime
import wishlist_app as app

ORIGINAL = "https://www.adafruit.com/product/5888"
LEAD = "https://example.com/p/lead"


class Response:
    def __init__(self, text):
        self.text = text

    def read(self):
        return json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": self.text}}]}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class EvidenceMergeTests(unittest.TestCase):
    def setUp(self):
        self.network = patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def source(self):
        return ("## Electronics\n- [NeoRGB, x1](" + ORIGINAL + ")\n  - NOTE-NEO: exact requested board.\n"
                f"- [Lead]({LEAD})\n  - NOTE-LEAD\n"
                "- [Third](https://example.com/p/3)\n- [Fourth](https://example.com/p/4)\n")

    def run_local(self, source, render, *, body_filter=None, option_pages=None):
        def pages(entries, *args, **kwargs):
            return [{"url": entry["url"], "title": "Adafruit NeoRGB Stemma - NeoPixel to RGB PWM LEDs and Strips" if entry["url"] == ORIGINAL else entry["name"], "price_value": 4.95 if entry["url"] == ORIGINAL else 10,
                     "currency": "USD", "availability": "In stock", "source": "Merchant page",
                     "identifiers": {"gtin13": "1234567890123"},
                     "verification_state": "lead" if entry["url"] == LEAD else "merchant"}
                    for entry in entries]

        def endpoint(request, **kwargs):
            payload = json.loads(request.data)
            user = next(message["content"] for message in payload["messages"] if "<product_link_list>" in str(message.get("content", "")))
            source_batch = user.split("<product_link_list>\n", 1)[1].split("\n</product_link_list>", 1)[0]
            entries = app.extract_product_links(source_batch)
            return Response(render(entries) if "<product_link_list>" in str(payload["messages"][-1].get("content", "")) else self.rows(entries))

        with patch.object(local_runtime, "open_request", side_effect=endpoint), \
             patch.object(app, "preflight_product_pages", side_effect=pages) as preflight, \
             patch.object(app, "find_similar_products", return_value={'offers': [], 'research': {'stop_reason': 'mocked bounded search', 'shortfall': 10}}) as similar, \
             patch.object(app, "find_exact_product_elsewhere", return_value={'same_product_options': [], 'checked_listings': 0, 'research': {'queries_used': 0, 'stop_reason': 'offline fixture'}}), \
             patch.object(app, "fetch_product_page", side_effect=lambda url, zipcode: option_pages[url] if option_pages and url in option_pages else self.fail("unexpected refetch")):
            if body_filter:
                with patch.object(app, "_l01_reference_batch_body", side_effect=body_filter):
                    output = app.run_local_research("", "fixture", "http://localhost:1235/v1", "60646", "10.5", "Chicago", "pipeline", source)
            else:
                output = app.run_local_research("", "fixture", "http://localhost:1235/v1", "60646", "10.5", "Chicago", "pipeline", source)
        preflight.similar_calls = list(similar.call_args_list)
        return output, preflight

    @staticmethod
    def rows(entries):
        return "".join(f"- [{entry['name']}]({entry['url']}) — delivered estimate unavailable\n" for entry in entries)

    def assert_original_and_lead(self, output):
        neo = next(line for line in output.splitlines() if f"]({ORIGINAL})" in line)
        self.assertIn("$4.95 -> $11.46 delivered", neo)
        self.assertNotIn("unavailable", neo)
        lead = next(line for line in output.splitlines() if f"]({LEAD})" in line)
        self.assertTrue(lead.rstrip().endswith("—"), lead)
        self.assertNotIn("$", lead)
        self.assertNotIn("-> $", lead)
        self.assertEqual(output.count("NOTE-NEO: exact requested board."), 1)
        self.assertEqual(output.count("NOTE-LEAD"), 1)

    def test_textual_tool_payload_cannot_displace_verified_original(self):
        entries = app.extract_product_links(self.source())
        pages = [{"url": entry["url"], "title": "Adafruit NeoRGB Stemma - NeoPixel to RGB PWM LEDs and Strips" if entry["url"] == ORIGINAL else entry["name"],
                  "price_value": 4.95 if entry["url"] == ORIGINAL else 10, "currency": "USD", "availability": "In stock",
                  "verification_state": "lead" if entry["url"] == LEAD else "merchant"} for entry in entries]
        evidence = app.build_page_evidence(entries, pages, 10.5)
        payload = {"name": "find_cheaper_options", "arguments": {"product_url": ORIGINAL,
                   "product_title": "Adafruit NeoRGB Stemma - NeoPixel to RGB PWM LEDs and Strips", "original_total": 11.46}}
        raw = "## Electronics\n" + json.dumps(payload) + "\n</tool_call>\n  - NOTE-NEO: exact requested board.\n" + self.rows(entries[1:])
        with patch.object(app, "find_similar_products", return_value={'offers': [], 'research': {'stop_reason': 'mocked bounded search', 'shortfall': 10}}), \
             patch.object(app, "find_exact_product_elsewhere", return_value={'same_product_options': [], 'checked_listings': 0, 'research': {'queries_used': 0, 'stop_reason': 'offline fixture'}}), \
             patch.object(app, "fetch_product_page", side_effect=AssertionError("unexpected refetch")):
            output = app.finalize_research_output(raw, self.source(), evidence, 10.5, "60646")
        self.assert_original_and_lead(output)
        self.assertNotIn('"name": "find_cheaper_options"', output)
        self.assertNotIn("</tool_call>", output)

    def test_model_omission_restores_merchant_price_but_not_search_lead(self):
        output, _ = self.run_local(self.source(), lambda entries: "## Electronics\n" + self.rows(entries[2:]) if len(entries) > 1 else self.rows(entries))
        self.assert_original_and_lead(output)

    def test_angle_and_bare_product_rows_are_normalized_and_evidence_repaired(self):
        for style in ("angle", "bare", "bare_bullet"):
            with self.subTest(style=style):
                def render(entries):
                    first = entries[0]
                    if style == "angle":
                        line = f"- [{first['name']}](<{first['url']}>)"
                    else:
                        line = ("- " if style == "bare_bullet" else "") + first["url"]
                    return line + " — delivered estimate unavailable\n" + self.rows(entries[1:])
                output, _ = self.run_local(self.source(), render)
                self.assert_original_and_lead(output)
                self.assertNotIn("</tool_call>", output)

    def test_outer_missing_row_reuses_run_evidence_without_refetch(self):
        real_body = app._l01_reference_batch_body

        def drop_one(output, prefix):
            body = real_body(output, prefix)
            return "\n".join(line for line in body.splitlines() if f"]({ORIGINAL})" not in line)

        output, _ = self.run_local(self.source(), self.rows, body_filter=drop_one)
        self.assert_original_and_lead(output)

    def test_angle_original_reaches_similar_finder_with_verified_total_and_quantity(self):
        def render(entries):
            return "".join(f"- [{entry['name']}](<{entry['url']}>) — delivered estimate unavailable\n" for entry in entries)

        output, preflight = self.run_local(self.source(), render)
        calls = [call for call in preflight.similar_calls if call.args[0] == ORIGINAL]
        self.assertTrue(calls)
        for call in calls:
            evidence = call.kwargs["original_evidence"]
            self.assertEqual(evidence["quantity"], 1)
            self.assertEqual(evidence["verification_state"], "merchant")
            self.assertEqual(evidence["delivered_estimate"]["delivered_total"], 11.46)
        self.assert_original_and_lead(output)

    def test_repeated_url_quantities_keep_evidence_notes_and_excluded_block(self):
        protected = f"## need research\r\n- [Excluded]({ORIGINAL}) — $999.00\r\n  - DO-NOT-CHANGE\r\n"
        source = (f"## A\n- [NeoRGB, x1]({ORIGINAL})\n  - NOTE-ONE\n"
                  f"## B\n- [NeoRGB, x2]({ORIGINAL})\n  - NOTE-TWO\n" + protected)
        output, preflight = self.run_local(source, lambda entries: "## Electronics\nNo other offers.")
        self.assertEqual(sum(len(call.args[0]) for call in preflight.call_args_list), 2)
        self.assertIn(protected, output)
        one, two = [block for section in app._l01_reference_document_sections(output) if not section["protected"]
                    for block in app._l01_reference_section_blocks(section["text"])[1]]
        self.assertIn("$4.95 -> $11.46 delivered", one["text"])
        self.assertIn("NOTE-ONE", one["text"])
        self.assertNotIn("NOTE-TWO", one["text"])
        self.assertIn("$4.95 each -> $16.93 delivered", two["text"])
        self.assertIn("NOTE-TWO", two["text"])
        self.assertNotIn("NOTE-ONE", two["text"])

    def test_model_options_do_not_bypass_similar_verification_or_change_owned_quantities(self):
        offer = "https://other.example/products/same-board"
        option_pages = {offer: {"url": offer, "title": "Adafruit NeoRGB Stemma - NeoPixel to RGB PWM LEDs and Strips",
                               "price_value": 1, "currency": "USD", "availability": "In stock",
                               "verification_state": "merchant", "identifiers": {"gtin13": "1234567890123"}}}
        def render(entries):
            return "".join(f"- **[{entry['name']}]({entry['url']})**\n  - Same product from another source: [Fresh]({offer}) — $1.00 -> $7.10 delivered\n"
                           for entry in entries)
        for second_in_scope in (True, False):
            with self.subTest(second_in_scope=second_in_scope):
                first = f"## A\n- [NeoRGB, x1]({ORIGINAL})\n  - NOTE-ONE\n"
                second = f"## B\n- [NeoRGB, x2]({ORIGINAL})\n  - NOTE-TWO\n"
                source = first + (second if second_in_scope else second.replace("## B", "## need research"))
                output, _ = self.run_local(source, render, option_pages=option_pages)
                self.assertIn("$4.95 -> $11.46 delivered", output)
                self.assertEqual(output.count("NOTE-ONE"), 1)
                self.assertEqual(output.count("NOTE-TWO"), 1)
                if second_in_scope:
                    self.assertIn("$4.95 each -> $16.93 delivered", output)
                    self.assertNotIn(offer, output)
                else:
                    self.assertIn(second.replace("## B", "## need research"), output)
                    self.assertNotIn(offer, output)
                    self.assertNotIn("$1.00 -> $7.10 delivered", output)
                self.assertNotIn("Shortfall:", output)
                self.assertNotIn("Similar product", output)


if __name__ == "__main__":
    unittest.main()
