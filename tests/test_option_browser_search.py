"""Offline browser-search fallback retains deadlines and merchant proof gates."""
from pathlib import Path
import base64
import os
import sys
import time
import unittest
import urllib.error
import urllib.parse
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import option_research as budget
import web_research as web
import wishlist_app as app

QUERY = 'Blackmagic ATEM Mini Pro ISO'
URL = 'https://www.sweetwater.com/store/detail/ATEMMiniPIH--blackmagic-design-atem-mini-pro-iso-hdmi-video-production-studio-with-5-stream-recording-engine'
DOCUMENT = ('<div class="result"><a class="result__a" href="' + URL + '">' + QUERY +
            '</a><a class="result__snippet">Video production studio, $1.00 in stock</a></div>')
RSS = [{'url': 'https://rss.example/products/atem', 'title': QUERY, 'engine': 'Bing RSS'}]


class BrowserSearchFallbackTests(unittest.TestCase):
    def setUp(self):
        self.real_browser = web._browser
        self.browser = MagicMock()
        self.browser.enabled.return_value = True
        self.browser.fetch_html.return_value = {'html': DOCUMENT, 'url': 'https://duckduckgo.com/html/'}
        for guard in (patch.object(web, '_SEARCH_CACHE', {}), patch.object(web, '_DDG_BLOCKED_UNTIL', 0),
                      patch.object(web, '_browser', self.browser), patch.object(web, '_is_public_http_url', return_value=True)):
            guard.start()
            self.addCleanup(guard.stop)

    def test_first_fresh_failure_or_empty_uses_rendered_same_query_before_rss(self):
        for failure in (web.SearchBlocked('fixture challenge'), urllib.error.URLError('offline fixture'), None):
            with self.subTest(failure=type(failure).__name__):
                web._SEARCH_CACHE.clear()
                web._DDG_BLOCKED_UNTIL = 0
                self.browser.fetch_html.reset_mock()
                clock = [0.0]
                def http(*args):
                    clock[0] = 9.0
                    if failure is not None:
                        raise failure
                    return []
                with patch('time.monotonic', side_effect=lambda: clock[0]), \
                     patch.object(web, '_search_duckduckgo', side_effect=http) as ddg, \
                     patch.object(web, '_search_bing_rss') as rss, \
                     patch.object(web, '_search_bing') as bing, budget.network_budget(15, 10):
                    result = web.duckduckgo_search(QUERY, limit=15)
                ddg.assert_called_once_with(QUERY, 15)
                self.browser.fetch_html.assert_called_once()
                call = self.browser.fetch_html.call_args
                self.assertIn('q=Blackmagic+ATEM+Mini+Pro+ISO', call.args[0])
                self.assertEqual(call.kwargs, {'timeout': 6, 'scroll': False})
                self.assertEqual([row['url'] for row in result], [URL])
                self.assertEqual(result[0]['engine'], 'DuckDuckGo (browser)')
                self.assertNotIn('price_value', result[0], 'A snippet price is never merchant evidence')
                self.assertEqual(result[0]['title'], QUERY)
                rss.assert_not_called()
                bing.assert_not_called()

    def test_http_block_cooldown_does_not_suppress_browser_attempt(self):
        web._DDG_BLOCKED_UNTIL = time.monotonic() + 90
        with patch.object(web, '_search_duckduckgo') as ddg, \
             patch.object(web, '_search_bing_rss') as rss, budget.network_budget(time.monotonic() + 30, 10):
            result = web.duckduckgo_search(QUERY)
        self.assertEqual(result[0]['url'], URL)
        ddg.assert_not_called()
        self.browser.fetch_html.assert_called_once()
        rss.assert_not_called()

    def test_disabled_missing_unavailable_and_challenge_browser_fall_back_to_rss(self):
        for mode in ('disabled', 'environment-off', 'missing', 'unavailable', 'challenge', 'empty'):
            with self.subTest(mode=mode):
                web._SEARCH_CACHE.clear()
                web._DDG_BLOCKED_UNTIL = 0
                browser = MagicMock()
                browser.enabled.return_value = mode != 'disabled'
                browser.fetch_html.return_value = {'html': 'anomaly challenge' if mode == 'challenge' else ''}
                if mode == 'unavailable':
                    browser.fetch_html.side_effect = RuntimeError('Offline driver unavailable')
                if mode == 'environment-off':
                    browser.enabled.side_effect = self.real_browser.enabled
                with patch.object(web, '_browser', None if mode == 'missing' else browser), \
                     patch.dict(os.environ, {'WISHLIST_BROWSER': 'off'} if mode == 'environment-off' else {}), \
                     patch.object(web, '_search_duckduckgo', return_value=[]), \
                     patch.object(web, '_search_bing_rss', return_value=RSS) as rss, \
                     budget.network_budget(time.monotonic() + 30, 10):
                    self.assertEqual(web.duckduckgo_search(QUERY), RSS)
                rss.assert_called_once()
                if mode in {'disabled', 'environment-off', 'missing'}:
                    browser.fetch_html.assert_not_called()
                else:
                    browser.fetch_html.assert_called_once()

    def test_expired_deadline_prevents_new_browser_or_rss_work(self):
        clock = [0.0]
        def http(*args):
            clock[0] = 61
            return []
        with patch('time.monotonic', side_effect=lambda: clock[0]), \
             patch.object(web, '_search_duckduckgo', side_effect=http), \
             patch.object(web, '_search_bing_rss') as rss, budget.network_budget(60, 10):
            self.assertEqual(web.duckduckgo_search(QUERY), [])
        self.browser.fetch_html.assert_not_called()
        rss.assert_not_called()

    def test_general_research_retains_http_only_fallback(self):
        with patch.object(web, '_search_duckduckgo', side_effect=web.SearchBlocked('offline fixture')), \
             patch.object(web, '_search_bing', return_value=[]) as bing, \
             patch.object(web, '_search_bing_rss', return_value=RSS) as rss:
            self.assertEqual(web.duckduckgo_search(QUERY), RSS)
        self.browser.fetch_html.assert_not_called()
        bing.assert_called_once()
        rss.assert_called_once()

    def test_observed_store_detail_listing_survives_but_categories_and_search_do_not(self):
        self.assertTrue(app._looks_like_product_url(URL))
        self.assertTrue(app._option_discovery_product_url(URL))
        for url in ('https://www.sweetwater.com/store/detail/', 'https://www.sweetwater.com/store/detail/ATEMMiniPIH',
                    'https://www.sweetwater.com/store/cameras', 'https://www.sweetwater.com/store/search?s=atem',
                    URL + '?q=atem'):
            with self.subTest(url=url):
                self.assertFalse(app._looks_like_product_url(url))

    def test_nested_search_ad_redirect_is_rejected_but_known_merchant_unwrap_survives(self):
        def ddg(target):
            return 'https://duckduckgo.com/l/?' + urllib.parse.urlencode({'uddg': target})
        for url in (ddg('https://duckduckgo.com/y.js?ad_domain=amazon.com'),
                    ddg('https://www.bing.com/aclick?ad=fixture'),
                    'https://www.bing.com/aclick?ad=fixture'):
            with self.subTest(url=url):
                self.assertEqual(web._clean_result_url(url), '')
        token = base64.urlsafe_b64encode(URL.encode()).decode().rstrip('=')
        nested = ddg('https://www.bing.com/ck/a?u=a1' + token)
        self.assertEqual(web._clean_result_url(nested), URL, 'Existing direct merchant unwrapping stays supported')
        self.assertEqual(web._clean_result_url(ddg(URL)), URL)

    def test_ad_only_rendered_results_are_empty_and_allow_rss_fallback(self):
        redirect = 'https://duckduckgo.com/l/?' + urllib.parse.urlencode({
            'uddg': 'https://duckduckgo.com/y.js?ad_domain=amazon.com'})
        document = DOCUMENT.replace(URL, redirect)
        self.browser.fetch_html.return_value = {'html': document}
        with patch.object(web, '_search_duckduckgo', side_effect=web.SearchBlocked('offline challenge')), \
             patch.object(web, '_search_bing_rss', return_value=RSS) as rss, \
             budget.network_budget(time.monotonic() + 30, 10):
            self.assertEqual(web.duckduckgo_search(QUERY), RSS)
        self.browser.fetch_html.assert_called_once()
        rss.assert_called_once()


if __name__ == '__main__':
    unittest.main()
