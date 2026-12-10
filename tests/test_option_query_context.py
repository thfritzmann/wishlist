"""Query context uses observed identifiers, never comparison padding or invented IDs."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app
import option_research as budget


class PurchaseQueryContextTests(unittest.TestCase):
    def queries(self, title, identifiers, route=True):
        row = {'url': 'https://original.example/products/board', 'title': title, 'page_title': title,
               'brand': 'Example', 'identifiers': identifiers, 'variants': {}, 'quantity': 1,
               'price_value': 30, 'currency': 'USD', 'verification_state': 'merchant', 'availability': 'In stock'}
        before = dict(row)
        def routing(name, **kwargs):
            return [('merchant.example', 'site:merchant.example ' + (kwargs.get('identifiers') or name))] if route else []
        with patch.object(app, 'marketplace_queries', side_effect=routing), \
             patch.object(app, 'duckduckgo_search', return_value=[]) as search, \
             patch.object(app, 'bing_shopping_search', side_effect=AssertionError('Unused Shopping path')), \
             patch.object(app, 'fetch_product_page', side_effect=AssertionError('No candidates')):
            result = app._find_cheaper_options(row['url'], title, 30, False, 3, '60646', 0, original_evidence=row)
        self.assertEqual(row, before, 'Query cleanup must not alter observed facts')
        self.assertEqual(search.call_count, 3)
        self.assertEqual(result['research']['candidate_page_limit'], 6)
        self.assertEqual(result['research']['seconds_limit'], 60)
        return [call.args[0] for call in search.call_args_list]

    def test_mpn_keeps_title_and_second_slot_uses_natural_title(self):
        queries = self.queries('Arduino UNO Rev3', {'mpn': '7630049200050', 'sku': 'A000066'})
        self.assertEqual(queries[:2], [
            'Arduino UNO Rev3 "7630049200050" buy price USA USD',
            'Arduino UNO Rev3'])
        self.assertNotIn('"Arduino UNO Rev3" "', queries[0], 'Do not require retailers to use the full exact title')
        self.assertNotIn('A000066', ' '.join(queries[:2]), 'A seller SKU must not become an invented manufacturer ID')
        self.assertEqual(queries[2], 'Arduino UNO Rev3 compatible alternative buy price')

    def test_raw_gtin_spelling_survives_dictionary_and_string_metadata(self):
        canonical = '00194644227531'
        for key, raw in [('upc', '194644227531'), ('ean', '0194644227531'), ('gtin14', canonical)]:
            for identifiers in ({key: raw}, key.upper() + ':' + raw + ', SKU:B2692111'):
                with self.subTest(key=key, raw=raw, shape=type(identifiers).__name__):
                    queries = self.queries('Anker 45W USB-C Charger', identifiers)
                    self.assertIn('Anker 45W USB-C Charger', queries[0])
                    self.assertIn('"' + raw + '"', queries[0])
                    self.assertEqual(queries[1], 'Anker 45W USB-C Charger')
                    if len(raw) != 14:
                        self.assertNotIn('"' + canonical + '"', ' '.join(queries[:2]))
                    self.assertEqual(app._identity_fields({'identifiers': identifiers})['gtin'], canonical)

    def test_no_identifier_has_clean_purchase_and_natural_queries(self):
        queries = self.queries('Raspberry Pi Pico RP2040', {})
        self.assertEqual(queries[0], '"Raspberry Pi Pico RP2040" buy price USA USD')
        self.assertEqual(queries[1], 'Raspberry Pi Pico RP2040')
        self.assertNotIn('None', ' '.join(queries))
        fallback = self.queries('Raspberry Pi Pico RP2040', {}, route=False)
        self.assertEqual(fallback[1], 'Raspberry Pi Pico RP2040')

    def test_default_title_placeholder_is_removed_for_purchase_search_only(self):
        title = 'Arduino   Nano EveryDefault Title'
        queries = self.queries(title, {})
        self.assertIn('Arduino Nano Every', queries[0])
        self.assertNotIn('Default Title', queries[0] + queries[1])
        self.assertEqual(queries[2], title[:150] + ' compatible alternative buy price', 'Third query remains unchanged')

    def test_purchase_queries_stay_bounded_without_truncating_identifier(self):
        identifier = 'MANUFACTURER-MODEL-' + 'X' * 50
        queries = self.queries('Known Device ' + 'Long marketing description ' * 20, {'mpn': identifier})
        self.assertTrue(all(len(query) <= 150 for query in queries[:2]))
        self.assertTrue(all('Known Device' in query for query in queries[:2]))
        self.assertIn('"' + app._identity_fields({'identifiers': {'mpn': identifier}})['mpn'] + '"', queries[0])
        self.assertTrue(queries[0].endswith('USA USD'))
        self.assertEqual(queries[1], app._purchase_search_title('Known Device ' + 'Long marketing description ' * 20))

    def test_direct_find_owns_one_run_through_search_and_fetch(self):
        self.assertIsNone(budget.current_run())
        row = {'url': 'https://original.example/products/board', 'title': 'Known Board',
               'identifiers': {}, 'quantity': 1, 'price_value': 30, 'currency': 'USD',
               'verification_state': 'merchant', 'availability': 'In stock'}
        states = []
        def observe():
            states.append(budget.current_run())
        def search(query, limit=5):
            observe()
            return [{'url': 'https://merchant.example/products/board'}]
        def fetch(url, zipcode):
            observe()
            return {'url': url, 'verification_state': 'unknown', 'error': 'offline fixture'}
        with patch.object(app, 'marketplace_queries', return_value=[]), \
             patch.object(app, 'duckduckgo_search', side_effect=search) as searches, \
             patch.object(app, 'fetch_product_page', side_effect=fetch) as pages:
            app._find_cheaper_options(row['url'], row['title'], 30, False, 3, '60646', 0, original_evidence=row)
        self.assertEqual(searches.call_count, 3)
        self.assertEqual(pages.call_count, 1)
        self.assertEqual(len(states), 4)
        self.assertTrue(all(state is not None for state in states), 'Search and fetch must run inside the direct call-owned run')
        self.assertTrue(all(state is states[0] for state in states))
        self.assertIsNone(budget.current_run())

    def test_nested_autofill_reuses_all_three_queries(self):
        row = {'url': 'https://original.example/products/board', 'title': 'Known Board',
               'identifiers': {}, 'quantity': 1, 'price_value': 30, 'currency': 'USD',
               'verification_state': 'merchant', 'availability': 'In stock'}
        @budget.within_run
        def run():
            state = budget.current_run()
            first = app._find_cheaper_options(row['url'], row['title'], 30, False, 3, '60646', 0, original_evidence=row)
            app.auto_fill_cheaper_options(f'- [Known Board]({row["url"]}) — $30.00\n', [row], 0, '60646')
            replay = app._find_cheaper_options(row['url'], row['title'], 30, False, 3, '60646', 0, original_evidence=row)
            self.assertIs(budget.current_run(), state)
            return first, replay
        def search(query, limit=5):
            self.assertIsNotNone(budget.current_run())
            return []
        with patch.object(app, 'marketplace_queries', return_value=[]), \
             patch.object(app, 'duckduckgo_search', side_effect=search) as searches, \
             patch.object(app, 'fetch_product_page', side_effect=AssertionError('No candidate fetches')):
            first, replay = run()
        self.assertEqual(searches.call_count, 3, 'Nested autofill must reuse the existing bounded attempt')
        self.assertFalse(first['research']['cache_reused'])
        self.assertTrue(replay['research']['cache_reused'])
        self.assertIsNone(budget.current_run())

    def test_discovery_identifier_is_pure_outside_a_run(self):
        self.assertIsNone(budget.current_run())
        def identity(page):
            self.assertIsNone(budget.current_run(), 'Identifier parsing must not create an option-research run')
            return {'gtin': '00194644227531'}
        with patch.object(app, '_identity_fields', side_effect=identity):
            self.assertEqual(app._discovery_identifier({'identifiers': {'upc': '194644227531'}}), '194644227531')
        self.assertIsNone(budget.current_run())


if __name__ == '__main__':
    unittest.main()
