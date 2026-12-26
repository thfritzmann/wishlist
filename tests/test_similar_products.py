"""Deterministic similar choices: offline merchant fixtures, never live retailers."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_runtime
import option_research
import wishlist_app as app

SOURCE = 'https://www.target.com/p/-/A-94643937'
TEXT = '## Bathroom\n- [Dentalfloss](' + SOURCE + ')\n  - NOTE: preserve  these words\n'


def missing(url=SOURCE):
    return {'url': url, 'name': 'Dentalfloss', 'quantity': 1, 'verification_state': 'unknown', 'error': 'old reference unavailable'}


def floss(index, price=None, **extra):
    return {'url': f'https://merchant.example/products/floss-{index}', 'title': f'Brand {index} Dental Floss',
            'price_value': float(index + 1 if price is None else price), 'currency': 'USD',
            'verification_state': 'merchant', 'price_status': 'verified', 'availability': 'In stock',
            'identifiers': {}, 'variants': {}, **extra}


class SimilarProductsTests(unittest.TestCase):
    def setUp(self):
        app._RESEARCH_OUTPUT_CONTEXT.clear()
        for name in ('duckduckgo_search', 'fetch_product_page'):
            guard = patch.object(app, name, side_effect=AssertionError('unmocked external call forbidden'))
            guard.start()
            self.addCleanup(guard.stop)
        guard = patch.object(app, 'bing_shopping_search', return_value=[])
        guard.start()
        self.addCleanup(guard.stop)

    def sources(self, pages):
        by_url = {page['url']: page for page in pages}
        leads = [{'url': page['url'], 'title': page['title'], 'price_value': 0.01} for page in reversed(pages)]
        return patch.object(app, 'duckduckgo_search', return_value=leads), patch.object(app, 'fetch_product_page', side_effect=lambda url, zipcode: by_url[url])

    def find(self, **kwargs):
        return app.find_similar_products(SOURCE, 'Dentalfloss', zipcode='60646', tax_rate=10,
                                         original_evidence=missing(), **kwargs)

    def test_ten_ranked_by_full_delivered_total_and_deduplicated(self):
        pages = [floss(index) for index in range(13)]
        search, fetch = self.sources(pages)
        with search as queries, fetch as reads:
            result = self.find()
        offers = result['offers']
        self.assertEqual(len(offers), 10)
        totals = [offer['delivered_estimate']['delivered_total'] for offer in offers]
        self.assertEqual(totals, sorted(totals))
        self.assertEqual([offer['price_value'] for offer in offers], list(range(1, 11)))
        self.assertEqual(len({offer['url'] for offer in offers}), 10)
        self.assertEqual(queries.call_count, 4)
        self.assertEqual(reads.call_count, 13)
        self.assertEqual(result['research']['shortfall'], 0)
        self.assertEqual(result['research']['candidate_page_limit'], 30)
        self.assertEqual(result['research']['seconds_limit'], 180)
        self.assertTrue(any('dental floss' in call.args[0].lower() for call in queries.call_args_list))

    def test_shipping_estimate_changes_item_price_order(self):
        pages = [floss(1, 1), floss(2, 2)]
        with self.sources(pages)[0], self.sources(pages)[1], \
             patch.object(app, 'shipping_estimate', side_effect=lambda url, price: (20, 'estimated $20 shipping') if 'floss-1' in url else (0, 'estimated free shipping')):
            result = self.find()
        self.assertEqual([offer['price_value'] for offer in result['offers']], [2, 1])

    def test_multipack_full_price_is_multiplied_by_requested_packs(self):
        page = floss(1, 12, title='Other Brand Dental Floss 3-Pack')
        with self.sources([page])[0], self.sources([page])[1]:
            result = self.find(quantity=2)
        offer = result['offers'][0]
        self.assertEqual(offer['price_value'], 12)
        self.assertEqual(offer['quantity'], 2)
        self.assertEqual(offer['delivered_estimate']['item_price'], 24)
        self.assertIn('$12.00 ->', app._render_similar_offer(offer, 1))

    def test_rejects_dead_category_unknown_currency_stock_price_and_wrong_purpose(self):
        bad = [floss(1, verification_state='unknown', error='blocked'), floss(2, currency='EUR'),
               floss(3, price_status='ambiguous'), floss(4, availability='Out of stock'),
               floss(5, price_value=None), floss(6, title='Garden Rope'),
               floss(7, url='https://merchant.example/collections/floss')]
        with self.sources(bad)[0], self.sources(bad)[1]:
            result = self.find()
        self.assertEqual(result['offers'], [])
        self.assertEqual(result['research']['shortfall'], 10)

    def test_real_floss_purposes_across_brands_but_not_devices_or_pet_toys(self):
        titles = ['Oral-B Glide Dental Floss', 'Cocofloss Woven Dental Floss', 'Reach Waxed Dental Floss', 'Dentek Dental Floss']
        bad = ['Water Flosser Dental Floss Device', 'Empty Dental Floss Holder', 'Floss Action Brush Heads',
               'Electric Toothbrush with Dental Floss Mode', 'Dog Dental Floss Rope Toy']
        pages = [floss(index, title=title) for index, title in enumerate(titles + bad)]
        with self.sources(pages)[0], self.sources(pages)[1]:
            result = self.find()
        self.assertEqual({offer['title'] for offer in result['offers']}, set(titles))

    def test_ewg_is_explicit_only_and_other_constraints_are_not_invented(self):
        pages = [floss(1, title='Brand Mint Dental Floss'), floss(2, title='Other Unflavored Dental Floss')]
        with self.sources(pages)[0], self.sources(pages)[1]:
            self.assertEqual(len(self.find()['offers']), 2)
            self.assertEqual(self.find(constraints={'text': 'Only EWG Verified products'})['offers'], [])
            constrained = self.find(constraints={'text': 'Only mint'})
            self.assertEqual([offer['title'] for offer in constrained['offers']], [pages[0]['title']])
            self.assertEqual(self.find(constraints={'text': 'Must be USDA Organic certified'})['offers'], [])

    def test_original_is_excluded_and_variant_urls_remain_distinct(self):
        original = floss(1, url=SOURCE)
        pages = [floss(2, url='https://merchant.example/products/floss?variant=red'),
                 floss(3, url='https://merchant.example/products/floss?variant=blue')]
        with self.sources(pages)[0], self.sources(pages)[1]:
            result = app.find_similar_products(SOURCE, 'Dental floss', original_evidence=original)
        self.assertEqual(len(result['offers']), 2)
        self.assertNotIn(SOURCE, [offer['url'] for offer in result['offers']])

    def test_trusted_gtin_deduplicates_sellers_but_not_distinct_packs_or_variants(self):
        base = floss(1, 9, identifiers={'gtin12': '194644227531'})
        cheaper = {**base, 'url': 'https://other.example/products/same-floss', 'price_value': 3}
        pack = {**base, 'url': 'https://other.example/products/floss-pack', 'title': 'Brand 1 Dental Floss 3-Pack'}
        variant = {**base, 'url': 'https://other.example/products/floss-red', 'variants': {'color': 'red'}}
        other_id = {**base, 'url': 'https://other.example/products/other-floss', 'identifiers': {'gtin12': '194644300920'}}
        bundle = {**base, 'url': 'https://other.example/products/bundle-floss-extra'}
        pages = [base, cheaper, pack, variant, other_id, bundle]
        with self.sources(pages)[0], self.sources(pages)[1]:
            result = self.find()
        self.assertEqual(len(result['offers']), 5)
        self.assertIn(cheaper['url'], [offer['url'] for offer in result['offers']])
        self.assertNotIn(base['url'], [offer['url'] for offer in result['offers']])
        local_skus = [floss(7, identifiers={'sku': 'SAME-LOCAL'}), floss(8, identifiers={'sku': 'SAME-LOCAL'})]
        with self.sources(local_skus)[0], self.sources(local_skus)[1]:
            self.assertEqual(len(self.find()['offers']), 2, 'A retailer-local SKU never proves global equivalence')

    def test_other_source_urls_are_excluded_before_page_limit(self):
        originals = [floss(i, url=f'https://merchant.example/products/original-{i}') for i in range(6)]
        alternative = floss(10)
        source = ''.join(f"- [{row['title']}]({row['url']})\n" for row in originals)
        @option_research.within_run
        def run():
            app._remember_similar_inputs(source)
            return app.find_similar_products(originals[0]['url'], 'Dental floss', original_evidence=originals[0])
        with patch.object(app, 'SIMILAR_LIMITS', option_research.Limits(queries=4, candidate_pages=1, seconds=180)), \
             patch.object(app, 'duckduckgo_search', return_value=[dict(url=p['url'], title=p['title']) for p in originals + [alternative]]), \
             patch.object(app, '_similar_candidate_order', side_effect=lambda leads, *args: list(leads)), \
             patch.object(app, 'fetch_product_page', return_value=alternative) as fetch:
            result = run()
        self.assertEqual([row['url'] for row in result['offers']], [alternative['url']])
        fetch.assert_called_once_with(alternative['url'], '')
        self.assertEqual(result['research']['candidate_count'], 1)
        self.assertEqual(result['research']['rejections']['original listing excluded'], 6)

    def test_enriched_original_identity_filters_cached_pool_and_backfills(self):
        pages = [floss(i, identifiers={'gtin12': '194644227531'} if i == 0 else {}) for i in range(11)]
        original_two = 'https://reference.example/products/another-original'
        @option_research.within_run
        def run():
            source = TEXT + f'- [Dental floss]({original_two})\n'
            app._remember_similar_inputs(source)
            first = self.find()
            option_research.remember_originals([dict(missing(original_two), identifiers={'gtin14': '00194644227531'})], '')
            repeated = self.find()
            return first, repeated
        with self.sources(pages)[0] as search, self.sources(pages)[1]:
            first, repeated = run()
        self.assertIn(pages[0]['url'], [row['url'] for row in first['offers']])
        self.assertNotIn(pages[0]['url'], [row['url'] for row in repeated['offers']])
        self.assertEqual(len(repeated['offers']), 10)
        self.assertIn(pages[-1]['url'], [row['url'] for row in repeated['offers']])
        self.assertTrue(repeated['research']['cache_reused'])
        self.assertEqual(search.call_count, 4)

    def test_same_original_at_another_seller_excluded_but_repackaging_kept(self):
        original = dict(missing(), identifiers={'gtin12': '194644227531'})
        same = floss(1, identifiers={'gtin14': '00194644227531'})
        pack = floss(2, title='Other Brand Dental Floss 3-Pack', identifiers={'gtin12': '194644227531'})
        with self.sources([same, pack])[0], self.sources([same, pack])[1]:
            result = app.find_similar_products(SOURCE, 'Dental floss', original_evidence=original)
        self.assertEqual([row['url'] for row in result['offers']], [pack['url']])

    def test_lens_converter_is_an_adapter_with_requested_mounts_not_a_lens(self):
        title = 'EF camera lens converter for Micro Four Thirds'
        adapter = {'title': 'Canon EF to MFT Lens Adapter'}
        lens = {'title': 'Canon EF Camera Lens'}
        self.assertTrue(app._alternative_relevant({'title': title}, adapter))
        self.assertFalse(app._alternative_relevant({'title': title}, lens))
        self.assertFalse(app._alternative_relevant(lens, adapter))
        rules = app._similar_constraints(title)
        self.assertEqual(app._similar_constraint_failure(adapter, rules), '')
        self.assertIn('mount', app._similar_constraint_failure({'title': 'Sony Lens Adapter'}, rules))

    def test_model_links_are_removed_notes_protected_sections_and_shortfall_preserved(self):
        source = TEXT + '\n## Need research\n- [Later](https://later.example/products/later)\n  - untouched\n'
        raw = TEXT + '    - Similar product 1: [Invented](https://invented.example/products/floss) — $0.01 -> $0.01 delivered\n'
        raw += '    - [Unlabeled invention](https://invented.example/products/other)\n'
        pages = [floss(1)]
        with self.sources(pages)[0], self.sources(pages)[1]:
            output = app.finalize_research_output(raw, source, [missing()], 10, '60646')
        self.assertNotIn('invented.example', output)
        self.assertIn('    - (&) 1 -> [Brand 1 Dental Floss]', output)
        self.assertNotIn('Shortfall:', output)
        self.assertNotIn('Same product elsewhere: Not verified', output)
        self.assertIn('  - NOTE: preserve  these words', output)
        self.assertLess(output.index('(&) 1 ->'), output.index('  - NOTE:'))
        self.assertIn('## Need research\n- [Later](https://later.example/products/later)\n  - untouched\n', output)
        self.assertEqual(app.validate_markdown(source, output), [])
        self.assertIn('total', output.splitlines()[0])

    def test_run_cache_and_deadline_do_not_restart_discovery(self):
        @option_research.within_run
        def run():
            return self.find(), self.find()
        with patch.object(app, 'duckduckgo_search', return_value=[]) as search:
            first, repeated = run()
        self.assertEqual(search.call_count, 4)
        self.assertTrue(repeated['research']['cache_reused'])
        clock = [0]
        def slow_search(*args, **kwargs):
            clock[0] = 181
            return []
        with patch('time.monotonic', side_effect=lambda: clock[0]), patch.object(app, 'duckduckgo_search', side_effect=slow_search) as search:
            result = self.find()
        self.assertEqual(search.call_count, 1)
        self.assertEqual(result['research']['stop_reason'], 'time budget reached')

    def test_public_mode_has_verified_choices_without_any_model_call(self):
        pages = [floss(index) for index in range(11)]
        progress = []
        with self.sources(pages)[0], self.sources(pages)[1], \
             patch.object(app, 'preflight_product_pages', return_value=[missing()]), \
             patch.object(app, '_run_chat_research', side_effect=AssertionError('No model in public mode')):
            output, warnings = app.run_public_web_research(TEXT, '60646', '10', 'Chicago', lambda *args: progress.append(args))
        self.assertEqual(output.count('    - (&) '), 10)
        self.assertEqual(warnings, [])
        self.assertEqual(progress[-1][:2], (1, 1))

    def test_local_mock_flow_and_large_input_keep_model_batches_and_source_rows(self):
        source = '## Bathroom\n' + ''.join(f'- [Dentalfloss x1](https://reference.example/products/old-{index})\n' for index in range(20))
        pages = [floss(index) for index in range(10)]
        sizes = []
        def draft(*args, **kwargs):
            sizes.append(len(app.extract_product_links(args[6])))
            return args[6]
        with self.sources(pages)[0], self.sources(pages)[1] as reads, patch.object(app, '_run_chat_research', side_effect=draft):
            output = app.run_local_research('', 'fixture', 'http://localhost:1235/v1', '60646', '10', 'Chicago',
                                            'pipeline', source, runtime_config=local_runtime.RuntimeConfig(tools_enabled=False))
        self.assertEqual(len(app.top_level_product_urls(output)), 20)
        self.assertEqual(output.count('    - (&) '), 200)
        self.assertLessEqual(max(sizes), 3)
        self.assertEqual(reads.call_count, 10, 'Shared merchant pages are reused within this run')

    def test_cross_thread_history_proof_independent_choices_and_unpriced_source(self):
        pages = [floss(index) for index in range(10)]
        with self.sources(pages)[0], self.sources(pages)[1], ThreadPoolExecutor(max_workers=1) as pool:
            output = pool.submit(app.finalize_research_output, TEXT, TEXT, [missing()], 10, '60646').result()
        points = app.history_points(output)
        self.assertEqual(len(points), 1, 'History keeps only the wishlist product, never alternates')
        self.assertEqual(points[0]['kind'], 'original')
        self.assertEqual(points[0]['url'], SOURCE)
        self.assertIsNone(points[0]['item_price'])
        self.assertIsNone(points[0]['delivered_total'])
        self.assertEqual(points[0]['verification_state'], 'unknown')
        self.assertFalse(any(point['kind'] in {'similar', 'same', 'alternative'} for point in points))
        self.assertTrue(all(point['verification_state'] == 'unknown' for point in app.history_points(output + '\n')))
        alternates = app.alternates_from_research(output, app._research_context_for(output))
        self.assertEqual(len(alternates), 10, 'the ten alternates still feed the alternatives note')

    def test_output_proof_is_bounded_and_expires_instead_of_promoting_old_markup(self):
        pages = [floss(1)]
        with self.sources(pages)[0], self.sources(pages)[1]:
            output = app.finalize_research_output(TEXT, TEXT, [missing()], 10, '60646')
        future = time.monotonic() + 601
        with patch('time.monotonic', return_value=future):
            self.assertTrue(all(point['verification_state'] == 'unknown' for point in app.history_points(output)))
        for index in range(12):
            app._remember_research_output('separate output ' + str(index), [], '60646', 10)
        self.assertLessEqual(len(app._RESEARCH_OUTPUT_CONTEXT), 8)


if __name__ == '__main__':
    unittest.main()
