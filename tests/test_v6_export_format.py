"""v6 export format, price fallbacks, round-trip safety and stress checks.

Everything here is offline: search, page fetch, and model calls are replaced by
small deterministic fixtures. The real finalizer/parser/price extractors run.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app
import web_research as wr

ZIP = "60646"
TAX = 10.5
SOURCE = "https://www.target.com/p/-/A-94643937"
ALT = "https://www.target.com/p/dental-floss-mint-dealworthy-8482/-/A-89240078"
FLAT = "https://other.example/products/flat-alt"
MYSTERY = "https://unknown.example/products/mystery"


def row(url, title, price=None, **extra):
    data = {
        "url": url,
        "title": title,
        "page_title": title,
        "currency": "USD",
        "verification_state": "merchant" if price is not None else "unknown",
        "price_status": "verified" if price is not None else "unverified",
        "availability": "In stock" if price is not None else "",
        "identifiers": {},
        "variants": {},
        "quantity": 1,
    }
    if price is not None:
        data["price_value"] = float(price)
        data["price"] = f"${float(price):,.2f}"
    data.update(extra)
    return data


def offer(url, title, price, quantity=1, tax_rate=TAX):
    estimate = app.delivered_estimate(url, float(price) * quantity, tax_rate)
    return {
        "url": url,
        "title": title,
        "price_value": float(price),
        "price": f"${float(price):,.2f}",
        "currency": "USD",
        "verification_state": "merchant",
        "availability": "In stock",
        "quantity": quantity,
        "delivered_estimate": estimate,
        "kind": "similar",
    }


def finalize(source_md, evidence, *, similar=None, exact=None, tax_rate=TAX):
    similar = similar or {}
    exact = exact or {}

    def similar_side(url, *args, **kwargs):
        value = similar.get(url, [])
        if callable(value):
            value = value(url, *args, **kwargs)
        return {"offers": value, "research": {"stop_reason": "mocked bounded search"}}

    def exact_side(row_value, *args, **kwargs):
        value = exact.get(row_value.get("url"), [])
        if callable(value):
            value = value(row_value, *args, **kwargs)
        return {"same_product_options": value, "checked_listings": 0,
                "research": {"queries_used": 0, "stop_reason": "mocked bounded search"}}

    with patch.object(app, "find_similar_products", side_effect=similar_side), \
         patch.object(app, "find_exact_product_elsewhere", side_effect=exact_side):
        return app.finalize_research_output(source_md, source_md, evidence, tax_rate, ZIP)


def block_lines(output, url):
    lines = output.splitlines()
    start = next(index for index, line in enumerate(lines) if f"]({url})" in line)
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("#") or (
            lines[index].startswith("- ") and not lines[index].startswith("    ")
        ):
            end = index
            break
    return lines[start:end]


class V6ExportTests(unittest.TestCase):
    def test_v6_page_titles_blank_price_estimated_delivery_and_minimal_output(self):
        source = (
            "## bathroom — $999.00 total\n"
            f"- [floss]({SOURCE})\n"
            "  - NOTE: keep these exact words.\n"
            f"- [mystery label]({MYSTERY})\n"
        )
        evidence = [
            row(SOURCE, "Cocolab Cocofloss Refillable Woven Expanding Dental Floss - Young Coconut - 33yd", 10.59),
            row(MYSTERY, "Mystery Product", None),
        ]
        output = finalize(
            source, evidence,
            similar={SOURCE: [offer(ALT, "Dental Floss Mint 55yd - Dealworthy™", 0.99)]},
        )
        self.assertIn("## bathroom — $7.08 total", output)
        product = next(line for line in output.splitlines() if f"]({SOURCE})" in line)
        self.assertIn("[Cocolab Cocofloss Refillable Woven Expanding Dental Floss - Young Coconut - 33yd]", product)
        self.assertNotIn("[floss]", product)
        self.assertTrue(product.endswith("$10.59 -> $17.69 delivered"), product)
        alternate = next(line for line in output.splitlines() if line.startswith("    - (&) "))
        self.assertEqual(
            alternate,
            f"    - (&) 1 -> [Dental Floss Mint 55yd - Dealworthy™]({ALT}) — $0.99 -> $7.08 delivered",
        )
        self.assertIn("  - NOTE: keep these exact words.", output)
        mystery = next(line for line in output.splitlines() if f"]({MYSTERY})" in line)
        self.assertEqual(mystery, f"- [Mystery Product]({MYSTERY}) —")
        # Nothing is invented beneath the unpriced product.
        self.assertFalse(any(line.startswith("    - ") for line in block_lines(output, MYSTERY)))
        for fluff in ("Same product", "Similar product", "Shortfall", "unverified",
                      "tax and shipping estimate noted", "estimated $", "shipping estimate"):
            self.assertNotIn(fluff, output)

    def test_no_alternates_prints_nothing_under_product_and_no_shortfall_text(self):
        url = "https://shop.example/products/only"
        source = f"## tools\n- [item]({url})\n"
        evidence = [row(url, "Real Product Page Title", 19.99)]
        output = finalize(source, evidence)
        self.assertIn("- [Real Product Page Title](https://shop.example/products/only) — $19.99 -> $", output)
        self.assertNotIn("(&)", output)
        self.assertEqual(len(block_lines(output, url)), 1, output)
        for fluff in ("Shortfall", "Not verified", "Search incomplete", "Similar-products search",
                      "Same product elsewhere"):
            self.assertNotIn(fluff, output)

    def test_out_of_stock_known_usd_price_keeps_price_and_delivered_total(self):
        url = "https://shop.example/products/ended"
        evidence = [row(url, "Ended Listing", 16.89, availability="Out of stock")]
        output = finalize(f"## items\n- [ended]({url})\n", evidence)
        line = next(line for line in output.splitlines() if f"]({url})" in line)
        self.assertIn("$16.89 -> $", line)
        self.assertIn("delivered", line)

    def test_exact_offer_is_pinned_and_alternates_are_unique_sorted_and_capped(self):
        original = row(SOURCE, "Acme Camera Red", 100, quantity=2,
                       identifiers={"gtin12": "194644227531"})
        exact_url = "https://second.example/products/floss-seller456"
        exact = offer(exact_url, "Acme Camera Red Exact", 12, quantity=2)
        similar = [offer(f"https://alt.example/products/camera-{i}", f"Other Camera Red Model {i}", i, quantity=2)
                   for i in range(1, 13)]
        source = f"## Cameras\n- [Acme Camera Red x2]({SOURCE})\n"
        output = finalize(source, [original], similar={SOURCE: similar}, exact={SOURCE: [exact]})
        alternates = [line for line in output.splitlines() if line.startswith("    - (&) ")]
        self.assertEqual(len(alternates), 10)
        self.assertEqual([line.split("- (&) ", 1)[1].split(" ->", 1)[0] for line in alternates],
                         [str(index) for index in range(1, 11)])
        self.assertTrue(any(exact_url in line for line in alternates), output)
        self.assertFalse(any(SOURCE in line for line in alternates))
        urls = [line.split("](", 1)[1].split(")", 1)[0] for line in alternates]
        self.assertEqual(len(urls), len(set(urls)))
        totals = [float(line.rsplit("$", 1)[1].split(" delivered")[0].replace(",", ""))
                  for line in alternates]
        self.assertEqual(totals, sorted(totals), "alternates must be sorted by delivered total")

    def test_v6_round_trip_handles_escaped_dollars_nbsp_crlf_and_flattened_alternates(self):
        source = (
            "* * *\r\n\r\n"
            "## need research\r\n\r\n"
            "- future project idea\r\n\r\n"
            "* * *\r\n\r\n"
            "## bathroom — \\$17.69 total\r\n\r\n"
            f"- [floss]({SOURCE}) — \\$10.59 -> \\$17.69 delivered\r\n"
            f"    - (&) 1-> [Alt One]({ALT}) — \\$0.99 -> \\$7.08 delivered\r\n"
            f"(&) 2 ->\u00a0[Flat Alt]({FLAT}) — \\$1.50 -> \\$7.50 delivered\r\n"
            "- (&) 3 -> [Flattened Bullet](https://other.example/products/bullet) — \\$2.00 -> \\$8.00 delivered\r\n"
        )
        self.assertEqual([entry["url"] for entry in app.extract_product_links(source)], [SOURCE])
        self.assertEqual(app.top_level_product_urls(source), [SOURCE])
        self.assertEqual(app.option_coverage(source)["products"], 1)
        points = app.history_points(source)
        self.assertEqual([point["kind"] for point in points].count("original"), 1)
        self.assertTrue(all(point["source_url"] == SOURCE for point in points if point["kind"] == "similar"))
        evidence = app.build_page_evidence(app.extract_product_links(source), [row(SOURCE, "Cocolab Cocofloss", 10.59)], TAX)
        offers = [offer(ALT, "Alt One", 0.99), offer(FLAT, "Flat Alt", 1.50)]
        first = finalize(source, evidence, similar={SOURCE: offers})
        second = finalize(first, evidence, similar={SOURCE: offers})
        self.assertEqual(first, second, "re-running exported v6 Markdown must be idempotent")
        self.assertEqual([entry["url"] for entry in app.extract_product_links(first)], [SOURCE])
        self.assertEqual(app.top_level_product_urls(first), [SOURCE])
        self.assertIn("* * *", first)
        self.assertIn("## need research", first)
        self.assertLess(first.index("future project idea"), first.index("## bathroom"))
        self.assertLess(first.index("## bathroom"), first.index(ALT))
        self.assertLess(first.index("- [Cocolab Cocofloss]"), first.index(ALT))
        self.assertEqual(first.count("- (&) 1 ->"), 1)
        self.assertEqual(app.validate_markdown(first, first), [])

    def test_duplicate_url_quantities_keep_distinct_rows_and_alternates(self):
        url = "https://shop.example/products/duplicate"
        alt1 = "https://other.example/products/alt-one"
        alt2 = "https://other.example/products/alt-two"
        source = f"## section\n- [Same x1]({url})\n- [Same x2]({url})\n"
        evidence = [
            row(url, "Real Duplicate Product", 10, quantity=1),
            row(url, "Real Duplicate Product", 10, quantity=2),
        ]

        def similar_side(source_url, *args, **kwargs):
            quantity = kwargs.get("quantity") or 1
            return [offer(alt1 if quantity == 1 else alt2, f"Alt for {quantity}", 1 if quantity == 1 else 2,
                          quantity=quantity)]

        output = finalize(source, evidence, similar={url: similar_side})
        products = [line for line in output.splitlines() if f"]({url})" in line and line.startswith("- ")]
        self.assertEqual(len(products), 2)
        self.assertTrue(products[0].endswith("$10.00 -> $17.04 delivered"), products[0])
        self.assertIn("$10.00 each ->", products[1])
        self.assertIn(f"]({alt1})", output)
        self.assertIn(f"]({alt2})", output)
        self.assertEqual(output.count("- [Real Duplicate Product]"), 2)

    def test_stress_100_products_with_long_unicode_titles_and_ten_alternates_each(self):
        count = 100
        lines, evidence = ["## bulk"], []
        for index in range(count):
            url = f"https://shop{index % 7}.example.com/products/item-{index}"
            title = f"Stress Product {index} " + ("™ café Ω " * 18)
            lines.append(f"- [item {index}]({url})")
            evidence.append(row(url, title, 10 + index % 20))
        source = "\n".join(lines) + "\n"

        def similar_side(source_url, *args, **kwargs):
            item = source_url.rsplit("-", 1)[-1]
            return [offer(f"https://alternate{item}.example/products/choice-{choice}",
                          f"Ω Alternate {item}-{choice} café", float(choice) + 0.5)
                    for choice in range(1, 13)]

        started = time.monotonic()
        output = finalize(source, evidence, similar={url: similar_side for url in
                                                     [row_value["url"] for row_value in evidence]})
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 20.0, f"finalization took {elapsed:.1f}s")
        coverage = app.option_coverage(output)
        self.assertEqual(coverage["products"], count)
        self.assertEqual(coverage["alternative"], count * 10)
        self.assertEqual(output.count("    - (&) "), count * 10)
        self.assertEqual(output.count("- [Stress Product "), count)
        self.assertGreater(len(output), 100_000)
        # Every product block has exactly ten distinct, price-sorted alternates.
        rows = output.splitlines()
        product_indexes = [i for i, line in enumerate(rows) if line.startswith("- [Stress Product ")]
        self.assertEqual(len(product_indexes), count)
        for start in product_indexes[:10]:
            following = rows[start + 1:start + 11]
            self.assertTrue(all(line.startswith("    - (&) ") for line in following))
            totals = [float(line.rsplit("$", 1)[1].split(" delivered")[0]) for line in following]
            self.assertEqual(totals, sorted(totals))


class ResearchPriceExtractionTests(unittest.TestCase):
    @staticmethod
    def fetch(products, *, title, url="https://shop.example/products/item", doc_body=""):
        doc = ("<html><head><title>" + title + "</title>"
               '<script type="application/ld+json">' + json.dumps(products) + "</script></head>"
               "<body>" + doc_body + "</body></html>")
        with patch.object(wr, "_open_document", return_value=(url, doc)):
            return wr._fetch_generic_page(url)

    @staticmethod
    def product(name, price=None, **fields):
        data = {"@type": "Product", "name": name, **fields}
        if price is not None:
            data["offers"] = {"@type": "Offer", "price": str(price), "priceCurrency": "USD",
                              "availability": "https://schema.org/InStock"}
        return data

    def test_reader_prefers_current_price_over_shipping_threshold_and_coupon_text(self):
        text = ("Title: ATTITUDE Deodorant\n"
                "Free shipping on orders over $35\n"
                "$6.99 shipping\n"
                "You save $5.00\n"
                "Now Price: USD $17.07\n"
                "In Stock\n")
        data = wr._parse_reader_text(text, "https://www.walmart.com/ip/1")
        self.assertEqual(data["price_value"], "17.07")
        self.assertEqual(data["availability"], "In stock (page data)")
        self.assertEqual(data["verification_state"], "reader")
        self.assertTrue(app._merchant_evidence(data))
        lead = {**data, "verification_state": "lead", "price_status": "unverified"}
        self.assertFalse(app._merchant_evidence(lead))

    def test_reader_line_scored_fallback_ignores_old_price_and_reports_stock(self):
        text = "Title: Thing\n$5.99 shipping\nWas $99.00\n$17.07\nAdd to cart\n"
        data = wr._parse_reader_text(text, "https://shop.example/products/thing")
        self.assertEqual(data["price_value"], "17.07")
        self.assertEqual(data["availability"], "In stock (page data)")

    def test_reader_out_of_stock_keeps_reference_price_but_is_not_available(self):
        data = wr._parse_reader_text("Title: Thing\nOut of stock\n$10.00\n", "https://shop.example/products/thing")
        self.assertEqual(data["price_value"], "10.00")
        self.assertIn("Out of stock", data["availability"])
        self.assertFalse(app._available(data))

    def test_visible_price_fallback_ignores_struck_through_old_price(self):
        html = ('<span class="old" style="text-decoration:line-through">$99.00</span>'
                '<span class="price">$24.99</span>')
        self.assertEqual(wr._extract_visible_price(html)["price_value"], "24.99")

    def test_generic_page_uses_visible_price_when_no_structured_product_exists(self):
        page = self.fetch([], title="ProClip MagnePro", doc_body='<span class="price">$39.99</span>')
        self.assertEqual(page["price_value"], "39.99")
        self.assertEqual(page["price_status"], "verified")
        self.assertEqual(page["verification_state"], "merchant")

    def test_rejected_structured_product_is_not_rescued_by_visible_price(self):
        main = self.product("Drive 22TB")
        main["offers"] = {"@type": "AggregateOffer", "lowPrice": "2", "highPrice": "99", "priceCurrency": "USD"}
        page = self.fetch(main, title="Drive 22TB", doc_body='<span class="price">$99.00</span>')
        self.assertEqual(page["price_status"], "rejected")
        self.assertIn(page["price_value"], ("", None))

    def test_product_group_without_url_selector_uses_first_variant_not_minimum(self):
        url = "https://shop.example/item/drive"
        children = [
            self.product("Drive 22TB", "399.99", url=url, sku="22TB"),
            self.product("Drive 2TB", "2.00", url=url, sku="2TB"),
        ]
        group = {"@type": "ProductGroup", "name": "Drive", "hasVariant": children}
        page = self.fetch(group, title="Drive", url=url)
        self.assertEqual(page["price_value"], "399.99")
        self.assertEqual(page["price_status"], "verified")

    def test_multiple_offers_select_offer_matching_primary_product_sku(self):
        url = "https://shop.example/item/light"
        main = self.product("SmallRig RT190 Light Support 5475", sku="5475", url=url)
        main["offers"] = [
            {"@type": "Offer", "price": "119.00", "priceCurrency": "USD", "sku": "4300",
             "availability": "https://schema.org/InStock"},
            {"@type": "Offer", "price": "29.74", "priceCurrency": "USD", "sku": "5475",
             "availability": "https://schema.org/InStock"},
        ]
        page = self.fetch(main, title="SmallRig RT190 Light Support 5475", url=url)
        self.assertEqual(page["price_value"], "29.74")
        self.assertEqual(page["price_status"], "verified")


class BingFallbackTests(unittest.TestCase):
    def setUp(self):
        app._RESEARCH_OUTPUT_CONTEXT.clear()
        guard = patch.object(app, "bing_shopping_search", return_value=[])
        guard.start()
        self.addCleanup(guard.stop)

    def test_bing_shopping_fills_shortfall_and_prices_come_from_pages_not_snippets(self):
        source = "https://www.target.com/p/-/A-94643937"
        original = {"url": source, "name": "Dentalfloss", "quantity": 1, "verification_state": "unknown"}
        pages = {}
        leads = []
        for index in range(10):
            url = f"https://shop{index}.example/products/floss-{index}"
            pages[url] = row(url, f"Brand {index} Dental Floss", 3 + index)
            leads.append({"url": url, "title": f"Brand {index} Dental Floss", "price_value": 0.01})
        events = []
        with patch.object(app, "duckduckgo_search", return_value=[]), \
             patch.object(app, "bing_shopping_search", return_value=leads) as shopping, \
             patch.object(app, "fetch_product_page", side_effect=lambda url, zipcode: dict(pages[url])):
            result = app.find_similar_products(source, "Dental floss", original_evidence=original,
                                               zipcode=ZIP, tax_rate=TAX, progress=events.append)
        self.assertEqual(shopping.call_count, 1)
        self.assertEqual(len(result["offers"]), 10)
        self.assertTrue(all(offer["price_value"] >= 3 for offer in result["offers"]),
                        "Bing snippet prices must never be trusted")
        self.assertTrue(any(getattr(event, "stage", None) == "shopping" for event in events))

    def test_bing_is_not_called_when_general_search_supplies_enough_leads(self):
        source = "https://www.target.com/p/-/A-94643937"
        original = {"url": source, "name": "Dentalfloss", "quantity": 1, "verification_state": "unknown"}
        pages, leads = {}, []
        for index in range(10):
            url = f"https://shop{index}.example/products/floss-{index}"
            pages[url] = row(url, f"Brand {index} Dental Floss", 3 + index)
            leads.append({"url": url, "title": f"Brand {index} Dental Floss"})
        with patch.object(app, "duckduckgo_search", return_value=leads), \
             patch.object(app, "bing_shopping_search", side_effect=AssertionError("Bing should not run")), \
             patch.object(app, "fetch_product_page", side_effect=lambda url, zipcode: dict(pages[url])):
            result = app.find_similar_products(source, "Dental floss", original_evidence=original,
                                               zipcode=ZIP, tax_rate=TAX)
        self.assertEqual(len(result["offers"]), 10)


if __name__ == "__main__":
    unittest.main()
