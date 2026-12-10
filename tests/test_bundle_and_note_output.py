"""Observed bundle mismatch and source-note nesting regressions, fully offline."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app

PLAIN = 'https://www.eufy.com/products/a2692-45w-usb-c-fast-charger'
ANKER = 'https://www.anker.com/products/a2692'
KEY = 'a2692111-1-a82e2012-1'
BUNDLE = 'https://www.anker.com/products/bundle-' + KEY


def original(url=PLAIN):
    return {'url': url, 'title': 'Anker Nano Charger (45W) with USB-C to USB-C Cable',
            'brand': 'Anker', 'identifiers': {'gtin12': '194644227531'}, 'variants': {},
            'price_value': 25.99, 'currency': 'USD', 'price_status': 'verified',
            'verification_state': 'merchant', 'availability': 'In stock', 'quantity': 1}


class BundleEvidenceTests(unittest.TestCase):
    def offer(self, page, source=None, label='same'):
        return app._offer_from_evidence(page['url'], page, source or original(), 0, label)

    def test_additional_bundle_reusing_base_gtin_is_rejected(self):
        extra = {**original(BUNDLE), 'price_value': 57.98,
                 'title': original()['title'] + ' AND Anker USB-C to USB-C Cable (6ft 240W Upcycled-Braided)'}
        self.assertIsNone(self.offer(extra), 'A shared base-item GTIN does not prove the extra bundle is the requested product')
        alternative = {**extra, 'identifiers': {'gtin12': '194644300920'}}
        self.assertIsNone(self.offer(alternative, label='alternative'), 'Extra components also invalidate the plain-product comparison')

    def test_plain_candidate_does_not_replace_requested_bundle(self):
        self.assertIsNone(self.offer(original(ANKER), source=original(BUNDLE)))
        candidate = {**original(ANKER), 'identifiers': {'gtin12': '194644300920'}}
        self.assertIsNone(self.offer(candidate, source=original(BUNDLE), label='alternative'))

    def test_plain_eufy_and_anker_listings_still_match(self):
        self.assertIsNotNone(self.offer(original(ANKER)))
        self.assertIsNotNone(self.offer(original(PLAIN), source=original(ANKER)))

    def test_equal_explicit_bundle_key_still_requires_every_existing_gate(self):
        source = original(BUNDLE)
        page = original('https://merchant.example/bundles/' + KEY)
        self.assertIsNotNone(self.offer(page, source))
        for changes in ({'availability': 'Out of stock'}, {'currency': 'EUR'},
                        {'verification_state': 'lead'}, {'identifiers': {'gtin12': '194644300920'}},
                        {'variants': {'color': 'red'}}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.offer({**page, **changes}, source))

    def test_different_bundle_key_is_rejected_even_with_shared_gtin(self):
        source = original(BUNDLE)
        page = original('https://merchant.example/products/bundle-a2692111-1-other-extra')
        self.assertIsNone(self.offer(page, source))


class StatusNotePlacementTests(unittest.TestCase):
    def coverage(self, text):
        return app.ensure_option_result_coverage(text, [original()], '60646', 0)

    def test_two_space_note_and_nested_source_text_follow_direct_product_statuses(self):
        note = ('  - LIVE_NOTE: preserve exactly  \n'
                '    source continuation with  two spaces\n'
                '    - Nested source note\n'
                '      nested continuation\n')
        text = f'- [Anker Nano Charger]({PLAIN})\n' + note
        result = self.coverage(text)
        self.assertIn(note, result)
        for title in ('Same product elsewhere:', 'Alternative product:', 'Cheaper-price check:'):
            line = next(line for line in result.splitlines() if title in line)
            self.assertTrue(line.startswith('    - '))
            self.assertLess(result.index(line), result.index('  - LIVE_NOTE:'))
        self.assertEqual(self.coverage(result), result, 'Repeated finalization must not duplicate or move statuses')

    def test_statuses_follow_leading_offer_but_precede_source_continuation(self):
        offer = f'    - Same product from another source: [Anker seller]({ANKER}) — $30.00 -> $35.99 delivered\n'
        notes = '  Preserve this original product continuation\n  - Owner note\n    - Nested note\n'
        text = f'- [Anker Nano Charger]({PLAIN})\n' + offer + notes
        result = self.coverage(text)
        self.assertIn(offer, result)
        self.assertIn(notes, result)
        self.assertNotIn('Same product elsewhere:', result, 'The existing same-category offer supplies that result')
        self.assertLess(result.index(offer), result.index('    - Alternative product:'))
        self.assertLess(result.index('    - Alternative product:'), result.index(notes))
        self.assertLess(result.index('    - Cheaper-price check:'), result.index(notes))
        self.assertEqual(self.coverage(result), result)


if __name__ == '__main__':
    unittest.main()
