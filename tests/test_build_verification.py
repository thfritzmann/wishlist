"""Build-verification contract without browsers, model calls, or credentials."""
import json
import contextlib
import io
import os
import re
from pathlib import Path
import sys
import tempfile
import textwrap
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_verification as checker
import local_runtime
import readiness_diagnostics
import wishlist_app as app


class BuildVerificationTests(unittest.TestCase):
    def test_release_waits_for_desktop_and_attaches_matching_iphone_artifact(self):
        workflows = Path(__file__).resolve().parents[1] / '.github' / 'workflows'
        release = (workflows / 'release.yml').read_text()
        iphone = (workflows / 'iphone.yml').read_text()
        gate = re.search(r'^  release:\n    needs: \[([^\]]+)\]', release, re.MULTILINE)
        self.assertIsNotNone(gate)
        # The macOS runner queue must never hold the desktop release hostage.
        self.assertEqual({job.strip() for job in gate.group(1).split(',')}, {'build'})
        self.assertNotIn('  iphone:\n', release)
        self.assertIn('Wishlist-iPhone-SideStore', release)
        self.assertIn("if [ \"$sha\" = \"${GITHUB_SHA}\" ]", release)
        self.assertIn('actions: read', release)
        self.assertIn('workflow_call:', iphone)
        self.assertNotIn('action-gh-release', iphone)
        self.assertNotIn('tags:', iphone)
        self.assertIn('sha256sum "${files[@]}" > SHA256SUMS.txt', release)
        self.assertIn('merge-multiple: true', release)

    def fixture(self, root):
        for name in checker.RESOURCES:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("2.1.2" if name == "VERSION" else "fixture resource", encoding="utf-8")
        manager = root / "selenium-manager.exe"
        manager.write_bytes(b"packaged-binary-fixture")
        return manager

    def test_missing_resource_writes_failure_report_without_settings_or_network(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manager = self.fixture(root)
            (root / "research_pipeline.md").unlink()
            report = root / "reports" / "build.json"
            with patch.object(sys, "_MEIPASS", str(root), create=True), \
                 patch.object(checker, "_core_modules", return_value=["local_runtime", "option_research"]), \
                 patch.object(checker, "_selenium_manager_path", return_value=manager), \
                 patch.object(app, "load_settings", side_effect=AssertionError("settings forbidden")), \
                 patch.object(local_runtime, "open_request", side_effect=AssertionError("network forbidden")):
                status = checker.main(["--verify-build", "--report", str(report)])
            result = json.loads(report.read_text())
            self.assertEqual(status, 2)
            self.assertFalse(result["ok"])
            self.assertFalse(result["resources"]["research_pipeline.md"]["ok"])
            self.assertFalse(result["model_calls"])
            self.assertFalse(result["settings_read"])

    def test_complete_bundle_succeeds_and_browser_failure_blocks_release_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manager = self.fixture(root)
            for browser, expected in ((False, 0), (True, 2)):
                with self.subTest(browser=browser), \
                     patch.object(sys, "_MEIPASS", str(root), create=True), \
                     patch.object(sys, "frozen", True, create=True), \
                     patch.object(checker, "_core_modules", return_value=["local_runtime"]), \
                     patch.object(checker, "_selenium_manager_path", return_value=manager), \
                     patch.object(readiness_diagnostics, "check_browser", return_value={"ok": False, "startup_ok": False}) as fixture:
                    report = root / f"report-{browser}.json"
                    self.assertEqual(checker.main(["--verify-build", "--report", str(report)] + (["--browser"] if browser else [])), expected)
                    result = json.loads(report.read_text())
                    self.assertEqual(result["ok"], not browser)
                    self.assertTrue(result["frozen"])
                    self.assertEqual(result["version"], "2.1.2")
                    self.assertEqual(fixture.call_count, int(browser))

    def test_missing_core_dependency_and_manager_are_reported_as_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            with patch.object(sys, "_MEIPASS", str(root), create=True), \
                 patch.object(checker, "_core_modules", side_effect=ImportError("fixture dependency")), \
                 patch.object(checker, "_selenium_manager_path", return_value=root / "missing-manager.exe"):
                result = checker.verify()
            self.assertFalse(result["ok"])
            self.assertFalse(result["core_imports"]["ok"])
            self.assertEqual(result["core_imports"]["detail"], "fixture dependency")
            self.assertFalse(result["selenium_manager"]["ok"])

    def test_app_routes_verification_before_gui_or_settings(self):
        arguments = ["--verify-build", "--report", "fixture-report.json", "--browser"]
        with patch.object(sys, "argv", ["WishlistResearcher.exe"] + arguments), \
             patch.object(checker, "main", return_value=2) as verify, \
             patch.object(app.tk, "Tk", side_effect=AssertionError("GUI forbidden")), \
             patch.object(app, "load_settings", side_effect=AssertionError("settings forbidden")):
            with self.assertRaises(SystemExit) as exit_status:
                app.main()
        self.assertEqual(exit_status.exception.code, 2)
        verify.assert_called_once_with(arguments)

    def test_package_workflow_prints_failure_json_before_propagating_exit_status(self):
        workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "package-check.yml"
        source = workflow.read_text()
        block = source.split("      - name: Verify frozen resources and imports\n", 1)[1].split("        run: |\n", 1)[1].split("      - name:", 1)[0]
        code = textwrap.dedent(block)
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "wishlist-linux-build.json"
            report.write_text(json.dumps({"ok": False, "core_imports": {"error_type": "ImportError", "detail": "fixture dependency"}}))
            output = io.StringIO()
            with patch.dict(os.environ, {"RUNNER_TEMP": directory}), \
                 patch("subprocess.run", return_value=types.SimpleNamespace(returncode=2)), \
                 contextlib.redirect_stdout(output):
                with self.assertRaises(SystemExit) as status:
                    exec(compile(code, str(workflow), "exec"), {})
            self.assertEqual(status.exception.code, 2)
            self.assertIn('"error_type": "ImportError"', output.getvalue())
            self.assertIn("fixture dependency", output.getvalue())

    def test_manager_uses_selenium_resolver_for_current_and_legacy_platform_layouts(self):
        import selenium
        from selenium.webdriver.common.selenium_manager import SeleniumManager

        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "selenium"
            package.mkdir()
            for layout in ("linux-x86_64", "linux-arm64", "linux"):
                with self.subTest(layout=layout):
                    binary = package / "webdriver" / "common" / layout / "selenium-manager"
                    binary.parent.mkdir(parents=True, exist_ok=True)
                    binary.write_bytes(b"bundled-manager-fixture")
                    with patch.object(selenium, "__file__", str(package / "__init__.py")), \
                         patch.object(SeleniumManager, "_get_binary", return_value=binary, create=True) as resolve, \
                         patch("subprocess.run", side_effect=AssertionError("manager execution forbidden")):
                        self.assertEqual(checker._selenium_manager_path(), binary.resolve())
                    resolve.assert_called_once_with()

    def test_external_manager_override_cannot_mask_missing_bundled_manager(self):
        import selenium
        from selenium.webdriver.common.selenium_manager import SeleniumManager

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "selenium"
            package.mkdir()
            external = root / "external-manager"
            external.write_bytes(b"external-binary-fixture")
            with patch.object(selenium, "__file__", str(package / "__init__.py")), \
                 patch.dict(os.environ, {"SE_MANAGER_PATH": str(external)}), \
                 patch.object(SeleniumManager, "_get_binary", return_value=external, create=True), \
                 patch("subprocess.run", side_effect=AssertionError("manager execution forbidden")):
                with self.assertRaisesRegex(ValueError, "bundled inside the selenium package"):
                    checker._selenium_manager_path()


if __name__ == "__main__":
    unittest.main()
