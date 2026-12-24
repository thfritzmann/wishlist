"""Offline regression tests for authoritative prices and option evidence."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app

ORIGINAL = 'https://shop.example/products/original'
SAME = 'https://other.example/products/same'
ALT = 'https://other.example/products/alternative'


def page(url=ORIGINAL, price=100, **extra):
    return {'url': url, 'title': 'Acme Camera Red', 'price_value': price, 'currency': 'USD',
            'verification_state': 'merchant', 'availability': 'In stock',
            'identifiers': {'gtin13': '1234567890123'}, 'variants': {'color': 'red'}, **extra}


class EvidenceOptionTests(unittest.TestCase):
    def test_eur_never_becomes_dollars_in_repair_restoration_or_history(self):
        entries = [{'url': ORIGINAL, 'name': 'Camera'}]
        evidence = app.build_page_evidence(entries, [page(currency='EUR')], 10)
        self.assertEqual(evidence[0]['currency'], 'EUR')
        self.assertNotIn('delivered_estimate', evidence[0])
        text = app.repair_original_entries(f'- [Camera]({ORIGINAL}) — $1 -> $2 delivered', evidence, 10)
        missing = app.restore_original_urls('', f'- [Camera]({ORIGINAL})', evidence, 10)
        for output in (text, missing):
            self.assertTrue(output.rstrip().endswith(' —'), output)
            self.assertNotIn('$', output)
            self.assertNotIn('EUR', output)
            points = app.history_points(output)
            self.assertEqual(len(points), 1, 'An unpriced original remains independently trackable')
            self.assertIsNone(points[0]['item_price'])
            self.assertIsNone(points[0]['delivered_total'])
            self.assertNotIn('$', app.add_section_totals('## Test\n' + output))

    def test_missing_currency_and_search_leads_cannot_make_estimates(self):
        for raw in (page(currency='', price='$100'), page(verification_state='lead')):
            evidence = app.build_page_evidence([{'url': ORIGINAL}], [raw], 10)
            self.assertNotIn('delivered_estimate', evidence[0])
            text = app.repair_original_entries(f'- [W]({ORIGINAL}) — $1 -> $2 delivered', evidence, 10)
            self.assertNotIn('$', text)
            self.assertNotIn('delivered_estimate', app._tool_page_payload(raw, 10))

    def test_live_price_wins_over_stale_search_lead_and_one_fetch_per_url(self):
        original = page()
        offer = {'url': SAME, 'title': 'Acme Camera Red', 'price_value': 1}
        with patch.object(app, 'marketplace_queries', return_value=[]), patch.object(app, 'duckduckgo_search', return_value=[offer, offer]), patch.object(app, 'bing_shopping_search', side_effect=AssertionError('Unused Shopping discovery slot')), patch.object(app, 'fetch_product_page', return_value=page(SAME, 90)) as fetch:
            result = app._find_cheaper_options(ORIGINAL, 'Acme Camera Red', 100, False, 3, '', 0, original_evidence=original)
        self.assertEqual(result['same_product_options'][0]['price_value'], 90)
        self.assertEqual(fetch.call_count, 1)

    def test_search_only_out_of_stock_unknown_stock_and_foreign_options_rejected(self):
        for bad in (page(SAME, 1, verification_state='lead'), page(SAME, None),
                    page(SAME, 1, availability='Out of stock'), page(SAME, 1, availability='Not in stock'),
                    page(SAME, 1, availability='Listing ended'), page(SAME, 1, availability='Unknown'),
                    page(SAME, 1, currency='EUR')):
            with self.subTest(bad=bad):
                self.assertIsNone(app._offer_from_evidence(SAME, bad, page(), 0, 'same'))

    def test_fabricated_model_numbers_are_replaced_by_page_numbers(self):
        text = f'- [Camera]({ORIGINAL}) — $100.00 -> $100.00 delivered\n  - Cheaper alternative: [Invented]({ALT}) — $1.00 -> $1.00 delivered\n'
        cache = {ORIGINAL: page(), ALT: page(ALT, 80, title='Alternative Camera', identifiers={'gtin13': '9999999999999'}, variants={})}
        output = app.repair_options(text, 0, '', evidence_cache=cache)
        self.assertIn('$80.00 -> $80.00 delivered', output)
        self.assertNotIn('$1 ->', output)
        cache[ALT] = {'url': ALT, 'error': '404', 'verification_state': 'unknown'}
        self.assertNotIn('Cheaper alternative', app.repair_options(text, 0, '', evidence_cache=cache))

    def test_unknown_original_cannot_make_cheaper_claim_even_with_model_total(self):
        text = f'- [Camera]({ORIGINAL}) — $999.00 -> $999.00 delivered\n  - Cheaper alternative: [W]({ALT}) — $1.00 -> $1.00 delivered\n'
        output = app.repair_options(text, 0, '', evidence_cache={ORIGINAL: page(price=None), ALT: page(ALT, 1)})
        self.assertNotIn('Cheaper alternative', output)

    def test_exact_identity_requires_ids_and_variant_compatibility(self):
        self.assertTrue(app._exact_product_match(page(), page(SAME)))
        self.assertFalse(app._exact_product_match(page(), page(SAME, title='Acme Camera Blue', variants={'color': 'blue'})))
        self.assertFalse(app._exact_product_match(page(), page(SAME, identifiers={})))
        self.assertFalse(app._exact_product_match(page(), page(SAME, title='Acme Camera', variants={})))
        self.assertFalse(app._exact_product_match(page(), page(SAME, identifiers={'mpn': 'A1'}, brand='Acme')))

    def test_valid_same_and_alternative_use_authoritative_pages(self):
        text = f'- [Camera]({ORIGINAL}) — $100.00 -> $100.00 delivered\n  - Same product from another source: [W]({SAME}) — $1.00 -> $1.00 delivered\n  - Cheaper alternative: [W]({ALT}) — $1.00 -> $1.00 delivered\n'
        cache = {ORIGINAL: page(), SAME: page(SAME, 70), ALT: page(ALT, 60, title='Other Camera', identifiers={'gtin13': '9999999999999'}, variants={})}
        output = app.repair_options(text, 0, '', evidence_cache=cache)
        self.assertIn('Same product from another source', output)
        self.assertIn('Cheaper alternative', output)
        self.assertIn('$70.00 -> $70.00 delivered', output)
        self.assertIn('$60.00 -> $60.00 delivered', output)

    def test_invalid_model_option_is_removed_before_missing_option_search(self):
        text = f'- [Camera]({ORIGINAL}) — $100.00 -> $100.00 delivered\n  - Cheaper alternative: [Invented]({ALT}) — $1.00 -> $1.00 delivered\n'
        with patch.object(app, 'fetch_product_page', return_value={'error': '404', 'verification_state': 'unknown'}) as fetch, patch.object(app, '_find_cheaper_options', return_value={}) as find:
            result = app.auto_fill_cheaper_options(text, [page()], 0, '')
        self.assertNotIn('Invented', result)
        self.assertEqual(find.call_count, 1)
        self.assertEqual(fetch.call_count, 1)

    def test_certification_must_be_official_exact_and_variant_matched(self):
        original = page(title='Acme Lotion Red')
        candidate = page(ALT, 60, title='Other Lotion', identifiers={'gtin13': '9999999999999'}, variants={})
        matching = {'url': 'https://www.ewg.org/skindeep/products/12345-other-lotion/', 'is_verified': True,
                    'verification_state': 'official', 'title': 'Other Lotion',
                    'identifiers': {'gtin13': '9999999999999'}, 'variants': {}}
        self.assertIsNone(app._offer_from_evidence(ALT, candidate, original, 0, 'alternative'))
        for record in ({**matching, 'url': 'https://www.ewg.org/ewgverified/'},
                       {**matching, 'identifiers': {'gtin13': '1234567890123'}},
                       {**matching, 'variants': {'size': '20ml'}},
                       {**matching, 'is_verified': False}, {**matching, 'verification_state': 'lead'}):
            self.assertIsNone(app._offer_from_evidence(ALT, {**candidate, 'ewg_record': record}, original, 0, 'alternative'))
        offer = app._offer_from_evidence(ALT, {**candidate, 'ewg_record': matching}, original, 0, 'alternative')
        self.assertEqual(offer['ewg_url'], matching['url'])

    def test_equal_requested_quantity_and_pack_conflicts(self):
        original = page(quantity=2)
        offer = app._offer_from_evidence(SAME, page(SAME, 30), original, 0, 'same')
        self.assertEqual(offer['delivered_estimate']['delivered_total'], 60)
        self.assertEqual(offer['quantity'], 2)
        self.assertIsNone(app._offer_from_evidence(SAME, page(SAME, 30, variants={'color': 'red', 'pack_count': '3'}), original, 0, 'same'))

    def test_finalize_reuses_option_pages_and_never_trusts_model_totals(self):
        evidence = app.build_page_evidence([{'url': ORIGINAL, 'name': 'Acme Camera Red'}], [page()], 0)
        pages = {SAME: page(SAME, 70), ALT: page(ALT, 60, title='Other Camera', identifiers={'gtin13': '9999999999999'}, variants={})}
        text = f'- [W]({ORIGINAL}) — $100.00 -> $100.00 delivered\n  - Same product from another source: [S]({SAME}) — $1.00 -> $1.00 delivered\n  - Cheaper alternative: [A]({ALT}) — $1.00 -> $1.00 delivered\n'
        def exact_only(*args, **kwargs):
            self.assertIs(kwargs.get('exact_only'), True, 'Legacy two-category discovery must remain unused')
            return {'same_product_options': [], 'checked_listings': 0,
                    'research': {'stop_reason': 'offline fixture: exact match not verified'}}
        with patch.object(app, 'fetch_product_page', side_effect=lambda url, zipcode: pages[url]) as fetch, \
             patch.object(app, 'duckduckgo_search', return_value=[{'url': SAME, 'title': 'Acme Camera Red'}, {'url': ALT, 'title': 'Other Camera'}]), \
             patch.object(app, 'bing_shopping_search', return_value=[]), \
             patch.object(app, '_find_cheaper_options', side_effect=exact_only) as exact:
            result = app.finalize_research_output(text, f'- [W]({ORIGINAL})', evidence, 0, '')
        self.assertEqual(fetch.call_count, 2)
        exact.assert_called_once()
        self.assertNotIn('Same product elsewhere: Not verified', result)
        self.assertNotIn('Same product from another source:', result)
        self.assertNotIn('Cheaper alternative:', result)
        self.assertNotIn('Shortfall:', result)
        self.assertIn(f'- (&) 1 -> [Other Camera]({ALT}) — $60.00 -> $60.00 delivered', result)
        self.assertIn(f'- (&) 2 -> [Acme Camera Red]({SAME}) — $70.00 -> $70.00 delivered', result)
        self.assertNotIn('$1.00 ->', result)

    def test_model_and_auto_fill_cannot_attach_arbitrary_ewg_search_record(self):
        original = page(title='Acme Lotion Red')
        candidate = page(ALT, 60, title='Other Lotion', identifiers={'gtin13': '9999999999999'}, variants={})
        text = f'- [Lotion]({ORIGINAL}) — $100.00 -> $100.00 delivered\n  - Cheaper alternative: [Lotion]({ALT}) — $1.00 -> $1.00 delivered ([EWG record](https://www.ewg.org/skindeep/products/unrelated/))\n'
        cache = {ORIGINAL: original, ALT: candidate}
        self.assertNotIn('Cheaper alternative', app.repair_options(text, 0, '', evidence_cache=cache))
        with patch.object(app, '_find_cheaper_options', return_value={'alternative_options': [candidate], 'ewg_records': [{'url': 'https://www.ewg.org/skindeep/products/unrelated/'}]}):
            result = app.auto_fill_cheaper_options(text, [original], 0, '', evidence_cache=cache)
        self.assertNotIn('Cheaper alternative', result)
        self.assertNotIn('EWG record', result)

    def test_identical_product_does_not_fill_different_alternative_slot(self):
        self.assertIsNone(app._offer_from_evidence(SAME, page(SAME, 60), page(), 0, 'alternative'))


if __name__ == '__main__':
    unittest.main()
