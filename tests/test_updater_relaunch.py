"""Update-helper launch contract and bundled artwork checks."""
import os
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_verification
import wishlist_app as app

ROOT = Path(__file__).resolve().parents[1]


class HelperLaunchContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config = patch.object(app, "config_path", return_value=self.root / "settings.json")
        config.start()
        self.addCleanup(config.stop)

    def test_windows_helper_hides_the_console_without_detaching_powershell(self):
        # DETACHED_PROCESS made powershell.exe exit with code 0 without running the
        # helper, so the app closed, nothing installed and nothing reopened.
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x8)
        self.assertFalse(app.update_helper_flags() & detached)

    def test_wait_for_helper_start_detects_the_first_log_line_and_times_out(self):
        log = self.root / "update.log"
        log.write_text("Installer helper started: C:\\Temp\\wishlist-setup-abc.exe\n", encoding="utf-8")
        self.assertTrue(app.wait_for_helper_start(log, "wishlist-setup-abc.exe", timeout=0.1))
        self.assertFalse(app.wait_for_helper_start(log, "wishlist-setup-other.exe", timeout=0.1))
        self.assertFalse(app.wait_for_helper_start(self.root / "missing.log", "anything", timeout=0.1))

    @unittest.skipUnless(os.name == "nt", "uses the Windows PowerShell installer helper")
    def test_helper_script_installs_silently_and_does_not_reopen_twice(self):
        setup = self.root / "wishlist-setup-guard.exe"
        setup.write_bytes(b"stub installer")
        captured = {}

        def fake_popen(args, **kwargs):
            captured["args"] = list(args)
            captured["flags"] = kwargs.get("creationflags", 0)
            helper = Path(args[args.index("-File") + 1])
            captured["script"] = helper.read_text(encoding="utf-8-sig")
            app.update_log_path().write_text(f"Installer helper started: {setup}\n", encoding="utf-8")
            return types.SimpleNamespace(pid=1)

        with patch.object(app.tempfile, "gettempdir", return_value=str(self.root)), \
             patch.object(app.subprocess, "Popen", side_effect=fake_popen):
            app.launch_installer_and_relaunch(setup, "v2.4.0")
        script = captured["script"]
        for expected in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS",
                         "Get-Process -Name 'WishlistResearcher'", "Setup reopened the app."):
            self.assertIn(expected, script)
        self.assertFalse(captured["flags"] & getattr(subprocess, "DETACHED_PROCESS", 0x8))
        self.assertEqual(app.read_pending_update().get("version"), "v2.4.0")

    @unittest.skipUnless(os.name == "nt", "uses the Windows PowerShell installer helper")
    def test_app_is_not_left_closing_when_the_helper_never_starts(self):
        setup = self.root / "wishlist-setup-silent.exe"
        setup.write_bytes(b"stub installer")
        with patch.object(app.tempfile, "gettempdir", return_value=str(self.root)), \
             patch.object(app.subprocess, "Popen"), \
             patch.object(app, "HELPER_START_TIMEOUT", 0.05):
            with self.assertRaisesRegex(RuntimeError, "helper did not start"):
                app.launch_installer_and_relaunch(setup, "v2.4.0")
        self.assertEqual(app.read_pending_update(), {})


class BundledArtworkTests(unittest.TestCase):
    def test_bundle_verification_requires_the_icon_assets(self):
        self.assertIn("assets/wishlist.ico", build_verification.RESOURCES)
        self.assertIn("assets/wishlist-48.png", build_verification.RESOURCES)

    def test_icon_assets_are_present_and_valid(self):
        data = (ROOT / "assets" / "wishlist.ico").read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", data, 0)
        self.assertEqual((reserved, kind), (0, 1))
        self.assertGreaterEqual(count, 6)
        for path in (ROOT / "assets" / "wishlist-48.png",
                     ROOT / "ios" / "Assets.xcassets" / "AppIcon.appiconset" / "AppIcon-1024.png"):
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        contents = ROOT / "ios" / "Assets.xcassets" / "AppIcon.appiconset" / "Contents.json"
        self.assertIn("AppIcon-1024.png", contents.read_text(encoding="utf-8"))

    def test_missing_artwork_never_breaks_window_creation(self):
        root = types.SimpleNamespace()
        with patch.object(app, "resource_path", side_effect=lambda name: ROOT / "missing" / name):
            app.apply_app_icon(root)


if __name__ == "__main__":
    unittest.main()
