"""Primary-product fields survive parsing, evidence building, and offer matching."""
from __future__ import annotations
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web_research as research
import wishlist_app as app

ORIGINAL = 'https://shop.example/products/camera'
CANDIDATE = 'https://other.example/products/camera'


def parse_product(url, price=100, **properties):
    item = {'@type': 'Product', 'name': 'Acme Camera XYZ', 'url': url,
            'brand': {'@type': 'Brand', 'name': 'Acme'}, 'mpn': 'CAMERA-XYZ',
            'offers': {'@type': 'Offer', 'price': price, 'priceCurrency': 'USD',
                       'availability': 'https://schema.org/InStock'}, **properties}
    document = '<html><head><title>Acme Camera XYZ</title><script type="application/ld+json">' + json.dumps(item) + '</script></head><body>Camera</body></html>'
    with patch.object(research, '_open_document', return_value=(url, document)):
        return research._fetch_generic_page(url)


class IdentityFieldContractTests(unittest.TestCase):
    def test_mpn_brand_and_price_reach_same_product_offer_end_to_end(self):
        original = parse_product(ORIGINAL, 100, color='Red', size='35mm')
        candidate = parse_product(CANDIDATE, 70, color='Red', size='35mm')
        evidence = app.build_page_evidence([{'url': ORIGINAL, 'name': 'Acme Camera XYZ'}], [original], 0)[0]
        self.assertEqual(evidence.get('brand'), 'Acme')
        self.assertEqual(evidence.get('variants'), {'color': 'Red', 'size': '35mm'})
        self.assertTrue(app._exact_product_match(evidence, candidate))
        offer = app._offer_from_evidence(CANDIDATE, candidate, evidence, 0, 'same')
        self.assertIsNotNone(offer)
        self.assertEqual(offer['price_value'], 70)
        self.assertEqual(offer['delivered_estimate']['delivered_total'], 70)

    def test_non_title_variant_conflict_rejects_same_product(self):
        original = parse_product(ORIGINAL, color='Red', size='35mm', gtin13='1234567890123')
        for changes in ({'color': 'Blue', 'size': '35mm'}, {'color': 'Red', 'size': '50mm'}):
            candidate = parse_product(CANDIDATE, 70, gtin13='1234567890123', **changes)
            with self.subTest(changes=changes):
                self.assertFalse(app._exact_product_match(original, candidate))
                self.assertIsNone(app._offer_from_evidence(CANDIDATE, candidate, original, 0, 'same'))

    def test_model_and_plain_brand_are_supported_without_guessing_brand(self):
        original = parse_product(ORIGINAL, mpn=None, model='XYZ', brand='Acme')
        candidate = parse_product(CANDIDATE, 70, mpn=None, model={'@type': 'ProductModel', 'name': 'XYZ'}, brand={'name': 'Acme'})
        self.assertIn('MODEL:XYZ', original['identifiers'])
        self.assertTrue(app._exact_product_match(original, candidate))
        self.assertFalse(app._exact_product_match(original, parse_product(CANDIDATE, 70, mpn=None, model='XYZ', brand=None)))

    def test_additional_property_and_quantitative_size_preserve_explicit_variants(self):
        original = parse_product(ORIGINAL, size={'@type': 'QuantitativeValue', 'value': 35, 'unitText': 'mm'}, additionalProperty=[{'@type': 'PropertyValue', 'name': 'Generation', 'value': '2'}, {'@type': 'PropertyValue', 'name': 'Pack Count', 'value': 1}])
        self.assertEqual(original.get('variants'), {'size': '35mm', 'generation': '2', 'pack_count': '1'})
        candidate = parse_product(CANDIDATE, 70, size={'value': 35, 'unitText': 'mm'}, additionalProperty=[{'name': 'Generation', 'value': '3'}, {'name': 'Pack Count', 'value': 1}])
        self.assertFalse(app._exact_product_match(original, candidate))

    def test_recommendation_brand_and_variants_never_leak_to_primary(self):
        main = {'@type': 'Product', 'name': 'Acme Camera XYZ', 'url': ORIGINAL, 'brand': 'Acme', 'mpn': 'CAMERA-XYZ', 'color': 'Red', 'offers': {'price': '100', 'priceCurrency': 'USD'}}
        accessory = {'@type': 'Product', 'name': 'Battery', 'brand': 'Other', 'mpn': 'BATTERY', 'color': 'Blue', 'size': 'Tiny', 'offers': {'price': '2', 'priceCurrency': 'USD'}}
        document = '<html><title>Acme Camera XYZ</title><script type="application/ld+json">' + json.dumps([accessory, main]) + '</script></html>'
        with patch.object(research, '_open_document', return_value=(ORIGINAL, document)):
            page = research._fetch_generic_page(ORIGINAL)
        self.assertEqual(page.get('brand'), 'Acme')
        self.assertEqual(page.get('variants'), {'color': 'Red'})
        self.assertEqual(page['identifiers'], 'MPN:CAMERA-XYZ')

    def test_unknown_and_ambiguous_primary_fields_remain_unknown(self):
        page = parse_product(ORIGINAL, brand=['Acme', 'Other'], size={'unexpected': '35mm'})
        self.assertEqual(page.get('brand'), '')
        self.assertNotIn('size', page.get('variants', {}))

    def test_category_and_product_type_reach_original_evidence(self):
        page = parse_product(ORIGINAL, category=['Electronics', 'Cameras'], productType='Camera')
        evidence = app.build_page_evidence([{'url': ORIGINAL, 'name': 'Acme Camera XYZ'}], [page], 0)[0]
        self.assertEqual(evidence.get('category'), 'Electronics; Cameras')
        self.assertEqual(evidence.get('product_type'), 'Camera')


if __name__ == '__main__':
    unittest.main()
