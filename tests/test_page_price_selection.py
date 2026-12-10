"""Requested listing/variant prices use synthetic merchant HTML, never network."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web_research as research


def product(name, price=None, **fields):
    data = {'@type': 'Product', 'name': name, **fields}
    if price is not None:
        data['offers'] = {'@type': 'Offer', 'price': str(price), 'priceCurrency': 'USD', 'availability': 'https://schema.org/InStock'}
    return data


class RequestedPagePriceTests(unittest.TestCase):
    def fetch(self, products, *, title='Seagate IronWolf Pro 22TB ST22000NT001', url='https://shop.example/products/22tb-drive', canonical='', meta_price='', meta_stock=''):
        extra = ('<link rel="canonical" href="' + canonical + '">') if canonical else ''
        if meta_price:
            extra += '<meta property="product:price:amount" content="' + meta_price + '"><meta property="product:price:currency" content="USD">'
        if meta_stock:
            extra += '<meta property="product:availability" content="' + meta_stock + '">'
        document = '<html><head><title>' + title + '</title>' + extra + '<script type="application/ld+json">' + json.dumps(products) + '</script></head><body>Merchant fixture</body></html>'
        with patch.object(research, '_open_document', return_value=(url, document)):
            return research._fetch_generic_page(url)

    def assert_unpriced(self, page, status):
        self.assertEqual(page.get('price'), '')
        self.assertIn(page.get('price_value'), ('', None))
        self.assertEqual(page.get('price_status'), status)
        self.assertEqual(page.get('verification_state'), 'unknown')
        self.assertTrue(page.get('price_reason'))

    def test_drive_offer_for_accessory_is_rejected_even_with_primary_meta_price(self):
        main = product('Seagate IronWolf Pro 22TB ST22000NT001', sku='22TB')
        main['offers'] = {'@type': 'Offer', 'price': '19.99', 'priceCurrency': 'USD', 'itemOffered': product('USB hard drive enclosure', sku='ENCLOSURE')}
        self.assert_unpriced(self.fetch(main, meta_price='19.99'), 'rejected')

    def test_recommendation_reusing_page_url_does_not_supply_drive_price(self):
        url = 'https://shop.example/products/22tb-drive'
        main = product('Seagate IronWolf Pro 22TB ST22000NT001', '399.99', url=url, sku='ST22000NT001')
        accessory = product('USB hard drive enclosure', '19.99', url=url, sku='ENCLOSURE')
        page = self.fetch([accessory, main], url=url)
        self.assertEqual(page['price_value'], '399.99')
        self.assertEqual(page['price_status'], 'verified')

    def test_unrelated_smallrig_schema_cannot_fall_back_to_global_119_metadata(self):
        rows = [product('SmallRig Camera Cage 4300', '119', url='https://shop.example/products/camera-cage-4300', sku='4300'), product('SmallRig Camera Cage 4500', '119', url='https://shop.example/products/camera-cage-4500', sku='4500')]
        page = self.fetch(rows, title='SmallRig RT190 Light Support 5475', url='https://shop.example/products/light-support-5475', meta_price='119')
        self.assert_unpriced(page, 'rejected')

    def test_specific_smallrig_model_wins_over_recommendation_on_same_page_url(self):
        url = 'https://shop.example/products/light-support-5475'
        rows = [product('SmallRig Camera Cage 4300', '119', url=url, sku='4300'), product('SmallRig RT190 Light Support 5475', '34.99', url=url, sku='5475')]
        self.assertEqual(self.fetch(rows, title='SmallRig RT190 Light Support 5475', url=url)['price_value'], '34.99')

    def test_requested_sku_selects_child_instead_of_parent_minimum(self):
        canonical = 'https://shop.example/item/drive'
        children = [product('Seagate IronWolf Pro 2TB', '2', url=canonical, sku='2TB'), product('Seagate IronWolf Pro 22TB ST22000NT001', '399.99', url=canonical, sku='22TB')]
        group = {'@type': 'ProductGroup', 'name': 'Seagate IronWolf Pro', 'hasVariant': children}
        page = self.fetch(group, url=canonical + '?sku_id=22TB', canonical=canonical, meta_price='2')
        self.assertEqual(page['price_value'], '399.99')
        self.assertEqual(page['price_status'], 'verified')

    def test_canonical_does_not_erase_unresolved_requested_variant(self):
        canonical = 'https://shop.example/item/drive'
        page = self.fetch(product('Seagate IronWolf Pro 22TB ST22000NT001', '2', url=canonical), url=canonical + '?sku_id=22TB', canonical=canonical, meta_price='2')
        self.assert_unpriced(page, 'unverified')

    def test_query_selected_sku_rejects_offer_for_another_variant(self):
        canonical = 'https://shop.example/item/drive'
        main = product('Seagate IronWolf Pro 22TB ST22000NT001', url=canonical, sku='22TB')
        main['offers'] = {'@type': 'Offer', 'price': '2', 'priceCurrency': 'USD', 'itemOffered': product('Seagate IronWolf Pro 2TB', sku='2TB')}
        self.assert_unpriced(self.fetch(main, url=canonical + '?sku_id=22TB', canonical=canonical, meta_price='2'), 'rejected')

    def test_product_and_offer_graph_references_keep_stock_and_reference_price(self):
        url = 'https://shop.example/products/22tb-drive'
        main = product('Seagate IronWolf Pro 22TB ST22000NT001', **{'@id': '#drive', 'url': url, 'sku': '22TB'})
        main['offers'] = {'@id': '#drive-offer'}
        offer = {'@type': 'Offer', '@id': '#drive-offer', 'itemOffered': {'@id': '#drive'}, 'price': '399.99', 'priceCurrency': 'USD', 'availability': 'https://schema.org/OutOfStock'}
        page = self.fetch({'@graph': [main, offer]})
        self.assertEqual(page['price_value'], '399.99')
        self.assertEqual(page['price_status'], 'verified')
        self.assertIn('Out of stock', page['availability'])
        self.assertIn('reference', page['price_reason'].lower())

    def test_ambiguous_prices_are_not_rescued_by_minimum_meta_price(self):
        main = product('Seagate IronWolf Pro 22TB ST22000NT001')
        main['offers'] = [{'@type': 'Offer', 'price': '2', 'priceCurrency': 'USD'}, {'@type': 'Offer', 'price': '399.99', 'priceCurrency': 'USD'}]
        self.assert_unpriced(self.fetch(main, meta_price='2'), 'ambiguous')

    def test_aggregate_variant_minimum_cannot_become_selected_price_via_meta(self):
        main = product('Seagate IronWolf Pro 22TB ST22000NT001')
        main['offers'] = {'@type': 'AggregateOffer', 'lowPrice': '2', 'highPrice': '399.99', 'priceCurrency': 'USD'}
        self.assert_unpriced(self.fetch(main, meta_price='2'), 'rejected')

    def test_canonical_listing_with_nonvariant_query_keeps_valid_usd_price(self):
        canonical = 'https://shop.example/products/22tb-drive'
        page = self.fetch(product('Seagate IronWolf Pro 22TB ST22000NT001', '399.99', url=canonical), url=canonical + '?campaign=mailer', canonical=canonical)
        self.assertEqual((page['price_value'], page['currency'], page['price_status']), ('399.99', 'USD', 'verified'))

    def test_valid_price_without_stock_is_preserved_with_explicit_uncertainty(self):
        main = product('Seagate IronWolf Pro 22TB ST22000NT001', '399.99')
        main['offers'].pop('availability')
        page = self.fetch(main)
        self.assertEqual(page['price_value'], '399.99')
        self.assertEqual(page['price_status'], 'verified')
        self.assertIn('stock', page['price_reason'].lower())

    def test_meta_only_plain_product_still_has_usable_valid_price(self):
        page = self.fetch([], meta_price='399.99', meta_stock='https://schema.org/InStock')
        self.assertEqual((page['price_value'], page['verification_state'], page['price_status']), ('399.99', 'merchant', 'verified'))

    def test_reader_and_snippet_cannot_overwrite_structured_rejection(self):
        rejected = {'url': 'https://shop.example/products/drive', 'title': '22TB Drive', 'price': '', 'price_value': '', 'price_status': 'rejected', 'price_reason': 'Wrong variant', 'verification_state': 'unknown'}
        lead = {**rejected, 'price': '$2.00', 'price_value': '2.00', 'verification_state': 'lead', 'price_status': 'unverified'}
        with patch.object(research, '_fetch_generic_page', return_value=rejected), patch.object(research, '_fetch_via_reader', return_value=lead), patch.object(research, '_fetch_from_search_result', return_value=lead):
            page = research._fetch_product_page_uncached(rejected['url'], 'shop.example', '')
        self.assert_unpriced(page, 'rejected')


if __name__ == '__main__':
    unittest.main()
