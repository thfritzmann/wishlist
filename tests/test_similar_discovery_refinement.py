"""Offline regression for product-directed personal-care discovery and priority."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app

SOURCE = 'https://www.target.com/p/-/A-94643937'


def page(url, price=10.59, **extra):
    return {'url': url, 'title': 'Brand Dental Floss', 'price_value': price, 'currency': 'USD',
            'verification_state': 'merchant', 'price_status': 'verified', 'availability': 'In stock',
            'identifiers': {}, 'variants': {}, **extra}


class SimilarDiscoveryRefinementTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(app, 'bing_shopping_search', return_value=[])
        guard.start()
        self.addCleanup(guard.stop)

    def test_floss_plan_targets_distinct_product_queries_without_ungrounded_iherb(self):
        self.assertEqual(app._similar_search_queries('floss', 'dental floss'), [
            'dental floss site:target.com/p/', 'dental floss picks site:target.com/p/',
            'dental floss site:walmart.com/ip/', 'dental floss site:amazon.com/dp/'])
        shampoo = app._similar_search_queries('Brand Shampoo', 'shampoo')
        self.assertEqual(len(set(shampoo)), 4)
        self.assertTrue(all('shampoo' in query for query in shampoo))
        self.assertTrue(all('site:' in query and 'iherb' not in query for query in shampoo))
        self.assertFalse(app._option_discovery_product_url('https://www.iherb.com/pr/floss/123'))
        self.assertEqual(app._similar_search_queries('Known Camera Z9', 'camera'), [
            'Known Camera Z9', 'camera buy price USA USD', 'camera cheapest in stock', 'camera buy online'])

    def test_verified_source_host_gets_priority_with_other_host_seeds_and_no_dropped_urls(self):
        unknown = ['https://www.walmart.com/ip/floss-1', 'https://www.amazon.com/dp/FAKEFLOSS1',
                   'https://www.walmart.com/ip/floss-2']
        readable = [f'https://www.target.com/p/floss/-/A-{10000000 + index}' for index in range(15)]
        leads = {url: 'Dental Floss' for url in unknown + readable + [SOURCE]}
        ordered = app._similar_candidate_order(leads, 'dental floss', SOURCE, page(SOURCE))
        self.assertEqual(ordered[0], SOURCE)
        self.assertTrue(all(app._vendor_of(url) == 'target.com' for url in ordered[:10]))
        self.assertEqual(ordered[10:12], unknown[:2])
        self.assertEqual(len(ordered), len(leads))
        self.assertEqual(set(ordered), set(leads))
        self.assertEqual(len(ordered), len(set(ordered)))

    def test_unverified_foreign_out_of_stock_source_cannot_claim_readable_host_priority(self):
        first = 'https://www.walmart.com/ip/floss-1'
        target = 'https://www.target.com/p/floss/-/A-11111111'
        leads = {first: 'Dental Floss', target: 'Dental Floss', SOURCE: 'Dental Floss'}
        for change in ({'verification_state': 'lead'}, {'currency': 'EUR'},
                       {'availability': 'Out of stock'}, {'price_status': 'ambiguous'}):
            with self.subTest(change=change):
                ordered = app._similar_candidate_order(leads, 'dental floss', SOURCE, page(SOURCE, **change))
                self.assertEqual(ordered[:2], [first, target])

    def test_distinct_target_queries_can_fill_ten_without_duplicates_or_extra_budget(self):
        target_pages = [page(f'https://www.target.com/p/floss/-/A-{20000000 + index}', index + 1,
                             title=('Brand Dental Floss Picks' if index >= 6 else 'Brand Dental Floss'))
                        for index in range(12)]
        walmart = page('https://www.walmart.com/ip/floss-1', 0.01, verification_state='lead')
        amazon = page('https://www.amazon.com/dp/FAKEFLOSS1', 0.01, availability='Unknown')
        by_url = {row['url']: row for row in target_pages + [walmart, amazon]}
        groups = [target_pages[:6], target_pages[6:] + target_pages[:2], [walmart], [amazon]]
        leads = [[{'url': row['url'], 'title': row['title'], 'price_value': 0.01} for row in group] for group in groups]
        fetched = []
        def fetch(url, zipcode):
            fetched.append(url)
            return by_url[url]
        with patch.object(app, 'duckduckgo_search', side_effect=leads) as search, \
             patch.object(app, 'fetch_product_page', side_effect=fetch):
            result = app.find_similar_products(SOURCE, 'floss', original_evidence=page(SOURCE), zipcode='60646', tax_rate=10.5)
        self.assertEqual(search.call_count, 4)
        self.assertEqual([call.args[0] for call in search.call_args_list], app._similar_search_queries('floss', 'dental floss'))
        self.assertEqual(len(result['offers']), 10)
        self.assertEqual(result['research']['shortfall'], 0)
        self.assertEqual(result['research']['seconds_limit'], 180)
        self.assertEqual(result['research']['candidate_page_limit'], 30)
        self.assertEqual(len(fetched), len(set(fetched)), 'Duplicate discoveries never fetch the same URL twice')
        self.assertIn(walmart['url'], fetched)
        self.assertIn(amazon['url'], fetched)
        totals = [offer['delivered_estimate']['delivered_total'] for offer in result['offers']]
        self.assertEqual(totals, sorted(totals))
        self.assertFalse(any(offer['url'] in {walmart['url'], amazon['url']} for offer in result['offers']))

    def test_trusted_retailer_priority_does_not_verify_its_other_pages(self):
        bad = page('https://www.target.com/p/floss/-/A-33333333', 0.01, price_status='unverified')
        good = page('https://www.walmart.com/ip/floss-2', 3)
        leads = [{'url': row['url'], 'title': row['title']} for row in (bad, good)]
        with patch.object(app, 'duckduckgo_search', return_value=leads) as search, \
             patch.object(app, 'fetch_product_page', side_effect=lambda url, zipcode: bad if url == bad['url'] else good):
            result = app.find_similar_products(SOURCE, 'floss', original_evidence=page(SOURCE))
        self.assertEqual(search.call_count, 4)
        urls = [offer['url'] for offer in result['offers']]
        self.assertNotIn(bad['url'], urls)
        self.assertIn(good['url'], urls)
        self.assertNotIn(SOURCE, urls)
        self.assertEqual(result['research']['shortfall'], 9)


if __name__ == '__main__':
    unittest.main()
