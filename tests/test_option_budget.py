"""Offline regressions for bounded option work, reuse, and evidence integrity."""
import json
import sys
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import option_research as budget
import web_research as web
import wishlist_app as app

ORIGINAL = 'https://original.example/products/camera?variant=red&size=small'


def original(url=ORIGINAL, quantity=1):
    return {'url': url, 'title': 'Acme Camera Red', 'page_title': 'Acme Camera Red',
            'price_value': 100, 'currency': 'USD', 'verification_state': 'merchant',
            'availability': 'In stock', 'identifiers': {'gtin13': '1234567890123'},
            'variants': {'color': 'red'}, 'quantity': quantity}


class ScriptedSources:
    def __init__(self):
        self.searches = []
        self.pages = []

    def search(self, query, limit=5):
        self.searches.append(query)
        return [{'url': f'https://merchant.example/products/search-{len(self.searches)}-{i}',
                 'title': 'Acme Camera Red', 'price_value': 1} for i in range(limit)]

    def page(self, url, zipcode):
        self.pages.append(url)
        # A search-only $1 is deliberately unusable; offline failures cannot
        # manufacture merchant evidence or pass a cheaper-price comparison.
        return {'url': url, 'verification_state': 'unknown', 'error': 'offline unavailable'}


class OptionBudgetTests(unittest.TestCase):
    def patches(self, sources):
        return (patch.object(app, 'duckduckgo_search', side_effect=sources.search),
                patch.object(app, 'bing_shopping_search', side_effect=sources.search),
                patch.object(app, 'fetch_product_page', side_effect=sources.page))

    def find(self, row=None, **kwargs):
        row = row or original()
        return app._find_cheaper_options(row['url'], row['title'], 100, False, 3, '12345', 0,
                                         original_evidence=row, **kwargs)

    def test_one_product_has_three_discovery_calls_six_pages_and_progress(self):
        sources, updates = ScriptedSources(), []
        a, b, c = self.patches(sources)
        with a, b, c:
            result = self.find(progress=updates.append)
        self.assertEqual(len(sources.searches), 3)
        self.assertEqual(len(sources.pages), 6)
        self.assertEqual(result['checked_listings'], 6)
        self.assertEqual(result['research']['stop_reason'], 'candidate page budget reached')
        self.assertEqual(len(set(sources.pages)), 6)
        self.assertTrue(any('search 3/3' in update for update in updates))
        self.assertTrue(any('listing 6/6' in update for update in updates))
        self.assertIn('other cheaper listings may exist', result['research']['scope'].lower())
        self.assertEqual(result['same_product_options'], [])
        self.assertEqual(result['alternative_options'], [])
        # Alternative discovery still receives candidate slots when exact-match
        # searches fill their result sets first.
        self.assertTrue(any('search-3-' in url for url in sources.pages))

    def test_model_tool_then_finalizer_reuses_failed_attempt_and_requested_quantity(self):
        sources = ScriptedSources()
        a, b, c = self.patches(sources)
        row = original(quantity=2)
        row['name'] = 'Camera x2'

        @budget.within_run
        def run():
            budget.remember_originals([row], '12345')
            tool = json.loads(app.nvidia_tool_result('find_similar_products', json.dumps({
                'source_url': ORIGINAL}),
                zipcode='12345', tax_rate=0))
            text = f'- [Camera x2]({ORIGINAL})\n'
            final = app.finalize_research_output(text, text, [row], 0, '12345')
            return tool, final, app.find_similar_products(ORIGINAL, 'Camera x2', zipcode='12345', tax_rate=0, original_evidence=row)

        with a, b, c:
            tool, output, replay = run()
        self.assertEqual(len(sources.searches), 6, 'Four similar searches plus two dedicated exact-product searches')
        self.assertEqual(len(sources.pages), 36, 'Thirty alternative pages plus at most six exact-product pages')
        self.assertEqual(tool['research']['pages_used'], 30)
        self.assertTrue(replay['research']['cache_reused'])
        self.assertNotIn('Cheaper alternative', output)
        self.assertNotIn('2 units', output)
        self.assertIn('$100.00 each -> $200.00 delivered', output)
        self.assertIsNone(budget.current_run())

    def test_same_full_url_and_quantity_reuse_but_variants_and_quantity_do_not(self):
        sources = ScriptedSources()
        a, b, c = self.patches(sources)

        @budget.within_run
        def run():
            first = self.find()
            repeated = app._find_cheaper_options(ORIGINAL, 'Changed model title', 999999, False, 1,
                                                  '12345', 0, original_evidence=original())
            two = self.find(original(quantity=2))
            variant = self.find(original(ORIGINAL.replace('variant=red', 'variant=blue')))
            return first, repeated, two, variant

        with a, b, c:
            results = run()
        self.assertEqual(len(sources.searches), 9)
        self.assertFalse(results[0]['research']['cache_reused'])
        self.assertTrue(results[1]['research']['cache_reused'])
        self.assertFalse(results[2]['research']['cache_reused'])
        self.assertFalse(results[3]['research']['cache_reused'])

    def test_ambiguous_original_quantity_does_not_silently_reuse_another_quantity(self):
        @budget.within_run
        def run():
            budget.remember_originals([original(quantity=1), original(quantity=2)], '12345')
            return json.loads(app.nvidia_tool_result('find_cheaper_options', json.dumps({
                'product_url': ORIGINAL, 'product_title': 'Acme Camera Red', 'original_total': 100}),
                zipcode='12345', tax_rate=0))
        with patch.object(app, 'duckduckgo_search') as search, patch.object(app, 'fetch_product_page') as fetch:
            result = run()
        self.assertIn('multiple requested quantities', result['error'])
        search.assert_not_called()
        fetch.assert_not_called()

    def test_requested_quantity_from_preflight_reaches_verified_offers(self):
        row = original(quantity=2)
        candidate = {**original('https://other.example/products/same'), 'price_value': 30}
        @budget.within_run
        def run():
            budget.remember_originals([row], '12345')
            return json.loads(app.nvidia_tool_result('find_cheaper_options', json.dumps({
                'product_url': ORIGINAL, 'product_title': 'Acme Camera Red', 'original_total': 100}),
                zipcode='12345', tax_rate=0))
        with patch.object(app, 'duckduckgo_search', return_value=[{'url':candidate['url']}]), \
             patch.object(app, 'bing_shopping_search', return_value=[]), \
             patch.object(app, 'fetch_product_page', return_value=candidate):
            result = run()
        offer = result['same_product_options'][0]
        self.assertEqual(offer['quantity'], 2)
        self.assertEqual(offer['delivered_estimate']['delivered_total'], 60)

    def test_separate_runs_never_reuse_option_attempts(self):
        sources = ScriptedSources()
        a, b, c = self.patches(sources)
        with a, b, c:
            self.find()
            self.find()
        self.assertEqual(len(sources.searches), 6)
        self.assertEqual(len(sources.pages), 12)

    def test_exception_clears_run_context(self):
        @budget.within_run
        def broken():
            raise ValueError('offline')
        with self.assertRaises(ValueError):
            broken()
        self.assertIsNone(budget.current_run())

    def test_cooperative_deadline_stops_starting_more_work_and_caches_partial_attempt(self):
        clock = [0.0]
        searches, pages = [], []
        def slow_search(query, limit=5):
            searches.append(query)
            clock[0] += 31
            return [{'url': f'https://merchant.example/products/{len(searches)}'}]

        @budget.within_run
        def run():
            return self.find(), self.find()

        with patch('time.monotonic', side_effect=lambda: clock[0]), \
             patch.object(app, 'duckduckgo_search', side_effect=slow_search), \
             patch.object(app, 'bing_shopping_search', side_effect=slow_search), \
             patch.object(app, 'fetch_product_page', side_effect=lambda *a: pages.append(a)):
            result, repeated = run()
        self.assertEqual(len(searches), 2)
        self.assertEqual(pages, [])
        self.assertEqual(result['research']['stop_reason'], 'time budget reached')
        self.assertTrue(repeated['research']['cache_reused'])

    def test_source_evidence_rules_still_reject_search_prices_foreign_and_unavailable(self):
        for fields in ({'verification_state': 'lead'}, {'currency': 'EUR'}, {'availability': 'Out of stock'},
                       {'availability': 'Unknown'}, {'identifiers': {}}, {'variants': {'color': 'blue'}}):
            with self.subTest(fields=fields):
                page = {**original('https://other.example/products/camera'), 'price_value': 1, **fields}
                with patch.object(app, 'duckduckgo_search', return_value=[{'url': page['url']}]), \
                     patch.object(app, 'bing_shopping_search', return_value=[]), \
                     patch.object(app, 'fetch_product_page', return_value=page):
                    result = self.find()
                self.assertEqual(result['same_product_options'], [])


class NetworkBudgetTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(web._browser, 'enabled', return_value=False)
        guard.start()
        self.addCleanup(guard.stop)

    def test_http_timeout_is_capped_and_503_is_not_retried_in_budget(self):
        opener = MagicMock()
        opener.open.side_effect = urllib.error.HTTPError('https://merchant.example/products/p', 503, 'busy', {}, None)
        with budget.network_budget(time.monotonic() + 30, 4), \
             patch.object(web, '_is_public_http_url', return_value=True), \
             patch.object(web.urllib.request, 'build_opener', return_value=opener):
            with self.assertRaises(urllib.error.HTTPError):
                web._open_public_url('https://merchant.example/products/p', timeout=28)
        self.assertEqual(opener.open.call_count, 1)
        self.assertLessEqual(opener.open.call_args.kwargs['timeout'], 4)
        self.assertFalse(budget.network_limited())

    def test_expired_budget_never_starts_http_request(self):
        with budget.network_budget(time.monotonic() - 1, 4), \
             patch.object(web.urllib.request, 'build_opener') as opener:
            with self.assertRaises(TimeoutError):
                web._open_public_url('https://merchant.example/products/p', timeout=28)
        opener.assert_not_called()

    def test_fresh_blocked_query_uses_only_one_rss_fallback(self):
        with patch.object(web, '_SEARCH_CACHE', {}), patch.object(web, '_DDG_BLOCKED_UNTIL', 0), \
             patch.object(web, '_search_duckduckgo', side_effect=web.SearchBlocked('offline challenge')) as ddg, \
             patch.object(web, '_search_bing') as bing, patch.object(web, '_search_bing_rss', return_value=[]) as rss, \
             budget.network_budget(time.monotonic() + 30, 4):
            self.assertEqual(web.duckduckgo_search('Offline Acme Camera'), [])
        ddg.assert_called_once()
        bing.assert_not_called()
        rss.assert_called_once()

    def test_already_blocked_provider_uses_only_one_fallback(self):
        with patch.object(web, '_SEARCH_CACHE', {}), patch.object(web, '_DDG_BLOCKED_UNTIL', time.monotonic()+100), \
             patch.object(web, '_search_duckduckgo') as ddg, patch.object(web, '_search_bing', return_value=[]) as bing, \
             patch.object(web, '_search_bing_rss', return_value=[]) as rss, budget.network_budget(time.monotonic() + 30, 4):
            self.assertEqual(web.duckduckgo_search('Offline Acme Camera'), [])
        ddg.assert_not_called()
        bing.assert_not_called()
        rss.assert_called_once()

    def test_retailer_error_does_not_retry_and_release_lock_after_deadline(self):
        with patch.object(web, '_require_public_product_url'), patch.object(web, '_PAGE_CACHE', {}), \
             patch.object(web, '_fetch_product_page_uncached', return_value={'error':'offline'}) as fetch, \
             budget.network_budget(time.monotonic() + 30, 4):
            web.fetch_product_page('https://www.target.com/p/offline')
        fetch.assert_called_once()
        lock = web._host_lock('www.target.com')
        self.assertTrue(lock.acquire(blocking=False))
        lock.release()


if __name__ == '__main__':
    unittest.main()
