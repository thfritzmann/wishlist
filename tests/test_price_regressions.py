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
import urllib.error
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


class AmazonPriceFallbackTests(unittest.TestCase):
    URL = 'https://www.amazon.com/dp/B0G7KM4HGF'

    @staticmethod
    def page(body='', title='Amazon.com: ATTITUDE Conditioner : Health & Household', pad=0):
        filler = '<!--' + ('x' * pad) + '-->' if pad else ''
        return (f'<html><head><title>{title}</title></head>'
                f'<body>{body}{filler}</body></html>')

    def test_mobile_and_desktop_buybox_prices_are_parsed(self):
        cases = {
            'mobile': self.page('<script>{"mobile_buybox_group_1":[{'
                               '"priceAmount":19.95,"currencyCode":"USD"}]}</script>'),
            'priceToPay': self.page('<script>{"priceToPay":{"amount":22.99,'
                                   '"currencyCode":"USD"}}</script>'),
            'corePrice': self.page('<div id="corePriceDisplay_desktop_feature_div">'
                                   '<span class="a-price priceToPay">'
                                   '<span class="a-offscreen">$24.99</span></span></div>'),
            'wholeFraction': self.page('<div id="corePrice_feature_div">'
                                       '<span class="a-price-symbol">$</span>'
                                       '<span class="a-price-whole">10'
                                       '<span class="a-price-decimal">.</span></span>'
                                       '<span class="a-price-fraction">98</span></div>'),
            'priceblock': self.page('<span id="priceblock_ourprice">$31.50</span>'),
        }
        expected = {'mobile': '19.95', 'priceToPay': '22.99', 'corePrice': '24.99',
                    'wholeFraction': '10.98', 'priceblock': '31.50'}
        for name, document in cases.items():
            with self.subTest(layout=name):
                self.assertEqual(wr._amazon_price(document), expected[name])

    def test_parse_amazon_document_returns_title_and_price(self):
        document = self.page('<div id="corePriceDisplay_desktop_feature_div">'
                             '<span class="a-offscreen">$19.95</span></div>')
        result = wr._parse_amazon_document(self.URL, document, source='Amazon product page')
        self.assertEqual(result['title'], 'ATTITUDE Conditioner')
        self.assertEqual(result['price_value'], '19.95')
        self.assertEqual(result['price_status'], 'verified')
        self.assertEqual(result['verification_state'], 'merchant')

    def test_large_bot_challenge_page_is_rejected(self):
        challenge = self.page('<form action="/errors/validateCaptcha">'
                              'Type the characters you see in this image</form>',
                              title='Robot Check', pad=60_000)
        self.assertTrue(wr._amazon_blocked(challenge))
        with self.assertRaises(ValueError):
            wr._parse_amazon_document(self.URL, challenge, source='Amazon product page')

    def test_fetch_amazon_page_retries_after_challenge(self):
        challenge = self.page('Type the characters you see in this image', title='Amazon.com', pad=60_000)
        good = self.page('<script>{"mobile_buybox_group_1":[{"priceAmount":19.95}]}</script>', pad=60_000)
        responses = [
            ('https://www.amazon.com/gp/aw/d/B0G7KM4HGF', challenge.encode(), 'utf-8'),
            ('https://www.amazon.com/gp/aw/d/B0G7KM4HGF', good.encode(), 'utf-8'),
        ]
        with patch.object(wr, '_browser_enabled', return_value=False), \
                patch.object(wr, '_open_public_url', side_effect=responses), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            result = wr._fetch_amazon_page(self.URL)
        self.assertEqual(result['price_value'], '19.95')
        self.assertEqual(result['title'], 'ATTITUDE Conditioner')

    def test_amazon_falls_back_to_translate_proxy_when_direct_and_reader_fail(self):
        proxy_page = self.page('<div id="corePriceDisplay_desktop_feature_div">'
                               '<span class="a-offscreen">$16.96</span></div>')
        calls = []

        def fake_open(url, **kwargs):
            calls.append(url)
            return url, proxy_page.encode(), 'utf-8'

        with patch.object(wr, '_fetch_amazon_page', side_effect=ValueError('bot check')), \
                patch.object(wr, '_fetch_via_reader', side_effect=ValueError('reader blocked')), \
                patch.object(wr, '_open_public_url', side_effect=fake_open), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            result = wr._fetch_product_page_uncached(self.URL, 'www.amazon.com', '')
        self.assertEqual(result['price_value'], '16.96')
        self.assertEqual(result['title'], 'ATTITUDE Conditioner')
        self.assertIn('Google Translate proxy', result['source'])
        self.assertTrue(any('translate.goog' in url for url in calls))

    def test_amazon_proxy_rejects_challenge_instead_of_returning_a_title(self):
        proxy_page = self.page('Type the characters you see below', title='Robot Check', pad=60_000)
        with patch.object(wr, '_open_public_url',
                          return_value=('https://www-amazon-com.translate.goog/dp/B0G7KM4HGF',
                                        proxy_page.encode(), 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            with self.assertRaises(ValueError):
                wr._fetch_amazon_via_proxy(self.URL)

    def test_missing_price_page_keeps_title_for_other_retailers_but_is_rejected(self):
        no_price_bot = self.page('Currently unavailable', title='Robot Check')
        with self.assertRaises(ValueError):
            wr._parse_amazon_document(self.URL, no_price_bot, source='Amazon product page')


class TargetSeoFallbackTests(unittest.TestCase):
    URL = 'https://www.target.com/p/-/A-94643937'
    CANONICAL = 'https://www.target.com/p/cocolab-cocofloss/-/A-94643937'

    def page(self, price='9.99', *, title='Cocolab Cocofloss', challenge=False):
        payload = {
            '@context': 'https://schema.org', '@type': 'Product', 'name': title, 'sku': '94643937',
            'offers': {'@type': 'Offer', 'price': price, 'priceCurrency': 'USD',
                       'availability': 'https://schema.org/InStock', 'url': self.CANONICAL},
        }
        head = ('' if challenge else
                '<link rel="canonical" href="' + self.CANONICAL + '">'
                '<script type="application/ld+json">' + json.dumps(payload) + '</script>')
        return (f'<html><head><title>{title}</title>{head}</head>'
                f'<body>{"x" * 21_000}</body></html>')

    def test_crawler_rendered_target_page_supplies_jsonld_price(self):
        with patch.object(wr, '_open_public_url',
                          return_value=(self.URL, self.page().encode(), 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            result = wr._fetch_target_seo_page(self.URL)
        self.assertEqual(result['price_value'], '9.99')
        self.assertEqual(result['price_status'], 'verified')
        self.assertEqual(result['title'], 'Cocolab Cocofloss')
        self.assertIn('SKU:94643937', result['identifiers'])

    def test_target_seo_page_rejects_challenge_and_missing_price(self):
        challenge = self.page(challenge=True).replace('<body>', '<body>Access to this page has been denied')
        with patch.object(wr, '_open_public_url',
                          return_value=(self.URL, challenge.encode(), 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            with self.assertRaises(ValueError):
                wr._fetch_target_seo_page(self.URL)
        unpriced = self.page(price='')
        with patch.object(wr, '_open_public_url',
                          return_value=(self.URL, unpriced.encode(), 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            with self.assertRaises(ValueError):
                wr._fetch_target_seo_page(self.URL)

    def test_target_dispatch_falls_back_to_seo_page_after_px_block(self):
        priced = {'url': self.URL, 'title': 'Cocolab Cocofloss', 'price': '$9.99',
                  'price_value': '9.99', 'price_status': 'verified', 'verification_state': 'merchant'}
        with patch.object(wr, '_fetch_target_page', side_effect=urllib.error.HTTPError(
                self.URL, 435, 'Unknown Error', {}, None)), \
                patch.object(wr, '_fetch_target_seo_page', return_value=priced), \
                patch.object(wr, '_fetch_generic_page', side_effect=AssertionError('generic should not run')):
            result = wr._fetch_product_page_uncached(self.URL, 'www.target.com', '60646')
        self.assertEqual(result['price_value'], '9.99')


class EtsyListingApiTests(unittest.TestCase):
    URL = 'https://www.etsy.com/listing/1045125380/crackling-wooden-candle-wicks-10-pcs'
    VARIANT_URL = ('https://www.etsy.com/listing/4447478613/hand-carved-mountain-incense-box-with'
                   '?variation0=6242127337')

    @staticmethod
    def listing(**overrides):
        payload = {
            'listing_id': 1045125380, 'title': 'Crackling Wooden Candle Wicks (10 pcs) + Metal Stand',
            'state': 'active', 'is_active': True, 'is_available': True, 'is_sold_out': False,
            'currency_code': 'USD', 'price': '0.20', 'price_usd': 20, 'display_price_usd': 20,
            'shop_name': 'WoodenCandleWick',
            'money_price': {'amount': 20, 'divisor': 100, 'currency_code': 'USD'},
        }
        payload.update(overrides)
        return payload

    def test_listing_api_supplies_title_and_current_usd_price(self):
        body = json.dumps(self.listing()).encode()
        with patch.object(wr, '_open_public_url', return_value=(self.URL, body, 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            result = wr._fetch_etsy_page(self.URL)
        self.assertEqual(result['title'], 'Crackling Wooden Candle Wicks (10 pcs) + Metal Stand')
        self.assertEqual(result['price_value'], '0.20')
        self.assertEqual(result['price_status'], 'verified')
        self.assertEqual(result['source'], 'Etsy listing API')
        self.assertEqual(result['brand'], 'WoodenCandleWick')
        self.assertEqual(result['identifiers'], 'SKU:1045125380')

    def test_promotional_display_price_is_applied_to_requested_variation(self):
        listing = self.listing(listing_id=4447478613, title='Japandi Mountain Incense Box',
                               price='138.00', price_usd=13800, display_price_usd=11040,
                               money_price={'amount': 13800, 'divisor': 100, 'currency_code': 'USD'})
        variations = [{'name': 'Style / Wood Type', 'values': [
            {'listing_variation_id': 6242127337, 'value': 'Black Walnut',
             'price': {'amount': 13800, 'divisor': 100, 'currency_code': 'USD'}},
        ]}]

        def fake_open(url, **kwargs):
            payload = variations if '/variations' in url else listing
            return url, json.dumps(payload).encode(), 'utf-8'

        with patch.object(wr, '_open_public_url', side_effect=fake_open), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            result = wr._fetch_etsy_page(self.VARIANT_URL)
        self.assertEqual(result['price_value'], '110.40')
        self.assertEqual(result['price_status'], 'verified')

    def test_variation_api_failure_falls_back_to_listing_price_and_bad_json_rejected(self):
        listing = self.listing(listing_id=4447478613, title='Japandi Mountain Incense Box',
                               price='138.00', price_usd=13800, display_price_usd=11040,
                               money_price={'amount': 13800, 'divisor': 100, 'currency_code': 'USD'})

        def fake_open(url, **kwargs):
            if '/variations' in url:
                return url, b'malformed', 'utf-8'
            return url, json.dumps(listing).encode(), 'utf-8'

        with patch.object(wr, '_open_public_url', side_effect=fake_open), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            result = wr._fetch_etsy_page(self.VARIANT_URL)
        self.assertEqual(result['price_value'], '110.40')
        with patch.object(wr, '_open_public_url', return_value=(self.URL, b'not json', 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            with self.assertRaises(ValueError):
                wr._fetch_etsy_page(self.URL)

    def test_unavailable_listing_is_labeled_and_mismatched_listing_rejected(self):
        sold_out = self.listing(is_sold_out=True, is_available=False)
        with patch.object(wr, '_open_public_url',
                          return_value=(self.URL, json.dumps(sold_out).encode(), 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            result = wr._fetch_etsy_page(self.URL)
        self.assertEqual(result['availability'], 'Out of stock (Etsy listing data)')
        wrong = self.listing(listing_id=999)
        with patch.object(wr, '_open_public_url',
                          return_value=(self.URL, json.dumps(wrong).encode(), 'utf-8')), \
                patch.object(wr.option_research, 'bounded_sleep', return_value=None):
            with self.assertRaises(ValueError):
                wr._fetch_etsy_page(self.URL)

    def test_etsy_dispatch_uses_listing_api_without_html_fetch(self):
        priced = {'url': self.URL, 'title': 'Crackling Wooden Candle Wicks', 'price': '$0.20',
                  'price_value': '0.20', 'price_status': 'verified', 'verification_state': 'merchant'}
        with patch.object(wr, '_fetch_etsy_page', return_value=priced), \
                patch.object(wr, '_fetch_generic_page', side_effect=AssertionError('HTML route should not run')):
            result = wr._fetch_product_page_uncached(self.URL, 'www.etsy.com', '')
        self.assertEqual(result['price_value'], '0.20')


class VariantVisiblePriceTests(unittest.TestCase):
    URL = 'https://www.pelican.com/us/en/product/cases/air/1535?sku=015350-0002-RBL'

    @staticmethod
    def document(sections, jsonld_price='269.95'):
        payload = {'@context': 'https://schema.org', '@type': 'Product', 'name': '1535 Air Carry-On Case',
                   'url': 'https://www.pelican.com/us/en/product/cases/air/1535',
                   'offers': {'@type': 'Offer', 'price': jsonld_price, 'priceCurrency': 'USD',
                              'availability': 'https://schema.org/InStock'}}
        return ('<html><head><title>1535 Air Carry-On Case</title>'
                '<script type="application/ld+json">' + json.dumps(payload) + '</script></head>'
                '<body>' + sections + '</body></html>')

    def test_selected_sku_section_price_overrides_generic_jsonld(self):
        sections = ('<section id="cart-api-product-add-to-cart" aria-label="015350-0002-RBL" '
                    'data-sku="015350-0002-RBL" data-colorname="Reef Blue">'
                    '<span class="compare-at-price">$399.99</span>'
                    '<span class="product-price h4 mb-0"> $314.95</span>'
                    '<span class="shop-pay-installments">4 interest-free installments of $78.74</span>'
                    '</section>')
        with patch.object(wr, '_open_document', return_value=(self.URL, self.document(sections))):
            page = wr._fetch_generic_page(self.URL)
        self.assertEqual(page['price_value'], '314.95')
        self.assertEqual(page['price_status'], 'verified')
        self.assertEqual(page['source'], 'Merchant variant product price')

    def test_other_variant_section_price_is_never_borrowed(self):
        sections = ('<section data-sku="015350-0002-110"><span class="product-price">$999.99</span></section>'
                    '<section data-sku="015350-0002-RBL"><span class="product-price">$314.95</span></section>')
        with patch.object(wr, '_open_document', return_value=(self.URL, self.document(sections))):
            page = wr._fetch_generic_page(self.URL)
        self.assertEqual(page['price_value'], '314.95')
        extracted = wr._extract_variant_price(self.document('<section data-sku="OTHER">'
                                                             '<span class="product-price">$999.99</span></section>'),
                                               self.URL)
        self.assertEqual(extracted, {})

    def test_strikethrough_only_and_unrequested_variant_are_ignored(self):
        strikethrough = ('<section data-sku="015350-0002-RBL">'
                         '<span class="old-price">$314.95</span></section>')
        document = self.document(strikethrough)
        self.assertEqual(wr._extract_variant_price(document, self.URL), {})
        base_url = self.URL.split('?')[0]
        self.assertEqual(wr._extract_variant_price(document, base_url), {})

    def test_conflicting_prices_for_same_sku_are_not_guessed(self):
        sections = ('<section data-sku="015350-0002-RBL"><span class="product-price">$314.95</span></section>'
                    '<section data-sku="015350-0002-RBL"><span class="product-price">$299.00</span></section>')
        self.assertEqual(wr._extract_variant_price(self.document(sections), self.URL), {})
        with patch.object(wr, '_open_document', return_value=(self.URL, self.document(sections))):
            page = wr._fetch_generic_page(self.URL)
        self.assertEqual(page['price_value'], '')
        self.assertNotEqual(page['price_status'], 'verified')

    def test_variant_selector_without_matching_marker_keeps_structured_rejection(self):
        document = self.document('', jsonld_price='')
        with patch.object(wr, '_open_document', return_value=(self.URL, document)):
            page = wr._fetch_generic_page(self.URL)
        self.assertNotEqual(page['price_status'], 'verified')
        self.assertEqual(page['price_value'], '')


class EbayPriceFallbackTests(unittest.TestCase):
    URL = 'https://www.ebay.com/itm/267823592825'
    TITLE = 'RØDE Stereo VideoMic X SVMX Stereo Camera Microphone Tested + Windscreens'

    def ebay_document(self, body='', jsonld=None, title=None):
        head = '<title>' + (title or (self.TITLE + ' | eBay')) + '</title>'
        if jsonld is not None:
            head += '<script type="application/ld+json">' + json.dumps(jsonld) + '</script>'
        return '<html><head>' + head + '</head><body>' + body + '<!--' + ('x' * 20000) + '--></body></html>'

    def jsonld_offer(self, price='580.0', condition='UsedCondition', availability='InStock', offers=None):
        return {
            '@context': 'https://schema.org', '@type': 'Product', 'name': self.TITLE,
            'offers': offers if offers is not None else {
                '@type': 'Offer', 'url': self.URL, 'price': price, 'priceCurrency': 'USD',
                'itemCondition': 'https://schema.org/' + condition,
                'availability': 'https://schema.org/' + availability,
            },
        }

    def test_item_id_and_proxy_language_helpers(self):
        self.assertEqual(wr._ebay_item_id(self.URL), '267823592825')
        self.assertEqual(wr._ebay_item_id('https://www.ebay.com/itm/rode-mic/267823592825?hash=x'), '267823592825')
        self.assertEqual(wr._ebay_item_id('https://www.amazon.com/dp/B0G7KM4HGF'), '')
        self.assertIn('_x_tr_tl=de', wr._translate_proxy_url(self.URL, 'de'))
        self.assertIn('_x_tr_tl=es', wr._translate_proxy_url(self.URL))

    def test_jsonld_offer_supplies_price_title_and_condition(self):
        page = wr._parse_ebay_document(self.URL, self.ebay_document(jsonld=self.jsonld_offer()), source='eBay test')
        self.assertEqual(page['price_value'], '580.00')
        self.assertEqual(page['currency'], 'USD')
        self.assertEqual(page['price_status'], 'verified')
        self.assertEqual(page['condition'], 'Used')
        self.assertIn('VideoMic X', page['title'])
        self.assertEqual(page['verification_state'], 'merchant')

    def test_buybox_dom_used_when_jsonld_price_is_missing_and_other_prices_ignored(self):
        body = (
            '<div class="shipping">$52.07 shipping</div>'
            '<div class="x-bin-price__content"><div class="x-price-primary" data-testid="x-price-primary">'
            '<span data-testid="ux-textual-display" class="x-price-primary__price">'
            '<span class="ux-textspans">US $580.00</span></span>'
            '<span class="x-price-primary__orBestOffer"><span class="ux-textspans">or Best Offer</span></span>'
            '</div></div>'
            '<div class="related-items">$20.00 $624.89</div>'
        )
        page = wr._parse_ebay_document(self.URL, self.ebay_document(body=body), source='eBay test')
        self.assertEqual(page['price_value'], '580.00')
        self.assertEqual(page['price_status'], 'verified')
        self.assertIn("buy-box price", page['price_reason'])

    def test_embedded_buybox_model_used_when_dom_price_is_absent(self):
        state = {
            'BUY_BOX': {
                '_type': 'BuyBoxModule',
                'binModel': {
                    'price': {
                        '_type': 'TextualDisplayValue',
                        'value': {'value': 580, 'currency': 'USD'},
                        'textSpans': [{'_type': 'TextSpan', 'text': 'US $580.00'}],
                    }
                },
            }
        }
        body = '<script>window.__state = ' + json.dumps(state) + ';</script><div>$20.00</div>'
        page = wr._parse_ebay_document(self.URL, self.ebay_document(body=body), source='eBay test')
        self.assertEqual(page['price_value'], '580.00')
        self.assertEqual(page['price_status'], 'verified')

    def test_rejected_structured_offer_is_not_rescued_by_buybox(self):
        jsonld = self.jsonld_offer(offers={
            '@type': 'AggregateOffer', 'lowPrice': '2', 'highPrice': '99', 'priceCurrency': 'USD'
        })
        body = '<div class="x-price-primary"><span class="ux-textspans">US $99.00</span></div>'
        page = wr._parse_ebay_document(self.URL, self.ebay_document(body=body, jsonld=jsonld), source='eBay test')
        self.assertEqual(page['price_status'], 'rejected')
        self.assertEqual(page['price_value'], '')

    def test_bot_wall_and_error_page_are_rejected(self):
        for title in ('Pardon Our Interruption...', 'Error Page | eBay'):
            with self.subTest(title=title), self.assertRaises(ValueError):
                wr._parse_ebay_document(self.URL, self.ebay_document(title=title), source='eBay test')

    def test_item_mismatch_is_detected(self):
        self.assertTrue(wr._ebay_item_matches_document('267823592825', self.URL, ''))
        self.assertTrue(wr._ebay_item_matches_document(
            '267823592825', 'https://www-ebay-com.translate.goog/itm/267823592825?x=1', ''))
        self.assertFalse(wr._ebay_item_matches_document(
            '267823592825', 'https://www.ebay.com/itm/999999999999', '<link rel="canonical" href="https://www.ebay.com/itm/999999999999">'))

    def test_search_page_fallback_reads_only_exact_item_card(self):
        search_doc = (
            '<html><head><title>267823592825 for sale | eBay</title></head><body>'
            '<div class="s-card"><a href="https://www-ebay-com.translate.goog/itm/999999999999">img</a>'
            '<span class="s-card__title">Unrelated Item</span><span class="s-card__price">$20.00</span></div>'
            '<div class="s-card"><a href="https://www-ebay-com.translate.goog/itm/267823592825?_skw=x">img</a>'
            '<span class="su-styled-text primary default s-card__title">' + self.TITLE + '</span>'
            '<span class="su-styled-text secondary default">Pre-Owned</span>'
            '<span class="su-styled-text primary bold large-1 s-card__price">$580.00</span></div>'
            '</body></html>'
        )
        page = wr._parse_ebay_search_document(self.URL, search_doc, '267823592825')
        self.assertEqual(page['price_value'], '580.00')
        self.assertIn('VideoMic X', page['title'])
        self.assertEqual(page['condition'], 'Used')
        self.assertIn('search results', page['source'])
        with self.assertRaises(ValueError):
            wr._parse_ebay_search_document(self.URL, search_doc.replace('267823592825', '111111111111'), '267823592825')

    def test_fetch_rotates_proxy_languages_until_price_is_found(self):
        jsonld = self.jsonld_offer()
        good_doc = self.ebay_document(body='<div class="x-price-primary">US $580.00</div>', jsonld=jsonld)
        calls = []

        def fake_open(url, **kwargs):
            calls.append(url)
            if 'translate.goog' not in url:
                raise urllib.error.HTTPError(url, 403, 'Forbidden', None, None)
            if '_x_tr_tl=es' in url:
                raise urllib.error.HTTPError(url, 503, 'Service Unavailable', None, None)
            return url, good_doc.encode('utf-8'), 'utf-8'

        with patch.object(wr, '_open_public_url', side_effect=fake_open), \
                patch.object(wr, '_throttle', return_value=None), \
                patch.object(wr, '_browser_enabled', return_value=False):
            result = wr._fetch_ebay_page(self.URL)
        self.assertEqual(result['price_value'], '580.00')
        self.assertEqual(result['price_status'], 'verified')
        self.assertTrue(any('_x_tr_tl=es' in url for url in calls))
        self.assertTrue(any('_x_tr_tl=fr' in url for url in calls))

    def test_fetch_falls_back_to_exact_item_search_page(self):
        search_doc = (
            '<html><head><title>267823592825 for sale | eBay</title></head><body>'
            '<div class="s-card"><a href="https://www-ebay-com.translate.goog/itm/267823592825">img</a>'
            '<span class="s-card__title">' + self.TITLE + '</span>'
            '<span class="s-card__price">$580.00</span></div>'
            '<!--' + ('x' * 20000) + '--></body></html>'
        )

        def fake_open(url, **kwargs):
            if '/sch/i.html' in url:
                return url, search_doc.encode('utf-8'), 'utf-8'
            if 'translate.goog' in url:
                return url, self.ebay_document(title='Pardon Our Interruption...').encode('utf-8'), 'utf-8'
            raise urllib.error.HTTPError(url, 403, 'Forbidden', None, None)

        with patch.object(wr, '_open_public_url', side_effect=fake_open), \
                patch.object(wr, '_throttle', return_value=None), \
                patch.object(wr, '_browser_enabled', return_value=False):
            result = wr._fetch_ebay_page(self.URL)
        self.assertEqual(result['price_value'], '580.00')
        self.assertIn('search results', result['source'])

    def test_negative_cache_is_short_lived_but_verified_cache_is_reused(self):
        key = (self.URL, '')
        verified = {
            'url': self.URL, 'title': self.TITLE, 'price': '$580.00', 'price_value': '580.00',
            'price_status': 'verified', 'verification_state': 'merchant', 'currency': 'USD',
        }
        failed = {'url': self.URL, 'title': '', 'price': '', 'price_value': '',
                  'price_status': 'unverified', 'verification_state': 'unknown', 'error': 'proxy blocked'}
        self.assertEqual(wr._page_cache_seconds(verified), wr.PAGE_CACHE_SECONDS)
        self.assertEqual(wr._page_cache_seconds(failed), wr.FAILED_PAGE_CACHE_SECONDS)
        try:
            with patch.object(wr, '_require_public_product_url', return_value=None), \
                    patch.object(wr, '_PAGE_CACHE', {}), \
                    patch.object(wr, '_fetch_product_page_uncached', return_value=dict(verified)) as fetch:
                wr._PAGE_CACHE[key] = (__import__('time').monotonic() - 10, dict(failed))
                result = wr.fetch_product_page(self.URL)
                self.assertEqual(result['price_value'], '580.00')
                fetch.assert_called_once()
                wr._PAGE_CACHE[key] = (__import__('time').monotonic() - 10, dict(verified))
                result = wr.fetch_product_page(self.URL)
                self.assertEqual(result['price_value'], '580.00')
                fetch.assert_called_once()
        finally:
            wr._PAGE_CACHE.clear()


if __name__ == '__main__':
    unittest.main()
