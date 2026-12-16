"""Offline checks for similar-offer finalization and retained legacy offer gates.

This file exercises this checkout's real finalizer and local batch planner;
only transport, merchant retrieval and discovery sources are replaced.
"""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import local_runtime
import option_research
import wishlist_app as app

ORIGINAL = 'https://original.example/products/camera?variant=red'
SAME = 'https://other.example/products/same-camera'
ALT = 'https://other.example/products/other-camera'
ZIP = '60646'


def page(url=ORIGINAL, price=100, **extra):
    return {'url': url, 'title': 'Acme Camera Red', 'page_title': 'Acme Camera Red',
            'price_value': price, 'currency': 'USD', 'verification_state': 'merchant',
            'availability': 'In stock', 'identifiers': {'gtin13': '4006381333931'},
            'variants': {'color': 'red'}, 'quantity': 1, **extra}


def other(price=80, **extra):
    fields = {'title': 'Other Camera Red', 'page_title': 'Other Camera Red',
              'identifiers': {'gtin13': '5901234123457'}, **extra}
    return page(ALT, price, **fields)


def source(url=ORIGINAL, name='Acme Camera Red x1', note='Keep the red version.'):
    return f'## Cameras\n- [{name}]({url})\n  - NOTE: {note}\n'


def products(text):
    return [block for section in app._l01_reference_document_sections(text) if not section['protected']
            for block in app._l01_reference_section_blocks(section['text'])[1]]


def categories(block):
    # Source constraints can mention category names. Only the generated result
    # indentation is counted, independently of the implementation's label regex.
    return [line for line in block['text'].splitlines()[1:]
            if re.match(r'^ {4}- (?:Same product(?: from another source| elsewhere)?|Cheaper alternative|Alternative product):', line)]


class Response:
    def __init__(self, text):
        self.text = text
    def read(self):
        return json.dumps({'choices': [{'finish_reason': 'stop', 'message': {'content': self.text}}]}).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


class OptionResultCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if Path(app.__file__).resolve().parent != ROOT:
            raise AssertionError('Tests imported another checkout; run this candidate in a fresh Python process')

    def setUp(self):
        for owner, name in ((app, 'fetch_product_page'), (app, 'duckduckgo_search'),
                            (app, 'bing_shopping_search'), (local_runtime, 'open_request')):
            guard = patch.object(owner, name, side_effect=AssertionError('unmocked external call forbidden'))
            guard.start()
            self.addCleanup(guard.stop)
        dns = patch('socket.getaddrinfo', side_effect=AssertionError('unmocked DNS forbidden'))
        dns.start()
        self.addCleanup(dns.stop)

    @staticmethod
    def no_exact_result():
        return {'same_product_options': [], 'checked_listings': 0,
                'research': {'queries_used': 0, 'stop_reason': 'offline fixture: exact match not verified'}}

    def assert_two_categories(self, text, count=1):
        blocks = products(text)
        self.assertEqual(len(blocks), count)
        for block in blocks:
            with self.subTest(original=block['entries'][0]):
                rows = categories(block)
                self.assertEqual(len(rows), 2, block['text'])
                self.assertEqual(sum('Same product' in row for row in rows), 1)
                self.assertEqual(sum('Alternative product:' in row or 'Cheaper alternative:' in row for row in rows), 1)
        return blocks

    def evidence(self, text, originals=None):
        entries = app.extract_product_links(text)
        return app.build_page_evidence(entries, originals or [page(entry['url']) for entry in entries], 0)

    def similar_result(self, source_url, title='', *, candidate_pages=None, **kwargs):
        reference = {**kwargs['original_evidence'], 'quantity': kwargs.get('quantity', 1)}
        rules = app._similar_constraints(title, kwargs.get('constraints'))
        offers, rejected = [], {}
        for url, candidate in (candidate_pages or {}).items():
            offer, reason = app._similar_offer_from_evidence(url, candidate, reference, kwargs.get('tax_rate', 0), rules)
            if offer and app.is_original_product(offer, app._similar_originals(source_url, reference)):
                offer, reason = None, 'original product excluded'
            if offer:
                offers.append(offer)
            else:
                rejected[reason] = rejected.get(reason, 0) + 1
        offers.sort(key=lambda offer: offer['delivered_estimate']['delivered_total'])
        return {'source_url': source_url, 'offers': offers[:10],
                'research': {'stop_reason': 'mocked bounded search completed', 'shortfall': max(0, 10-len(offers)), 'rejections': rejected}}

    def assert_similar_results(self, text, count=1, expected_offers=None):
        blocks = products(text)
        self.assertEqual(len(blocks), count)
        for block in blocks:
            rows = [line for line in block['text'].splitlines() if re.match(r'^ {4}- Similar product \d+:', line)]
            status = [line for line in block['text'].splitlines() if line.startswith('    - Similar-products search:')]
            self.assertEqual(len(status), 1, block['text'])
            self.assertIn(f'{len(rows)}/10 verified purchasable products', status[0])
            self.assertLessEqual(len(rows), 10)
            if len(rows) < 10:
                self.assertIn('Shortfall:', status[0])
            if expected_offers is not None:
                self.assertEqual(len(rows), expected_offers, block['text'])
            generated = categories(block)
            self.assertEqual(len(generated), 1, block['text'])
            self.assertTrue(generated[0].startswith('    - Same product elsewhere:'), generated)
            self.assertIn('Not verified', generated[0])
        return blocks

    def finalize(self, text, raw=None, originals=None, candidate_pages=None):
        with patch.object(app, 'find_exact_product_elsewhere', return_value=self.no_exact_result()), \
             patch.object(app, 'find_similar_products', side_effect=lambda *a, **k: self.similar_result(*a, candidate_pages=candidate_pages, **k)):
            return app.finalize_research_output(raw or text, text, self.evidence(text, originals), 0, ZIP)

    def run_local(self, text, *, actual_discovery=False):
        batches = []
        def endpoint(request, **kwargs):
            payload = json.loads(request.data)
            prompt = next(message['content'] for message in payload['messages'] if '<product_link_list>' in str(message.get('content', '')))
            batch = prompt.split('<product_link_list>\n', 1)[1].split('\n</product_link_list>', 1)[0]
            entries = app.extract_product_links(batch)
            batches.append(entries)
            self.assertLessEqual(len(entries), 3)
            return Response(''.join(f"- [{entry['name']}]({entry['url']})\n" for entry in reversed(entries)))
        def preflight(entries, *args, **kwargs):
            return [page(entry['url']) for entry in entries]
        discovery = patch.object(app, 'find_similar_products', side_effect=self.similar_result) if not actual_discovery else patch.object(app, 'duckduckgo_search', return_value=[])
        with patch.object(local_runtime, 'open_request', side_effect=endpoint), \
             patch.object(app, 'preflight_product_pages', side_effect=preflight), discovery as discovery_calls, \
             patch.object(app, 'find_exact_product_elsewhere', return_value=self.no_exact_result()), \
             patch.object(app, 'bing_shopping_search', return_value=[]) as shopping:
            output = app.run_local_research('', 'fixture', 'http://localhost:1235/v1', ZIP, '0', 'Chicago',
                                           'Return product Markdown.', text,
                                           runtime_config=local_runtime.RuntimeConfig(context_tokens=32768, output_tokens=8192, tools_enabled=False))
        self.assertEqual(shopping.call_count, 0, 'The active option plan uses the general-search provider')
        return output, batches, discovery_calls.call_count if actual_discovery else 0

    def test_finalizer_retains_verified_similar_offers_at_lower_equal_and_higher_prices(self):
        for amount in (60, 100, 140):
            with self.subTest(price=amount):
                text = source()
                raw = text + f'  - Same product from another source: [Same]({SAME}) — $1.00 -> $1.00 delivered\n' \
                             f'  - Cheaper alternative: [Other]({ALT}) — $1.00 -> $1.00 delivered\n'
                output = self.finalize(text, raw, candidate_pages={SAME: page(SAME, amount), ALT: other(amount)})
                self.assert_similar_results(output, expected_offers=1)
                self.assertNotIn(f']({SAME})', output, 'The original identity must not fill a similar-product slot')
                for url in (ALT,):
                    self.assertEqual(output.count(f']({url})'), 1)
                    row = next(line for line in output.splitlines() if f']({url})' in line)
                    self.assertIn(f'${amount:.2f} -> ${amount:.2f}', row)
                    self.assertIn('Similar product', row)
                self.assertNotIn('Same product from another source:', output)
                self.assertNotIn('Cheaper alternative:', output)
                self.assertNotIn('$1.00 -> $1.00', output)

    def test_usd_display_price_is_normalized_but_rejected_selection_stays_unpriced(self):
        original = {**page(price=None), 'price': 'USD 16.89'}
        rows = app.build_page_evidence([{'url': ORIGINAL, 'name': 'Acme Camera x2'}], [original], 0)
        self.assertEqual(rows[0]['price_value'], 16.89)
        self.assertEqual(rows[0]['quantity'], 2)
        self.assertEqual(rows[0]['delivered_estimate']['subtotal'], 33.78)
        rejected = {**original, 'price_status': 'rejected', 'price_reason': 'Selected variant is ambiguous'}
        row = app.build_page_evidence([{'url': ORIGINAL, 'name': 'Acme Camera'}], [rejected], 0)[0]
        self.assertNotIn('delivered_estimate', row)
        rendered = app._original_suffix(row, ORIGINAL, 0)
        self.assertNotIn('16.89', rendered)
        self.assertIn('Selected variant is ambiguous', rendered)

    def test_required_explanations_are_valid_and_only_model_formatting_notes_are_removed(self):
        text = source(note='Note: keep the camera in its original box.')
        raw = 'Note: The output is compact, with one line per product.\n' + text
        raw += '  Note: The output only includes the products from the original list.\n'
        output = self.finalize(text, raw)
        self.assertIn('Note: keep the camera in its original box.', output)
        self.assertNotIn('The output is compact', output)
        self.assertNotIn('The output only includes', output)
        self.assert_similar_results(output, expected_offers=0)
        self.assertFalse(any('placeholder' in warning.lower() for warning in app.validate_markdown(text, output)))

    def test_alternative_type_and_storage_capacity_remain_meaningful(self):
        self.assertTrue(app._alternative_relevant({'title': 'Raspberry Pi Pico RP2040'}, {'title': 'Other Microcontroller Development Board'}))
        self.assertFalse(app._alternative_relevant({'title': '22TB External Hard Drive'}, {'title': '1TB External SSD'}))
        self.assertFalse(app._alternative_relevant({'title': '22TB External Hard Drive'}, {'title': 'External HDD'}))
        self.assertTrue(app._alternative_relevant({'title': '22TB External Hard Drive'}, {'title': '24TB External HDD'}))
        self.assertFalse(app._alternative_relevant({'title': 'Coil Incense'}, {'title': 'Coil Incense Burner'}))

    def test_unknown_original_price_still_researches_and_retains_comparable_product_links(self):
        original = page(price=None)
        def discover(query, limit=5):
            return [{'url': ALT if 'alternative' in query.lower() else SAME}]
        with patch.object(app, 'duckduckgo_search', side_effect=discover) as web, \
             patch.object(app, 'bing_shopping_search', side_effect=discover) as shopping, \
             patch.object(app, 'fetch_product_page', side_effect=lambda url, zipcode: {SAME: page(SAME, 60), ALT: other(70)}[url]):
            result = app._find_cheaper_options(ORIGINAL, original['title'], None, False, 3, ZIP, 0, original_evidence=original)
        self.assertEqual(web.call_count + shopping.call_count, 3)
        self.assertEqual(result['checked_listings'], 2)
        self.assertEqual(len(result['same_product_options']), 1)
        self.assertEqual(len(result['alternative_options']), 1)
        self.assertTrue(all(offer['cheaper'] is None for key in ('same_product_options', 'alternative_options') for offer in result[key]))
        raw = source() + f'  - Same product from another source: [Same]({SAME})\n  - Alternative product: [Other]({ALT})\n'
        output = self.finalize(source(), raw, originals=[original], candidate_pages={SAME: page(SAME, 60), ALT: other(70)})
        self.assert_similar_results(output, expected_offers=1)
        self.assertNotIn(f']({SAME})', output)
        self.assertIn(f']({ALT})', output)
        self.assertIn('1/10 verified purchasable products', output)
        self.assertNotIn('No cheaper version found', output)

    def test_missing_results_report_zero_verified_similar_offers_and_truthful_shortfall(self):
        output = self.finalize(source())
        self.assert_similar_results(output, expected_offers=0)
        self.assertIn('Shortfall:', output)
        self.assertNotIn('No cheaper version found', output)
        self.assertEqual(app.source_product_urls(output), [ORIGINAL])

    def test_completed_noncheaper_comparisons_are_scoped_to_checked_sources(self):
        for completed in (True, False):
            with self.subTest(completed=completed):
                @option_research.within_run
                def run():
                    original = page()
                    offers = [app._offer_from_evidence(SAME, page(SAME, 120), original, 0, 'same'),
                              app._offer_from_evidence(ALT, other(110), original, 0, 'alternative')]
                    option_research.current_run().options[(ORIGINAL, 1, ZIP, 0)] = {
                        'same_product_options': [offers[0]], 'alternative_options': [offers[1]],
                        'research': {'completed': completed, 'stop_reason': 'completed bounded search' if completed else 'time budget reached'}}
                    raw = source() + '\n'.join(app._render_offer(offer, label, 0) for offer, label in zip(offers, ('same', 'alternative')))
                    return app.ensure_option_result_coverage(raw, [page()], ZIP, 0)
                output = run()
                self.assert_two_categories(output)
                if completed:
                    self.assertIn('No cheaper version found in the checked sources', output)
                else:
                    self.assertNotIn('No cheaper version found', output)
                    self.assertIn('Comparison incomplete', output)

    def test_empty_or_failed_discovery_does_not_claim_completed_search_as_failure_reason(self):
        for failure in (False, True):
            with self.subTest(search_failed=failure):
                @option_research.within_run
                def run():
                    option_research.remember_originals([page()], ZIP)
                    search = patch.object(app, 'duckduckgo_search', side_effect=RuntimeError('blocked')) if failure else patch.object(app, 'duckduckgo_search', return_value=[])
                    shop = patch.object(app, 'bing_shopping_search', side_effect=RuntimeError('blocked')) if failure else patch.object(app, 'bing_shopping_search', return_value=[])
                    with search, shop:
                        result = app._find_cheaper_options(ORIGINAL, 'Acme Camera Red', 100, False, 3, ZIP, 0, original_evidence=page())
                    return result, app.ensure_option_result_coverage(source(), [page()], ZIP, 0)
                result, output = run()
                self.assertFalse(result['research']['completed'])
                self.assertEqual(result['research']['search_errors'], 3 if failure else 0)
                self.assertEqual(result['research']['empty_searches'], 3)
                self.assert_two_categories(output)
                self.assertNotIn('Search incomplete: completed bounded search', output)
                self.assertNotIn('No cheaper version found', output)

    def test_blocked_candidate_pages_are_explained_as_incomplete_verification(self):
        @option_research.within_run
        def run():
            with patch.object(app, 'duckduckgo_search', return_value=[{'url': SAME}]), \
                 patch.object(app, 'bing_shopping_search', return_value=[{'url': SAME}]), \
                 patch.object(app, 'fetch_product_page', return_value={'url': SAME, 'verification_state': 'unknown', 'error': 'HTTP 403 blocked'}):
                result = app._find_cheaper_options(ORIGINAL, 'Acme Camera Red', 100, False, 3, ZIP, 0, original_evidence=page())
            return result, app.ensure_option_result_coverage(source(), [page()], ZIP, 0)
        result, output = run()
        self.assertEqual(result['research']['rejections']['page unavailable or unverified'], 1)
        rows = categories(self.assert_two_categories(output)[0])
        self.assertTrue(all('incomplete' in row.lower() and re.search(
            r'page.*(?:unavailable|unverified|inaccessible|blocked|could not|cannot|failed)|(?:unavailable|unverified|inaccessible|blocked).*page',
            row, re.I) for row in rows), output)
        self.assertNotIn('No cheaper version found', output)

    def test_budget_limited_attempt_is_cached_and_explained_without_no_cheaper_claim(self):
        calls = []
        def discover(query, limit=5):
            calls.append(query)
            return [{'url': f'https://other.example/products/candidate-{len(calls)}-{n}'} for n in range(5)]
        @option_research.within_run
        def run():
            with patch.object(app, 'duckduckgo_search', side_effect=discover), \
                 patch.object(app, 'bing_shopping_search', side_effect=discover), \
                 patch.object(app, 'fetch_product_page', return_value={'verification_state': 'unknown', 'error': 'blocked'}) as fetch:
                first = app._find_cheaper_options(ORIGINAL, 'Acme Camera Red', 100, False, 3, ZIP, 0, original_evidence=page())
                replay = app._find_cheaper_options(ORIGINAL, 'Different model title', 999, False, 1, ZIP, 0, original_evidence=page())
            return first, replay, fetch.call_count, app.ensure_option_result_coverage(source(), [page()], ZIP, 0)
        first, replay, fetched, output = run()
        self.assertEqual((len(calls), fetched), (3, 6))
        self.assertEqual(first['research']['stop_reason'], 'candidate page budget reached')
        self.assertFalse(first['research']['completed'])
        self.assertTrue(replay['research']['cache_reused'])
        self.assert_two_categories(output)
        self.assertEqual(output.count('candidate page budget reached'), 2)
        self.assertNotIn('No cheaper version found', output)

    def test_personal_care_missing_official_certification_explains_alternative_omission(self):
        lotion = page(title='Acme Lotion Red', page_title='Acme Lotion Red')
        candidate = other(60, title='Other Lotion Red', page_title='Other Lotion Red')
        @option_research.within_run
        def run():
            with patch.object(app, 'duckduckgo_search', return_value=[{'url': ALT}]), \
                 patch.object(app, 'bing_shopping_search', return_value=[{'url': ALT}]), \
                 patch.object(app, 'fetch_product_page', return_value=candidate):
                result = app._find_cheaper_options(ORIGINAL, lotion['title'], 100, True, 3, ZIP, 0, original_evidence=lotion)
            return result, app.ensure_option_result_coverage(source(name='Acme Lotion Red x1'), [lotion], ZIP, 0)
        result, output = run()
        self.assertEqual(result['alternative_options'], [])
        self.assertEqual(result['research']['rejections']['official EWG verification missing'], 1)
        self.assert_two_categories(output)
        self.assertIn('Official EWG verification', output)
        self.assertNotIn(f']({ALT})', output)
        self.assertNotIn('No cheaper version found', output)

    def test_duplicate_source_labels_keep_own_notes_and_bounded_similar_attempts(self):
        text = source(name='First camera x1', note='FIRST-OWNED') + source(name='Second camera x1', note='SECOND-OWNED').replace('## Cameras', '## Second section')
        output, batches, discovery_calls = self.run_local(text, actual_discovery=True)
        blocks = self.assert_similar_results(output, 2)
        self.assertEqual(len(batches), 2)
        self.assertEqual(discovery_calls, 8, 'Distinct source-owned names/constraints receive their own bounded four-query attempts')
        self.assertIn('FIRST-OWNED', blocks[0]['text'])
        self.assertNotIn('SECOND-OWNED', blocks[0]['text'])
        self.assertIn('SECOND-OWNED', blocks[1]['text'])
        self.assertNotIn('FIRST-OWNED', blocks[1]['text'])

    def test_distinct_quantities_retain_owned_context_and_excluded_duplicate_is_not_researched(self):
        excluded = f'## need research\n- [Excluded camera x2]({ORIGINAL})\n  - EXCLUDED NOTE\n'
        for ambiguous in (False, True):
            with self.subTest(ambiguous=ambiguous):
                text = source(name='First camera x1', note='FIRST-OWNED')
                if ambiguous:
                    text += source(name='Second camera x2', note='SECOND-OWNED').replace('## Cameras', '## Second section')
                text += excluded
                output, _, discovery_calls = self.run_local(text, actual_discovery=True)
                blocks = self.assert_similar_results(output, 2 if ambiguous else 1)
                self.assertIn(excluded, output)
                self.assertEqual(output.count('EXCLUDED NOTE'), 1)
                if ambiguous:
                    self.assertEqual(discovery_calls, 8)
                    self.assertIn('$100.00 each -> $200.00', output)
                else:
                    self.assertEqual(discovery_calls, 4, 'Excluded duplicate must not add a second four-query attempt')
                    self.assertNotIn('same source URL requests different quantities', output)

    def test_mocked_local_batches_cover_1_3_4_8_and_100_products_with_explicit_similar_shortfalls(self):
        for count in (1, 3, 4, 8, 100):
            with self.subTest(products=count):
                text = '## Cameras\nContext applies to every camera.\n' + ''.join(
                    f'- [Camera {n} x1](https://original.example/products/camera-{n})\n  - OWN-NOTE-{n}: exact requested variant.\n'
                    for n in range(count))
                output, batches, _ = self.run_local(text)
                self.assertEqual(len(batches), math.ceil(count / 3))
                self.assertEqual(sum(map(len, batches)), count)
                blocks = self.assert_similar_results(output, count, expected_offers=0)
                expected = Counter(entry['url'] for entry in app.extract_product_links(text))
                actual = Counter(block['entries'][0]['url'] for block in blocks)
                self.assertEqual(actual, expected)
                for block in blocks:
                    n = block['entries'][0]['url'].rsplit('-', 1)[1]
                    self.assertIn(f'OWN-NOTE-{n}:', block['text'])
                    self.assertEqual(output.count(f'OWN-NOTE-{n}:'), 1)
                self.assertEqual(output.count('Context applies to every camera.'), 1)

    def test_similar_finalization_is_idempotent_and_preserves_legitimate_source_notes(self):
        text = source() + '  - Same product elsewhere: only the red variant fits.\n  - Alternative product: constraints only.\n  - Reference price was $5.00 last year; this is a note.\n'
        output = self.finalize(text)
        self.assert_similar_results(output, expected_offers=0)
        again = self.finalize(text, raw=output)
        self.assertEqual(again, output)
        for note in ('Same product elsewhere: only the red variant fits.', 'Alternative product: constraints only.', 'Reference price was $5.00 last year; this is a note.'):
            self.assertEqual(output.count(note), 1)


if __name__ == '__main__':
    unittest.main()
