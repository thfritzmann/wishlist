"""Regression tests for the research pipeline.

These tests use small fixtures and do not make network requests.  Live retailer
adapters are exercised separately by running the app.
"""

from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import marketplace_library as ml
import notifications as notif
import web_research as wr

try:
    import wishlist_app as wa
except Exception:  # Tkinter is unavailable on some headless test machines.
    wa = None


class LinkExtractionTests(unittest.TestCase):
    def test_skips_need_research_and_reference_links(self):
        markdown = """## need research
- ef camera lenses

## bathroom
- [floss](https://www.target.com/p/-/A-1) — $9.99 ([alternate](https://www.iherb.com/c/attitude))
- https://www.walmart.com/ip/2
"""
        entries = wr.extract_product_links(markdown)
        self.assertEqual(
            [entry["url"] for entry in entries],
            ["https://www.target.com/p/-/A-1", "https://www.walmart.com/ip/2"],
        )
        self.assertEqual(entries[0]["section"], "bathroom")

    def test_plain_url_list(self):
        entries = wr.extract_product_links("https://a.example/1\nhttps://b.example/2\n")
        self.assertEqual(
            [entry["url"] for entry in entries],
            ["https://a.example/1", "https://b.example/2"],
        )

    def test_keeps_multiple_products_but_skips_labeled_references(self):
        entries = wr.extract_product_links(
            "- [A](https://a.example/1) and [B](https://b.example/2) "
            "([alternate retailer](https://c.example/3))"
        )
        self.assertEqual(
            [entry["url"] for entry in entries],
            ["https://a.example/1", "https://b.example/2"],
        )


class SearchResultTests(unittest.TestCase):
    def test_rejects_unrelated_filler_results(self):
        self.assertFalse(
            wr._result_relevant(
                "site:etsy.com hand carved mountain incense box",
                "Hand - Wikipedia",
                "The terminal part of the vertebrate forelimb.",
                "https://en.wikipedia.org/wiki/Hand",
            )
        )

    def test_rejects_wrong_domain_for_site_query(self):
        self.assertFalse(
            wr._result_relevant(
                "site:ebay.com camera microphone 267823592825",
                "Free Webcam Test Online",
                "Test your camera and microphone.",
                "https://webcam.org/test/",
            )
        )

    def test_accepts_exact_product_result(self):
        self.assertTrue(
            wr._result_relevant(
                "ATTITUDE Sensitive Natural Unscented Deodorant 2.64 oz",
                "ATTITUDE Sensitive Natural Unscented Deodorant, 2.64 oz",
                "Aluminum free deodorant.",
                "https://www.walmart.com/ip/ATTITUDE-Sensitive-Natural-Unscented-Deodorant/20039221814",
            )
        )

    def test_decodes_bing_redirect(self):
        token = base64.urlsafe_b64encode(b"https://www.walmart.com/ip/20039221814").decode().rstrip("=")
        redirect = f"https://www.bing.com/ck/a?u=a1{token}&x=1"
        self.assertEqual(
            wr._decode_bing_redirect(redirect),
            "https://www.walmart.com/ip/20039221814",
        )


class ProductParsingTests(unittest.TestCase):
    def test_jsonld_price_and_availability(self):
        document = """
        <html><head>
        <meta property="og:title" content="Wein MRB625 1.35V Zinc-Air Battery">
        <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"Product","name":"Wein MRB625 1.35V Zinc-Air Battery",
         "offers":{"@type":"Offer","price":"6.99","priceCurrency":"USD",
         "availability":"https://schema.org/InStock"}}
        </script>
        </head></html>
        """
        parser = wr._ProductPageParser()
        parser.feed(document)
        parser.close()
        data = wr._extract_jsonld(parser, "Wein MRB625 1.35V Zinc-Air Battery")
        self.assertEqual(data["price"], "$6.99 USD")
        self.assertEqual(data["price_value"], "6.99")
        self.assertIn("In stock", data["availability"])


@unittest.skipIf(wa is None, "Tkinter is unavailable")
class OutputCleanupTests(unittest.TestCase):
    def test_removes_preface_and_placeholder_bullets(self):
        output = wa.clean_model_markdown(
            "Based on my research, here is the updated Markdown document.\n\n"
            "## bathroom\n\n"
            "- [floss](https://www.target.com/p/-/A-1) — $9.99\n"
            "  - Same product from another source: not verified\n"
            "  - Cheaper alternative: not verified\n"
        )
        self.assertTrue(output.startswith("## bathroom"))
        self.assertNotIn("not verified", output)
        self.assertIn("https://www.target.com/p/-/A-1", output)

    def test_repairs_original_line_with_verified_price(self):
        evidence = [
            {
                "url": "https://www.target.com/p/-/A-1",
                "price_value": "10.59",
                "price": "$10.59",
                "availability": "In stock for shipping (page data)",
                "delivered_estimate": {
                    "item_price": 10.59,
                    "tax": 1.11,
                    "shipping": 5.99,
                    "shipping_note": "estimated $5.99 standard shipping",
                    "delivered_total": 17.69,
                },
            }
        ]
        output = wa.repair_original_entries(
            "## bathroom\n\n- [floss](https://www.target.com/p/-/A-1) — $9.99 (supplied price; unverified)\n",
            evidence,
            10.5,
        )
        self.assertIn("$10.59 -> $17.69 delivered", output)
        self.assertNotIn("supplied price", output)

    def test_quantity_is_multiplied_in_delivered_total(self):
        self.assertEqual(wa.quantity_from_name("light stand X 2"), 2)
        self.assertEqual(wa.quantity_from_name("2x widget"), 2)
        evidence = [
            {
                "url": "https://www.smallrig.com/RT190-Reversible-Portable-Studio-Light-Support-5475.html",
                "price_value": "34.99",
                "currency": "USD",
                "quantity": 2,
                "availability": "In stock (page data)",
                "delivered_estimate": {
                    "item_price": 34.99,
                    "subtotal": 69.98,
                    "tax": 7.35,
                    "shipping": 0.0,
                    "shipping_note": "free standard shipping on $35+",
                    "delivered_total": 77.33,
                },
            }
        ]
        output = wa.repair_original_entries(
            "- [light stand X 2](https://www.smallrig.com/RT190-Reversible-Portable-Studio-Light-Support-5475.html) — $34.99",
            evidence,
            10.5,
        )
        self.assertIn("$34.99 each -> $77.33 delivered", output)
        self.assertNotIn("2 units", output)

    def test_sorts_products_by_cheapest_delivered_total(self):
        markdown = (
            "## bathroom\n\n"
            "- [expensive](https://a.example/1) — $1.00 -> $20.00 delivered\n"
            "- [cheap](https://b.example/2) — $1.00 -> $10.00 delivered\n"
            "- [middle](https://c.example/3) — $1.00 -> $15.00 delivered\n"
        )
        output = wa.sort_section_products(markdown)
        self.assertLess(output.index("[cheap]"), output.index("[middle]"))
        self.assertLess(output.index("[middle]"), output.index("[expensive]"))

    def test_sections_keep_source_order_while_items_sort_lowest_first(self):
        markdown = (
            "* * *\n\n"
            "## need research\n\n- future project idea\n\n"
            "* * *\n\n"
            "## server — $751.39 total\n\n"
            "- [expensive drive](https://a.example/1) — $679.99 -> $751.39 delivered\n"
            "- [cheap drive](https://a.example/2) — $10.00 -> $20.00 delivered\n\n"
            "* * *\n\n"
            "## tools — $162.76 total\n\n"
            "- [pricy ball](https://b.example/1) — $10.98 -> $162.76 delivered\n"
            "- [unpriced tool](https://b.example/2) —\n"
            "- [cheap ball](https://b.example/3) — $1.00 -> $5.00 delivered\n"
        )
        output = wa.finalize_section_layout(markdown)
        self.assertTrue(output.startswith("* * *\n\n## need research"))
        self.assertLess(output.index("## need research"), output.index("## server"))
        self.assertLess(output.index("## server"), output.index("## tools"))
        self.assertLess(output.index("[cheap drive]"), output.index("[expensive drive]"))
        self.assertLess(output.index("[cheap ball]"), output.index("[pricy ball]"))
        self.assertLess(output.index("[pricy ball]"), output.index("[unpriced tool]"))
        self.assertIn("- future project idea", output)

    def test_product_table_rows_sort_within_sections_keeping_section_order(self):
        markdown = (
            "## server\n\n"
            "| Name | Image | Price |\n| --- | --- | --- |\n"
            "| [Drive B](https://a.example/2) | No image | $700.00 -> $751.39 delivered |\n"
            "| [Drive A](https://a.example/1) | No image | $10.00 -> $20.00 delivered |\n"
            "| [Drive C](https://a.example/3) | No image | \u2014 |\n\n"
            "## tools\n\n"
            "| Name | Image | Price |\n| --- | --- | --- |\n"
            "| [Ball B](https://b.example/1) | No image | $10.00 -> $162.76 delivered |\n"
            "| [Ball A](https://b.example/2) | No image | $1.00 -> $5.00 delivered |\n"
        )
        output = wa.sort_section_products(markdown)
        self.assertLess(output.index("## server"), output.index("## tools"))
        self.assertLess(output.index("[Drive A]"), output.index("[Drive B]"))
        self.assertLess(output.index("[Drive B]"), output.index("[Drive C]"))
        self.assertLess(output.index("[Ball A]"), output.index("[Ball B]"))
        self.assertEqual(output.count("| Name | Image | Price |"), 2)

    def test_wishlist_note_table_sorts_items_within_section_only(self):
        markdown = (
            "## expensive section — $20.00 total\n\n"
            "- [A expensive](https://a.example/1) — $2.00 -> $20.00 delivered\n"
            "- [A cheap](https://a.example/2) — $1.00 -> $5.00 delivered\n\n"
            "## cheap section — $5.00 total\n\n"
            "- [B](https://b.example/2) — $1.00 -> $5.00 delivered\n"
        )
        output = wa.render_wishlist_note_table(markdown)
        self.assertLess(output.index("## expensive section"), output.index("## cheap section"))
        self.assertLess(output.index("[A cheap]"), output.index("[A expensive]"))

    def test_wishlist_note_table_normalizes_linked_image_table_without_duplicates(self):
        old_table = (
            "## bathroom — $40.00 total\n\n"
            "| Name | Image | Price |\n| --- | --- | --- |\n\n"
            "| Name | Image | Price |\n| --- | --- | --- |\n"
            "| [Pricy \\| Soap](https://shop.example/pricy) | [![Pricy](https://img.example/pricy.jpg)](https://shop.example/pricy) | [$10.00 -> $30.00 delivered](https://shop.example/pricy) |\n"
            "| [Cheap Soap](https://shop.example/cheap) | [![Cheap](https://img.example/cheap.jpg)](https://shop.example/cheap) | [$2.00 -> $10.00 delivered](https://shop.example/cheap) |\n"
            "| [!(Bogus Image Row](https://img.example/bogus.jpg) | [No image](https://img.example/bogus.jpg) | [\u2014](https://img.example/bogus.jpg) |\n"
        )
        output = wa.render_wishlist_note_table(old_table)
        self.assertEqual(output.count("| Name | Image | Price |"), 1)
        self.assertEqual(output.count("| --- | --- | --- |"), 1)
        self.assertNotIn("Bogus", output)
        self.assertLess(output.index("[Cheap Soap]"), output.index("[Pricy \\| Soap]"))
        rows = [line for line in output.splitlines() if line.startswith("| [")]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(len(wr.scan_markdown_links(row)[0]), 1, "only the product name is hyperlinked")
        self.assertIn("![Cheap Soap](https://img.example/cheap.jpg)", rows[0])
        self.assertIn("$2.00 -> $10.00 delivered", rows[0])
        products = wr.extract_product_links(output)
        self.assertEqual([entry["url"] for entry in products],
                         ["https://shop.example/cheap", "https://shop.example/pricy"])
        self.assertTrue(all(not entry["name"].startswith("!") for entry in products))
        self.assertEqual(wa.render_wishlist_note_table(output), output, "rendering is idempotent")

    def test_section_order_is_preserved_for_need_research_and_unpriced_sections(self):
        markdown = (
            "## need research\n\n- future idea\n\n"
            "## expensive\n\n- [a](https://a.example/1) — $10.00 -> $40.00 delivered\n\n"
            "## unpriced\n\n- [u](https://u.example/1) —\n\n"
            "## cheap\n\n- [b](https://b.example/2) — $1.00 -> $5.00 delivered\n"
        )
        output = wa.finalize_section_layout(markdown)
        self.assertLess(output.index("## need research"), output.index("## expensive"))
        self.assertLess(output.index("## expensive"), output.index("## unpriced"))
        self.assertLess(output.index("## unpriced"), output.index("## cheap"))

    def test_restore_missing_section_heading(self):
        original = "## bathroom\n\n- [floss](https://www.target.com/p/-/A-94643937)\n"
        output = "- [floss](https://www.target.com/p/-/A-94643937) — $1.00 -> $2.00 delivered\n"
        restored = wa.restore_section_headings(output, original)
        self.assertIn("## bathroom", restored)
        self.assertLess(restored.index("## bathroom"), restored.index("[floss]"))

    def test_clean_removes_malformed_top_level_option(self):
        output = wa.clean_model_markdown(
            "## bathroom\n\n"
            "- [floss](https://www.target.com/p/-/A-94643937) — $1.00 -> $2.00 delivered\n"
            "- Cheaper alternative: [other](https://www.example.com/p/2) — $1.00 -> $2.00 delivered\n"
        )
        self.assertNotIn("- Cheaper alternative:", output)
        self.assertIn("[floss]", output)

    def test_auto_fill_adds_missing_same_and_alternative(self):
            evidence = [
                {
                    "url": "https://a.example/1",
                    "page_title": "Example Camera",
                    "name": "example",
                    "price_value": "10.00",
                    "currency": "USD", "verification_state": "merchant", "availability": "In stock",
                    "identifiers": {"gtin13": "1234567890123"},
                }
            ]
            candidate = {
                "title": "Example Camera",
                "url": "https://b.example/2",
                "price_value": 8.0,
                "delivered_estimate": {"delivered_total": 14.0, "shipping_note": "estimated $5.00 shipping"},
                "availability": "In stock",
                "condition": "",
                "seller": "Example Store",
            }
            original = wa._find_cheaper_options
            wa._find_cheaper_options = lambda *args, **kwargs: {
                "same_product_options": [candidate],
                "alternative_options": [{**candidate, "title": "Other Camera", "url": "https://c.example/3"}],
                "ewg_records": [],
            }
            def verified_page(url, zipcode):
                return {"url": url, "title": "Example Camera" if "b.example" in url else "Other Camera",
                        "price_value": 8, "currency": "USD", "verification_state": "merchant",
                        "availability": "In stock", "identifiers": {"gtin13": "1234567890123" if "b.example" in url else "9999999999999"}}
            try:
                with patch.object(wa, "fetch_product_page", side_effect=verified_page):
                    output = wa.auto_fill_cheaper_options(
                    "## bathroom\n\n- [example](https://a.example/1) — $10.00 -> $16.00 delivered\n",
                    evidence,
                    10.5,
                    "60646",
                )
            finally:
                wa._find_cheaper_options = original
            self.assertIn("Same product from another source", output)
            self.assertIn("Cheaper alternative", output)
            self.assertIn("delivered", output)

    def test_section_total_uses_cheapest_option_per_product(self):
        markdown = (
            "## bathroom\n\n"
            "- [a](https://a.example/1) — $1.00 -> $10.00 delivered\n"
            "  - Same product from another source: [b](https://b.example/2) — $1.00 -> $8.00 delivered\n"
            "- [c](https://c.example/3) — $1.00 -> $20.00 delivered\n"
        )
        output = wa.add_section_totals(markdown)
        self.assertIn("## bathroom — $28.00 total", output)

    def test_repair_options_keeps_only_cheaper_same_and_alternative(self):
            markdown = (
                "## bathroom\n\n"
                "- [a](https://a.example/1) — $1.00 -> $10.00 delivered\n"
                "  - Same product from another source: [expensive](https://b.example/2) — $1.00 -> $12.00 delivered\n"
                "  - Same product from another source: [cheap](https://c.example/3) — $1.00 -> $9.00 delivered\n"
                "  - Cheaper alternative: [alt](https://d.example/4) — $1.00 -> $7.00 delivered\n"
            )
            prices = {"a.example": 4, "b.example": 8, "c.example": 3, "d.example": 1}
            def verified_page(url, zipcode):
                host = url.split("/")[2]
                return {"url": url, "title": {"a.example": "original Camera", "b.example": "expensive Camera", "c.example": "cheap Camera", "d.example": "alt Camera"}[host],
                        "price_value": prices[host], "currency": "USD", "verification_state": "merchant", "availability": "In stock",
                        "identifiers": {"gtin13": "9999999999999" if host == "d.example" else "1234567890123"}}
            with patch.object(wa, "fetch_product_page", side_effect=verified_page):
                output = wa.repair_options(markdown, 10.5, "60646")
            self.assertIn("cheap", output)
            self.assertIn("alt", output)
            self.assertNotIn("expensive", output)
            self.assertEqual(output.count("Same product from another source"), 1)
            self.assertEqual(output.count("Cheaper alternative"), 1)

    def test_brand_match_avoids_cross_brand_same_product(self):
        self.assertTrue(
            wa._brand_match(
                "ATTITUDE Sensitive Natural Unscented Deodorant",
                "ATTITUDE Sensitive Natural Deodorant Unscented",
            )
        )
        self.assertFalse(
            wa._brand_match(
                "ATTITUDE Sensitive Natural Unscented Deodorant",
                "Tom's of Maine Unscented Natural Deodorant",
            )
        )

    def test_delivered_estimate_uses_retailer_shipping(self):
        estimate = wa.delivered_estimate("https://www.target.com/p/-/A-1", 10.59, 10.5)
        self.assertEqual(estimate["delivered_total"], 17.69)
        self.assertEqual(estimate["shipping"], 5.99)

        amazon = wa.delivered_estimate("https://www.amazon.com/dp/B0GYB2V3RC", 10.99, 10.5)
        self.assertEqual(amazon["shipping"], 6.99)


@unittest.skipIf(wa is None, "Tkinter is unavailable")
class LocalProviderTests(unittest.TestCase):
    def test_local_model_listing(self):
        class FakeResponse:
            def read(self):
                return json.dumps({"data": [{"id": "model-a"}, {"id": "model-b"}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("local_runtime.open_request", return_value=FakeResponse()):
            ids = wa.local_list_models("http://localhost:1234/v1", "")
        self.assertEqual(ids, ["model-a", "model-b"])

    def test_split_markdown_sections(self):
        sections = wa.split_markdown_sections("## A\n\n- a\n\n## B\n\n- b\n")
        self.assertEqual(len(sections), 2)
        self.assertTrue(sections[0].startswith("## A"))
        self.assertTrue(sections[1].startswith("## B"))

    def test_local_research_uses_chat_completions(self):
        captured = {}

        def fake_run(*args, **kwargs):
            captured.update(kwargs)
            return "ok"

        with patch.object(wa, "_run_chat_research", side_effect=fake_run):
            result = wa.run_local_research(
                "",
                "model-a",
                "http://localhost:1234/v1/",
                "60646",
                "10.5",
                "Chicago, Illinois",
                "pipeline",
                "## A\n\n- [x](https://example.com/p/1)\n",
            )
        self.assertEqual(result, "ok")
        self.assertEqual(captured["endpoint"], "http://localhost:1234/v1/chat/completions")
        self.assertEqual(captured["provider_label"], "Local model")
        self.assertFalse(captured["include_parallel_tools"])


@unittest.skipIf(wa is None, "Tkinter is unavailable")
class JoplinTests(unittest.TestCase):
    def test_find_notebook_by_title(self):
        notebooks = [{"id": "nb1", "title": "02 notes", "parent_id": None}]
        with patch.object(wa, "joplin_list_notebooks", return_value=notebooks):
            found = wa.joplin_find_notebook("http://127.0.0.1:41184", "token", "02 notes")
        self.assertEqual(found["id"], "nb1")

    def test_publish_creates_next_version_and_markdown_note(self):
        captured = {}

        def fake_request(base_url, token, method, path, params=None, payload=None):
            captured.update({"method": method, "path": path, "payload": payload})
            return {"id": "note1", "title": payload["title"]}

        with patch.object(
            wa,
            "joplin_find_notebook",
            return_value={"id": "nb1", "title": "02 notes"},
        ), patch.object(
            wa,
            "joplin_list_note_titles",
            return_value=["wishlist v1", "wishlist v2"],
        ), patch.object(wa, "_joplin_request", side_effect=fake_request):
            versions = {}
            note, title, notebook = wa.publish_markdown_to_joplin(
                "http://127.0.0.1:41184",
                "token",
                "02 notes",
                "wishlist",
                "# Wishlist",
                versions,
            )

        self.assertEqual(title, "wishlist v3")
        self.assertEqual(versions["wishlist"], 3)
        self.assertEqual(notebook["title"], "02 notes")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["path"], "/notes")
        self.assertEqual(captured["payload"]["parent_id"], "nb1")
        self.assertEqual(captured["payload"]["markup_language"], 1)
        self.assertEqual(captured["payload"]["body"], "# Wishlist")

    def _publish(self, base_name, joplin_titles):
        captured = {}

        def fake_request(base_url, token, method, path, params=None, payload=None):
            captured['payload'] = payload
            return {'id': 'note1', 'title': payload['title']}

        with patch.object(wa, 'joplin_find_notebook',
                          return_value={'id': 'nb1', 'title': '02 notes'}), \
                patch.object(wa, 'joplin_list_note_titles', return_value=list(joplin_titles)), \
                patch.object(wa, '_joplin_request', side_effect=fake_request):
            versions = {}
            _, title, _ = wa.publish_markdown_to_joplin(
                'http://127.0.0.1:41184', 'token', '02 notes', base_name, '# Wishlist', versions
            )
        return title, versions, captured['payload']['title']

    def test_versioned_source_name_increments_instead_of_stacking_suffixes(self):
        title, versions, payload_title = self._publish('wishlist v1', ['wishlist v1'])
        self.assertEqual(title, 'wishlist v2')
        self.assertEqual(payload_title, 'wishlist v2')
        self.assertEqual(versions['wishlist'], 2)

    def test_versioned_source_name_respects_newer_joplin_versions(self):
        title, _, _ = self._publish(
            'wishlist v1', ['wishlist v1', 'wishlist v2', 'wishlist v3']
        )
        self.assertEqual(title, 'wishlist v4')

    def test_repeated_version_suffixes_are_collapsed(self):
        title, versions, _ = self._publish('wishlist v1 v1', ['wishlist v1 v1'])
        self.assertEqual(title, 'wishlist v2')
        self.assertEqual(versions['wishlist'], 2)

    def test_underscore_and_version_word_suffixes_are_detected(self):
        self.assertEqual(self._publish('wishlist_v2', [])[0], 'wishlist v3')
        self.assertEqual(self._publish('wishlist version 4', [])[0], 'wishlist v5')

    def test_unknown_notebook_is_rejected(self):
        with patch.object(wa, "joplin_list_notebooks", return_value=[{"id": "1", "title": "Other"}]):
            with self.assertRaises(ValueError):
                wa.joplin_find_notebook("http://127.0.0.1:41184", "token", "02 notes")


if __name__ == "__main__":
    unittest.main()


class UrlIdentityTests(unittest.TestCase):
    def test_tracking_parameters_and_trailing_slash_are_ignored(self):
        base = "https://www.target.com/p/-/A-12345678"
        tracked = "http://target.com/p/-/A-12345678/?utm_source=now&gclid=abc"
        self.assertTrue(wr.urls_equivalent(base, tracked))

    def test_different_products_are_not_equivalent(self):
        self.assertFalse(
            wr.urls_equivalent(
                "https://www.target.com/p/-/A-11111111",
                "https://www.target.com/p/-/A-22222222",
            )
        )

    def test_product_identity_uses_retailer_ids(self):
        self.assertEqual(
            wr.product_identity("https://www.amazon.com/Some-Title/dp/B08N5WRWNW/ref=sr_1_1"),
            "amazon.com:b08n5wrwnw",
        )


class OriginalLinkRepairTests(unittest.TestCase):
    def test_rewritten_and_dropped_links_are_restored(self):
        original = (
            "## bathroom\n"
            "- [Floss](https://www.target.com/p/-/A-11111111)\n"
            "- [Toothpaste](https://www.walmart.com/ip/222222222)\n"
        )
        model_output = (
            "## bathroom\n"
            "- [Floss](https://www.target.com/p/floss/-/A-11111111?utm_source=x) — $4.99 -> $7.10 delivered (tax)\n"
        )
        repaired = wa.restore_original_urls(model_output, original, [], 10.0)
        self.assertIn("https://www.target.com/p/-/A-11111111", repaired)
        self.assertIn("https://www.walmart.com/ip/222222222", repaired)
        missing, unexpected = wa.match_supplied_urls(original, repaired)
        self.assertEqual(missing, [])
        self.assertEqual(unexpected, [])

    def test_unexpected_top_level_entry_becomes_a_cheaper_option(self):
        original = "- [Floss](https://www.target.com/p/-/A-11111111)\n"
        model_output = (
            "- [Floss](https://www.target.com/p/-/A-11111111) — $4.99 -> $7.10 delivered (tax)\n"
            "- [Other floss](https://www.iherb.com/pr/x) — $3.99 -> $5.90 delivered (tax)\n"
        )
        repaired = wa.restore_original_urls(model_output, original, [], 10.0)
        self.assertIn("  - Cheaper alternative: [Other floss]", repaired)
        missing, unexpected = wa.match_supplied_urls(original, repaired)
        self.assertEqual(unexpected, [])

    def test_validate_markdown_accepts_normalised_links(self):
        original = "- [Floss](https://www.target.com/p/-/A-11111111)\n"
        result = (
            "## Bathroom\n"
            "- [Floss](http://target.com/p/-/A-11111111/?utm_campaign=z) — $4.99 -> $7.10 delivered (tax)\n"
        )
        self.assertEqual(wa.validate_markdown(original, result), [])

    def test_option_coverage_counts_verified_options(self):
        markdown = (
            "- [Floss](https://www.target.com/p/-/A-11111111) — $4.99 -> $7.10 delivered\n"
            "  - Same product from another source: [x](https://www.walmart.com/ip/1) — $4.49 -> $6.50 delivered\n"
        )
        coverage = wa.option_coverage(markdown)
        self.assertEqual(coverage["products"], 1)
        self.assertEqual(coverage["same"], 1)
        self.assertEqual(coverage["alternative"], 0)


class MarketplaceLibraryTests(unittest.TestCase):
    def test_library_parses_bundled_catalogue(self):
        stats = ml.stats()
        self.assertTrue(stats["found"], stats["path"])
        self.assertGreater(stats["total"], 500)

    def test_ranking_prefers_large_general_marketplaces(self):
        hosts = [source.host for source in ml.rank_sources("Sony wireless headphones", limit=5)]
        self.assertIn("ebay.com", hosts)
        self.assertIn("amazon.com", hosts)

    def test_site_queries_use_site_prefix(self):
        queries = ml.site_search_queries("used iPhone 13", condition="used", limit=3)
        self.assertTrue(queries)
        for host, query in queries:
            self.assertTrue(query.startswith("site:" + host))

    def test_missing_library_falls_back(self):
        import site_catalog
        with patch.object(ml, "library_path", return_value=Path("does-not-exist.md")), \
                patch.object(site_catalog, "sources", return_value=[]):
            sources = ml.load(force=True)
            self.assertTrue(sources)
            self.assertTrue(all(source.source_id.startswith("fallback-") for source in sources))
        ml.load(force=True)


class NotificationTests(unittest.TestCase):
    def test_refuses_non_allowlisted_chat(self):
        with self.assertRaises(PermissionError):
            notif.send_message("token", "12345", "hello")

    def test_sends_to_allowlisted_chat(self):
        with patch.object(notif, "_api", return_value={"ok": True, "result": {"message_id": 1}}) as api:
            notif.send_message("token", "9250414461", "hello")
        payload = api.call_args[0][2]
        self.assertEqual(payload["chat_id"], "9250414461")

    def test_long_messages_are_truncated(self):
        with patch.object(notif, "_api", return_value={"ok": True, "result": {}}) as api:
            notif.send_message("token", "9250414461", "x" * (notif.MAX_MESSAGE_CHARS + 500))
        payload = api.call_args[0][2]
        self.assertLessEqual(len(payload["text"]), notif.MAX_MESSAGE_CHARS)
