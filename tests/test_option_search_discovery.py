"""Offline regressions for purchase-intent discovery without weakening evidence."""
import sys
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import option_research as budget
import web_research as web
import wishlist_app as app

QUERY = 'Raspberry Pi Pico RP2040'
ORIGINAL = 'https://original.example/products/pico'
MERCHANT = 'https://merchant.example/products/other-rp2040-board'
LEAD = {'url': MERCHANT, 'title': 'RP2040 Microcontroller Development Board', 'snippet': 'Raspberry Pi Pico RP2040 compatible board', 'price_value': '1.00'}


def original():
    return {'url': ORIGINAL, 'title': QUERY, 'page_title': QUERY, 'price_value': 4,
            'currency': 'USD', 'verification_state': 'merchant', 'price_status': 'verified',
            'availability': 'In stock', 'identifiers': {}, 'variants': {}, 'quantity': 1,
            'category': 'Microcontrollers', 'product_type': 'Microcontroller development board'}


class SearchFallbackTests(unittest.TestCase):
    def setUp(self):
        for name, value in (('_SEARCH_CACHE', {}), ('_DDG_BLOCKED_UNTIL', 0)):
            guard = patch.object(web, name, value)
            guard.start()
            self.addCleanup(guard.stop)
        guard = patch.object(web._browser, 'enabled', return_value=False)
        guard.start()
        self.addCleanup(guard.stop)

    def test_fresh_bounded_challenge_uses_rss_with_remaining_budget(self):
        clock, remaining = [0.0], []
        def ddg(*args):
            clock[0] = 9.0
            raise web.SearchBlocked('fixture challenge')
        def rss(*args):
            remaining.append(budget.remaining_timeout(20))
            return [LEAD]
        with patch('time.monotonic', side_effect=lambda: clock[0]), \
             patch.object(web, '_search_duckduckgo', side_effect=ddg) as first, \
             patch.object(web, '_search_bing_rss', side_effect=rss) as fallback, \
             patch.object(web, '_search_bing', side_effect=AssertionError('unbounded HTML fallback')), \
             budget.network_budget(15, 10):
            result = web.duckduckgo_search(QUERY, limit=15)
        self.assertEqual(result, [LEAD])
        first.assert_called_once_with(QUERY, 15)
        fallback.assert_called_once_with(QUERY, 15)
        self.assertEqual(remaining, [6])

    def test_fresh_valid_empty_also_uses_one_rss_fallback(self):
        with patch.object(web, '_search_duckduckgo', return_value=[]), \
             patch.object(web, '_search_bing_rss', return_value=[LEAD]) as rss, \
             patch.object(web, '_search_bing', side_effect=AssertionError('HTML fallback')), \
             budget.network_budget(time.monotonic() + 30, 10):
            self.assertEqual(web.duckduckgo_search(QUERY, 15), [LEAD])
        rss.assert_called_once()

    def test_transport_empty_does_not_poison_next_query_for_fifteen_minutes(self):
        with patch.object(web, '_search_duckduckgo', side_effect=[urllib.error.URLError('fixture outage'), [LEAD]]) as ddg, \
             patch.object(web, '_search_bing_rss', side_effect=urllib.error.URLError('fixture outage')) as rss, \
             budget.network_budget(time.monotonic() + 30, 10):
            self.assertEqual(web.duckduckgo_search(QUERY, 15), [])
            self.assertNotIn((QUERY.lower(), 15), web._SEARCH_CACHE)
            self.assertEqual(web.duckduckgo_search(QUERY, 15), [LEAD])
        self.assertEqual(ddg.call_count, 2)
        self.assertEqual(rss.call_count, 1)

    def test_deadline_prevents_starting_the_fallback(self):
        clock = [0.0]
        def ddg(*args):
            clock[0] = 61.0
            return []
        with patch('time.monotonic', side_effect=lambda: clock[0]), \
             patch.object(web, '_search_duckduckgo', side_effect=ddg), \
             patch.object(web, '_search_bing_rss') as rss, \
             patch.object(web, '_search_bing'), budget.network_budget(60, 10):
            self.assertEqual(web.duckduckgo_search(QUERY, 15), [])
        rss.assert_not_called()

    def test_general_search_does_not_filter_documentation(self):
        doc = {'url': 'https://info.example/documentation/products/pico', 'title': QUERY}
        with patch.object(web, '_search_duckduckgo', return_value=[doc]), \
             patch.object(web, '_search_bing_rss') as rss:
            self.assertEqual(web.duckduckgo_search(QUERY), [doc])
        rss.assert_not_called()


class OptionMerchantDiscoveryTests(unittest.TestCase):
    def find(self, row=None):
        row = row or original()
        return app._find_cheaper_options(row['url'], row['title'], 4, False, 3, '60646', 0, original_evidence=row)

    def test_same_serp_lower_ranked_merchant_survives_docs_and_original(self):
        urls = ['https://info.example/products/pico.pdf',
                'https://info.example/documentation/products/pico',
                'https://info.example/blog/products/pico',
                'https://info.example/reviews/products/pico',
                'https://info.example/learn/products/pico', ORIGINAL, MERCHANT]
        document = ''.join('<div class="result"><a class="result__a" href="' + url + '">' + QUERY + '</a><a class="result__snippet">Raspberry Pi Pico RP2040 compatible board</a></div>' for url in urls)
        candidate = {**original(), 'url': MERCHANT, 'title': 'Other RP2040 Microcontroller Development Board',
                     'page_title': 'Other RP2040 Microcontroller Development Board', 'price_value': 3}
        with patch.object(web, '_SEARCH_CACHE', {}), patch.object(web, '_DDG_BLOCKED_UNTIL', 0), \
             patch.object(web, '_throttle'), \
             patch.object(web, '_open_public_url', return_value=('https://duckduckgo.com/html/', document.encode(), 'utf-8')) as http, \
             patch.object(app, 'duckduckgo_search', wraps=web.duckduckgo_search) as search, \
             patch.object(app, 'bing_shopping_search', side_effect=AssertionError('Shopping DOM is not a discovery slot')), \
             patch.object(app, 'marketplace_queries', return_value=[('merchant.example', 'site:merchant.example ' + QUERY)]), \
             patch.object(app, 'fetch_product_page', side_effect=lambda url, zipcode: candidate if url == MERCHANT else self.fail('Informational/original URL consumed page budget')) as fetch:
            result = self.find()
        self.assertEqual(http.call_count, 3, 'Parsing more results must not add HTTP requests')
        self.assertEqual(search.call_count, 3)
        self.assertTrue(all(call.kwargs['limit'] == 15 for call in search.call_args_list))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result['checked_listings'], 1)
        self.assertEqual(result['alternative_options'][0]['url'], MERCHANT)
        self.assertEqual(result['alternative_options'][0]['price_value'], 3)

    def test_precise_natural_alternative_plan_has_three_slots_and_shared_attempt(self):
        route = 'site:merchant.example Raspberry Pi Pico RP2040'
        @budget.within_run
        def run():
            return self.find(), self.find()
        with patch.object(app, 'marketplace_queries', return_value=[('merchant.example', route)]) as routes, \
             patch.object(app, 'duckduckgo_search', return_value=[]) as search, \
             patch.object(app, 'bing_shopping_search', side_effect=AssertionError('Shopping called')), \
             patch.object(app, 'fetch_product_page', side_effect=AssertionError('No candidates')):
            first, replay = run()
        self.assertEqual([call.args[0] for call in search.call_args_list], [
            '"Raspberry Pi Pico RP2040" buy price USA USD', 'Raspberry Pi Pico RP2040',
            'Raspberry Pi Pico RP2040 compatible alternative buy price'])
        self.assertTrue(all(call.kwargs['limit'] == 15 for call in search.call_args_list))
        routes.assert_not_called()
        self.assertEqual(first['research']['queries_used'], 3)
        self.assertEqual(first['research']['candidate_page_limit'], 6)
        self.assertEqual(first['research']['seconds_limit'], 60)
        self.assertTrue(replay['research']['cache_reused'])

    def test_missing_route_has_clean_buy_fallback_without_extra_slot(self):
        with patch.object(app, 'marketplace_queries', return_value=[]), \
             patch.object(app, 'duckduckgo_search', return_value=[]) as search, \
             patch.object(app, 'bing_shopping_search', side_effect=AssertionError('Shopping called')):
            self.find()
        self.assertEqual(search.call_count, 3)
        self.assertEqual(search.call_args_list[1].args[0], 'Raspberry Pi Pico RP2040')


if __name__ == '__main__':
    unittest.main()
