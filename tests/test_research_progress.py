"""Real counters, legacy callbacks and Tk lifecycle without network or Tk root."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import price_history
import price_tracking
import wishlist_app as app
from research_progress import ProgressUpdate, ProgressView
from test_similar_history_ui import Widget, Value
from test_similar_products import floss, missing, SOURCE


class ProgressTests(unittest.TestCase):
    def test_structured_event_stays_compatible_with_text_callbacks(self):
        event = ProgressUpdate('Checking', stage='listings', completed=8, total=3)
        self.assertIsInstance(event, str)
        self.assertEqual(str(event), 'Checking')
        self.assertEqual(event.snapshot()['completed'], 3)

    def test_view_switches_between_known_unknown_and_all_terminal_states(self):
        with patch.object(app.ttk, 'Frame', Widget), patch.object(app.ttk, 'Label', Widget), \
             patch.object(app.ttk, 'Progressbar', Widget), patch.object(app.tk, 'StringVar', Value):
            view = ProgressView(Widget(), 'Ready')
        view.update(ProgressUpdate('2/4', completed=2, total=4))
        self.assertEqual(view.bar.options['value'], 50)
        view.update('Waiting for Mellum')
        self.assertEqual(view.bar.options['mode'], 'indeterminate')
        starts = sum(call[0] == 'start' for call in view.bar.calls)
        view.update('Still waiting')
        self.assertEqual(sum(call[0] == 'start' for call in view.bar.calls), starts)
        for state in ['error', 'skipped', 'cancelled']:
            view.finish(state, state=state)
            self.assertFalse(view.spinning)
            self.assertEqual(view.bar.options['value'], 0)
        view.finish('Done')
        self.assertEqual(view.bar.options['value'], 100)
        view.update(ProgressUpdate('Empty', total=0, completed=0, state='complete'))
        self.assertEqual(view.bar.options['value'], 0)

    def test_discovery_reports_attempts_not_fake_time_percentage(self):
        page = floss(1)
        events = []
        with patch.object(app, 'duckduckgo_search', return_value=[{'url': page['url']}]), \
             patch.object(app, 'fetch_product_page', return_value=page):
            app.find_similar_products(SOURCE, 'Dental floss', original_evidence=missing(), progress=events.append)
        searches = [event for event in events if event.stage == 'search']
        self.assertEqual([event.completed for event in searches], [0, 1, 2, 3])
        listing = [event for event in events if event.stage == 'listings']
        self.assertEqual(listing[-1].completed, listing[-1].total)
        self.assertEqual(listing[-1].total, 1)

    def test_history_counts_failed_and_removed_attempts_and_skips_without_fetch(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / 'history.db'
            for index in range(3):
                price_history.record_run([dict(product_key=str(index), title=str(index),
                    url=f'https://merchant.example/products/floss-{index}', kind='original')], path=db)
            events = []
            def fetch(url, zipcode):
                if url.endswith('-0'):
                    raise OSError('Offline fixture')
                if url.endswith('-1'):
                    price_tracking.remove_tracked(['1'], path=db)
                return dict(floss(3), url=url)
            settings = dict(browser_enabled=False, telegram_notify=False)
            now = datetime(2026, 12, 12, 15, tzinfo=timezone.utc)
            with patch.object(price_tracking.notifications, 'load_secret', return_value=''):
                result = price_tracking.run_daily(path=db, settings=settings, now=now,
                    fetcher=fetch, progress=events.append)
                self.assertEqual((result['attempted'], result['errors']), (3, 1))
                history = [event for event in events if event.stage == 'history' and event.total == 3]
                self.assertEqual([event.completed for event in history], [0, 0, 1, 1, 2, 2, 3, 3])
                self.assertEqual(events[-1].state, 'complete')
                fetcher = Mock(side_effect=AssertionError('Already checked'))
                events.clear()
                result = price_tracking.run_daily(path=db, settings=settings, now=now,
                    fetcher=fetcher, progress=events.append)
                self.assertTrue(result['skipped'])
                self.assertEqual(events[-1].state, 'skipped')
                fetcher.assert_not_called()

    def test_empty_history_finishes_without_one_hundred_percent_price_claim(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(price_tracking.notifications, 'load_secret', return_value=''):
            events = []
            price_tracking.run_daily(force=True, path=Path(folder)/'history.db',
                settings=dict(browser_enabled=False), progress=events.append)
        self.assertEqual(events[-1].snapshot(), dict(message='Checked 0; 0 changed; 0 Telegram alerts; 0 errors.',
            stage='history', completed=0, total=0, state='complete'))
