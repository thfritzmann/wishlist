"""Window chrome: screen-aware geometry, native window icon and bottom-anchored controls."""
import os
import re
import sys
import unittest
from pathlib import Path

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


class BottomAnchoredControlsTests(unittest.TestCase):
    def test_footer_and_research_actions_are_anchored_before_the_expanding_widgets(self):
        notebook_pack = SOURCE.index('self.notebook.pack(fill="both", expand=True)')
        self.assertLess(SOURCE.index('footer.pack(side="bottom"'), notebook_pack)
        panes = SOURCE.index("panes = ttk.Panedwindow(self.research_tab")
        self.assertLess(SOURCE.index('actions.pack(side="bottom"'), panes)
        self.assertLess(SOURCE.index('self.research_progress.pack(side="bottom"'), panes)


if __name__ == "__main__":
    unittest.main()
