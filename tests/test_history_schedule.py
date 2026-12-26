"""Tests for price history, the chart helpers, and the scheduler glue."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chart
import price_history as ph
import scheduler
import wishlist_app as wa

MARKDOWN = """## Bathroom
- [Bamboo floss](https://www.target.com/p/-/A-10000001) — $9.99 -> $17.03 delivered
  - Same product from another source: [Floss 2pk](https://www.walmart.com/ip/100000002) — $8.49 -> $15.60 delivered
  - Cheaper alternative: [Silk floss](https://www.amazon.com/dp/B000000002) — $7.99 -> $14.90 delivered
"""


class HistoryPointTests(unittest.TestCase):
    def test_extracts_only_wishlist_original_points(self):
        points = wa.history_points(MARKDOWN)
        self.assertEqual([point["kind"] for point in points], ["original"])
        self.assertEqual(points[0]["product_key"], "target.com:10000001")
        self.assertEqual(points[0]["delivered_total"], 17.03)
        self.assertEqual(points[0]["vendor"], "target.com")

    def test_unpriced_original_is_retained_for_independent_tracking(self):
        points = wa.history_points("- [x](https://example.com/p/1)\n")
        self.assertEqual(len(points), 1)
        self.assertIsNone(points[0]['item_price'])
        self.assertIsNone(points[0]['delivered_total'])
        self.assertEqual(points[0]['verification_state'], 'unknown')


class PriceHistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "history.db"

    def test_records_runs_and_builds_series(self):
        points = wa.history_points(MARKDOWN)
        ph.record_run(points, provider="local", path=self.tmp)
        ph.record_run(points, provider="local", path=self.tmp)
        rows = ph.products(path=self.tmp)
        self.assertEqual(len(rows), 1)
        original_key = points[0]['product_key']
        self.assertEqual({row['key'] for row in rows}, {original_key})
        self.assertTrue(all(row['observations'] == 2 for row in rows))
        original_series = ph.series(original_key, path=self.tmp)
        self.assertEqual(len(original_series), 2)
        for observation in original_series:
            self.assertEqual(observation['total'], 17.03)
            self.assertIsNone(observation['alternative'])
            self.assertIsNone(observation['same'])
        self.assertEqual(ph.stats(path=self.tmp)["points"], 2)

    def test_record_run_drops_alternate_points(self):
        result = ph.record_run([
            {"product_key": "keep", "url": "https://shop.example/products/keep", "title": "Keep",
             "kind": "original", "item_price": 10, "delivered_total": 12},
            {"product_key": "drop-same", "url": "https://shop.example/products/same", "title": "Same",
             "kind": "same", "item_price": 5, "delivered_total": 7},
            {"product_key": "drop-similar", "url": "https://shop.example/products/sim", "title": "Sim",
             "kind": "similar", "item_price": 6, "delivered_total": 8},
        ], path=self.tmp)
        self.assertEqual((result["points"], result["products"]), (1, 1))
        self.assertEqual([row["key"] for row in ph.products(path=self.tmp)], ["keep"])

    def test_legacy_database_cleanup_removes_non_original_history(self):
        ph.connect(self.tmp).close()
        import sqlite3
        conn = sqlite3.connect(self.tmp)
        # Simulate a pre-upgrade database whose cleanup has not run yet.
        conn.execute("DELETE FROM tracking_state WHERE key='history_originals_only'")
        conn.execute("INSERT INTO runs VALUES('r1','2026-01-01','p','s',2)")
        for key, kind, url, title in (
            ("orig", "original", "https://shop.example/p/orig", "Original"),
            ("alt", "similar", "https://other.example/p/alt", "Alternate"),
            ("same", "same", "https://other.example/p/same", "Same"),
        ):
            conn.execute("INSERT INTO points(run_id,captured_at,product_key,url,title,kind,item_price,delivered_total) VALUES('r1','2026-01-01',?,?,?,?,10,12)",
                         (key, url, title, kind))
        conn.execute("INSERT INTO watched_products(product_key,title,url) VALUES('orig','Original','https://shop.example/p/orig')")
        conn.execute("INSERT INTO watched_products(product_key,title,url) VALUES('alt','Alternate','https://other.example/p/alt')")
        conn.execute("INSERT INTO watched_products(product_key,title,url) VALUES('same','Same','https://other.example/p/same')")
        conn.commit()
        conn.close()
        rows = ph.products(path=self.tmp)
        self.assertEqual([row["key"] for row in rows], ["orig"])
        self.assertEqual(ph.stats(path=self.tmp)["points"], 1)
        import price_tracking
        self.assertEqual([row["key"] for row in price_tracking.list_tracked(path=self.tmp)], ["orig"])

    def test_duplicate_points_in_one_run_are_ignored(self):
        points = wa.history_points(MARKDOWN)
        first = ph.record_run(points, path=self.tmp)
        second = ph.record_run(points, path=self.tmp, run_id=first["run_id"])
        self.assertEqual(second["points"], 0)

    def test_clear_removes_everything(self):
        ph.record_run(wa.history_points(MARKDOWN), path=self.tmp)
        ph.clear(path=self.tmp)
        self.assertEqual(ph.stats(path=self.tmp)["points"], 0)


class ChartHelperTests(unittest.TestCase):
    def test_money_formatting(self):
        self.assertEqual(chart.format_money(1234.5), "$1,234.50")
        self.assertEqual(chart.format_money(None), "n/a")

    def test_axis_step_is_positive_and_rounded(self):
        self.assertAlmostEqual(chart._nice_step(100), 25.0)
        self.assertGreater(chart._nice_step(0), 0)


class SchedulerTests(unittest.TestCase):
    def test_task_name_is_sanitised(self):
        self.assertEqual(scheduler.task_name("my wishlist!"), "WishlistResearcher-my-wishlist")

    def test_daily_schedule_arguments(self):
        args = scheduler.schedule_arguments({"kind": "DAILY", "time": "07:30"})
        self.assertEqual(args, ["/SC", "DAILY", "/ST", "07:30"])

    def test_weekly_schedule_arguments(self):
        args = scheduler.schedule_arguments({"kind": "WEEKLY", "days": "mon,thu", "time": "06:00"})
        self.assertEqual(args, ["/SC", "WEEKLY", "/D", "MON,THU", "/ST", "06:00"])

    def test_cron_line_shape(self):
        line = scheduler.cron_line("/usr/bin/python3", ["x.py", "--headless"], {"time": "07:15"})
        self.assertTrue(line.startswith("15 7 * * * "))
        self.assertIn("--headless", line)

    def test_launcher_contains_the_command(self):
        with patch.object(scheduler, "launcher_path", return_value=Path(tempfile.mkdtemp()) / "run.cmd"):
            path = scheduler.write_launcher("WishlistResearcher-x", "C:/app/app.exe", ["--headless", "--input", "a b.md"])
            text = path.read_text(encoding="utf-8")
        self.assertIn("--headless", text)
        self.assertIn('"a b.md"', text)


if __name__ == "__main__":
    unittest.main()
