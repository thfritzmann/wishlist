"""Offline better-price checks for newly discovered library sources."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import notifications
import price_history
import price_tracking
import site_catalog
import source_price_checks


def _page(url, title, price, **extra):
    data = {
        'url': url,
        'title': title,
        'price_value': price,
        'price': f'${price:,.2f}',
        'currency': 'USD',
        'availability': 'In stock',
        'verification_state': 'merchant',
        'identifiers': {},
        'variants': {},
        'brand': '',
        'source': 'merchant page (json-ld)',
    }
    data.update(extra)
    return data


class SourcePriceCheckTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'history.db'
        self.addCleanup(patch.stopall)
        site_catalog.reset_catalog_cooldown()
        self.addCleanup(site_catalog.reset_catalog_cooldown)
        patch.object(notifications, 'load_secret', return_value='').start()

    def watch(self, key, title, url, total, **extra):
        point = {
            'product_key': key, 'url': url, 'title': title, 'section': extra.pop('section', 'Home'),
            'kind': price_history.KIND_ORIGINAL, 'vendor': 'oldshop.com',
            'item_price': total, 'delivered_total': total, 'quantity': 1, 'zipcode': '10001',
            'tax_rate': 0, 'shipping': None, 'currency': 'USD', 'verification_state': 'merchant',
            'identifiers': extra.pop('identifiers', ''), 'variants': extra.pop('variants', {}),
            'brand': extra.pop('brand', ''),
        }
        point.update(extra)
        price_history.record_run([point], provider='fixture', source_name='fixture', path=self.path)
        return point

    def tracked(self, key):
        return next(row for row in price_tracking.list_tracked(path=self.path) if row['key'] == key)

    def test_exact_match_records_verified_cheaper_offer_updates_history_and_alerts(self):
        self.watch('OLD-1', 'Mint dental floss', 'https://oldshop.com/products/floss', 150.0,
                   identifiers={'gtin': '0123456789012'}, brand='MintCo')
        offer_url = 'https://newshop.com/products/mint-floss'
        sent, events = [], []
        with patch.object(notifications, 'load_secret', return_value='token-123'):
            summary = source_price_checks.check_new_sources(
                [{'host': 'newshop.com', 'categories': ['personal care']}],
                settings={'zipcode': '10001', 'telegram_chat_id': '9250414461', 'telegram_notify': True},
                path=self.path, progress=events.append,
                search_shop=lambda host, query, limit: [{'url': offer_url, 'title': 'Mint dental floss'}],
                fetcher=lambda url, zipcode: _page(url, 'Mint dental floss', 100.0,
                                                   identifiers={'gtin': '0123456789012'}, brand='MintCo'),
                sender=lambda token, chat, text: sent.append((token, chat, text)),
                now=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc))

        self.assertEqual(
            (summary['sources_checked'], summary['products_checked'], summary['pages_checked'],
             summary['better_prices'], summary['history_added'], summary['alerts_sent']),
            (1, 1, 1, 1, 1, 1))
        finding = summary['findings'][0]
        self.assertEqual((finding['host'], finding['match'], finding['old_total'], finding['new_total']),
                         ('newshop.com', 'exact product match', 150.0, 100.0))
        self.assertEqual(finding['offer_key'], offer_url)
        rows = {row['key']: row for row in price_tracking.list_tracked(path=self.path)}
        self.assertIn(offer_url, rows)
        self.assertAlmostEqual(rows[offer_url]['baseline_total'], 100.0)
        self.assertEqual(rows[offer_url]['url'], offer_url)
        original = rows['OLD-1']
        self.assertEqual(original['status'], 'Best found: $100.00 at newshop.com')
        self.assertEqual(price_tracking.best_offer('OLD-1', self.path),
                         {'total': 100.0, 'host': 'newshop.com', 'url': offer_url})
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), {'OLD-1'})
        self.assertEqual(len(sent), 1)
        token, chat, message = sent[0]
        self.assertEqual((token, chat), ('token-123', '9250414461'))
        self.assertIn('Better price found at a new library source: Mint dental floss', message)
        self.assertIn('New source: newshop.com', message)
        self.assertIn('$150.00 delivered', message)
        self.assertIn('$100.00 delivered', message)
        self.assertIn('Added to History as a tracked offer.', message)
        messages = [event.get('message', '') for event in events]
        self.assertTrue(all(event.get('stage') == 'source_check' for event in events))
        self.assertTrue(any('Better price found for Mint dental floss at newshop.com' in text for text in messages))
        self.assertTrue(any('Telegram alert sent' in text for text in messages))
        self.assertIn('New-source price check finished', messages[-1])

    def test_title_match_and_rejections_require_identity_brand_variant_and_coverage(self):
        title_watch = {'title': 'Mint dental floss', 'brand': '', 'variants': {}, 'identifiers': {}}
        self.assertEqual(
            source_price_checks.match_product(title_watch, {'title': 'Mint dental floss'}),
            'title')
        self.assertEqual(source_price_checks.match_product(
            {**title_watch, 'brand': 'MintCo'}, {'title': 'Mint dental floss', 'brand': 'OtherCo'}), '')
        self.assertEqual(source_price_checks.match_product(
            {**title_watch, 'variants': {'color': 'blue'}},
            {'title': 'Mint dental floss', 'variants': {'color': 'red'}}), '')
        self.assertEqual(source_price_checks.match_product(
            {**title_watch, 'title': 'Mint dental floss travel case holder'},
            {'title': 'Mint dental floss'}), '')
        self.assertEqual(source_price_checks.match_product(
            title_watch, {'title': 'Mint dental floss travel size'}), '')
        self.assertEqual(source_price_checks.match_product(
            {**title_watch, 'identifiers': {'gtin': '0123456789012'}},
            {'title': 'Mint dental floss', 'identifiers': {'gtin': '9999999999999'}}), '')
        self.assertEqual(source_price_checks.match_product(
            {**title_watch, 'identifiers': {'gtin': '0123456789012'}},
            {'title': 'Mint dental floss', 'identifiers': {'gtin': '0123456789012'}}), 'exact')

    def test_not_cheaper_and_already_recorded_urls_are_skipped(self):
        self.watch('OLD-2', 'Mint dental floss', 'https://oldshop.com/products/floss', 150.0)
        expensive = 'https://newshop.com/products/pricey'
        summary = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
            search_shop=lambda host, query, limit: [{'url': expensive, 'title': 'Mint dental floss'}],
            fetcher=lambda url, zipcode: _page(url, 'Mint dental floss', 200.0),
            sender=Mock(), progress=lambda event: None)
        self.assertEqual((summary['better_prices'], summary['history_added'], summary['alerts_sent']), (0, 0, 0))
        self.assertEqual(summary['pages_checked'], 1)
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})
        self.assertNotEqual(self.tracked('OLD-2')['status'], 'Best found: $200.00 at newshop.com')

        existing = 'https://secondshop.com/products/already-recorded'
        price_history.record_run([{
            'product_key': existing, 'url': existing, 'title': 'Existing offer',
            'kind': price_history.KIND_SIMILAR, 'vendor': 'secondshop.com',
            'item_price': 90.0, 'delivered_total': 90.0, 'currency': 'USD',
            'verification_state': 'merchant', 'quantity': 1, 'zipcode': '', 'tax_rate': 0,
        }], provider='fixture', source_name='fixture', path=self.path)
        self.watch('OLD-3', 'Mint dental floss', 'https://othershop.com/products/floss', 180.0)
        fetcher = Mock()
        summary = source_price_checks.check_new_sources(
            [{'host': 'secondshop.com', 'categories': ['personal care']}], path=self.path,
            search_shop=lambda host, query, limit: [{'url': existing, 'title': 'Mint dental floss'}],
            fetcher=fetcher, sender=Mock(), progress=lambda event: None)
        fetcher.assert_not_called()
        self.assertEqual((summary['pages_checked'], summary['better_prices'], summary['skipped']), (0, 0, 2))

    def test_category_mismatch_and_unpriced_watch_do_not_trigger_searches(self):
        self.watch('OLD-4', 'Mint dental floss', 'https://oldshop.com/products/floss', 150.0)
        self.watch('UNPRICED', 'Mint dental floss', 'https://oldshop.com/products/unpriced', 0.0,
                   verification_state='unknown', item_price=None, delivered_total=None)
        search = Mock(return_value=[])
        summary = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['electronics']}], path=self.path,
            search_shop=search, fetcher=Mock(), sender=Mock(), progress=lambda event: None)
        search.assert_not_called()
        self.assertEqual((summary['products_checked'], summary['better_prices'], summary['skipped']), (0, 0, 1))
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), set())

    def test_uncategorized_tracked_products_are_checked_after_category_matches(self):
        self.watch('INCENSE', 'Celadon Incense Burner', 'https://oldshop.com/products/incense', 50.0)
        self.watch('FLOSS', 'Mint dental floss', 'https://oldshop.com/products/floss', 150.0)
        queries = []
        def search(host, query, limit):
            queries.append(query)
            return [{'url': 'https://newshop.com/products/unrelated', 'title': 'House Blend Coffee Beans'}]
        fetcher = Mock()
        summary = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
            search_shop=search, fetcher=fetcher, sender=Mock(), progress=lambda event: None)
        self.assertEqual(queries, ['Mint dental floss', 'Celadon Incense Burner'])
        fetcher.assert_not_called()
        self.assertEqual(summary['products_checked'], 2)
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path),
                         {'FLOSS', 'INCENSE'})

    def test_failed_search_retries_next_pass_and_failed_fetch_is_tolerated(self):
        self.watch('OLD-5', 'Mint dental floss', 'https://oldshop.com/products/floss', 150.0,
                   identifiers={'gtin': '0123456789012'})
        failed = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
            search_shop=Mock(side_effect=RuntimeError('catalog offline')),
            fetcher=Mock(), sender=Mock(), progress=lambda event: None)
        self.assertIn('Catalog search failed', failed['errors'][0])
        self.assertEqual(source_price_checks.checked_sources(self.path), set())
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), set())

        url = 'https://newshop.com/products/mint-floss'
        def broken_fetch(target, zipcode):
            raise RuntimeError('headless browser unavailable')
        recovered = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
            search_shop=lambda host, query, limit: [{'url': url, 'title': 'Mint dental floss'}],
            fetcher=broken_fetch, sender=Mock(), progress=lambda event: None)
        self.assertEqual((recovered['pages_checked'], recovered['better_prices']), (1, 0))
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), {'OLD-5'})

    def test_batches_all_matching_products_across_idle_passes_and_caps_sources(self):
        for index in range(4):
            self.watch(f'BATCH-{index}', f'Mint dental floss option {index}',
                       f'https://oldshop.com/products/floss-{index}', 150.0)
        source = [{'host': 'newshop.com', 'categories': ['personal care']}]
        search = Mock(return_value=[])
        first = source_price_checks.check_new_sources(
            source, path=self.path, search_shop=search, fetcher=Mock(),
            sender=Mock(), progress=lambda event: None)
        self.assertEqual(first['products_checked'], source_price_checks.MAX_PRODUCTS_PER_SOURCE)
        self.assertEqual(source_price_checks.checked_sources(self.path), set())
        self.assertEqual(len(source_price_checks.checked_products('newshop.com', self.path)),
                         source_price_checks.MAX_PRODUCTS_PER_SOURCE)
        second = source_price_checks.check_new_sources(
            source, path=self.path, search_shop=search, fetcher=Mock(),
            sender=Mock(), progress=lambda event: None)
        self.assertEqual(second['products_checked'], 4 - source_price_checks.MAX_PRODUCTS_PER_SOURCE)
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})
        self.assertEqual(len(source_price_checks.checked_products('newshop.com', self.path)), 4)
        self.assertEqual(search.call_count, 4)

        sources = [{'host': f'shop{index}.com', 'categories': ['electronics']} for index in range(5)]
        capped = source_price_checks.check_new_sources(
            sources, path=self.path, search_shop=Mock(return_value=[]), fetcher=Mock(),
            sender=Mock(), progress=lambda event: None)
        self.assertEqual(capped['sources_checked'], source_price_checks.MAX_SOURCES)
        self.assertEqual(source_price_checks.checked_sources(self.path),
                         {'newshop.com', 'shop0.com', 'shop1.com', 'shop2.com'})

    def test_best_offer_only_lowers_and_telegram_requires_notify_and_allowlist(self):
        self.watch('OLD-6', 'Mint dental floss', 'https://oldshop.com/products/floss', 150.0,
                   identifiers={'gtin': '0123456789012'})
        offers = {'shop-a.com': 100.0, 'shop-b.com': 120.0, 'shop-c.com': 80.0}
        findings = []
        for host, price in offers.items():
            url = f'https://{host}/products/mint-floss'
            summary = source_price_checks.check_new_sources(
                [{'host': host, 'categories': ['personal care']}], path=self.path,
                settings={'telegram_chat_id': 'not-allowed', 'telegram_notify': True},
                search_shop=lambda source, query, limit, url=url: [{'url': url, 'title': 'Mint dental floss'}],
                fetcher=lambda target, zipcode, price=price: _page(target, 'Mint dental floss', price,
                                                                   identifiers={'gtin': '0123456789012'}),
                sender=Mock(), progress=lambda event: None)
            findings.extend(summary['findings'])
            self.assertEqual(summary['alerts_sent'], 0)
        self.assertEqual([finding['new_total'] for finding in findings], [100.0, 80.0])
        self.assertEqual(price_tracking.best_offer('OLD-6', self.path)['total'], 80.0)
        self.assertEqual(self.tracked('OLD-6')['status'], 'Best found: $80.00 at shop-c.com')

        sender = Mock()
        off = source_price_checks.check_new_sources(
            [{'host': 'shop-d.com', 'categories': ['personal care']}], path=self.path,
            settings={'telegram_chat_id': '9250414461', 'telegram_notify': False},
            search_shop=lambda host, query, limit: [{'url': 'https://shop-d.com/products/mint',
                                                    'title': 'Mint dental floss'}],
            fetcher=lambda target, zipcode: _page(target, 'Mint dental floss', 60.0,
                                                  identifiers={'gtin': '0123456789012'}),
            sender=sender, progress=lambda event: None)
        self.assertEqual(off['better_prices'], 1)
        self.assertEqual(off['alerts_sent'], 0)
        sender.assert_not_called()

    def test_cancellation_stops_mid_product_and_leaves_source_pending(self):
        self.watch('OLD-7', 'Mint dental floss', 'https://oldshop.com/products/floss', 150.0)
        flag = {'cancel': False}
        url = 'https://newshop.com/products/mint-floss'
        def search(host, query, limit):
            flag['cancel'] = True
            return [{'url': url, 'title': 'Mint dental floss'}]
        fetcher = Mock()
        summary = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
            cancelled=lambda: flag['cancel'], search_shop=search, fetcher=fetcher,
            sender=Mock(), progress=lambda event: None)
        fetcher.assert_not_called()
        self.assertEqual(summary['pages_checked'], 0)
        self.assertEqual(source_price_checks.checked_sources(self.path), set())
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), set())

        flag['cancel'] = False
        summary = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
            cancelled=lambda: flag['cancel'],
            search_shop=lambda host, query, limit: [{'url': url, 'title': 'Mint dental floss'}],
            fetcher=lambda target, zipcode: _page(target, 'Mint dental floss', 120.0),
            sender=Mock(), progress=lambda event: None)
        self.assertEqual(summary['pages_checked'], 1)
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), {'OLD-7'})

    def test_pending_sources_normalizes_hosts_and_respects_checked_state(self):
        import site_catalog
        discovered = [{'host': 'WWW.NewShop.com', 'title': 'New Shop',
                       'url': 'https://newshop.com/products/x', 'categories': ['home']}]
        with patch.object(site_catalog, 'discovered_sites', return_value=discovered):
            pending = source_price_checks.pending_sources(path=self.path, site_path=self.path)
        self.assertEqual([source['host'] for source in pending], ['newshop.com'])
        self.assertEqual(pending[0]['categories'], ['home'])
        source_price_checks.mark_source_checked('www.newshop.com', self.path)
        with patch.object(site_catalog, 'discovered_sites', return_value=discovered):
            self.assertEqual(source_price_checks.pending_sources(path=self.path, site_path=self.path), [])

    def test_rate_limit_stops_batch_immediately_and_pauses_until_cooldown_ends(self):
        for index in range(3):
            self.watch(f'RL-{index}', f'Mint dental floss {index}',
                       f'https://oldshop.com/products/rl-{index}', 150.0)
        search = Mock(side_effect=site_catalog._SearchRefused('search provider refused the query (HTTP 429)'))
        events = []
        with patch.object(site_catalog, '_CATALOG_BACKOFF', 60.0):
            summary = source_price_checks.check_new_sources(
                [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
                search_shop=search, fetcher=Mock(), sender=Mock(), progress=events.append)
        self.assertEqual(search.call_count, 1)
        self.assertTrue(summary['throttled'])
        self.assertEqual(summary['retry_after'], 60)
        self.assertEqual(summary['products_checked'], 1)
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), set())
        self.assertEqual(source_price_checks.checked_sources(self.path), set())
        messages = [event.get('message', '') for event in events]
        self.assertTrue(any('rate-limited' in text for text in messages))
        self.assertTrue(any('cooldown' in text for text in messages))

        with patch.object(site_catalog, 'catalog_cooldown_remaining', return_value=42.0):
            search2 = Mock()
            again = source_price_checks.check_new_sources(
                [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
                search_shop=search2, fetcher=Mock(), sender=Mock(), progress=events.append)
        search2.assert_not_called()
        self.assertTrue(again['throttled'])
        self.assertEqual(again['retry_after'], 42)
        self.assertEqual(again['sources_checked'], 0)

    def test_repeated_failures_exhaust_attempts_without_starving_other_products(self):
        for index in range(4):
            self.watch(f'FAIL-{index}', f'Mint dental floss option {index}',
                       f'https://oldshop.com/products/fail-{index}', 150.0)
        source = [{'host': 'newshop.com', 'categories': ['personal care']}]
        search = Mock(side_effect=RuntimeError('catalog offline'))
        counts = []
        for _ in range(6):
            summary = source_price_checks.check_new_sources(
                source, path=self.path, search_shop=search, fetcher=Mock(),
                sender=Mock(), progress=lambda event: None)
            counts.append(summary['products_checked'])
            if source_price_checks.checked_sources(self.path):
                break
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path),
                         {f'FAIL-{index}' for index in range(4)})
        # Two attempts per product, with unattempted products checked first.
        self.assertLessEqual(max(counts), source_price_checks.MAX_CONSECUTIVE_FAILURES)
        self.assertEqual(sum(counts), 8)
        self.assertEqual(search.call_count, 8)

    def test_single_transient_failure_retries_on_the_next_pass_and_completes(self):
        self.watch('TRANSIENT', 'Mint dental floss transient', 'https://oldshop.com/products/transient', 150.0)
        calls = {'n': 0}
        def flaky(host, query, limit):
            calls['n'] += 1
            if calls['n'] == 1:
                raise RuntimeError('temporary network failure')
            return []
        source = [{'host': 'secondshop.com', 'categories': ['personal care']}]
        first = source_price_checks.check_new_sources(
            source, path=self.path, search_shop=flaky, fetcher=Mock(),
            sender=Mock(), progress=lambda event: None)
        self.assertEqual(first['products_checked'], 1)
        self.assertEqual(source_price_checks.checked_sources(self.path), set())
        self.assertEqual(source_price_checks.checked_products('secondshop.com', self.path), set())
        second = source_price_checks.check_new_sources(
            source, path=self.path, search_shop=flaky, fetcher=Mock(),
            sender=Mock(), progress=lambda event: None)
        self.assertEqual(second['products_checked'], 1)
        self.assertIn('secondshop.com', source_price_checks.checked_sources(self.path))

    def test_time_budget_pauses_and_resumes_on_next_pass(self):
        for index in range(3):
            self.watch(f'BUDGET-{index}', f'Mint dental floss budget {index}',
                       f'https://oldshop.com/products/budget-{index}', 150.0)
        clock = {'now': 0.0}
        events = []
        def search(host, query, limit):
            clock['now'] += 30.0
            return []
        source = [{'host': 'newshop.com', 'categories': ['personal care']}]
        summary = source_price_checks.check_new_sources(
            source, path=self.path, search_shop=search, fetcher=Mock(), sender=Mock(),
            progress=events.append, clock=lambda: clock['now'], time_budget=45)
        self.assertEqual(summary['products_checked'], 2)
        self.assertEqual(len(source_price_checks.checked_products('newshop.com', self.path)), 2)
        self.assertEqual(source_price_checks.checked_sources(self.path), set())
        self.assertTrue(any('time budget' in event.get('message', '') for event in events))
        resumed = source_price_checks.check_new_sources(
            source, path=self.path, search_shop=search, fetcher=Mock(), sender=Mock(),
            progress=events.append, clock=lambda: clock['now'], time_budget=45)
        self.assertEqual(resumed['products_checked'], 1)
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})

    def test_malformed_inputs_fetches_and_callback_failures_are_tolerated(self):
        empty = source_price_checks.check_new_sources(None, path=self.path)
        self.assertEqual(empty['sources_checked'], 0)
        junk = source_price_checks.check_new_sources(
            [None, 'x', {}, {'host': ''}, {'host': 'not a host'}, {'host': 'bad..host'}],
            path=self.path, progress=lambda event: None)
        self.assertEqual((junk['sources_checked'], junk['products_checked']), (0, 0))

        self.watch('WEIRD', ('Mint dental floss \u2603 ' * 50), 'https://oldshop.com/products/weird', 150.0)
        def raising_progress(event):
            raise RuntimeError('progress callback failed')
        def search(host, query, limit):
            return [None, 5, {}, {'url': 'http://insecure.com/p'}, {'url': 'https://newshop.com/'},
                    {'url': 'https://other.com/products/x', 'title': 'x'},
                    {'url': 'https://newshop.com/products/a', 'title': 'Mint dental floss'},
                    {'url': 'https://newshop.com/products/b', 'title': 'Mint dental floss'}]
        pages = iter(['not-a-dict'])
        def fetcher(url, zipcode):
            try:
                return next(pages)
            except StopIteration:
                raise RuntimeError('headless browser failed')
        summary = source_price_checks.check_new_sources(
            [{'host': 'newshop.com', 'categories': ['personal care', None, 5]}],
            path=self.path, settings=None, search_shop=search, fetcher=fetcher,
            sender=Mock(), progress=raising_progress, now=datetime(2026, 12, 20, 12, 0))
        self.assertEqual(summary['products_checked'], 1)
        self.assertEqual(summary['pages_checked'], 2)
        self.assertEqual(summary['better_prices'], 0)
        self.assertEqual(source_price_checks.checked_sources(self.path), {'newshop.com'})

        unavailable = source_price_checks.check_new_sources(
            [{'host': 'secondshop.com', 'categories': ['personal care']}],
            path=self.path.parent, search_shop=Mock(), fetcher=Mock())
        self.assertIn('History is unavailable', unavailable['errors'][0])
        self.assertEqual(unavailable['products_checked'], 0)

    def test_telegram_send_failure_is_reported_but_the_offer_is_kept(self):
        self.watch('OLD-TG', 'Mint dental floss', 'https://oldshop.com/products/floss-tg', 150.0,
                   identifiers={'gtin': '0123456789012'})
        url = 'https://newshop.com/products/mint-floss-tg'
        sender = Mock(side_effect=RuntimeError('telegram is down'))
        with patch.object(notifications, 'load_secret', return_value='token-xyz'):
            summary = source_price_checks.check_new_sources(
                [{'host': 'newshop.com', 'categories': ['personal care']}], path=self.path,
                settings={'telegram_chat_id': '9250414461', 'telegram_notify': True},
                search_shop=lambda host, query, limit: [{'url': url, 'title': 'Mint dental floss'}],
                fetcher=lambda target, zipcode: _page(target, 'Mint dental floss', 100.0,
                                                      identifiers={'gtin': '0123456789012'}),
                sender=sender, progress=lambda event: None)
        self.assertEqual((summary['better_prices'], summary['history_added'], summary['alerts_sent']), (1, 1, 0))
        self.assertTrue(any('Telegram alert failed' in item for item in summary['errors']))
        sender.assert_called_once()
        self.assertEqual(self.tracked('OLD-TG')['status'], 'Best found: $100.00 at newshop.com')
        self.assertEqual(price_tracking.best_offer('OLD-TG', self.path)['total'], 100.0)
        self.assertIn(url, {row['key'] for row in price_tracking.list_tracked(path=self.path)})

    def test_best_offers_lower_within_one_call_and_checked_sources_are_not_reprocessed(self):
        self.watch('OLD-MULTI', 'Mint dental floss', 'https://oldshop.com/products/multi', 150.0,
                   identifiers={'gtin': '0123456789012'})
        prices = {'shop-a.com': 100.0, 'shop-b.com': 120.0, 'shop-c.com': 80.0}
        findings = []
        def search(host, query, limit):
            return [{'url': f'https://{host}/products/mint', 'title': 'Mint dental floss'}]
        def fetcher(url, zipcode):
            host = url.split('/')[2]
            return _page(url, 'Mint dental floss', prices[host], identifiers={'gtin': '0123456789012'})
        summary = source_price_checks.check_new_sources(
            [{'host': host, 'categories': ['personal care']} for host in prices],
            path=self.path, search_shop=search, fetcher=fetcher, sender=Mock(),
            progress=lambda event: None)
        findings.extend(summary['findings'])
        self.assertEqual([finding['new_total'] for finding in findings], [100.0, 80.0])
        self.assertEqual(price_tracking.best_offer('OLD-MULTI', self.path)['total'], 80.0)
        search_again = Mock()
        repeat = source_price_checks.check_new_sources(
            [{'host': 'shop-a.com', 'categories': ['personal care']}], path=self.path,
            search_shop=search_again, fetcher=Mock(), sender=Mock(), progress=lambda event: None)
        search_again.assert_not_called()
        self.assertEqual((repeat['sources_checked'], repeat['products_checked']), (0, 0))

    def test_old_progress_schema_is_migrated_and_treated_as_completed(self):
        with closing(price_history.connect(self.path)) as db:
            db.execute('DROP TABLE source_check_progress')
            db.execute('CREATE TABLE source_check_progress (host TEXT NOT NULL, product_key TEXT NOT NULL, '
                       'checked_utc TEXT NOT NULL, PRIMARY KEY(host, product_key))')
            db.execute("INSERT INTO source_check_progress VALUES('newshop.com','OLD-1','2026-12-20T00:00:00+00:00')")
            db.commit()
        self.assertEqual(source_price_checks.checked_products('newshop.com', self.path), {'OLD-1'})
        with closing(price_history.connect(self.path)) as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(source_check_progress)')}
        self.assertTrue({'attempts', 'done'} <= columns)

    def test_watchlist_stress_bounded_batches_and_eventual_completion(self):
        points = []
        for index in range(36):
            points.append({
                'product_key': f'STRESS-{index}',
                'url': f'https://oldshop.com/products/stress-{index}',
                'title': f'Celadon Incense Burner {index}',
                'section': 'Stress', 'kind': price_history.KIND_ORIGINAL, 'vendor': 'oldshop.com',
                'item_price': 50.0, 'delivered_total': 50.0, 'quantity': 1, 'zipcode': '10001',
                'tax_rate': 0, 'shipping': None, 'currency': 'USD', 'verification_state': 'merchant',
                'identifiers': '', 'variants': {}, 'brand': '',
            })
        price_history.record_run(points, provider='fixture', source_name='fixture', path=self.path)
        sources = [{'host': f'shop{index}.com', 'categories': ['personal care']} for index in range(4)]
        hosts = {source['host'] for source in sources}
        calls = []
        def search(host, query, limit):
            calls.append((host, query))
            return []
        passes = 0
        while passes < 60:
            summary = source_price_checks.check_new_sources(
                sources, path=self.path, search_shop=search, fetcher=Mock(),
                sender=Mock(), progress=lambda event: None)
            passes += 1
            self.assertLessEqual(summary['products_checked'],
                                 source_price_checks.MAX_SOURCES * source_price_checks.MAX_PRODUCTS_PER_SOURCE)
            self.assertLessEqual(summary['sources_checked'], source_price_checks.MAX_SOURCES)
            if source_price_checks.checked_sources(self.path) == hosts:
                break
        self.assertEqual(source_price_checks.checked_sources(self.path), hosts)
        self.assertEqual(len(calls), 36 * len(sources))
        for host in hosts:
            self.assertEqual(len(source_price_checks.checked_products(host, self.path)), 36)
        self.assertLessEqual(passes, 60)


if __name__ == '__main__':
    unittest.main()
