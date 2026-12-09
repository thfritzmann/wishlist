"""The readiness CLI uses generated content and never exposes optional keys."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import readiness_diagnostics as diagnostic
import wishlist_app as app
import wishlist_browser as browser


class ReadinessDiagnosticTests(unittest.TestCase):
    def test_browser_fixture_uses_generated_content_and_releases_driver(self):
        class Driver:
            capabilities = {"browserName": "fake-chrome", "browserVersion": "test"}
            page_source = diagnostic.FIXTURE_HTML
            def get(self, url):
                self.url = url
            def execute_script(self, script):
                return "rendered"
        driver = Driver()
        with patch.object(browser._POOL, "acquire", return_value=driver), \
             patch.object(browser._POOL, "release") as release, \
             patch.object(browser, "shutdown") as shutdown:
            result = diagnostic.check_browser()
        self.assertTrue(result["ok"], result)
        self.assertTrue(driver.url.startswith("data:text/html"))
        self.assertTrue(result["javascript_ok"])
        self.assertTrue(result["structured_price_ok"])
        release.assert_called_once_with(driver, healthy=False)
        shutdown.assert_called_once()

    def test_browser_startup_failure_is_explicit_and_still_cleans_up(self):
        with patch.object(browser._POOL, "acquire", side_effect=browser.BrowserUnavailable("fixture missing browser")), \
             patch.object(browser._POOL, "release") as release, \
             patch.object(browser, "shutdown") as shutdown:
            result = diagnostic.check_browser()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "BrowserUnavailable")
        release.assert_not_called()
        shutdown.assert_called_once()

    def test_model_listing_keeps_optional_credential_out_of_report(self):
        with patch.object(app, "load_settings", return_value={"local_api_key": "fake-test-secret"}), \
             patch.object(app, "local_list_models", return_value=["mellum-fixture"]) as listing:
            result = diagnostic.check_model("http://user:fake-password@localhost:1235/v1?token=fake-query")
        self.assertTrue(result["ok"])
        self.assertEqual(result["base_url"], "http://localhost:1235/v1")
        self.assertNotIn("fake-", json.dumps(result))
        self.assertEqual(listing.call_args.args[1], "fake-test-secret")

    def test_completion_uses_exact_configured_model_and_local_runtime(self):
        import local_runtime
        with patch.object(app, "load_settings", return_value={"local_api_key": "fake-test-key"}), \
             patch.object(local_runtime, "run_chat", return_value="OK") as chat:
            result = diagnostic.check_completion("http://localhost:1235/v1", "mellum-fixture")
        self.assertTrue(result["ok"])
        self.assertNotIn("fake-test-key", json.dumps(result))
        self.assertEqual(chat.call_args.kwargs["endpoint"], "http://localhost:1235/v1/chat/completions")
        self.assertEqual(chat.call_args.kwargs["model"], "mellum-fixture")
        self.assertFalse(chat.call_args.kwargs["config"].tools_enabled)

    def test_completion_failure_does_not_echo_server_or_key(self):
        import local_runtime
        with patch.object(app, "load_settings", return_value={}), \
             patch.object(local_runtime, "run_chat", side_effect=local_runtime.LocalRuntimeError("capability", "fake-sensitive-detail")):
            result = diagnostic.check_completion("http://localhost:1235/v1", "mellum-fixture")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_kind"], "capability")
        self.assertNotIn("fake-sensitive-detail", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
