"""Window chrome: screen-aware geometry, native window icon and bottom-anchored controls."""
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "wishlist_app.py").read_text(encoding="utf-8")


class WindowGeometryTests(unittest.TestCase):
    def geometry(self, screen):
        match = re.fullmatch(r"(\d+)x(\d+)\+(\d+)\+(\d+)", app.initial_window_geometry(*screen))
        self.assertIsNotNone(match, "geometry should carry size and position")
        return tuple(map(int, match.groups()))

    def test_geometry_stays_on_screen_and_keeps_room_for_the_research_panes(self):
        for screen in ((2048, 1152), (2560, 1440), (1366, 768)):
            with self.subTest(screen=screen):
                width, height, x, y = self.geometry(screen)
                self.assertGreaterEqual(width, 920)
                self.assertGreaterEqual(height, 720)
                self.assertLessEqual(x + width, screen[0])
                self.assertLessEqual(y + height, screen[1])
                if screen[1] >= 900:
                    self.assertLessEqual(y + height, screen[1] - 60)  # clear of the taskbar


class NativeIconTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "wm iconbitmap is the Windows window-icon path")
    def test_windows_icon_is_set_with_a_positional_ico_path(self):
        calls = []

        class FakeRoot:
            def iconbitmap(self, *args, **kwargs):
                calls.append((args, kwargs))

        app.apply_app_icon(FakeRoot())
        self.assertTrue(calls, "the window icon must be applied")
        icon = str(ROOT / "assets" / "wishlist.ico")
        # iconphoto and iconbitmap(default=...) alone left the Tk feather icon in place.
        self.assertEqual(calls[0], ((icon,), {}))
        self.assertEqual(calls[1], ((), {"default": icon}))


class WindowsIdentityTests(unittest.TestCase):
    """Explicit taskbar identity and icon-cache refresh after an in-place update."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings_path = Path(temporary.name) / "settings.json"
        config = patch.object(app, "config_path", return_value=self.settings_path)
        config.start()
        self.addCleanup(config.stop)

    @staticmethod
    def fake_shell():
        calls = []

        def set_app_id(value):
            calls.append(("app_id", value))
            return 0

        def sh_change_notify(event, flags, item1, item2):
            calls.append(("refresh", event, flags))

        shell32 = types.SimpleNamespace(
            SetCurrentProcessExplicitAppUserModelID=set_app_id,
            SHChangeNotify=sh_change_notify,
        )
        return calls, types.SimpleNamespace(shell32=shell32)

    @unittest.skipUnless(os.name == "nt", "uses the Windows shell API")
    def test_windows_identity_refreshes_the_icon_cache_once_per_version(self):
        calls, windll = self.fake_shell()
        with patch("ctypes.windll", windll), patch.object(app, "load_version", return_value="2.4.2"):
            app.configure_windows_identity()
            app.configure_windows_identity()
        self.assertIn(("app_id", app.APP_USER_MODEL_ID), calls)
        # SHCNE_ASSOCCHANGED with SHCNF_IDLIST | SHCNF_FLUSHNOWAIT invalidates the shell
        # icon cache, which otherwise keeps the previous build's taskbar icon.
        self.assertEqual([call for call in calls if call[0] == "refresh"],
                         [("refresh", 0x08000000, 0x2000)])
        self.assertEqual(app.load_settings().get(app.SHELL_ICON_VERSION_KEY), "2.4.2")

    @unittest.skipUnless(os.name == "nt", "uses the Windows shell API")
    def test_a_new_version_after_an_update_refreshes_the_icon_cache_again(self):
        calls, windll = self.fake_shell()
        for version in ("2.4.2", "2.4.3"):
            with patch("ctypes.windll", windll), patch.object(app, "load_version", return_value=version):
                app.configure_windows_identity()
        self.assertEqual(len([call for call in calls if call[0] == "refresh"]), 2)

    @unittest.skipUnless(os.name == "nt", "uses the Windows shell API")
    def test_missing_shell_api_never_breaks_startup(self):
        class FailingShell32:
            def __getattr__(self, name):
                raise OSError("shell32 unavailable")

        with patch("ctypes.windll", types.SimpleNamespace(shell32=FailingShell32())), \
             patch.object(app, "load_version", return_value="2.4.2"):
            app.configure_windows_identity()

    def test_identity_is_configured_before_the_window_exists(self):
        self.assertIn("configure_windows_identity()\n    root = tk.Tk()", SOURCE)

    def test_installer_shortcuts_share_the_app_user_model_id(self):
        installer = (ROOT / "installer" / "wishlist_researcher.iss").read_text(encoding="utf-8")
        self.assertIn(f'#define AppUserModelID "{app.APP_USER_MODEL_ID}"', installer)
        self.assertEqual(installer.count('AppUserModelID: "{#AppUserModelID}"'), 2)
        self.assertIn("ChangesAssociations=yes", installer)


class BottomAnchoredControlsTests(unittest.TestCase):
    def test_footer_and_research_actions_are_anchored_before_the_expanding_widgets(self):
        notebook_pack = SOURCE.index('self.notebook.pack(fill="both", expand=True)')
        self.assertLess(SOURCE.index('footer.pack(side="bottom"'), notebook_pack)
        panes = SOURCE.index("panes = ttk.Panedwindow(self.research_tab")
        self.assertLess(SOURCE.index('actions.pack(side="bottom"'), panes)
        self.assertLess(SOURCE.index('self.research_progress.pack(side="bottom"'), panes)


if __name__ == "__main__":
    unittest.main()
