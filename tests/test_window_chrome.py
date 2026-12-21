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

    def test_geometry_never_exceeds_a_small_remote_session_screen(self):
        for screen in ((1024, 768), (800, 600), (640, 480)):
            with self.subTest(screen=screen):
                width, height, x, y = self.geometry(screen)
                self.assertLessEqual(width, screen[0])
                self.assertLessEqual(height, screen[1])
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(x + width, screen[0])
                self.assertLessEqual(y + height, screen[1])

    def test_parse_window_geometry_reads_size_and_position_and_rejects_bad_input(self):
        self.assertEqual(app.parse_window_geometry("1024x768+12+34"), (1024, 768, 12, 34))
        self.assertEqual(app.parse_window_geometry("800x600+-5+-7"), (800, 600, -5, -7))
        for bad in (None, "", "maximized", "1024x768", "1024x768+12"):
            self.assertIsNone(app.parse_window_geometry(bad))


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
        panes = SOURCE.index("panes = ttk.Panedwindow(body")
        self.assertLess(SOURCE.index('actions.pack(side="bottom"'), panes)
        self.assertLess(SOURCE.index('self.research_progress.pack(side="bottom"'), panes)

    def test_research_tab_is_scrollable_and_settings_can_collapse(self):
        self.assertIn("self.research_canvas = tk.Canvas(holder", SOURCE)
        self.assertIn("create_window((0, 0), window=body, anchor=\"nw\")", SOURCE)
        self.assertIn("self.research_scrollbar.pack(side=\"right\", fill=\"y\")", SOURCE)
        self.assertIn("self.settings_toggle_button = ttk.Button(settings_header", SOURCE)
        self.assertIn("self.root.after(4000, self._watch_screen_size)", SOURCE)
        self.assertIn("self.finalize_actions = ttk.Frame(actions)", SOURCE)


class RemoteResolutionFitTests(unittest.TestCase):
    class FakeRoot:
        def __init__(self, screen=(1024, 768), window=(1280, 980, 100, 40), state="normal"):
            self.screen = screen
            self.window = list(window)
            self.mode = state
            self.geometry_calls = []
            self.minsize_calls = []
            self.timers = []

        def winfo_screenwidth(self):
            return self.screen[0]

        def winfo_screenheight(self):
            return self.screen[1]

        def state(self):
            return self.mode

        def winfo_width(self):
            return self.window[0]

        def winfo_height(self):
            return self.window[1]

        def winfo_x(self):
            return self.window[2]

        def winfo_y(self):
            return self.window[3]

        def geometry(self, value):
            self.geometry_calls.append(value)
            w, h, x, y = app.parse_window_geometry(value)
            self.window = [w, h, x, y]

        def minsize(self, width, height):
            self.minsize_calls.append((width, height))

        def after(self, delay, callback):
            self.timers.append((delay, callback))

    def make_ui(self, root, initial_screen=(1920, 1080)):
        ui = object.__new__(app.WishlistApp)
        ui.root = root
        ui._screen_size = initial_screen
        return ui

    def test_fit_window_clamps_size_and_position_inside_a_smaller_remote_screen(self):
        root = self.FakeRoot(screen=(1024, 768), window=(1280, 980, 100, 40))
        ui = self.make_ui(root)
        ui._fit_window_to_screen()
        self.assertEqual(root.window, [1024, 768, 0, 0])
        self.assertEqual(root.minsize_calls[-1], (860, 620))

    def test_fit_window_moves_an_offscreen_window_back_into_view(self):
        root = self.FakeRoot(screen=(1024, 768), window=(900, 700, 400, 300))
        ui = self.make_ui(root)
        ui._fit_window_to_screen()
        self.assertEqual(root.window, [900, 700, 124, 68])

    def test_fit_window_limits_minsize_to_a_tiny_remote_screen(self):
        root = self.FakeRoot(screen=(640, 480), window=(640, 480, 0, 0))
        ui = self.make_ui(root)
        ui._fit_window_to_screen()
        self.assertEqual(root.minsize_calls[-1], (640, 480))

    def test_fit_window_leaves_maximized_or_minimized_windows_to_windows(self):
        for mode in ("zoomed", "iconic", "withdrawn"):
            with self.subTest(mode=mode):
                root = self.FakeRoot(screen=(1024, 768), window=(1280, 980, 100, 40), state=mode)
                ui = self.make_ui(root)
                ui._fit_window_to_screen()
                self.assertEqual(root.geometry_calls, [])

    def test_fit_window_ignores_bad_screen_measurements(self):
        class Broken(self.FakeRoot):
            def winfo_screenwidth(self):
                raise RuntimeError("no display")
        ui = self.make_ui(Broken())
        ui._fit_window_to_screen()
        ui._watch_screen_size()
        self.assertEqual(ui.root.geometry_calls, [])

    def test_watch_screen_size_refits_and_collapses_settings_after_resolution_drop(self):
        root = self.FakeRoot(screen=(1024, 768), window=(1280, 980, 100, 40))
        ui = self.make_ui(root, initial_screen=(1920, 1080))
        callbacks = []
        ui._set_research_settings_collapsed = callbacks.append
        ui._watch_screen_size()
        self.assertEqual(root.window, [1024, 768, 0, 0])
        self.assertEqual(callbacks, [True])
        self.assertEqual(root.timers[-1][0], 4000)
        self.assertEqual(root.timers[-1][1], ui._watch_screen_size)
        ui._watch_screen_size()
        self.assertEqual(callbacks, [True])
        self.assertEqual(len(root.geometry_calls), 1)

    def test_watch_screen_size_keeps_settings_open_on_tall_screens_and_stops_after_close(self):
        root = self.FakeRoot(screen=(1920, 1080), window=(1280, 980, 100, 40))
        ui = self.make_ui(root, initial_screen=(1024, 768))
        callbacks = []
        ui._set_research_settings_collapsed = callbacks.append
        ui._watch_screen_size()
        self.assertEqual(callbacks, [])
        self.assertEqual(root.geometry_calls, [])
        root.screen = (1024, 768)
        ui._watch_screen_size()
        self.assertEqual(callbacks, [True])
        self.assertEqual(root.window, [1024, 768, 0, 0])
        root.timers.clear()
        ui._queue_shutdown = True
        ui._watch_screen_size()
        self.assertEqual(root.timers, [])


if __name__ == "__main__":
    unittest.main()
