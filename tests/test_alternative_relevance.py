"""Alternative-purpose checks shared by model repair and deterministic fill."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app


def merchant(url, title, price, gtin):
    return {'url': url, 'title': title, 'price_value': price, 'currency': 'USD',
            'verification_state': 'merchant', 'availability': 'In stock', 'identifiers': {'gtin13': gtin}}


class AlternativeRelevanceTests(unittest.TestCase):
    def test_unrelated_product_is_rejected_in_shared_offer_guard(self):
        original = merchant('https://a.example/products/camera', 'Acme Camera', 100, '1234567890123')
        hose = merchant('https://b.example/products/hose', 'Acme Garden Hose', 10, '9999999999999')
        self.assertIsNone(app._offer_from_evidence(hose['url'], hose, original, 0, 'alternative'))
        camera = merchant('https://b.example/products/camera', 'Other Digital Camera', 50, '9999999999999')
        self.assertIsNotNone(app._offer_from_evidence(camera['url'], camera, original, 0, 'alternative'))

    def test_brand_overlap_ambiguous_accessory_and_unknown_types_do_not_establish_relevance(self):
        for left, right in [('Acme Professional Camera', 'Acme Professional Garden Hose'),
                            ('Acme Camera', 'Camera Bag'), ('Acme Camera', 'Camera Lens'),
                            ('Acme Professional Thing', 'Acme Professional Object')]:
            with self.subTest(left=left, right=right):
                self.assertFalse(app._alternative_relevant({'title': left}, {'title': right}))

    def test_unrelated_model_bullet_removed_and_autofill_candidate_rechecked(self):
        original = merchant('https://a.example/products/camera', 'Acme Camera', 100, '1234567890123')
        hose = merchant('https://b.example/products/hose', 'Acme Garden Hose', 10, '9999999999999')
        cache = {original['url']: original, hose['url']: hose}
        text = f'- [Camera]({original["url"]}) — $100.00 -> $100.00 delivered\n  - Cheaper alternative: [Hose]({hose["url"]}) — $1.00 -> $1.00 delivered\n'
        self.assertNotIn('Cheaper alternative', app.repair_options(text, 0, '', evidence_cache=cache))
        with patch.object(app, '_find_cheaper_options', return_value={'alternative_options': [hose]}):
            result = app.auto_fill_cheaper_options(text, [original], 0, '', evidence_cache=cache)
        self.assertNotIn('Cheaper alternative', result)
        self.assertNotIn('[Hose]', result)


if __name__ == '__main__':
    unittest.main()
