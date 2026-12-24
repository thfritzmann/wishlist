"""Daily checks are fully offline: fake merchant facts and fake Telegram sender."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from contextlib import closing
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import price_history as ph
import price_tracking as tracking
import scheduler
import headless

URL = 'https://shop.example/products/camera'
NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


def facts(price=100, **kwargs):
    return {'url': URL, 'title': 'Camera', 'price_value': price, 'currency': 'USD',
            'availability': 'In stock', 'verification_state': 'merchant', **kwargs}


class TrackingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'history.db'
        self.sender = Mock()
        self.settings = {'telegram_chat_id': 'test', 'telegram_notify': True, 'browser_enabled': False}
        self.addCleanup(patch.stopall)
        patch.object(tracking.notifications, 'load_secret', return_value='fake-token').start()
        patch.object(tracking.notifications, 'allowed_chat_ids', return_value={'test'}).start()

    def enroll(self, **kwargs):
        point = {'product_key': 'camera', 'url': URL, 'title': 'Camera', 'kind': 'original',
                 'item_price': None, 'delivered_total': None, 'currency': 'USD', 'reenroll': True, **kwargs}
        ph.record_run([point], path=self.path)

    def run_check(self, price=100, now=NOW, **kwargs):
        return tracking.run_daily(path=self.path, settings=self.settings, now=now,
                                  sender=self.sender, fetcher=lambda *args: facts(price, **kwargs))

    def test_unpriced_enrollment_baseline_then_daily_down_up_and_idempotence(self):
        self.enroll()
        self.assertEqual(len(tracking.list_tracked('cam', self.path)), 1)
        self.assertIsNone(tracking.list_tracked(path=self.path)[0]['latest_total'])
        self.assertEqual(self.run_check()['changed'], 0)
        self.assertTrue(self.run_check(1)['skipped'])
        self.assertEqual(self.run_check(80, NOW+timedelta(days=1))['notified'], 1)
        self.assertIn('Price DOWN', self.sender.call_args.args[2])
        self.assertEqual(self.run_check(120, NOW+timedelta(days=2))['notified'], 1)
        self.assertIn('Price UP', self.sender.call_args.args[2])
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(tracking.status(self.path)['last_day'], '2026-12-12')

    def test_rejected_stale_positive_out_of_stock_unknown_and_wrong_identity_preserve_baseline(self):
        self.enroll(item_price=100, delivered_total=100, verification_state='merchant')
        for index, bad in enumerate(({'price_status': 'rejected'}, {'price_status': 'ambiguous'}, {'price_status': 'unverified'},
                                     {'availability': 'Out of stock'}, {'verification_state': 'lead'},
                                     {'is_product': False}, {'url': 'https://shop.example/products/hose'})):
            result = self.run_check(1, NOW+timedelta(days=index), **bad)
            self.assertEqual(result['changed'], 0)
            self.assertEqual(result['errors'], 1)
            self.assertEqual(tracking.list_tracked(path=self.path)[0]['item_price'], 100)
        self.sender.assert_not_called()

    def test_context_changes_reset_comparison_and_partial_baseline_is_not_a_drop(self):
        self.enroll(item_price=100, delivered_total=100, verification_state='merchant')
        self.enroll(quantity=2, tax_rate=10)
        self.assertIsNone(tracking.list_tracked(path=self.path)[0]['latest_total'])
        result = self.run_check(100)
        self.assertEqual(result['changed'], 0)
        self.assertEqual(tracking.list_tracked(path=self.path)[0]['latest_total'], 220)
        self.enroll(quantity=1, item_price=100, delivered_total=None, verification_state='merchant')
        result = self.run_check(90, NOW+timedelta(days=1))
        self.assertEqual(result['changed'], 0)
        self.sender.assert_not_called()

    def test_remove_during_fetch_prevents_resurrection_and_reresearch_can_reenroll(self):
        self.enroll(item_price=100, delivered_total=100, verification_state='merchant')
        def fetch(*args):
            tracking.remove_tracked(['camera'], self.path)
            return facts(50)
        result = tracking.run_daily(path=self.path, settings=self.settings, now=NOW, fetcher=fetch, sender=self.sender)
        self.assertEqual(result['changed'], 0)
        self.assertEqual(tracking.list_tracked(path=self.path), [])
        with closing(ph.connect(self.path)) as db, db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM points').fetchone()[0], 0)
        self.enroll()
        self.assertEqual(len(tracking.list_tracked(path=self.path)), 1)
        self.sender.assert_not_called()

    def test_reresearch_reliable_variant_identity_replaces_old_context_without_false_alert(self):
        identity = {'gtin13': '1234567890123'}
        self.enroll(item_price=100, delivered_total=100, verification_state='merchant',
                    title='Camera Red', identifiers=identity, variants={'color': 'red'})
        self.enroll(item_price=80, delivered_total=80, verification_state='merchant',
                    title='Camera Blue', identifiers=identity, variants={'color': 'blue'})
        watch = tracking.list_tracked(path=self.path)[0]
        self.assertEqual(json.loads(watch['identity_json'])['variants'], {'color': 'blue'})
        result = self.run_check(80, title='Camera Blue', identifiers=identity, variants={'color': 'blue'})
        self.assertEqual(result['errors'], 0)
        self.assertEqual(result['changed'], 0)
        self.sender.assert_not_called()

    def test_concurrent_run_and_force_cannot_bypass_active_lease(self):
        self.enroll()
        nested = []
        def fetch(*args):
            nested.append(tracking.run_daily(force=True, path=self.path, settings=self.settings, now=NOW, fetcher=Mock(side_effect=AssertionError('duplicate fetch'))))
            return facts()
        tracking.run_daily(path=self.path, settings=self.settings, now=NOW, fetcher=fetch, sender=self.sender)
        self.assertTrue(nested[0]['skipped'])
        self.assertIn('already running', nested[0]['status'])

    def test_expired_lease_restart_and_per_product_resume(self):
        self.enroll()
        self.run_check()
        with closing(ph.connect(self.path)) as db, db:
            tracking._put(db, 'last_day', '')
            tracking._put(db, 'lease', {'owner': 'crashed', 'until': (NOW-timedelta(minutes=1)).isoformat()})
        fetch = Mock(side_effect=AssertionError('completed product must not be rechecked'))
        result = tracking.run_daily(path=self.path, settings=self.settings, now=NOW, fetcher=fetch, sender=self.sender)
        self.assertEqual(result['attempted'], 0)
        fetch.assert_not_called()

    def test_disabled_and_before_time_are_skipped_and_force_is_explicit(self):
        self.enroll()
        with closing(ph.connect(self.path)) as db, db:
            tracking._put(db, 'settings', {'enabled': True, 'time': '13:00'})
        self.assertTrue(self.run_check()['skipped'])
        with closing(ph.connect(self.path)) as db, db:
            tracking._put(db, 'settings', {'enabled': False, 'time': '07:00'})
        self.assertTrue(self.run_check()['skipped'])
        result = tracking.run_daily(force=True, path=self.path, settings=self.settings, now=NOW, fetcher=lambda *args: facts(), sender=self.sender)
        self.assertEqual(result['attempted'], 1)

    def test_notify_off_and_disallowed_chat_never_send_and_failed_send_does_not_lose_baseline(self):
        self.enroll(item_price=100, delivered_total=100, verification_state='merchant')
        self.settings['telegram_notify'] = False
        self.run_check(80)
        self.settings.update(telegram_notify=True, telegram_chat_id='wrong-chat')
        self.run_check(70, NOW+timedelta(days=1))
        self.sender.assert_not_called()
        self.settings['telegram_chat_id'] = 'test'
        self.sender.side_effect = OSError('fake transport failure')
        self.assertEqual(self.run_check(60, NOW+timedelta(days=2))['errors'], 1)
        self.assertEqual(tracking.list_tracked(path=self.path)[0]['item_price'], 60)
        self.sender.reset_mock(side_effect=True)
        self.run_check(60, NOW+timedelta(days=3))
        self.sender.assert_not_called()

    def test_legacy_migration_unpriced_baseline_and_tombstone_are_durable(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(ph.SCHEMA)
            db.execute("INSERT INTO points(run_id,captured_at,product_key,url,title,kind,item_price,delivered_total) VALUES('legacy','2026-12-01','old',?,'Old camera','original',100,100)", (URL,))
        self.assertEqual(tracking.list_tracked(path=self.path)[0]['key'], 'old')
        self.assertIsNone(tracking.list_tracked(path=self.path)[0]['latest_total'])
        tracking.remove_tracked(['old'], self.path)
        self.assertEqual(tracking.list_tracked(path=self.path), [])

    def test_record_best_offer_updates_status_without_touching_tracked_price(self):
        self.enroll(item_price=100, delivered_total=100, verification_state='merchant')
        self.assertIsNone(tracking.best_offer('camera', self.path))
        self.assertEqual(tracking.best_offers(self.path), {})
        tracking.record_best_offer('camera', total=88.5, host='newshop.com',
                                   url='https://newshop.com/p/camera',
                                   status='Best found: $88.50 at newshop.com',
                                   path=self.path)
        tracking.record_best_offer('other', total=12, host='b.example',
                                   url='https://b.example/x', path=self.path)
        row = tracking.list_tracked('camera', self.path)[0]
        self.assertEqual(row['status'], 'Best found: $88.50 at newshop.com')
        self.assertEqual(row['item_price'], 100)
        self.assertEqual(row['baseline_total'], 100)
        self.assertEqual(tracking.best_offer('camera', self.path),
                         {'total': 88.5, 'host': 'newshop.com', 'url': 'https://newshop.com/p/camera'})
        with closing(ph.connect(self.path)) as db, db:
            db.execute("INSERT INTO tracking_state(key, value) VALUES('best_offer:bad', '{not json')")
            db.execute("INSERT INTO tracking_state(key, value) VALUES('best_offer:list', '[1,2]')")
        offers = tracking.best_offers(self.path)
        self.assertEqual(offers, {
            'camera': {'total': 88.5, 'host': 'newshop.com', 'url': 'https://newshop.com/p/camera'},
            'other': {'total': 12.0, 'host': 'b.example', 'url': 'https://b.example/x'}})
        tracking.record_best_offer('camera', total=70, host='newshop.com',
                                   url='https://newshop.com/p/camera',
                                   status='Best found: $70.00 at newshop.com', path=self.path)
        self.assertEqual(tracking.best_offer('camera', self.path)['total'], 70.0)
        self.assertEqual(tracking.list_tracked('camera', self.path)[0]['status'],
                         'Best found: $70.00 at newshop.com')
        tracking.record_best_offer('removed-product', total=5, host='x.example',
                                   url='https://x.example/p', status='ignored', path=self.path)
        self.assertEqual(tracking.list_tracked(path=self.path)[0]['status'],
                         'Best found: $70.00 at newshop.com')

    def test_clear_removes_all_tracked_products_observations_and_offer_state(self):
        self.enroll(item_price=100, delivered_total=100, verification_state='merchant')
        tracking.record_best_offer('camera', total=88.5, host='newshop.com',
                                   url='https://newshop.com/p/camera', path=self.path)
        with closing(ph.connect(self.path)) as db, db:
            db.execute("INSERT INTO source_check_progress(host,product_key,checked_utc) VALUES('newshop.com','camera','2026-12-10T00:00:00+00:00')")
            db.execute("INSERT INTO tracking_events(id,product_key,payload) VALUES('event-1','camera','{}')")
        self.assertEqual(len(tracking.list_tracked(path=self.path)), 1)
        self.assertTrue(tracking.best_offers(path=self.path))
        ph.clear(self.path)
        self.assertEqual(tracking.list_tracked(path=self.path), [])
        self.assertEqual(ph.products(self.path), [])
        self.assertEqual(ph.stats(self.path)['points'], 0)
        self.assertEqual(ph.stats(self.path)['runs'], 0)
        self.assertEqual(tracking.best_offers(path=self.path), {})
        with closing(ph.connect(self.path)) as db, db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM source_check_progress').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tracking_events').fetchone()[0], 0)
        self.enroll()
        self.assertEqual(len(tracking.list_tracked(path=self.path)), 1)
        self.assertEqual(tracking.best_offers(path=self.path), {})

    def test_tracking_check_cli_does_not_mutate_fetch_or_send(self):
        args = headless.build_parser().parse_args(['--headless', '--track-history', '--check'])
        with patch.dict(os.environ, {'WISHLIST_HISTORY_DB': str(self.path)}), patch.object(tracking, 'run_daily', side_effect=AssertionError('no tracking on check')), patch('builtins.print'):
            self.assertEqual(headless.run(args), 0)
        self.assertFalse(self.path.exists())

    def test_windows_tracking_xml_preserves_shell_metacharacters_as_data(self):
        captured = []
        def schtasks(args):
            captured.append((args, Path(args[args.index('/XML')+1]).read_bytes()))
            return Mock(returncode=0)
        exe = r'C:\Apps & Stuff\100%\WishlistResearcher.exe'
        prefix = [r'C:\source & (local)\wishlist_app.py']
        with patch.object(scheduler, 'is_windows', return_value=True), patch.object(scheduler, '_schtasks', side_effect=schtasks), patch.dict(os.environ, {'USERNAME': 'test', 'USERDOMAIN': 'PC'}):
            scheduler.configure_tracking_task(exe, prefix, '07:15')
        root = ET.fromstring(captured[0][1])
        ns = {'t': 'http://schemas.microsoft.com/windows/2004/02/mit/task'}
        self.assertEqual(root.find('.//t:Command', ns).text, exe)
        args = root.find('.//t:Arguments', ns).text
        self.assertIn('source & (local)', args)
        self.assertIn('--headless --track-history', args)
        self.assertNotIn('cmd /c', args)


if __name__ == '__main__':
    unittest.main()
