"""Fresh-process browser settings simulated without network or a GUI."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import headless


class HeadlessPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.browser = headless.app.wishlist_browser
        self.prior_override = self.browser._STATE['enabled']
        self.browser._STATE['enabled'] = None

    def tearDown(self):
        self.browser._STATE['enabled'] = self.prior_override

    def test_saved_preference_applied_before_research_and_environment_off_wins(self):
        for saved, environment, expected in ((False, {}, False), (True, {}, True), (True, {'WISHLIST_BROWSER': 'off'}, False)):
            with self.subTest(saved=saved, environment=environment), tempfile.TemporaryDirectory() as tmp:
                self.browser._STATE['enabled'] = None
                source = Path(tmp) / 'input.md'
                source.write_text('- [P](https://example.com/p/1)\n')
                args = headless.build_parser().parse_args(['--headless', '--input', str(source)])
                observed = []
                def research(*args, **kwargs):
                    observed.append(self.browser.enabled())
                    return '- [P](https://example.com/p/1)\n', []
                with patch.dict(os.environ, environment, clear=True), patch.object(headless.app, 'load_settings', return_value={'browser_enabled': saved}), patch.object(headless.app, 'run_public_web_research', side_effect=research), patch.object(headless.price_history, 'record_run', return_value={'points': 0, 'products': 0}), patch.object(headless, 'log'):
                    self.assertEqual(headless.run(args), 0)
                self.assertEqual(observed, [expected])

    def test_check_reports_effective_mode_without_database_or_browser_acquisition(self):
        args = headless.build_parser().parse_args(['--headless', '--input', 'not-read.md', '--check'])
        with patch.dict(os.environ, {}, clear=True), patch.object(headless.app, 'load_settings', return_value={'browser_enabled': False}), patch.object(headless.price_history, 'stats', side_effect=AssertionError('check should not open database')), patch.object(headless.price_history, 'default_db_path', return_value=Path('fixture-history.sqlite3')), patch.object(self.browser, 'fetch_html', side_effect=AssertionError('check should not acquire browser')), patch.object(headless, 'log') as log:
            self.assertEqual(headless.run(args), 0)
        self.assertIn('page_fetch=http', [call.args[0] for call in log.call_args_list])


if __name__ == '__main__':
    unittest.main()
