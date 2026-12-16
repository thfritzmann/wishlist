"""Offline interval, immediate-alert and daily-report integration checks."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import price_history as history
import price_tracking as tracking
import telegram_format

NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
URL = 'https://shop.example/products/camera'


class TrackingUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'history.db'
        self.sender = Mock()
        self.settings = {'telegram_chat_id': 'test', 'telegram_notify': True,
                         'telegram_daily_summary': True, 'browser_enabled': False}
        self.addCleanup(patch.stopall)
        patch.object(tracking.notifications, 'load_secret', return_value='fake-token').start()
        patch.object(tracking.notifications, 'allowed_chat_ids', return_value={'test'}).start()

    def enroll(self, key='camera', title='Camera', url=URL):
        history.record_run([{'product_key': key, 'title': title, 'url': url, 'kind': 'original',
                             'item_price': 100, 'delivered_total': 100, 'currency': 'USD',
                             'verification_state': 'merchant'}], path=self.path)

    @staticmethod
    def facts(price, url=URL, **fields):
        return {'url': url, 'title': 'Camera', 'price_value': price, 'currency': 'USD',
                'availability': 'In stock', 'verification_state': 'merchant', **fields}

    def check(self, price=100, now=NOW, **options):
        return tracking.run_daily(path=self.path, settings=self.settings, now=now,
                                  sender=self.sender, fetcher=lambda url, zip: self.facts(price, url),
                                  catalog_stats=lambda: {}, **options)

    def test_drop_is_delivered_after_commit_before_next_product_fetch(self):
        self.enroll(title='A camera')
        self.enroll('camera2', 'B camera', URL + '2')
        order = []
        def fetch(url, zipcode):
            order.append(('fetch', url))
            return self.facts(80, url)
        def send(token, chat, text):
            order.append(('send', text))
            with closing(history.connect(self.path)) as db:
                self.assertEqual(db.execute('SELECT MIN(baseline_price) FROM watched_products').fetchone()[0], 80)
        result = tracking.run_daily(path=self.path, settings=self.settings, now=NOW, mode='hourly',
                                    sender=send, fetcher=fetch)
        self.assertEqual([kind for kind, _ in order], ['fetch', 'send', 'fetch', 'send'])
        self.assertEqual(result['notified'], 2)
        message = order[1][1]
        for text in ('Price DOWN', '-20.00%', 'Delivered estimate (1 unit(s))', 'Verified:', 'Stock: In stock', URL):
            self.assertIn(text, message)

    def test_hourly_repeat_has_no_duplicate_and_does_not_block_daily(self):
        self.enroll()
        self.assertEqual(self.check(80, mode='hourly')['notified'], 1)
        self.assertTrue(self.check(70, mode='hourly')['skipped'])
        self.assertEqual(tracking.status(self.path)['last_day'], '')
        self.assertEqual(tracking.list_tracked(path=self.path)[0]['last_check_day'], '')
        self.assertEqual(self.check(80, NOW + timedelta(hours=1), mode='hourly')['notified'], 0)
        daily = self.check(80, NOW + timedelta(hours=2))
        self.assertEqual(daily['attempted'], 1)
        self.assertTrue(daily['digest_sent'])
        self.assertEqual(tracking.status(self.path)['last_day'], NOW.date().isoformat())
        self.assertEqual(self.sender.call_count, 2)
        self.assertIn('1 down', self.sender.call_args.args[2])

    def test_increase_appears_in_once_daily_digest_with_site_and_check_counts(self):
        self.enroll()
        self.check(120, mode='hourly')
        self.sender.assert_not_called()
        result = tracking.run_daily(path=self.path, settings=self.settings, now=NOW,
                                    sender=self.sender, fetcher=lambda *a: self.facts(120),
                                    catalog_stats=lambda: {'total': 555, 'new_today': 15})
        self.assertTrue(result['digest_sent'])
        message = self.sender.call_args.args[2]
        for text in ('Shopping sites: 555; new today: 15', 'Price checks: 2; verified: 2; unavailable: 0',
                     '1 up; 0 down', 'UP: Camera', 'Original price: $100.00\nNew price: $120.00', URL):
            self.assertIn(text, message)
        self.check(120, force=True)
        self.assertEqual(self.sender.call_count, 1)

    def test_empty_watchlist_and_catalog_still_get_one_daily_report(self):
        result = self.check()
        self.assertEqual(result['attempted'], 0)
        self.assertTrue(result['digest_sent'])
        self.assertIn('Shopping sites: unavailable; new today: unavailable', self.sender.call_args.args[2])
        self.assertIn('Price checks: 0; verified: 0; unavailable: 0', self.sender.call_args.args[2])
        self.check(force=True)
        self.assertEqual(self.sender.call_count, 1)

    def test_changes_after_report_survive_into_next_report(self):
        self.enroll()
        self.check()
        self.sender.reset_mock()
        self.check(120, NOW + timedelta(hours=1), mode='hourly')
        self.sender.assert_not_called()
        self.check(120, NOW + timedelta(days=1))
        self.assertIn('1 up; 0 down', self.sender.call_args.args[2])
        self.assertIn(URL, self.sender.call_args.args[2])

    def test_uncertain_drop_and_digest_delivery_are_not_resent(self):
        self.enroll()
        self.sender.side_effect = OSError('uncertain delivery')
        self.assertEqual(self.check(80, mode='hourly')['errors'], 1)
        self.sender.reset_mock(side_effect=True)
        self.check(80, NOW + timedelta(hours=1), mode='hourly')
        self.sender.assert_not_called()
        with closing(history.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT state FROM tracking_events').fetchone()[0], 'failed')
        self.sender.side_effect = OSError('uncertain digest')
        self.assertEqual(self.check(80)['errors'], 1)
        self.sender.reset_mock(side_effect=True)
        self.check(80, force=True)
        self.sender.assert_not_called()
        with closing(history.connect(self.path)) as db:
            self.assertEqual(tracking._get(db, 'digest:' + NOW.date().isoformat())['state'], 'failed')

    def test_unverified_listing_is_counted_without_price_alert(self):
        self.enroll()
        result = tracking.run_daily(path=self.path, settings=self.settings, now=NOW, sender=self.sender,
                                    fetcher=lambda *a: self.facts(1, availability='Out of stock'),
                                    catalog_stats=lambda: {})
        self.assertEqual(result['changed'], 0)
        self.assertEqual(self.sender.call_count, 1)
        self.assertIn('verified: 0; unavailable: 1', self.sender.call_args.args[2])

    def test_manual_check_ignores_schedule_without_marking_daily_complete(self):
        self.enroll()
        with closing(history.connect(self.path)) as db, db:
            tracking._put(db, 'settings', {'enabled': False, 'time': '23:00'})
        self.assertEqual(self.check(80, mode='manual')['attempted'], 1)
        self.assertEqual(tracking.status(self.path)['last_day'], '')
        self.assertEqual(tracking.list_tracked(path=self.path)[0]['last_check_day'], '')

    def test_report_bounds_details_but_keeps_full_counts_and_omission_notice(self):
        event = dict(title='Camera', url=URL + '?' + 'x' * 700, price=80, old_price=100,
                     quantity=1, total=80, old_total=100)
        message = telegram_format.daily_message('2026-12-12',
                    {'checked': 100, 'verified': 100, 'up': 0, 'down': 100, 'changes': [event] * 50}, {})
        self.assertLessEqual(len(message), 3600)
        self.assertIn('0 up; 100 down', message)
        shown = message.count('DOWN: Camera')
        self.assertIn(f'And {100 - shown} more price change(s) in History.', message)

    def test_verified_same_offer_enrolls_separately_and_alerts_on_its_own_url(self):
        self.enroll()
        other = 'https://other.example/products/camera?color=red'
        identity = {'gtin13': '1234567890123'}
        history.record_run([{'product_key': 'camera', 'origin_key': 'camera', 'kind': 'same',
                             'title': 'Other camera', 'url': other, 'item_price': 50, 'delivered_total': 100,
                             'quantity': 2, 'currency': 'USD', 'verification_state': 'merchant',
                             'identifiers': identity, 'variants': {'color': 'red'}}], path=self.path)
        watches = tracking.list_tracked(path=self.path)
        self.assertEqual({row['url'] for row in watches}, {URL, other})
        self.assertEqual(len({row['key'] for row in watches}), 2)
        def fetch(url, zipcode):
            return self.facts(40, other, identifiers=identity, variants={'color': 'red'}) if url == other else self.facts(100)
        tracking.run_daily(path=self.path, settings=self.settings, now=NOW, mode='hourly',
                           fetcher=fetch, sender=self.sender)
        self.assertEqual(self.sender.call_count, 1)
        self.assertIn(other, self.sender.call_args.args[2])
        self.assertIn('Delivered estimate (2 unit(s))', self.sender.call_args.args[2])

    def test_mixed_delivered_drop_is_drained_immediately_before_next_fetch(self):
        self.enroll(title='A camera')
        self.enroll('camera2', 'B camera', URL + '2')
        with closing(history.connect(self.path)) as db, db:
            db.execute("UPDATE watched_products SET baseline_total=200 WHERE product_key='camera'")
        order = []
        def fetch(url, zipcode):
            order.append('fetch')
            return self.facts(110 if url == URL else 100, url)
        def send(token, chat, text):
            order.append('send')
            self.assertIn('mixed change: item UP, delivered DOWN', text)
            self.assertIn(URL, text)
        tracking.run_daily(path=self.path, settings=self.settings, now=NOW, mode='hourly',
                           fetcher=fetch, sender=send)
        self.assertEqual(order, ['fetch', 'send', 'fetch'])

    def test_drop_formatter_handles_both_mixed_directions_and_invalid_total(self):
        data = dict(title='Camera', url=URL, old_price=100, price=80,
                    old_total=100, total=120, quantity=1)
        self.assertTrue(telegram_format.is_drop(data))
        self.assertIn('mixed change: item DOWN, delivered UP', telegram_format.price_message(data))
        self.assertFalse(telegram_format.is_drop({**data, 'price': 110, 'total': None}))
        message = telegram_format.daily_message('2026-12-12', {},
                    {'total_sites': 600, 'new_sites': 40, 'new_24h': 7, 'categories': {}})
        self.assertIn('Shopping sites: 600; added in 24h: 7', message)


if __name__ == '__main__':
    unittest.main()
