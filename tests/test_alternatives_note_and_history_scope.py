"""Tests for product-table notes, images, cumulative alternatives, and History scope."""
from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import price_history
import price_tracking
import web_research as wr
import wishlist_app as app


ORIGINAL = "https://www.target.com/p/-/A-1"
ALT_WALMART = "https://www.walmart.com/ip/100"
ALT_AMAZON = "https://www.amazon.com/dp/B000000001"

WISHLIST_MARKDOWN = (
    "* * *\n\n"
    "## need research\n\n"
    "- future project idea\n\n"
    "* * *\n\n"
    "## bathroom — $17.03 total\n\n"
    f"- [Cocolab Floss | Mint]({ORIGINAL}) — $9.99 -> $17.03 delivered\n"
    f"    - (&) 1 -> [Old Alt]({ALT_WALMART}) — $2.00 -> $8.00 delivered\n"
    "- [Unpriced Product](https://www.pelican.com/us/en/product/cases/air/1535?sku=1) —\n"
)

LEGACY_ALTERNATIVES_BODY = (
    "&nbsp;\n\n"
    "## bathroom\n\n"
    f"- [Cocolab Floss]({ORIGINAL}) — $9.99 -> $17.03 delivered\n"
    "    \n"
    f"    - (&) 1 -> [Old Alt]({ALT_WALMART}) — $2.00 -> $8.00 delivered\n"
    f"    - (&) 2 -> [Amazon Alt]({ALT_AMAZON}) — $3.00 -> $9.00 delivered\n"
)


class ImageExtractionTests(unittest.TestCase):
    def test_generic_page_prefers_primary_product_jsonld_image(self):
        html = (
            "<html><head><title>Widget</title>"
            '<meta property="og:image" content="https://img.example/og.jpg">'
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product",'
            '"name":"Widget","image":["https://img.example/ld.jpg"],'
            '"offers":{"@type":"Offer","price":"12.34","priceCurrency":"USD",'
            '"availability":"https://schema.org/InStock"}}</script></head><body></body></html>'
        )
        url = "https://shop.example/products/widget"
        result = wr._parse_generic_document(url, url, html)
        self.assertEqual(result["image"], "https://img.example/ld.jpg")
        self.assertEqual(result["price"], "$12.34 USD")

    def test_og_image_and_relative_candidates_are_normalized(self):
        html = (
            '<html><head><title>Plain Product</title>'
            '<meta property="og:image" content="//cdn.example/p.jpg"></head><body></body></html>'
        )
        url = "https://shop.example/products/a"
        result = wr._parse_generic_document(url, url, html)
        self.assertEqual(result["image"], "https://cdn.example/p.jpg")
        self.assertEqual(wr._image_url("/images/rel.jpg", "https://shop.example/products/a"),
                         "https://shop.example/images/rel.jpg")
        self.assertEqual(wr._image_url({"@type": "ImageObject", "contentUrl": "https://img.example/x.jpg"}),
                         "https://img.example/x.jpg")
        self.assertEqual(wr._image_url("javascript:alert(1)"), "")
        self.assertEqual(wr._image_url("data:image/png;base64,AAAA"), "")

    def test_amazon_document_image_and_etsy_payload_image(self):
        html = (
            "<html><head><title>Widget | Amazon.com</title></head><body>"
            '<img id="landingImage" data-old-hires="https://m.media-amazon.com/images/I/hero.jpg" '
            'src="https://m.media-amazon.com/images/I/small.jpg">'
            '<div id="corePriceDisplay_desktop_feature_div"><span class="a-price">'
            '<span class="a-offscreen">$19.99</span></span></div>'
            '<div id="add-to-cart-button"></div></body></html>'
        )
        page = wr._parse_amazon_document("https://www.amazon.com/dp/B0TEST1234", html, source="Amazon product page")
        self.assertEqual(page["image"], "https://m.media-amazon.com/images/I/hero.jpg")
        self.assertEqual(page["price_value"], "19.99")
        payload = {"images": [{"url_75x75": "https://i.etsystatic.com/s.jpg",
                               "url_570xN": "https://i.etsystatic.com/large.jpg"}]}
        self.assertEqual(wr._image_from_payload(payload), "https://i.etsystatic.com/large.jpg")
        walmart = {"imageInfo": {"thumbnailUrl": "https://i5.walmartimages.com/thumb.jpg",
                                  "allImages": [{"url": "https://i5.walmartimages.com/full.jpg"}]}}
        self.assertEqual(wr._image_from_payload(walmart), "https://i5.walmartimages.com/full.jpg")

    def test_page_result_never_keeps_unsafe_image_urls(self):
        result = wr._page_result(url="https://shop.example/p/1", title="Widget", image="javascript:alert(1)")
        self.assertEqual(result["image"], "")

    def test_alternate_offers_carry_page_images(self):
        page = {
            "url": "https://other.example/products/alt", "title": "Epsom Salt 4 lb", "price_value": "2.00",
            "currency": "USD", "price_status": "verified", "verification_state": "merchant",
            "availability": "In stock", "image": "https://img.example/alt.jpg",
            "brand": "Up&Up", "identifiers": {"gtin12": "0123456789012"}, "variants": {},
            "category": "", "product_type": "",
        }
        offer = app._offer_from_evidence(
            page["url"], page,
            {"url": ORIGINAL, "title": "Epsom Salt 4 lb", "price_value": "9.99", "currency": "USD",
             "price_status": "verified", "verification_state": "merchant", "availability": "In stock",
             "brand": "Up&Up", "identifiers": {"gtin12": "0123456789012"}},
            0, "same")
        self.assertIsNotNone(offer)
        self.assertEqual(offer["image"], "https://img.example/alt.jpg")


class WishlistTableTests(unittest.TestCase):
    def test_wishlist_note_is_a_linked_name_image_price_table(self):
        images = {app._similar_url_key(ORIGINAL): "https://img.example/floss.jpg"}
        output = app.render_wishlist_note_table(WISHLIST_MARKDOWN, images)
        self.assertEqual(output.count("| Name | Image | Price |"), 1)
        self.assertIn("| --- | --- | --- |", output)
        rows = [line for line in output.splitlines() if line.startswith("| [")]
        self.assertEqual(len(rows), 2)
        first, second = rows
        self.assertIn("[Cocolab Floss \\| Mint](" + ORIGINAL + ")", first)
        self.assertIn("| ![Cocolab Floss \\| Mint](https://img.example/floss.jpg) |", first)
        self.assertIn("| $9.99 -> $17.03 delivered |", first)
        self.assertEqual(len(wr.scan_markdown_links(first)[0]), 1, "only the product name is hyperlinked")
        self.assertEqual(wr.scan_markdown_links(first)[0][0][3], ORIGINAL)
        self.assertIn("| No image |", second)
        self.assertIn("| \u2014 |", second)
        self.assertEqual(len(wr.scan_markdown_links(second)[0]), 1, "only the product name is hyperlinked")
        self.assertEqual(wr.scan_markdown_links(second)[0][0][3], "https://www.pelican.com/us/en/product/cases/air/1535?sku=1")
        self.assertNotIn("(&)", output)
        self.assertNotIn("walmart.com", output)
        self.assertIn("## need research", output)
        self.assertIn("- future project idea", output)
        self.assertIn("## bathroom — $17.03 total", output)
        self.assertEqual(output.count("* * *"), 2)

    def test_table_round_trips_escaped_titles_and_prices(self):
        output = app.render_wishlist_note_table(WISHLIST_MARKDOWN, {})
        records = app.parse_alternatives_markdown(output)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["title"], "Cocolab Floss | Mint")
        self.assertEqual(records[0]["url"], ORIGINAL)
        self.assertAlmostEqual(records[0]["item_price"], 9.99)
        self.assertAlmostEqual(records[0]["delivered_total"], 17.03)
        self.assertIsNone(records[1]["item_price"])
        self.assertIsNone(records[1]["delivered_total"])

    def test_markdown_without_products_is_unchanged(self):
        body = "# Wishlist\n\n- a free-form note\n"
        self.assertEqual(app.render_wishlist_note_table(body), body)


class AlternativesMergeTests(unittest.TestCase):
    def test_legacy_bullets_are_read_and_top_level_originals_are_ignored(self):
        records = app.parse_alternatives_markdown(LEGACY_ALTERNATIVES_BODY)
        self.assertEqual([record["url"] for record in records], [ALT_WALMART, ALT_AMAZON])
        self.assertEqual({record["section"] for record in records}, {"bathroom"})
        self.assertAlmostEqual(records[0]["item_price"], 2.0)
        self.assertAlmostEqual(records[0]["delivered_total"], 8.0)

    def test_merge_keeps_previous_products_and_deduplicates_by_url_and_identity(self):
        existing = app.parse_alternatives_markdown(LEGACY_ALTERNATIVES_BODY)
        new = [
            {"section": "bathroom", "title": "Old Alt", "url": ALT_WALMART + "?utm_source=deal",
             "image": "https://img.example/old.jpg", "item_price": 1.5, "delivered_total": 7.5,
             "quantity": 1, "source_url": ORIGINAL},
            {"section": "bathroom", "title": "Amazon Alt", "url": "https://www.amazon.com/Some-Title/dp/B000000001",
             "image": "https://img.example/amazon.jpg", "item_price": 3.5, "delivered_total": 9.5,
             "quantity": 1, "source_url": ORIGINAL},
            {"section": "bathroom", "title": "New Alt", "url": "https://www.target.com/p/-/A-999",
             "image": "https://img.example/new.jpg", "item_price": 4.0, "delivered_total": 10.0,
             "quantity": 1, "source_url": ORIGINAL},
        ]
        merged, added, updated = app.merge_alternatives(existing, new)
        self.assertEqual((added, updated), (1, 2))
        self.assertEqual(len(merged), 3)
        self.assertEqual([record["url"] for record in merged[:2]], [ALT_WALMART, ALT_AMAZON])
        self.assertEqual(merged[0]["image"], "https://img.example/old.jpg")
        self.assertAlmostEqual(merged[0]["item_price"], 1.5)
        self.assertEqual(merged[1]["image"], "https://img.example/amazon.jpg")
        self.assertEqual(merged[2]["url"], "https://www.target.com/p/-/A-999")
        self.assertEqual(len({app._similar_url_key(record["url"]) for record in merged}), 3)

    def test_render_uses_identical_table_layout_with_linked_cells(self):
        merged = app.merge_alternatives(app.parse_alternatives_markdown(LEGACY_ALTERNATIVES_BODY), [{
            "section": "tools", "title": "New | Alt", "url": "https://www.target.com/p/-/A-999",
            "image": "https://img.example/new.jpg", "item_price": 4.0, "delivered_total": 10.0,
            "quantity": 1,
        }])[0]
        body = app.render_alternatives_table(merged)
        self.assertEqual(body.count("| Name | Image | Price |"), 2)
        self.assertIn("## bathroom", body)
        self.assertIn("## tools", body)
        self.assertIn("* * *", body)
        first_row = next(line for line in body.splitlines() if ALT_WALMART in line)
        self.assertEqual(first_row.count("]("), 1)
        self.assertIn("[Old Alt](" + ALT_WALMART + ")", first_row)
        self.assertIn("| No image |", first_row)
        self.assertNotIn("[No image](", first_row)
        new_row = next(line for line in body.splitlines() if "A-999" in line)
        self.assertIn("[New \\| Alt](https://www.target.com/p/-/A-999)", new_row)
        self.assertIn("![New \\| Alt](https://img.example/new.jpg)", new_row)
        self.assertIn("| $4.00 -> $10.00 delivered |", new_row)
        self.assertNotIn("[$4.00 -> $10.00 delivered](", new_row)
        reparsed = app.parse_alternatives_markdown(body)
        self.assertEqual(len(reparsed), 3)
        self.assertEqual(reparsed[2]["title"], "New | Alt")

    def test_alternates_from_research_combines_context_and_output(self):
        output = (
            "## bathroom — $17.03 total\n\n"
            f"- [Cocolab Floss]({ORIGINAL}) — $9.99 -> $17.03 delivered\n"
            f"    - (&) 1 -> [Old Alt]({ALT_WALMART}) — $2.00 -> $8.00 delivered\n"
        )
        context = {
            "facts": {},
            "alternates": [
                {"section": "bathroom", "original_url": ORIGINAL, "original_title": "Cocolab Floss",
                 "title": "Old Alt", "url": ALT_WALMART, "image": "https://img.example/old.jpg",
                 "price_value": 2.0, "delivered_total": 8.0, "quantity": 1},
                {"section": "bathroom", "original_url": ORIGINAL, "original_title": "Cocolab Floss",
                 "title": "Context Only", "url": "https://www.target.com/p/-/A-777", "image": "",
                 "price_value": 5.0, "delivered_total": 11.0, "quantity": 1},
            ],
        }
        records = app.alternates_from_research(output, context)
        self.assertEqual(len(records), 2)
        walmart = next(record for record in records if record["url"] == ALT_WALMART)
        self.assertEqual(walmart["image"], "https://img.example/old.jpg")
        self.assertAlmostEqual(walmart["item_price"], 2.0)
        self.assertEqual(walmart["section"], "bathroom")
        self.assertEqual(walmart["source_url"], ORIGINAL)
        fallback = app.alternates_from_research(output, {})
        self.assertEqual([record["url"] for record in fallback], [ALT_WALMART])
        self.assertAlmostEqual(fallback[0]["delivered_total"], 8.0)

    def test_source_findings_become_alternatives(self):
        records = app.alternates_from_source_findings([{
            "offer_url": "https://newshop.com/products/mint-floss", "offer_title": "Mint Floss 2pk",
            "price": 10.0, "new_total": 12.0, "quantity": 2, "section": "tools",
            "image": "https://img.example/mint.jpg", "product_url": ORIGINAL,
        }])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["section"], "tools")
        self.assertEqual(records[0]["image"], "https://img.example/mint.jpg")
        self.assertAlmostEqual(records[0]["item_price"], 10.0)
        self.assertAlmostEqual(records[0]["delivered_total"], 12.0)
        self.assertEqual(records[0]["quantity"], 2)
        self.assertEqual(records[0]["source_url"], ORIGINAL)


class JoplinAlternativesSyncTests(unittest.TestCase):
    def test_updates_existing_note_cumulatively_and_converts_legacy_rows(self):
        captured = {}

        def fake_request(base_url, token, method, path, params=None, payload=None):
            captured.update(method=method, path=path, payload=payload)
            return {}

        with patch.object(app, "joplin_find_notebook", return_value={"id": "nb1", "title": "02 notes"}), \
             patch.object(app, "_joplin_items", return_value=[{"id": "note1", "title": "wishlist alternates"}]), \
             patch.object(app, "joplin_get_note", return_value={"id": "note1", "title": "wishlist alternates",
                                                                "body": LEGACY_ALTERNATIVES_BODY}), \
             patch.object(app, "_joplin_request", side_effect=fake_request):
            result = app.sync_wishlist_alternatives("http://127.0.0.1:41184", "tok", "02 notes", [
                {"section": "bathroom", "title": "Old Alt", "url": ALT_WALMART + "?utm_source=x",
                 "image": "https://img.example/old.jpg", "item_price": 1.5, "delivered_total": 7.5, "quantity": 1},
                {"section": "bathroom", "title": "Brand New Alt", "url": "https://www.target.com/p/-/A-999",
                 "image": "https://img.example/new.jpg", "item_price": 4.0, "delivered_total": 10.0, "quantity": 1},
            ])
        self.assertEqual(captured["method"], "PUT")
        self.assertEqual(captured["path"], "/notes/note1")
        self.assertFalse(result["created"])
        self.assertEqual((result["added"], result["total"]), (1, 3))
        body = captured["payload"]["body"]
        self.assertEqual(body.count("| Name | Image | Price |"), 1)
        self.assertEqual(len(app.parse_alternatives_markdown(body)), 3)
        self.assertNotIn("(&)", body)
        self.assertNotIn("utm_source", body)
        self.assertIn("https://img.example/old.jpg", body)
        self.assertIn("https://img.example/new.jpg", body)

    def test_creates_note_when_missing(self):
        captured = {}

        def fake_request(base_url, token, method, path, params=None, payload=None):
            captured.update(method=method, path=path, payload=payload)
            return {"id": "created1"}

        with patch.object(app, "joplin_find_notebook", return_value={"id": "nb1", "title": "02 notes"}), \
             patch.object(app, "_joplin_items", return_value=[]), \
             patch.object(app, "_joplin_request", side_effect=fake_request):
            result = app.sync_wishlist_alternatives("http://127.0.0.1:41184", "tok", "02 notes", [{
                "section": "bathroom", "title": "Only Alt", "url": "https://www.target.com/p/-/A-999",
                "image": "https://img.example/new.jpg", "item_price": 4.0, "delivered_total": 10.0,
                "quantity": 1,
            }])
        self.assertEqual((captured["method"], captured["path"]), ("POST", "/notes"))
        self.assertEqual(captured["payload"]["title"], "wishlist alternatives")
        self.assertEqual(captured["payload"]["parent_id"], "nb1")
        self.assertIn("| Name | Image | Price |", captured["payload"]["body"])
        self.assertTrue(result["created"])
        self.assertEqual(result["note_id"], "created1")

    def test_sync_and_persist_merges_pending_and_clears_after_success(self):
        pending = [{"section": "bathroom", "title": "Pending", "url": "https://www.target.com/p/-/A-1",
                    "image": "", "item_price": 1.0, "delivered_total": 2.0, "quantity": 1}]
        new = [{"section": "bathroom", "title": "New", "url": "https://www.target.com/p/-/A-2",
                "image": "", "item_price": 1.0, "delivered_total": 2.0, "quantity": 1}]
        with patch.object(price_tracking, "pending_alternatives", return_value=pending), \
             patch.object(price_tracking, "clear_pending_alternatives") as clear, \
             patch.object(app, "sync_wishlist_alternatives",
                          return_value={"status": "ok", "added": 1, "total": 2}) as sync:
            result = app.sync_and_persist_alternatives("http://127.0.0.1:41184", "tok", "02 notes", new)
        self.assertEqual(len(sync.call_args.args[3]), 2)
        clear.assert_called_once()
        self.assertEqual(result["total"], 2)

    def test_sync_and_persist_queues_new_records_when_joplin_fails(self):
        new = [{"section": "bathroom", "title": "New", "url": "https://www.target.com/p/-/A-2",
                "image": "", "item_price": 1.0, "delivered_total": 2.0, "quantity": 1}]
        with patch.object(price_tracking, "pending_alternatives", return_value=[]), \
             patch.object(price_tracking, "queue_pending_alternatives") as queue, \
             patch.object(app, "sync_wishlist_alternatives", side_effect=RuntimeError("offline")):
            with self.assertRaises(RuntimeError):
                app.sync_and_persist_alternatives("http://127.0.0.1:41184", "tok", "02 notes", new)
        queue.assert_called_once_with(new)

    def test_empty_alternates_do_not_touch_joplin(self):
        with patch.object(app, "joplin_find_notebook") as notebook, \
             patch.object(app, "_joplin_request") as request:
            result = app.sync_wishlist_alternatives("http://127.0.0.1:41184", "tok", "02 notes", [])
        notebook.assert_not_called()
        request.assert_not_called()
        self.assertEqual(result["status"], "skipped")

    def test_publish_converts_wishlist_to_table_with_images_and_no_alternates(self):
        output = (
            "## bathroom — $17.03 total\n\n"
            f"- [Cocolab Floss]({ORIGINAL}) — $9.99 -> $17.03 delivered\n"
            f"    - (&) 1 -> [Old Alt]({ALT_WALMART}) — $2.00 -> $8.00 delivered\n"
        )
        evidence = [{
            "url": ORIGINAL, "image": "https://img.example/floss.jpg", "title": "Cocolab Floss",
            "price_value": "9.99", "currency": "USD", "verification_state": "merchant",
            "price_status": "verified", "availability": "In stock",
        }]
        app._remember_research_output(output, evidence, "60646", 10.5)
        captured = {}

        def fake_request(base_url, token, method, path, params=None, payload=None):
            captured.update(method=method, path=path, payload=payload)
            return {"id": "n1", "title": payload["title"]}

        with patch.object(app, "joplin_find_notebook", return_value={"id": "nb1", "title": "02 notes"}), \
             patch.object(app, "joplin_list_note_titles", return_value=[]), \
             patch.object(app, "_joplin_request", side_effect=fake_request):
            app.publish_markdown_to_joplin("http://127.0.0.1:41184", "tok", "02 notes", "wishlist", output, {})
        body = captured["payload"]["body"]
        self.assertIn("| Name | Image | Price |", body)
        self.assertIn("| [Cocolab Floss](" + ORIGINAL + ") | ![Cocolab Floss](https://img.example/floss.jpg) | $9.99 -> $17.03 delivered |", body)
        self.assertEqual(body.count("](" + ORIGINAL + ")"), 1)
        self.assertNotIn("(&)", body)
        self.assertNotIn("walmart.com", body)


class HistoryScopeEnforcementTests(unittest.TestCase):
    def test_enroll_refuses_non_original_kinds(self):
        path = Path(tempfile.mkdtemp()) / "history.db"
        with closing(price_history.connect(path)) as db:
            for index, kind in enumerate(("original", "same", "similar", "alternative")):
                price_tracking.enroll(db, {
                    "product_key": f"key-{index}", "url": f"https://shop.example/p/{index}",
                    "title": f"Item {index}", "kind": kind, "item_price": 10,
                    "delivered_total": 12, "currency": "USD", "verification_state": "merchant",
                    "quantity": 1, "zipcode": "60646", "tax_rate": 10, "reenroll": True,
                })
            db.commit()
        self.assertEqual([row["key"] for row in price_tracking.list_tracked(path=path)], ["key-0"])


class LinkAndTableParsingTests(unittest.TestCase):
    def test_scan_markdown_links_skips_images_and_resolves_linked_images(self):
        links, spans = wr.scan_markdown_links(
            "![plain](https://img.example/a.jpg) [![alt](https://img.example/b.jpg)](https://shop.example/p/1)"
        )
        self.assertEqual([(label, url) for _, _, label, url in links],
                         [("alt", "https://shop.example/p/1")])
        self.assertEqual(len(spans), 2)
        self.assertEqual(app._first_link("![plain](https://img.example/a.jpg)"), ("", ""))
        self.assertEqual(app._first_link("[![alt](https://img.example/b.jpg)](https://shop.example/p/1)"),
                         ("alt", "https://shop.example/p/1"))
        self.assertEqual(app._first_link("[broken](https://img.example/a.jpg)"), ("", ""))
        self.assertEqual(app.urls_in_text("[![alt](https://img.example/b.jpg)](https://shop.example/p/1)"),
                         ["https://shop.example/p/1"])

    def test_table_row_extracts_one_product_and_ignores_images(self):
        markdown = (
            "## bathroom\n\n"
            "| Name | Image | Price |\n| --- | --- | --- |\n"
            "| [Soap A](https://shop.example/a) | [![A](https://img.example/a.jpg)](https://shop.example/a) | [$2.00 -> $5.00 delivered](https://shop.example/a) |\n"
            "| [Soap B](https://shop.example/b) | ![B](https://img.example/b.jpg) | $3.00 -> $6.00 delivered |\n"
            "| [!(Image Row](https://img.example/c.jpg) | No image | \u2014 |\n"
        )
        entries = wr.extract_product_links(markdown)
        self.assertEqual([(entry["name"], entry["url"]) for entry in entries],
                         [("Soap A", "https://shop.example/a"), ("Soap B", "https://shop.example/b")])
        rendered = app.render_wishlist_note_table(markdown)
        self.assertEqual([entry["url"] for entry in wr.extract_product_links(rendered)],
                         ["https://shop.example/a", "https://shop.example/b"])
        self.assertEqual(wr.extract_product_links(rendered),
                         wr.extract_product_links(app.render_wishlist_note_table(rendered)))

    def test_existing_linked_image_tables_are_normalized_without_duplicates(self):
        rows = []
        for index in range(40):
            url = f"https://shop.example/p/{index}"
            total = 100.0 - index
            rows.append(
                f"| [Product {index}]({url}) | [![Product {index}](https://img.example/{index}.jpg)]({url}) | [$2.00 -> ${total:.2f} delivered]({url}) |"
            )
        markdown = (
            "## section\n\n"
            "| Name | Image | Price |\n| --- | --- | --- |\n\n"
            "| Name | Image | Price |\n| --- | --- | --- |\n" + "\n".join(rows) + "\n"
        )
        output = app.render_wishlist_note_table(markdown)
        self.assertEqual(output.count("| Name | Image | Price |"), 1)
        data_rows = [line for line in output.splitlines() if line.startswith("| [")]
        self.assertEqual(len(data_rows), 40)
        self.assertTrue(all(len(wr.scan_markdown_links(row)[0]) == 1 for row in data_rows))
        self.assertTrue(all("https://img.example/" in row for row in data_rows))
        totals = [app._table_row_price_value(row) for row in data_rows]
        self.assertEqual(totals, sorted(totals))
        products = wr.extract_product_links(output)
        self.assertEqual(len(products), 40)
        self.assertEqual(len({entry["url"] for entry in products}), 40)
        self.assertTrue(all(not entry["name"].startswith("!") for entry in products))
        self.assertEqual(app.render_wishlist_note_table(output), output)

    def test_stress_many_sections_products_round_trip_and_dedupe(self):
        import random
        rng = random.Random(7)
        sections = [f"section {number}" for number in range(8)]
        lines = []
        for section_index, section in enumerate(sections):
            lines.append(f"## {section}")
            lines.append("")
            for item_index in range(50):
                index = section_index * 50 + item_index
                price = round(rng.uniform(1, 2000), 2)
                lines.append(
                    f"- [Item {index} | Test](https://shop.example/p/{index}) \u2014 ${price:.2f} -> ${price * 1.105:.2f} delivered"
                )
            lines.append("")
        source = "\n".join(lines)
        rendered = app.render_wishlist_note_table(source)
        positions = [rendered.index(f"## {section}") for section in sections]
        self.assertEqual(positions, sorted(positions), "section order must be preserved")
        rows = [line for line in rendered.splitlines() if line.startswith("| [")]
        self.assertEqual(len(rows), 400)
        self.assertTrue(all(len(wr.scan_markdown_links(row)[0]) == 1 for row in rows))
        current = ""
        blocks: dict[str, list[float | None]] = {}
        for line in rendered.splitlines():
            if line.startswith("## "):
                current = line[3:].strip()
                blocks[current] = []
            elif line.startswith("| ["):
                blocks[current].append(app._table_row_price_value(line))
        for section in sections:
            values = blocks[section]
            self.assertEqual(values, sorted(values))
        parsed = wr.extract_product_links(rendered)
        self.assertEqual(len(parsed), 400)
        self.assertEqual(len({entry["url"] for entry in parsed}), 400)
        self.assertTrue(all(not entry["name"].startswith("!") for entry in parsed))
        self.assertEqual(app.render_wishlist_note_table(rendered), rendered)
        rescanned = wr.extract_product_links(rendered)
        failures = 0
        stable = 0
        for attempt in range(25):
            products = wr.extract_product_links(rendered)
            if products == rescanned:
                stable += 1
            else:
                failures += 1
        self.assertEqual((stable, failures), (25, 0))


if __name__ == "__main__":
    unittest.main()
