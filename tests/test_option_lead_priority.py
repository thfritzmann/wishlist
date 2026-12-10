"""Discovery priority controls fetch order, never merchant or identity proof."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app

ORIGINAL = 'https://original.example/products/camera'
EXACT = 'https://merchant.example/products/exact'
ALTERNATIVE = 'https://other.example/products/camera'
TITLE = 'Acme Mirrorless Camera Model Z9'


def original():
    return {'url': ORIGINAL, 'title': TITLE, 'page_title': TITLE, 'brand': 'Acme',
            'price_value': 100, 'currency': 'USD', 'price_status': 'verified',
            'verification_state': 'merchant', 'availability': 'In stock',
            'identifiers': {'gtin13': '1234567890123'}, 'variants': {}, 'quantity': 1}


class LeadPriorityTests(unittest.TestCase):
    def find(self):
        return app._find_cheaper_options(ORIGINAL, TITLE, 100, False, 3, '60646', 0,
                                         original_evidence=original())

    def test_late_exact_title_is_checked_while_alternative_keeps_its_turn(self):
        early = [{'url': f'https://merchant.example/products/accessory-{i}',
                  'title': 'Camera accessory carry pouch'} for i in range(5)]
        same = early + [{'url': EXACT, 'title': TITLE + ' - Merchant US'}]
        alternatives = [{'url': ALTERNATIVE, 'title': 'Other Mirrorless Camera'},
                        *[{'url': f'https://other.example/products/accessory-{i}',
                           'title': 'Camera accessory'} for i in range(4)]]
        pages = []
        def fetch(url, zipcode):
            pages.append(url)
            if url == EXACT:
                return {**original(), 'url': url, 'price_value': 90}
            if url == ALTERNATIVE:
                return {**original(), 'url': url, 'title': 'Other Mirrorless Camera',
                        'page_title': 'Other Mirrorless Camera', 'brand': 'Other',
                        'identifiers': {'gtin13': '9876543210123'}, 'price_value': 80}
            return {'url': url, 'verification_state': 'unknown', 'error': 'offline fixture'}
        with patch.object(app, 'marketplace_queries', return_value=[]), \
             patch.object(app, 'duckduckgo_search', side_effect=[same, [], alternatives]) as search, \
             patch.object(app, 'fetch_product_page', side_effect=fetch):
            result = self.find()
        self.assertEqual(pages[:2], [EXACT, ALTERNATIVE])
        self.assertEqual(search.call_count, 3)
        self.assertEqual(len(pages), 6)
        self.assertEqual(result['same_product_options'][0]['url'], EXACT)
        self.assertEqual(result['alternative_options'][0]['url'], ALTERNATIVE)
        self.assertEqual(result['research']['seconds_limit'], 60)

    def test_exact_search_title_and_snippet_price_cannot_verify_a_lead(self):
        lead = {'url': EXACT, 'title': TITLE, 'snippet': TITLE + ' in stock USD $1.00',
                'price_value': 1, 'currency': 'USD', 'identifiers': {'gtin13': '1234567890123'}}
        unverified = {**original(), 'url': EXACT, 'verification_state': 'lead', 'price_value': 1}
        with patch.object(app, 'marketplace_queries', return_value=[]), \
             patch.object(app, 'duckduckgo_search', return_value=[lead]), \
             patch.object(app, 'fetch_product_page', return_value=unverified) as fetch:
            result = self.find()
        fetch.assert_called_once()
        self.assertEqual(result['same_product_options'], [])
        self.assertEqual(result['alternative_options'], [])
        self.assertEqual(result['research']['verification_failures'], 1)

    def test_equal_scores_keep_first_seen_order_and_duplicate_urls_fetch_once(self):
        leads = [{'url': f'https://merchant.example/products/camera-{i}', 'title': TITLE}
                 for i in range(3)]
        pages = []
        def fetch(url, zipcode):
            pages.append(url)
            return {'url': url, 'verification_state': 'unknown', 'error': 'offline fixture'}
        with patch.object(app, 'marketplace_queries', return_value=[]), \
             patch.object(app, 'duckduckgo_search', side_effect=[leads, list(reversed(leads)), leads]), \
             patch.object(app, 'fetch_product_page', side_effect=fetch):
            result = self.find()
        self.assertEqual(pages, [lead['url'] for lead in leads])
        self.assertEqual(result['checked_listings'], 3)

    def test_repeated_hosts_do_not_crowd_out_new_merchant_after_category_seeds(self):
        same = [{'url': f'https://blocked-a.example/products/camera-{i}', 'title': TITLE,
                 'price_value': 1} for i in range(5)]
        alternate = [{'url': f'https://blocked-b.example/products/camera-{i}', 'title': TITLE,
                      'price_value': 1} for i in range(5)]
        pages = []
        def fetch(url, zipcode):
            pages.append(url)
            if url == EXACT:
                return {**original(), 'url': url, 'price_value': 90}
            return {'url': url, 'verification_state': 'unknown', 'error': 'offline blocked fixture'}
        with patch.object(app, 'marketplace_queries', side_effect=AssertionError('No routed query slot')), \
             patch.object(app, 'duckduckgo_search', side_effect=[same, [{'url': EXACT, 'title': TITLE}], alternate]) as search, \
             patch.object(app, 'fetch_product_page', side_effect=fetch):
            result = self.find()
        self.assertEqual(pages[:3], [same[0]['url'], alternate[0]['url'], EXACT])
        self.assertEqual(search.call_count, 3)
        self.assertEqual(len(pages), 6)
        self.assertEqual(result['research']['candidate_count'], 11, 'Ordering must retain every discovered URL')
        self.assertEqual(result['same_product_options'][0]['url'], EXACT)
        self.assertEqual(result['same_product_options'][0]['price_value'], 90, 'Only fetched merchant price is usable')
        self.assertEqual(result['alternative_options'], [], 'Blocked pages and SERP prices never become offers')


if __name__ == '__main__':
    unittest.main()
