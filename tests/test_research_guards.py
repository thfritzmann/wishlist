from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sys
import types
import unittest
from unittest.mock import Mock, patch

DEFAULT_REPO = Path(__file__).resolve().parents[1] if Path(__file__).parent.name == 'tests' else Path(__file__).resolve().parent / 'research_candidate'
REPO = Path(os.environ.get('RESEARCH_TEST_REPO', DEFAULT_REPO))
sys.path.insert(0, str(REPO))
import web_research as wr
import wishlist_app as app
import wishlist_browser as wb


def page_document(products, title='Main Camera XYZ', meta=''):
    return '<html><head><title>' + title + '</title>' + meta + '<script type="application/ld+json">' + json.dumps(products) + '</script></head><body>Product</body></html>'


def product(name, price=None, **extra):
    item = {'@type': 'Product', 'name': name, **extra}
    if price is not None:
        item['offers'] = {'@type': 'Offer', 'price': price, 'priceCurrency': 'USD', 'availability': 'https://schema.org/InStock'}
    return item


class ProductBindingTests(unittest.TestCase):
    url = 'https://store.example/products/main-camera'

    def fetch(self, document):
        with patch.object(wr, '_open_document', return_value=(self.url, document)):
            return wr._fetch_generic_page(self.url)

    def test_unpriced_main_never_uses_recommendation_price_or_identifiers(self):
        data = self.fetch(page_document([product('Replacement Battery ABC', '8.99', gtin13='1234567890123'), product('Main Camera XYZ')]))
        self.assertEqual(data['price_value'], '')
        self.assertEqual(data['identifiers'], '')
        self.assertEqual(data['verification_state'], 'unknown')

    def test_primary_identifiers_are_scoped_even_when_recommendation_comes_first(self):
        data = self.fetch(page_document([product('Replacement Battery ABC', '8.99', gtin13='1234567890123'), product('Main Camera XYZ', '499.00', gtin13='9999999999999')]))
        self.assertEqual(data['price_value'], '499.00')
        self.assertEqual(data['identifiers'], 'GTIN13:9999999999999')
        self.assertEqual(data['verification_state'], 'merchant')

    def test_matching_product_url_wins_over_similar_titles(self):
        data = self.fetch(page_document([product('Main Camera XYZ', '99.00', url='https://store.example/products/other'), product('Camera actual full title', '499.00', url=self.url)]))
        self.assertEqual(data['price_value'], '499.00')

    def test_webpage_main_entity_reference_selects_primary_product(self):
        main = product('Full camera title from manufacturer', '499.00', **{'@id': '#main'})
        graph = [{'@type': 'WebPage', '@id': self.url + '#webpage', 'mainEntity': {'@id': '#main'}}, product('Main Camera XYZ', '8.99'), main]
        self.assertEqual(self.fetch(page_document(graph))['price_value'], '499.00')

    def test_ambiguous_same_title_variants_remain_unknown(self):
        data = self.fetch(page_document([product('Main Camera XYZ', '99.00', sku='RED123'), product('Main Camera XYZ', '499.00', sku='BLUE123')]))
        self.assertEqual(data['price_value'], '')

    def test_aggregate_low_price_is_not_a_purchase_price(self):
        main = product('Main Camera XYZ')
        main['offers'] = {'@type': 'AggregateOffer', 'lowPrice': '1.00', 'highPrice': '499.00', 'priceCurrency': 'USD'}
        self.assertEqual(self.fetch(page_document(main))['price_value'], '')

    def test_meta_price_preserves_currency(self):
        for currency in ('USD', 'EUR'):
            with self.subTest(currency=currency):
                data = self.fetch(page_document([], meta='<meta property="product:price:amount" content="12.34"><meta property="product:price:currency" content="' + currency + '">'))
                self.assertEqual(data['price_value'], '12.34')
                self.assertEqual(data['currency'], currency)
                self.assertEqual(data['verification_state'], 'merchant')

    def test_jsonld_matching_price_precedes_meta_and_bad_meta_stays_unknown(self):
        meta = '<meta property="product:price:amount" content="12.34"><meta property="product:price:currency" content="EUR">'
        data = self.fetch(page_document(product('Main Camera XYZ', '499.00'), meta=meta))
        self.assertEqual((data['price_value'], data['currency']), ('499.00', 'USD'))
        for value in ('NaN', 'Infinity', '0', '-5', 'bad'):
            with self.subTest(value=value):
                data = self.fetch(page_document([], meta='<meta property="product:price:amount" content="' + value + '">'))
                self.assertEqual(data['price_value'], '')

    def test_walmart_requested_id_missing_does_not_use_other_product(self):
        payload = {'props': {'product': {'usItemId': '222', 'name': 'Other Product', 'priceInfo': {'currentPrice': {'price': 3.0}}}}}
        doc = '<script id="__NEXT_DATA__">' + json.dumps(payload) + '</script>'
        with patch.object(wr, '_is_public_http_url', return_value=True), patch.object(wr, '_open_document', return_value=('https://www.walmart.com/ip/111', doc)):
            with self.assertRaises(ValueError):
                wr._fetch_walmart_page('https://www.walmart.com/ip/111')

    def test_missing_currency_is_not_silently_usd(self):
        data = self.fetch(page_document([], meta='<meta property="product:price:amount" content="12.34">'))
        self.assertEqual(data['price_value'], '')
        self.assertEqual(data['currency'], '')

    def test_variant_query_difference_does_not_match_listing(self):
        self.assertFalse(wr._same_listing_url('https://www.ebay.com/itm/111111111111?var=red', 'https://www.ebay.com/itm/111111111111?var=blue'))


class SnippetAndDomainTests(unittest.TestCase):
    def test_different_listing_same_host_is_not_original_evidence(self):
        result = {'url': 'https://www.ebay.com/itm/222222222222', 'title': 'Other listing', 'snippet': '$3.00'}
        with patch.object(wr, 'duckduckgo_search', return_value=[result]), patch.object(wr, '_is_public_http_url', return_value=True):
            self.assertEqual(wr._fetch_from_search_result('https://www.ebay.com/itm/111111111111'), {})

    def test_exact_listing_snippet_is_a_lead_with_actual_evidence_url(self):
        url = 'https://www.ebay.com/itm/111111111111'
        result = {'url': url, 'title': 'Main Camera XYZ', 'snippet': '$3.00'}
        with patch.object(wr, 'duckduckgo_search', return_value=[result]), patch.object(wr, '_is_public_http_url', return_value=True):
            data = wr._fetch_from_search_result(url)
        self.assertEqual(data['verification_state'], 'lead')
        self.assertEqual(data['evidence_url'], url)
        self.assertTrue(data['observed_at'])

    def test_reader_heuristic_is_distinct_page_evidence(self):
        data = wr._parse_reader_text('Title: Camera\nIn Stock\n$3.00', 'https://store.example/products/camera')
        self.assertEqual(data['verification_state'], 'reader')
        self.assertEqual(data['price_value'], '3.00')
        self.assertEqual(data['price_status'], 'verified')
        lead = {**data, 'verification_state': 'lead', 'price_status': 'unverified'}
        self.assertFalse(app._merchant_evidence(lead), 'search-snippet leads remain untrusted')

    def test_site_filter_does_not_accept_domain_lookalikes(self):
        self.assertFalse(wr._result_relevant('site:ebay.com sony camera battery', 'Sony camera battery', '', 'https://notebay.com/product/sony-camera-battery'))
        self.assertTrue(wr._result_relevant('site:ebay.com sony camera battery', 'Sony camera battery', '', 'https://www.ebay.com/itm/111111111111'))

    def test_retailer_dispatch_does_not_rewrite_lookalike_into_target_api(self):
        with patch.object(wr, '_fetch_target_page', side_effect=AssertionError('wrong adapter')), patch.object(wr, '_fetch_generic_page', return_value={'price': '$2.00', 'verification_state': 'merchant'}):
            self.assertEqual(wr._fetch_product_page_uncached('https://nottarget.com/p/-/A-123', 'nottarget.com', '')['price'], '$2.00')


class PublicGuardTests(unittest.TestCase):
    def test_private_product_url_is_rejected_before_every_fallback(self):
        urls = ['http://127.0.0.1:41184/notes', 'http://localhost/product', 'http://192.168.1.2/p', 'http://169.254.169.254/latest', 'http://[::1]/p', 'https://user:pass@8.8.8.8/p', 'http://8.8.8.8:99999/p']
        for url in urls:
            with self.subTest(url=url), patch.object(wr, '_fetch_product_page_uncached', side_effect=AssertionError('network entered')), patch.object(wr, '_browser_enabled', side_effect=AssertionError('browser entered')):
                with self.assertRaises(ValueError):
                    wr.fetch_product_page(url)
                with self.assertRaises(ValueError):
                    wr._open_document(url)

    def test_browser_rejects_private_input_before_pool_acquisition(self):
        with patch.object(wb._POOL, 'acquire', side_effect=AssertionError('driver acquired')):
            with self.assertRaises(ValueError):
                wb.fetch_html('http://127.0.0.1:41184/notes', use_cache=False)

    def test_private_reader_input_never_reaches_reader_service(self):
        with patch.object(wr, '_open_public_url', side_effect=AssertionError('reader called')):
            with self.assertRaises(ValueError):
                wr._fetch_via_reader('http://127.0.0.1:41184/notes')

    def test_http_guard_rejects_private_input_before_opener(self):
        with patch.object(wr.urllib.request, 'build_opener', side_effect=AssertionError('opener created')):
            with self.assertRaises(ValueError):
                wr._open_public_url('http://127.0.0.1:41184/notes', timeout=1)

    def test_startup_diagnostics_include_error_and_policy_limit(self):
        previous = dict(wb._STATE)
        try:
            with patch.object(wb, '_candidate_binaries', return_value=[]):
                with self.assertRaises(wb.BrowserUnavailable):
                    wb._make_driver()
            self.assertTrue(wb.status()['error'])
            self.assertIn('not prevented', wb.status()['network_policy_limitations'])
        finally:
            wb._STATE.clear()
            wb._STATE.update(previous)

    def test_resolved_private_and_mixed_addresses_are_rejected(self):
        for answers in ([('127.0.0.1', 443)], [('8.8.8.8', 443), ('10.0.0.1', 443)]):
            records = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', address) for address in answers]
            with self.subTest(answers=answers), patch.object(wr.socket, 'getaddrinfo', return_value=records):
                self.assertFalse(wr._is_public_http_url('https://store.example/p', resolve_host=True))

    def test_enabled_browser_and_http_fallback_preserve_return_contract(self):
        document = '<html><body>Product</body></html>'
        with patch.object(wr, '_is_public_http_url', return_value=True), patch.object(wr, '_browser_enabled', return_value=True), patch.object(wr._browser, 'fetch_html', return_value={'url': 'https://store.example/p', 'html': document}), patch.object(wr, '_open_public_url', side_effect=AssertionError('HTTP called')):
            self.assertEqual(wr._open_document('https://store.example/p'), ('https://store.example/p', document))
        with patch.object(wr, '_is_public_http_url', return_value=True), patch.object(wr, '_browser_enabled', return_value=False), patch.object(wr._browser, 'fetch_html', side_effect=AssertionError('browser called')), patch.object(wr, '_open_public_url', return_value=('https://store.example/p', document.encode(), 'utf-8')):
            self.assertEqual(wr._open_document('https://store.example/p'), ('https://store.example/p', document))

    def test_browser_start_failure_falls_back_to_http(self):
        document = '<html><body>Product</body></html>'
        with patch.object(wr, '_is_public_http_url', return_value=True), patch.object(wr, '_browser_enabled', return_value=True), patch.object(wr._browser, 'fetch_html', side_effect=wb.BrowserUnavailable('fake startup failure')), patch.object(wr, '_open_public_url', return_value=('https://store.example/p', document.encode(), 'utf-8')):
            self.assertEqual(wr._open_document('https://store.example/p'), ('https://store.example/p', document))

    def test_chromium_sandbox_is_enabled_unless_explicitly_overridden(self):
        for override, expected in (('0', False), ('1', True)):
            options, service, driver = Mock(), Mock(), Mock()
            selenium = types.ModuleType('selenium')
            selenium.webdriver = types.SimpleNamespace(Chrome=Mock(return_value=driver))
            options_module = types.ModuleType('selenium.webdriver.chrome.options')
            options_module.Options = Mock(return_value=options)
            service_module = types.ModuleType('selenium.webdriver.chrome.service')
            service_module.Service = Mock(return_value=service)
            with self.subTest(override=override), patch.dict(os.environ, {'WISHLIST_BROWSER_NO_SANDBOX': override}), patch.dict(sys.modules, {'selenium': selenium, 'selenium.webdriver.chrome.options': options_module, 'selenium.webdriver.chrome.service': service_module}), patch.object(wb, 'resolve_driver_path', return_value=''):
                wb._build_driver('chrome', '/fake/chrome')
            flags = [call.args[0] for call in options.add_argument.call_args_list]
            self.assertEqual('--no-sandbox' in flags, expected)
            if hasattr(service.log_output, 'close'):
                service.log_output.close()


if __name__ == '__main__':
    unittest.main()
