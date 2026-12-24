"""Separate exact listings from ten genuinely different product choices."""
import unittest
from unittest.mock import patch
import wishlist_app as app

SOURCE = 'https://merchant.example/products/floss-source123'
OTHER = 'https://second.example/products/floss-seller456'


def product(url, price=10, **values):
    return dict(url=url, title='Acme Dental Floss', brand='Acme', currency='USD',
        availability='In stock', verification_state='merchant', price_status='verified',
        price_value=price, quantity=2, identifiers={'gtin12': '194644227531'}, **values)


class ExactElsewhereTests(unittest.TestCase):
    def test_non_cheaper_same_product_retained_and_variant_not_claimed_exact(self):
        row = product(SOURCE)
        different = product(OTHER + '?variant=red', variants={'color': 'red'})
        with patch.object(app, 'duckduckgo_search', return_value=[dict(url=OTHER), dict(url=different['url'])]) as search, \
             patch.object(app, 'fetch_product_page', side_effect=lambda url, *args: different if url == different['url'] else product(OTHER, 12)):
            result = app.find_exact_product_elsewhere(row, row['title'], '60646', 10)
        self.assertEqual(search.call_count, 2)
        self.assertEqual([offer['url'] for offer in result['same_product_options']], [OTHER])
        offer = result['same_product_options'][0]
        self.assertFalse(offer['cheaper'])
        self.assertEqual(offer['quantity'], 2)
        self.assertEqual(offer['price_value'], 12)

    def test_original_redirect_alias_cannot_be_a_second_source(self):
        row = product(SOURCE)
        redirected = product(OTHER, final_url=SOURCE)
        with patch.object(app, 'duckduckgo_search', return_value=[dict(url=OTHER)]), \
             patch.object(app, 'fetch_product_page', return_value=redirected):
            result = app.find_exact_product_elsewhere(row, row['title'], '60646', 10)
        self.assertEqual(result['same_product_options'], [])

    def test_final_output_has_one_exact_offer_and_ten_distinct_alternatives(self):
        original = product(SOURCE)
        exact = product(OTHER, 12)
        alternatives = [{**product(f'https://alternatives.example/products/camera-{i}', i),
                         'title': f'Other Camera Red Model {i}', 'brand': f'Other {i}',
                         'identifiers': {}} for i in range(1, 13)]
        pages = {row['url']: row for row in [exact, *alternatives]}
        leads = [dict(url=row['url'], title=row['title']) for row in pages.values()]
        source = f'- [Acme Camera Red x2]({SOURCE})\n'
        with patch.object(app, 'duckduckgo_search', return_value=leads), \
             patch.object(app, 'fetch_product_page', side_effect=lambda url, *args: pages[url]) as fetch:
            output = app.finalize_research_output(source, source, [original], 0, '60646')
        alternates = [line for line in output.splitlines() if line.startswith('    - (&) ')]
        self.assertEqual(len(alternates), 10)
        self.assertEqual([line.split('- (&) ', 1)[1].split(' ->', 1)[0] for line in alternates],
                         [str(index) for index in range(1, 11)])
        same = next(line for line in alternates if OTHER in line)
        self.assertIn('$12.00 each -> $29.99 delivered', same)
        self.assertNotIn('estimated $5.99 shipping', same)
        self.assertFalse(any(SOURCE in line for line in alternates))
        self.assertEqual(len({line.split('](')[1].split(')')[0] for line in alternates}), 10)
        self.assertNotIn('Same product elsewhere:', output)
        self.assertNotIn('Similar product', output)
        urls = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(len(urls), len(set(urls)), 'Exact search reuses checked pages')

    def test_missing_identity_keeps_explicit_reason_without_fabricating(self):
        row = dict(url=SOURCE, name='Dental floss', verification_state='unknown')
        with patch.object(app, 'duckduckgo_search', side_effect=AssertionError('No precise source identity')):
            result = app.find_exact_product_elsewhere(row, 'Dental floss', '60646', 10)
        self.assertEqual(result['same_product_options'], [])
        self.assertIn('identifiers are unavailable', result['research']['stop_reason'])
        self.assertEqual(result['checked_listings'], 0)
