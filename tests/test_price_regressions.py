"""Regression tests for missing prices and bot-wall titles (offline only)."""
from __future__ import annotations

import json
import os
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import price_history as history
import price_tracking as tracking
import web_research as wr
import wishlist_app as app


def document(payload, title='Product', canonical=''):
    head = '<title>' + title + '</title>'
    if canonical:
        head += '<link rel="canonical" href="' + canonical + '">'
    return ('<html><head>' + head + '<script type="application/ld+json">'
            + json.dumps(payload) + '</script></head><body>Merchant</body></html>')


def fetch(document_text, url, final_url=None):
    with patch.object(wr, '_open_document', return_value=(final_url or url, document_text)):
        return wr._fetch_generic_page(url)


class StructuredDataRegressionTests(unittest.TestCase):
    def test_shopify_product_with_one_offer_per_variant_selects_requested_variant(self):
        url = 'https://fanttik.com/products/fanttik-d2-cross-laser-level?variant=46429553000691'
        product = {
            '@type': 'Product', 'name': 'Fanttik D2 Cross Line Laser Level',
            'sku': 'USAFTKN1047175', 'url': '/products/fanttik-d2-cross-laser-level',
            'offers': [
                {'@type': 'Offer', 'name': 'Black', 'price': '64.97', 'priceCurrency': 'USD',
                 'availability': 'https://schema.org/InStock',
                 'url': '/products/fanttik-d2-cross-laser-level?variant=46429553000691'},
                {'@type': 'Offer', 'name': 'Green', 'price': '70.00', 'priceCurrency': 'USD',
                 'availability': 'https://schema.org/InStock',
                 'url': '/products/fanttik-d2-cross-laser-level?variant=46429553033459'},
            ],
        }
        page = fetch(document(product, 'Fanttik D2 Cross Laser Level'), url)
        self.assertEqual((page['price_value'], page['price_status']), ('64.97', 'verified'))
        # The other variant selects its own offer instead.
        other = fetch(document(product, 'Fanttik D2 Cross Laser Level'), url.replace('46429553000691', '46429553033459'))
        self.assertEqual((other['price_value'], other['price_status']), ('70.00', 'verified'))
        # A variant selector that matches neither offer must not use either price.
        missing = fetch(document(product, 'Fanttik D2 Cross Laser Level'), url.replace('46429553000691', '99999999999999'))
        self.assertEqual(missing['price_value'], '')
        self.assertEqual(missing['price_status'], 'rejected')

    def test_shared_offer_sku_does_not_trigger_model_token_conflict(self):
        url = 'https://wolfbox.com/products/compressed-air-duster-mf200'
        product = {
            '@type': 'Product', 'name': 'MF200PRO Air Duster | Swappable Battery',
            'url': url, 'sku': 'CD0MF200PS',
            'offers': {'@type': 'Offer', 'price': '129.99', 'priceCurrency': 'USD',
                       'availability': 'https://schema.org/InStock', 'sku': 'CD0MF200PS',
                       'url': url + '?variant=54727743045921'},
        }
        page = fetch(document(product, 'MF200PRO Air Duster | Swappable Battery | Stepless Control'), url)
        self.assertEqual((page['price_value'], page['price_status']), ('129.99', 'verified'))

    def test_sibling_sku_offer_url_in_same_family_is_accepted(self):
        url = 'https://www.denon.com/en-us/product/av-receivers/avr-x3800h/300609-new.html'
        canonical = 'https://www.denon.com/en-us/product/av-receivers/avr-x3800h/300609.html'
        product = {
            '@type': 'Product', 'name': 'AVR-X3800H', 'sku': '300609-01-00-101',
            'url': canonical,
            'offers': {'@type': 'Offer', 'price': '1399.00', 'priceCurrency': 'USD',
                       'availability': 'http://schema.org/InStock',
                       'url': 'https://www.denon.com/en-us/product/av-receivers/avr-x3800h/300609-01-00-101.html'},
        }
        page = fetch(document(product, 'AVR-X3800H | Home Theater Receiver', canonical=canonical), url)
        self.assertEqual((page['price_value'], page['price_status']), ('1399.00', 'verified'))

    def test_unrelated_offer_url_family_is_still_rejected(self):
        url = 'https://www.denon.com/en-us/product/av-receivers/avr-x3800h/300609-new.html'
        product = {
            '@type': 'Product', 'name': 'AVR-X3800H', 'url': url,
            'offers': {'@type': 'Offer', 'price': '99.00', 'priceCurrency': 'USD',
                       'url': 'https://www.denon.com/en-us/product/av-receivers/avr-x6700h/999999-new.html'},
        }
        page = fetch(document(product, 'AVR-X3800H | Home Theater Receiver'), url)
        self.assertEqual(page['price_value'], '')
        self.assertEqual(page['price_status'], 'rejected')

    def test_bot_wall_page_title_is_never_used_when_product_data_exists(self):
        url = 'https://www.walmart.com/ip/20039221814'
        product = {'@type': 'Product', 'name': 'ATTITUDE Deodorant', 'sku': '123',
                   'offers': {'@type': 'Offer', 'price': '17.07', 'priceCurrency': 'USD'}}
        page = fetch(document(product, 'Robot or human?'), url)
        self.assertEqual(page['title'], 'ATTITUDE Deodorant')
        self.assertEqual(page['price_value'], '17.07')

    def test_bot_and_error_titles_are_rejected(self):
        for title in ('Robot or human?', 'etsy.com', 'Error Page | eBay',
                      'Pardon Our Interruption...', 'Access to this page has been denied'):
            with self.subTest(title=title):
                self.assertEqual(wr._valid_page_title(title), '')
                self.assertEqual(wr._page_result(url='https://example.com/p', title=title)['title'], '')
        self.assertEqual(wr._valid_page_title('Crackling Wooden Candle Wicks - Etsy'),
                         'Crackling Wooden Candle Wicks - Etsy')

    def test_reader_403_shell_is_not_page_evidence(self):
        text = ('Title: etsy.com\n\nWarning: Target URL returned error 403: Forbidden\n'
                'Warning: This page maybe requiring CAPTCHA\n\nMarkdown Content:\nPlease enable JS and disable any ad blocker\n')
        self.assertEqual(wr._parse_reader_text(text, 'https://www.etsy.com/listing/1/x'), {})
        with patch.object(wr, '_open_public_url', return_value=('https://r.jina.ai/x', text.encode(), 'utf-8')):
            with self.assertRaises(ValueError):
                wr._fetch_via_reader('https://www.etsy.com/listing/1/x')

    def test_document_challenge_detection(self):
        self.assertTrue(wr._document_challenged('<html><head><title>Robot or human?</title></head><body>blocked</body></html>'))
        self.assertTrue(wr._document_challenged('<html><head><title>etsy.com</title></head><body>Please enable JS</body></html>'))
        self.assertTrue(wr._document_challenged('<html><head><title>Error Page | eBay</title></head><body>SORRY</body></html>'))
        self.assertTrue(wr._document_challenged('<html><head><title>Quick verification</title></head><body>hold</body></html>'))
        self.assertFalse(wr._document_challenged('<html><head><title>Product</title></head><body>Price $1.00</body></html>'))


class TargetReaderFallbackTests(unittest.TestCase):
    def test_target_api_uses_reader_json_when_direct_api_is_blocked(self):
        import urllib.error
        payload = {'data': {'product': {'tcin': '77586146', 'price': {'current_retail': 0.99,
                   'formatted_current_price': '$0.99'}}}}
        reader_text = 'Title: \n\nMarkdown Content: ' + json.dumps(payload)
        calls = []

        def fake_open(url, **kwargs):
            calls.append(url)
            if url.startswith('https://redsky.target.com'):
                raise urllib.error.HTTPError(url, 435, 'Unknown Error', {}, None)
            return 'https://r.jina.ai/' + url, reader_text.encode(), 'utf-8'

        with patch.object(wr, '_open_public_url', side_effect=fake_open), \
                patch.object(wr.option_research, 'network_limited', return_value=False), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None), \
                patch.object(wr.option_research, 'check_deadline', return_value=None):
            result = wr._target_api_json('https://redsky.target.com/redsky_aggregations/v1/web/pdp_client_v1?tcin=77586146',
                                         timeout=5, limit=1000, attempts=1, allow_reader=True)
        self.assertEqual(result['data']['product']['price']['current_retail'], 0.99)
        self.assertTrue(any(url.startswith('https://r.jina.ai/https://redsky.target.com') for url in calls))


class HistoryPriceFallbackTests(unittest.TestCase):
    URL = 'https://www.target.com/p/-/A-77586146'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'history.db'

    def enroll(self, price=0.99, total=1.01, now=None):
        point = {'product_key': 'target.com:77586146', 'url': self.URL,
                 'title': 'Baking Soda - 16oz - Good & Gather', 'kind': 'original',
                 'item_price': price, 'delivered_total': total, 'currency': 'USD',
                 'verification_state': 'merchant', 'quantity': 1, 'zipcode': '60646', 'tax_rate': 10.5,
                 'identifiers': 'SKU:123', 'variants': {'size': '16oz'}, 'brand': 'Good & Gather'}
        history.record_run([point], path=self.path)
        if now is not None:
            with closing(history.connect(self.path)) as db:
                db.execute('UPDATE watched_products SET last_seen=? WHERE url=?',
                           (now.isoformat(), self.URL))
                db.commit()

    def test_fresh_verified_history_price_is_returned_but_stale_is_not(self):
        now = datetime.now(timezone.utc)
        self.enroll(now=now)
        found = tracking.last_verified_price(self.URL, now=now + timedelta(hours=1), path=self.path)
        self.assertEqual(found['price'], 0.99)
        self.assertEqual(found['title'], 'Baking Soda - 16oz - Good & Gather')
        self.assertIsNone(tracking.last_verified_price(self.URL, now=now + timedelta(days=8), path=self.path))

    def test_app_fallback_fills_unverified_page_but_never_rejected_page(self):
        now = datetime.now(timezone.utc)
        self.enroll(now=now)
        fallback = tracking.last_verified_price(self.URL, now=now + timedelta(minutes=1), path=self.path)
        page = {'url': self.URL, 'title': 'Robot or human?', 'price': '', 'price_value': '',
                'price_status': 'unverified', 'verification_state': 'unknown', 'currency': ''}
        with patch.object(tracking, 'last_verified_price', return_value=fallback):
            filled = app._apply_history_price_fallback(self.URL, page)
        self.assertEqual((filled['price_value'], filled['price_status']), ('0.99', 'verified'))
        self.assertEqual(filled['title'], 'Baking Soda - 16oz - Good & Gather')
        self.assertIn('History', filled['source'])
        self.assertIn('SKU:123', str(filled.get('identifiers')))
        rejected = {**page, 'price_status': 'rejected'}
        with patch.object(tracking, 'last_verified_price', return_value=fallback):
            unchanged = app._apply_history_price_fallback(self.URL, rejected)
        self.assertEqual(unchanged['price_status'], 'rejected')
        self.assertEqual(unchanged['price'], '')


if __name__ == '__main__':
    unittest.main()
