"""Exercise the actual UI construction and workers without Tk/OS/network access."""
from contextlib import ExitStack
import queue
import unittest
from unittest.mock import Mock, patch

import wishlist_app as app
import price_tracking
import headless


class Value:
    def __init__(self, value=None, **kwargs):
        self.value = value
        self.callbacks = []

    def get(self):
        return self.value

    def set(self, value):
        self.value = value
        for callback in self.callbacks:
            callback()

    def trace_add(self, kind, callback):
        self.callbacks.append(callback)


class Widget:
    def __init__(self, *args, **kwargs):
        self.options = dict(kwargs)
        self.children = {}
        self.selected = ()
        self.text = ""
        self.tabs = []
        self.calls = []
        self.manager = ""
        self.pack_options = {}

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.calls.append((name, args, kwargs))

    def configure(self, *args, **kwargs):
        self.options.update(kwargs)

    def pack(self, *args, **kwargs):
        self.manager = "pack"
        self.pack_options = dict(kwargs)

    def pack_forget(self):
        self.manager = ""

    def winfo_manager(self):
        return self.manager

    def add(self, child, **kwargs):
        if "text" in kwargs:
            self.tabs.append(kwargs["text"])

    def insert(self, parent, where, **kwargs):
        if "iid" in kwargs:
            self.children[kwargs["iid"]] = kwargs
        else:
            self.text += str(where)

    def delete(self, *items):
        for item in items:
            self.children.pop(item, None)
        if "1.0" in items:
            self.text = ""

    def get(self, *args):
        return self.text

    def get_children(self):
        return tuple(self.children)

    def selection(self):
        return self.selected

    def selection_set(self, item):
        self.selected = (item,)


class Root(Widget):
    def __init__(self):
        super().__init__()
        self.timers = []

    def after(self, delay, callback):
        self.timers.append((delay, callback))
        return str(len(self.timers))

    def after_cancel(self, task):
        pass


class DeferredThread:
    jobs = []

    def __init__(self, target, daemon=True):
        self.target = target

    def start(self):
        self.jobs.append(self.target)


class SimilarHistoryUITests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("Frame", "LabelFrame", "Label", "Button", "Entry", "Checkbutton", "Combobox", "Notebook", "Panedwindow", "Scrollbar", "Treeview", "Style", "Progressbar"):
            self.stack.enter_context(patch.object(app.ttk, name, Widget))
        for name in ("StringVar", "BooleanVar"):
            self.stack.enter_context(patch.object(app.tk, name, Value))
        self.stack.enter_context(patch.object(app.tk, "Text", Widget))
        self.stack.enter_context(patch.object(app.tk, "Canvas", Widget))
        self.stack.enter_context(patch.object(app.chart, "PriceChart", Widget))
        self.stack.enter_context(patch.object(app, "load_settings", return_value={"pipeline": "legacy custom pipeline"}))
        self.save = self.stack.enter_context(patch.object(app, "save_settings"))
        self.stack.enter_context(patch.object(app.notifications, "load_secret", return_value=""))
        self.stack.enter_context(patch.object(app.wishlist_browser, "set_enabled"))
        self.stack.enter_context(patch.object(app.WishlistApp, "_browser_status_text", return_value="Ready"))
        self.listed = self.stack.enter_context(patch.object(price_tracking, "list_tracked", return_value=[]))
        self.stack.enter_context(patch.object(price_tracking, "pending_alternatives", return_value=[]))
        self.stack.enter_context(patch.object(price_tracking, "queue_pending_alternatives"))
        self.stack.enter_context(patch.object(price_tracking, "clear_pending_alternatives"))
        self.stack.enter_context(patch.object(price_tracking, "get_settings", return_value={"enabled": True, "time": "07:00"}))
        self.state = self.stack.enter_context(patch.object(price_tracking, "status", return_value={"last_day": "", "status": "Ready"}))
        self.stack.enter_context(patch.object(app.price_history, "series", return_value=[]))
        self.stack.enter_context(patch.object(app.threading, "Thread", DeferredThread))
        self.stack.enter_context(patch.object(app.messagebox, "showinfo"))
        self.stack.enter_context(patch.object(app.messagebox, "showwarning"))
        self.stack.enter_context(patch.object(app.messagebox, "showerror"))
        DeferredThread.jobs = []
        self.ui = app.WishlistApp(Root())

    def test_foreground_research_waits_for_discovery_completion(self):
        self.ui.research_method_var.set(app.MODE_WEB)
        self.ui.input_text.text = '- [Widget](https://example.com/products/widget)\n'
        self.ui.discovery.running = True
        self.ui.discovery.token = 1
        self.ui.start_research()
        self.assertTrue(self.ui.discovery.cancel.is_set())
        self.assertFalse(self.ui.research_running)
        self.assertEqual(DeferredThread.jobs, [])
        self.ui._handle_queue_event(('discovery_done', 1, {'status': 'cancelled'}))
        self.assertFalse(self.ui.research_running)
        self.ui.discovery._tick()
        self.assertTrue(self.ui.research_running)
        self.assertEqual(len(DeferredThread.jobs), 1)

    def test_phone_research_stays_queued_until_discovery_returns(self):
        self.ui.discovery.running = True
        self.ui.discovery.token = 2
        job = self.ui.companion.hub.create_job({'kind': 'research', 'markdown': '- [Widget](https://example.com/products/widget)\n'})
        self.ui._handle_queue_event(self.ui.bus.get_nowait())
        self.assertTrue(self.ui.discovery.cancel.is_set())
        self.assertEqual(self.ui.companion.hub.get_job(job['id'])['state'], 'queued')
        self.assertEqual(DeferredThread.jobs, [])
        self.ui._handle_queue_event(('discovery_done', 2, {'status': 'cancelled'}))
        self.ui.discovery._tick()
        self.assertEqual(self.ui.companion.hub.get_job(job['id'])['state'], 'running')
        self.assertTrue(self.ui.research_running)
        self.assertEqual(len(DeferredThread.jobs), 1)

    def test_completed_daily_and_hourly_slots_do_not_interrupt_discovery(self):
        self.ui.discovery.running = True
        self.ui._last_daily_day = app.datetime.now().date().isoformat()
        self.ui._last_hourly_slot = app.datetime.now(app.timezone.utc).strftime('%Y-%m-%dT%H')
        self.ui._daily_tracking_tick()
        self.ui._hourly_tracking_tick()
        self.assertFalse(self.ui.discovery.cancel.is_set())
        self.assertEqual(DeferredThread.jobs, [])
        self.ui.check_prices_now()
        self.assertTrue(self.ui.discovery.cancel.is_set())
        self.assertIn('tracking-manual', self.ui.discovery.pending)
        self.assertEqual(DeferredThread.jobs, [])

    def test_daily_poll_waits_for_configured_time_before_pausing_discovery(self):
        from datetime import datetime
        self.ui.discovery.running = True
        self.ui._last_daily_day = '2026-12-13'
        self.ui.tracking_time_var.set('07:00')
        with patch.object(app, 'datetime') as clock:
            clock.now.return_value = datetime(2026, 12, 14, 6, 59)
            self.ui._daily_tracking_tick()
            self.assertFalse(self.ui.discovery.cancel.is_set())
            clock.now.return_value = datetime(2026, 12, 14, 7, 0)
            self.ui._daily_tracking_tick()
        self.assertTrue(self.ui.discovery.cancel.is_set())
        self.assertIn('tracking-daily', self.ui.discovery.pending)
        self.assertEqual(DeferredThread.jobs, [])

    def test_close_cancels_discovery_before_saving_or_destroying_widgets(self):
        self.ui.discovery.running = True
        def save():
            self.assertTrue(self.ui._queue_shutdown)
            self.assertTrue(self.ui.discovery.closed)
            self.assertTrue(self.ui.discovery.cancel.is_set())
        with patch.object(self.ui, '_save_preferences', side_effect=save), patch.object(self.ui.companion, 'stop') as stop:
            self.ui.on_close()
        stop.assert_called_once()
        count = len(self.ui.root.timers)
        self.ui._handle_queue_event(('discovery_done', self.ui.discovery.token, {'status': 'completed', 'added': 3}))
        self.assertEqual(len(self.ui.root.timers), count)

    def test_actual_construction_has_three_tabs_no_deleted_widgets_and_daily_timers(self):
        self.assertEqual(self.ui.notebook.tabs, ["Research", "Joplin", "History", "Console", "iPhone"])
        self.assertEqual(self.ui.clear_history_button.options.get("text"), "Clear all")
        self.assertEqual(self.ui.clear_history_button.options.get("command"), self.ui.clear_history)
        self.assertFalse(hasattr(self.ui, "pipeline_text"))
        self.assertFalse(hasattr(self.ui, "pipeline_tab"))
        self.assertFalse(hasattr(self.ui, "schedule_tab"))
        callbacks = {(delay, callback.__name__) for delay, callback in self.ui.root.timers}
        self.assertIn((1500, "_initialize_daily_tracking"), callbacks)
        self.assertIn((60000, "_daily_tracking_tick"), callbacks)
        self.assertIn((30000, "_hourly_tracking_tick"), callbacks)
        self.assertTrue(self.ui.tracking_enabled_var.get())
        self.assertTrue(self.ui.tracking_hourly_var.get())
        self.assertTrue(self.ui.telegram_daily_summary_var.get())
        self.assertEqual(self.ui.tracking_time_var.get(), "07:00")
        self.ui._save_preferences()
        self.assertNotIn("pipeline", self.save.call_args.args[0])
        self.assertTrue(self.save.call_args.args[0]['tracking_hourly'])
        self.assertTrue(self.save.call_args.args[0]['telegram_daily_summary'])

    def test_both_progress_bars_reset_and_preserve_error_completion(self):
        event = app.ProgressUpdate('Checking 1/3', stage='history', completed=1, total=3)
        self.ui._handle_queue_event(('tracking_progress', event))
        self.assertAlmostEqual(self.ui.tracking_progress.bar.options['value'], 100 / 3)
        self.ui._handle_queue_event(('tracking_done', {'state': 'error', 'attempted': 1, 'status': 'Ownership lost'}, {}, None))
        self.assertEqual(self.ui.tracking_progress.bar.options['value'], 0)
        self.assertFalse(self.ui.tracking_progress.spinning)
        self.ui._handle_queue_event(('agent_progress', 'Waiting for local model'))
        self.assertTrue(self.ui.research_progress.spinning)
        self.ui._handle_queue_event(('error', 'Fixture failure'))
        self.assertFalse(self.ui.research_progress.spinning)
        self.assertEqual(self.ui.research_progress.bar.options['value'], 0)

    def test_phone_connection_stays_off_until_explicit_pairing_action(self):
        self.assertIsNone(self.ui.companion.service)
        self.assertIsNone(self.ui.companion.pairing)
        self.assertIn('Off', self.ui.companion.status.get())
        self.assertEqual(self.ui.companion.hub.status()['active_job'], None)

    def test_phone_research_uses_local_worker_and_preserves_desktop_drafts(self):
        source = '- [Camera](https://example.com/products/camera)'
        self.ui.input_text.text = 'Unsaved desktop input'
        self.ui.output_text.text = 'Unsaved desktop output'
        self.ui.research_method_var.set(app.MODE_LOCAL)
        self.ui.model_var.set('mellum-fixture')
        self.ui.local_base_url_var.set('http://localhost:1235/v1')
        job = self.ui.companion.hub.create_job({'kind': 'research', 'markdown': source})
        self.ui._handle_queue_event(self.ui.bus.get_nowait())
        self.assertTrue(self.ui.research_running)
        def research(*args, **kwargs):
            self.assertEqual(args[2], 'http://localhost:1235/v1')
            self.assertEqual(args[7], source)
            kwargs['progress'](app.ProgressUpdate('Checking 1/2', completed=1, total=2))
            return 'Verified phone result'
        with patch.object(app, 'run_local_research', side_effect=research), \
             patch.object(app, 'validate_markdown', return_value=[]), \
             patch.object(app, 'record_history', return_value={'points': 1}) as record, \
             patch.object(self.ui, 'refresh_history'):
            DeferredThread.jobs.pop()()
            self.ui._handle_queue_event(self.ui.bus.get_nowait())
            self.assertEqual(self.ui.companion.hub.get_job(job['id'])['progress']['completed'], 1)
            self.ui._handle_queue_event(self.ui.bus.get_nowait())
        self.assertEqual(record.call_args.args[1], source)
        self.assertEqual(self.ui.companion.hub.get_job(job['id'])['state'], 'complete')
        self.assertFalse(self.ui.research_running)
        self.assertEqual(self.ui.input_text.text, 'Unsaved desktop input')
        self.assertEqual(self.ui.output_text.text, 'Unsaved desktop output')

    def test_phone_job_error_clears_busy_state_without_disclosing_exception(self):
        source = 'https://example.com/products/camera'
        self.ui.research_method_var.set(app.MODE_LOCAL)
        self.ui.model_var.set('mellum-fixture')
        job = self.ui.companion.hub.create_job({'kind': 'research', 'markdown': source})
        self.ui._handle_queue_event(self.ui.bus.get_nowait())
        with patch.object(app, 'run_local_research', side_effect=ValueError('PRIVATE SECRET')):
            DeferredThread.jobs.pop()()
        self.ui._handle_queue_event(self.ui.bus.get_nowait())
        result = self.ui.companion.hub.get_job(job['id'])
        self.assertEqual(result['state'], 'failed')
        self.assertNotIn('PRIVATE', str(result))
        self.assertFalse(self.ui.research_running)
        self.assertFalse(self.ui.research_progress.spinning)
        self.assertIsNone(self.ui.companion.active)

    def test_unpriced_product_is_visible_and_search_is_forwarded(self):
        row = {"key": "p1", "title": "Unpriced widget", "url": "https://example.com/p/1", "section": "Office", "latest_total": None, "change": None, "status": "Awaiting verified price"}
        self.listed.return_value = [row]
        self.ui.history_search_var.set("office")
        self.ui.refresh_history()
        self.listed.assert_called_with(query="office")
        self.assertEqual(len(self.ui.history_tree.children), 1)
        self.assertEqual(self.ui.history_tree.children["row0"]["values"][0], "Unpriced")
        self.assertIn("Awaiting verified price", self.ui.history_caption_var.get())

    def test_remove_uses_selected_identity_and_respects_confirmation(self):
        self.ui.history_rows = {"row0": {"key": "p1", "title": "Widget"}}
        self.ui.history_tree.selection_set("row0")
        with patch.object(price_tracking, "remove_tracked") as remove, patch.object(app.messagebox, "askyesno", return_value=False):
            self.ui.remove_selected_history()
        remove.assert_not_called()
        with patch.object(price_tracking, "remove_tracked") as remove, patch.object(app.messagebox, "askyesno", return_value=True), patch.object(self.ui, "refresh_history") as refresh:
            self.ui.remove_selected_history()
        remove.assert_called_once_with(["p1"])
        refresh.assert_called_once()

    def test_tracking_backend_runs_only_in_worker_from_immutable_snapshot(self):
        self.ui.zip_var.set("60646")
        self.ui.telegram_chat_var.set("configured-chat")
        with patch.object(price_tracking, "configure", return_value={"status": "Registered"}) as configure, \
             patch.object(price_tracking, "run_daily", return_value={"status": "Checked", "attempted": 2}) as check:
            self.ui._start_tracking_job(configure=True)
            configure.assert_not_called()
            check.assert_not_called()
            self.assertTrue(self.ui.tracking_running)
            self.ui.zip_var.set("99999")
            self.ui.tracking_hourly_var.set(False)
            self.ui.telegram_daily_summary_var.set(False)
            DeferredThread.jobs.pop()()
        self.assertEqual(configure.call_args.args, (True, "07:00"))
        self.assertEqual(len(configure.call_args.kwargs["args"]), 1)
        self.assertEqual(check.call_args.kwargs["settings"]["zipcode"], "60646")
        self.assertTrue(check.call_args.kwargs["settings"]["tracking_hourly"])
        self.assertTrue(check.call_args.kwargs["settings"]["telegram_daily_summary"])
        self.assertEqual(check.call_args.kwargs['mode'], 'daily')
        self.assertIs(check.call_args.kwargs['catalog_stats'], app.catalog_stats)
        result = self.ui.bus.get_nowait()
        self.assertEqual(result[0], "tracking_done")
        with patch.object(self.ui, "refresh_history") as refresh:
            self.ui._handle_queue_event(result)
        self.assertFalse(self.ui.tracking_running)
        self.assertIn("Checked", self.ui.tracking_status_var.get())
        refresh.assert_called_once()

    def test_research_and_daily_checks_are_serialized_and_tick_rearms(self):
        self.ui.research_running = True
        self.ui._start_tracking_job(force=True)
        self.assertEqual(DeferredThread.jobs, [])
        self.ui._daily_tracking_tick()
        self.assertEqual(DeferredThread.jobs, [])
        self.assertEqual(self.ui.root.timers[-1][0], 60000)
        self.ui.research_running = False
        self.ui.tracking_running = True
        self.ui.start_research()
        self.assertEqual(DeferredThread.jobs, [])

    def test_hourly_poll_yields_to_research_and_respects_both_preferences(self):
        for research, enabled, hourly in ((True, True, True), (False, False, True), (False, True, False)):
            with self.subTest(research=research, enabled=enabled, hourly=hourly):
                self.ui.research_running = research
                self.ui.tracking_enabled_var.set(enabled)
                self.ui.tracking_hourly_var.set(hourly)
                self.ui._hourly_tracking_tick()
                self.assertEqual(DeferredThread.jobs, [])
                self.assertEqual(self.ui.root.timers[-1], (60000, self.ui._hourly_tracking_tick))
        self.ui._queue_shutdown = True
        timers = len(self.ui.root.timers)
        self.ui._hourly_tracking_tick()
        self.assertEqual(len(self.ui.root.timers), timers)

    def test_hourly_worker_uses_backend_slot_check_without_registering_task(self):
        with patch.object(price_tracking, 'configure') as configure, \
             patch.object(price_tracking, 'run_daily', return_value={'status': 'Checked', 'attempted': 1}) as check:
            self.ui._hourly_tracking_tick()
            check.assert_not_called()
            self.assertTrue(self.ui.tracking_progress.spinning)
            self.assertIn('hourly', self.ui.tracking_progress.text.get())
            DeferredThread.jobs.pop()()
        configure.assert_not_called()
        self.assertEqual(check.call_args.kwargs['mode'], 'hourly')
        self.assertFalse(check.call_args.kwargs['force'])
        self.assertEqual(self.ui.root.timers[-1], (60000, self.ui._hourly_tracking_tick))

    def test_manual_check_ignores_invalid_daily_time_and_preserves_daily_schedule(self):
        self.ui.tracking_time_var.set('not a time')
        with patch.object(price_tracking, 'configure') as configure, \
             patch.object(price_tracking, 'run_daily', return_value={'status': 'Checked', 'attempted': 1}) as check:
            self.ui.check_prices_now()
            check.assert_not_called()
            DeferredThread.jobs.pop()()
        configure.assert_not_called()
        self.assertEqual(check.call_args.kwargs['mode'], 'manual')

    def test_preferences_save_disabled_hourly_and_daily_summary(self):
        self.ui.tracking_hourly_var.set(False)
        self.ui.telegram_daily_summary_var.set(False)
        self.ui._save_preferences()
        saved = self.save.call_args.args[0]
        self.assertFalse(saved['tracking_hourly'])
        self.assertFalse(saved['telegram_daily_summary'])

    def test_optional_catalog_callback_tolerates_missing_module(self):
        with patch.dict('sys.modules', {'site_catalog': None}):
            self.assertEqual(app.catalog_stats(), {})

    def test_headless_daily_production_defaults_summary_without_saving_settings(self):
        args = headless.build_parser().parse_args(['--headless', '--track-history'])
        for saved, expected in (({}, True), ({'telegram_daily_summary': False}, False)):
            with self.subTest(saved=saved), patch.object(app, 'load_settings', return_value=saved), \
                 patch.object(price_tracking, 'run_daily', return_value={'status': 'Checked', 'errors': 0}) as check, \
                 patch.object(headless, 'log'):
                self.assertEqual(headless.run(args), 0)
            self.assertEqual(check.call_args.kwargs['settings']['telegram_daily_summary'], expected)
            self.assertIs(check.call_args.kwargs['catalog_stats'], app.catalog_stats)
        self.save.assert_not_called()

    def test_research_uses_internal_pipeline_and_records_captured_delivery_context(self):
        self.ui.research_method_var.set(app.MODE_LOCAL)
        self.ui.model_var.set("model")
        self.ui.input_text.text = "- [Widget](https://example.com/p/1)\n"
        with patch.object(app, "run_local_research", return_value="- [Widget](https://example.com/p/1)\n") as research, \
             patch.object(app, "resolve_local_base_url", side_effect=AssertionError("network discovery on Tk thread")), \
             patch.object(app, "validate_markdown", return_value=[]):
            self.ui.start_research()
            research.assert_not_called()
            DeferredThread.jobs.pop()()
        self.assertEqual(research.call_args.args[6], app.DEFAULT_PIPELINE)
        self.ui.zip_var.set("99999")
        self.ui.tax_var.set("20")
        with patch.object(app, "record_history", return_value={"points": 0}) as record, \
             patch.object(self.ui, "refresh_history"), patch.object(self.ui, "_notify_research_complete"):
            self.ui._handle_queue_event(self.ui.bus.get_nowait())
        self.assertEqual(record.call_args.kwargs["zipcode"], "60646")
        self.assertEqual(record.call_args.kwargs["tax_rate"], 10.5)

    def test_connection_test_is_deferred_and_never_lists_models_on_tk_thread(self):
        self.ui.research_method_var.set(app.MODE_LOCAL)
        self.ui.model_var.set("model")
        with patch.object(app, "test_provider_connection", return_value="OK") as test, \
             patch.object(app, "resolve_local_base_url", side_effect=AssertionError("network discovery on Tk thread")):
            self.ui.test_api_connection()
            test.assert_not_called()
            DeferredThread.jobs.pop()()
        test.assert_called_once()

    def test_public_research_produces_normal_markdown_without_calling_a_model(self):
        self.ui.research_method_var.set(app.MODE_WEB)
        self.ui.input_text.text = "- [Widget](https://example.com/p/1)\n"
        output = "- [Widget](https://example.com/p/1) — price not verified\n"
        with patch.object(app, "run_public_web_research", return_value=(output, ["Shortfall: fewer than ten offers qualified"])) as public, \
             patch.object(app, "run_local_research", side_effect=AssertionError("model called by public mode")), \
             patch.object(app, "run_research", side_effect=AssertionError("cloud model called by public mode")):
            self.ui.start_research()
            DeferredThread.jobs.pop()()
        public.assert_called_once()
        result = self.ui.bus.get_nowait()
        self.assertEqual(result[0], "research_done")
        self.assertEqual(result[3], "markdown")
        self.assertIn("no AI model", self.ui.status_var.get())

    def test_console_tab_logs_source_checks_history_progress_and_clears(self):
        lines = self.ui.console_lines
        self.assertTrue(any("[System]" in line for line in lines))
        self.ui._handle_queue_event(("console_log", "Source check", "Better price found for floss at newshop.com"))
        self.assertIn("[Source check] Better price found for floss at newshop.com", lines[-1])
        progress = app.ProgressUpdate("Checking History prices · 1/2", stage="history", completed=1, total=2)
        self.ui._handle_queue_event(("tracking_progress", progress))
        self.assertIn("[History] Checking History prices · 1/2", lines[-1])
        self.ui._handle_queue_event(("tracking_done", {"state": "complete", "attempted": 1,
            "status": "History prices checked · 1 updated"}, {}, None))
        self.assertIn("[History] History prices checked · 1 updated", lines[-1])
        self.ui._handle_queue_event(("tracking_error", "network down"))
        self.assertIn("[History] Price tracking failed: network down", lines[-1])
        self.assertIn("Better price found for floss", self.ui.console_text.text)
        self.ui.clear_console()
        self.assertEqual(len(self.ui.console_lines), 1)
        self.assertIn("Console cleared.", self.ui.console_lines[0])

    def test_console_appends_are_capped_and_respect_autoscroll(self):
        for index in range(510):
            self.ui._append_console("Site search", f"line {index}")
        self.assertEqual(len(self.ui.console_lines), 500)
        self.assertTrue(self.ui.console_lines[0].endswith("line 10"))
        self.ui.console_autoscroll_var.set(False)
        self.ui.console_text.calls.clear()
        self.ui._append_console("History", "one more")
        self.assertNotIn("see", [call[0] for call in self.ui.console_text.calls])
        self.ui.console_autoscroll_var.set(True)
        self.ui._append_console("History", "another")
        self.assertIn("see", [call[0] for call in self.ui.console_text.calls])

    def test_new_source_check_callback_dedupes_hosts_and_reports_console_progress(self):
        with patch.object(app.source_price_checks, "pending_sources", return_value=[]):
            self.assertEqual(self.ui._check_new_sources([], cancelled=lambda: False,
                                                        progress=lambda event: None, settings={}), {})
        seen = {}
        def fake_check(sources, *, settings, cancelled, progress):
            seen["sources"] = sources
            seen["settings"] = settings
            progress({"stage": "source_check", "host": "newshop.com",
                      "message": "Better price found for Mint dental floss at newshop.com."})
            return {"sources_checked": 1, "history_added": 1}
        pending = [{"host": "secondshop.com", "categories": ["home"]}]
        with patch.object(app.source_price_checks, "pending_sources", return_value=pending), \
             patch.object(app.source_price_checks, "check_new_sources", side_effect=fake_check):
            result = self.ui._check_new_sources(
                [{"host": "www.newshop.com", "categories": ["home"]},
                 {"host": "newshop.com", "categories": ["home"]}],
                cancelled=lambda: False, progress=lambda event: None, settings={"zipcode": "10001"})
        self.assertEqual(result["history_added"], 1)
        self.assertEqual([source["host"] for source in seen["sources"]],
                         ["www.newshop.com", "secondshop.com"])
        self.assertEqual(seen["settings"], {"zipcode": "10001"})
        event = self.ui.bus.get_nowait()
        self.assertEqual(event[0], "console_log")
        self.assertEqual(event[1], "Source check")
        self.assertIn("Better price found", event[2])

    def test_source_findings_go_to_alternatives_note_instead_of_history(self):
        self.ui.joplin_url_var.set("http://127.0.0.1:41184")
        self.ui.joplin_token_var.set("token")
        self.ui.joplin_notebook_var.set("02 notes")
        result = {"findings": [{
            "offer_url": "https://newshop.com/products/mint", "offer_title": "Mint Floss",
            "price": 10.0, "new_total": 12.0, "quantity": 1, "section": "Home",
            "image": "https://img.example/mint.jpg", "product_url": "https://oldshop.com/p/x",
        }]}
        with patch.object(app, "sync_wishlist_alternatives", return_value={
                "status": "Updated 'wishlist alternates': 1 new, 2 total", "added": 1,
                "title": "wishlist alternates", "created": False}) as sync:
            self.ui._sync_source_findings_to_alternatives(result, {
                "joplin_url": "http://127.0.0.1:41184", "joplin_token": "token",
                "joplin_notebook": "02 notes"})
        sync.assert_called_once()
        records = sync.call_args.args[3]
        self.assertEqual(records[0]["url"], "https://newshop.com/products/mint")
        self.assertEqual(records[0]["image"], "https://img.example/mint.jpg")
        self.assertEqual(records[0]["section"], "Home")
        self.assertEqual(result["alternatives_added"], 1)
        self.assertNotIn("history_added", result)

    def test_discovery_completion_logs_new_sources_and_alternatives(self):
        self.ui.discovery.running = True
        self.ui.discovery.token = 9
        report = {"status": "completed", "added": 1,
                  "added_sites": [{"host": "newshop.com", "title": "New Shop",
                                   "url": "https://newshop.com/products/x", "categories": ["home"]}],
                  "source_checks": {"sources_checked": 1, "pages_checked": 2, "better_prices": 1,
                                    "alternatives_added": 1, "alerts_sent": 1}}
        with patch.object(self.ui, "refresh_history") as refresh:
            self.ui._handle_queue_event(("discovery_done", 9, report))
        refresh.assert_called_once()
        joined = "\n".join(self.ui.console_lines)
        self.assertIn("New library source(s): newshop.com", joined)
        self.assertIn("1 better price(s), 1 alternative(s) saved, 1 Telegram alert(s)", joined)
        self.assertIn("Found 1 better price(s) added to wishlist alternatives.", self.ui.discovery_status_var.get())

    def test_discovery_completion_without_updates_does_not_refresh_history(self):
        self.ui.discovery.running = True
        self.ui.discovery.token = 10
        report = {"status": "completed", "added": 0, "added_sites": [],
                  "source_checks": {"sources_checked": 0, "pages_checked": 0, "better_prices": 0,
                                    "history_added": 0, "alternatives_added": 0, "alerts_sent": 0}}
        with patch.object(self.ui, "refresh_history") as refresh:
            self.ui._handle_queue_event(("discovery_done", 10, report))
        refresh.assert_not_called()
        self.assertIn("0 alternative(s) saved", "\n".join(self.ui.console_lines))

    def test_console_schedule_row_reports_next_search_time_and_edge_inputs(self):
        var = self.ui.console_next_search_var
        self.assertRegex(var.get(), r"^Next site search: \d\d:\d\d:\d\d \(in about 45 sec\)$")
        self.ui.discovery.changed()
        self.assertRegex(var.get(), r"^Next site search: \d\d:\d\d:\d\d \(in about 30 sec\)$")
        self.ui._on_site_search_schedule(None)
        self.assertIn("paused", var.get())
        for zero in (0, 0.5, -20):
            self.ui._on_site_search_schedule(zero)
            self.assertEqual(var.get(), "Next site search: now")
        self.ui._on_site_search_schedule(45)
        self.assertRegex(var.get(), r"^Next site search: \d\d:\d\d:\d\d \(in about 45 sec\)$")
        self.ui._on_site_search_schedule(300)
        self.assertRegex(var.get(), r"^Next site search: \d\d:\d\d \(in about 5 min\)$")
        before = var.get()
        for bad in ("not-a-number", object(), ["45"], 1j):
            self.ui._on_site_search_schedule(bad)
            self.assertEqual(var.get(), before)
        with patch.object(self.ui, "console_next_search_var", None):
            self.ui._on_site_search_schedule(45)

    def test_discovery_completion_surfaces_candidate_notes_and_skips_throttled_summary(self):
        self.ui.discovery.running = True
        self.ui.discovery.token = 11
        report = {"status": "completed", "added": 0, "added_sites": [],
                  "errors": ["page exceeds size limit: bigshop.com",
                             "conflicting structured product identifiers: www.shop.com"],
                  "source_checks": {"throttled": True, "retry_after": 120, "sources_checked": 0,
                                    "pages_checked": 0, "better_prices": 0, "history_added": 0,
                                    "alerts_sent": 0}}
        with patch.object(self.ui, "refresh_history") as refresh:
            self.ui._handle_queue_event(("discovery_done", 11, report))
        refresh.assert_not_called()
        joined = "\n".join(self.ui.console_lines)
        self.assertIn("Candidate notes: page exceeds size limit: bigshop.com; "
                      "conflicting structured product identifiers: www.shop.com", joined)
        self.assertNotIn("Checked 0 source(s)", joined)
        self.assertGreater(self.ui.discovery.source_check_after, self.ui.discovery.clock())
        self.assertEqual(self.ui.discovery_status_var.get(),
                         "Site discovery continues; new-source price checks are paused for catalog rate limiting.")

    def test_console_survives_malformed_events_and_burst_logging(self):
        before = len(self.ui.console_lines)
        for item in (("console_log",), ("console_log", None), ("console_log", None, None),
                     ("console_log", "Site search", ""), ("console_log", "History", None)):
            self.ui._handle_queue_event(item)
        self.assertEqual(len(self.ui.console_lines), before)
        for index in range(10000):
            self.ui._append_console("Source check", f"burst {index}")
        self.assertEqual(len(self.ui.console_lines), 500)
        self.assertTrue(self.ui.console_lines[0].endswith("burst 9500"))
        self.assertTrue(self.ui.console_lines[-1].endswith("burst 9999"))
        self.ui._append_console("Source check", "x" * 2000)
        self.assertLessEqual(len(self.ui.console_lines[-1]), len("[00:00:00] [Source check] ") + 500)
        self.ui._append_console("System", "   ")
        self.assertTrue(self.ui.console_lines[-1].endswith("x" * 10))

    def test_console_ignores_widget_failures_and_missing_widgets(self):
        broken = Mock()
        broken.configure.side_effect = RuntimeError("widget destroyed")
        with patch.object(self.ui, "console_text", broken):
            self.ui._append_console("System", "still recorded")
        self.assertIn("still recorded", self.ui.console_lines[-1])
        with patch.object(self.ui, "console_text", None):
            self.ui._append_console("System", "no widget")
            self.assertIn("no widget", self.ui.console_lines[-1])
            self.ui.clear_console()
            self.assertEqual(len(self.ui.console_lines), 1)
        with patch.object(self.ui, "console_lines", None):
            self.ui._append_console("System", "no buffer")
            self.ui.clear_console()
        self.assertTrue(isinstance(self.ui.console_lines, list))

    def test_research_settings_toggle_collapses_and_restores_the_card(self):
        self.assertTrue(self.ui._research_settings_collapsed)
        self.assertEqual(self.ui.settings_toggle_button.options.get("text"), "Show research settings")
        self.assertEqual(self.ui.research_settings_card.winfo_manager(), "")
        self.ui.toggle_research_settings()
        self.assertFalse(self.ui._research_settings_collapsed)
        self.assertEqual(self.ui.settings_toggle_button.options.get("text"), "Hide research settings")
        self.assertEqual(self.ui.research_settings_card.winfo_manager(), "pack")
        self.assertIs(self.ui.research_settings_card.pack_options.get("after"), self.ui.research_settings_header)
        self.ui.toggle_research_settings()
        self.assertTrue(self.ui._research_settings_collapsed)
        self.assertEqual(self.ui.research_settings_card.winfo_manager(), "")

    def test_finalize_review_row_is_only_shown_for_web_research_notes(self):
        self.assertFalse(self.ui.finalize_actions.winfo_manager())
        self.ui._set_output_mode("web_research")
        self.assertEqual(self.ui.finalize_actions.winfo_manager(), "pack")
        self.assertEqual(self.ui.export_button.options.get("text"), "Export research notes")
        self.assertIs(self.ui.finalize_actions.pack_options.get("after"), self.ui.primary_actions)
        self.ui._set_output_mode("markdown")
        self.assertFalse(self.ui.finalize_actions.winfo_manager())
        self.assertEqual(self.ui.export_button.options.get("text"), "Export updated Markdown")

    def test_research_scroll_sync_and_wheel_handle_geometry_and_events(self):
        class FakeCanvas:
            def __init__(self):
                self.width, self.height = 700, 400
                self.items = {}
                self.options = {}
                self.scrolled = []
                self.top = None

            def winfo_width(self):
                return self.width

            def winfo_height(self):
                return self.height

            def itemconfigure(self, window, **kwargs):
                self.items.setdefault(window, {}).update(kwargs)

            def configure(self, **kwargs):
                self.options.update(kwargs)

            def yview_scroll(self, step, unit):
                self.scrolled.append((step, unit))

            def yview_moveto(self, position):
                self.top = position

        class FakeBody:
            def __init__(self, needed):
                self.needed = needed

            def winfo_reqheight(self):
                return self.needed

        canvas, body = FakeCanvas(), FakeBody(650)
        with patch.object(self.ui, "research_canvas", canvas), patch.object(self.ui, "research_body", body), \
             patch.object(self.ui, "_research_window", "win1"):
            self.ui._sync_research_scroll()
            self.assertEqual(canvas.items["win1"], {"width": 700, "height": 650})
            self.assertEqual(canvas.options["scrollregion"], (0, 0, 700, 650))
            self.ui._sync_research_scroll()
        body.needed = 120
        with patch.object(self.ui, "research_canvas", canvas), patch.object(self.ui, "research_body", body), \
             patch.object(self.ui, "_research_window", "win1"):
            self.ui._sync_research_scroll()
            self.assertEqual(canvas.items["win1"], {"width": 700, "height": 400})
            self.assertEqual(canvas.options["scrollregion"], (0, 0, 700, 400))
            self.assertEqual(canvas.top, 0.0)
        for event, step in ((Mock(num=4, delta=0), -1), (Mock(num=5, delta=0), 1),
                            (Mock(num=None, delta=120), -1), (Mock(num=None, delta=-120), 1)):
            with patch.object(self.ui, "research_canvas", canvas):
                self.ui._on_research_wheel(event)
            self.assertEqual(canvas.scrolled[-1], (step, "units"))
        with patch.object(self.ui, "research_canvas", None):
            self.ui._on_research_wheel(Mock(num=4))
            self.ui._sync_research_scroll()

    def test_theme_palette_light_and_dark_are_distinct_and_complete(self):
        import chart

        light, dark = app.theme_palette(False), app.theme_palette(True)
        self.assertEqual(set(light), set(dark))
        self.assertEqual(light["canvas"], "#f0f4f8")
        self.assertEqual(light["accent"], app.ACCENT)
        for key in ("canvas", "window", "card", "text_bg"):
            self.assertNotEqual(light[key], dark[key])
        self.assertNotEqual(light["ink"], dark["ink"])
        self.assertEqual(app.theme_palette()["canvas"], light["canvas"])
        self.assertEqual(chart.theme_colors(False)["bg"], chart.LIGHT["bg"])
        self.assertEqual(chart.theme_colors(True)["bg"], chart.DARK["bg"])
        self.assertNotEqual(chart.theme_colors(False)["original"], chart.theme_colors(True)["original"])

    def test_toggle_dark_mode_restyles_widgets_and_persists(self):
        self.assertFalse(self.ui.dark_mode_var.get())
        self.assertEqual(self.ui.palette, app.theme_palette(False))
        self.assertEqual(self.ui.research_canvas.options["background"], app.LIGHT_THEME["canvas"])
        self.assertEqual(self.ui.input_text.options["background"], app.LIGHT_THEME["text_bg"])

        self.ui.dark_mode_var.set(True)
        self.ui.toggle_dark_mode()

        self.assertEqual(self.ui.palette, app.theme_palette(True))
        self.assertEqual(self.ui.root.options["background"], app.DARK_THEME["canvas"])
        self.assertEqual(self.ui.research_canvas.options["background"], app.DARK_THEME["canvas"])
        for name in ("input_text", "output_text", "joplin_preview", "console_text"):
            widget = getattr(self.ui, name)
            self.assertEqual(widget.options["background"], app.DARK_THEME["text_bg"], name)
            self.assertEqual(widget.options["foreground"], app.DARK_THEME["text_fg"], name)
        self.assertIn(("set_dark", (True,), {}), self.ui.history_chart.calls)
        self.assertIn(("tag_configure", ("up",), {"foreground": app.DARK_THEME["price_up"]}), self.ui.history_tree.calls)
        self.assertTrue(self.ui.settings["dark_mode"])
        self.assertEqual(self.save.call_args[0][0]["dark_mode"], True)

        self.ui.dark_mode_var.set(False)
        self.ui.toggle_dark_mode()
        self.assertEqual(self.ui.palette, app.theme_palette(False))
        self.assertEqual(self.ui.input_text.options["background"], app.LIGHT_THEME["text_bg"])
        self.assertIn(("set_dark", (False,), {}), self.ui.history_chart.calls)
        self.assertEqual(self.ui.settings["dark_mode"], False)

    def test_saved_dark_mode_is_applied_at_startup(self):
        with patch.object(app, "load_settings", return_value={"dark_mode": True}):
            ui = app.WishlistApp(Root())
        self.assertTrue(ui.dark_mode_var.get())
        self.assertEqual(ui.palette, app.theme_palette(True))
        self.assertEqual(ui.research_canvas.options["background"], app.DARK_THEME["canvas"])
        self.assertEqual(ui.input_text.options["background"], app.DARK_THEME["text_bg"])
        self.assertEqual(ui.history_chart.options.get("dark"), True)

    def test_theme_falls_back_for_partial_app_objects(self):
        fake = object.__new__(app.WishlistApp)
        self.assertEqual(fake._theme(), app.theme_palette(False))

    def _research_done(self, output):
        self.ui._handle_queue_event(("research_done", output, [], "markdown", app.MODE_LOCAL))

    def test_completed_research_auto_publishes_to_joplin_and_notifies(self):
        DeferredThread.jobs.clear()
        self.ui.joplin_token_var.set("token")
        output = "- [Widget](https://example.com/p/1) — $10.00 delivered\n"
        published = {"id": "note1", "title": "wishlist v1"}
        notebook = {"id": "nb1", "title": "02 notes"}

        def fake_publish(base_url, token, target, base_name, body, versions):
            versions[base_name] = 1
            return published, "wishlist v1", notebook

        with patch.object(app, "publish_markdown_to_joplin", side_effect=fake_publish) as publish, \
             patch.object(app, "sync_wishlist_alternatives") as sync, \
             patch.object(app, "record_history", return_value={"points": 0}), \
             patch.object(self.ui, "refresh_history"), \
             patch.object(self.ui, "_notify_research_complete") as notify:
            self._research_done(output)
            self.assertTrue(self.ui.joplin_publishing)
            self.assertEqual(self.ui.status_var.get(), "Research complete · publishing wishlist to Joplin…")
            self.assertEqual(len(DeferredThread.jobs), 1)
            notify.assert_not_called()
            self.assertIn("Publishing completed wishlist to Joplin", self.ui.console_lines[-1])
            DeferredThread.jobs.pop()()
            publish.assert_called_once()
            sync.assert_not_called()
            args = publish.call_args.args
            self.assertEqual(args[:4], ("http://127.0.0.1:41184", "token", "02 notes", "wishlist"))
            self.assertEqual(args[4], output.strip())
            event = self.ui.bus.get_nowait()
            self.assertEqual(event[0], "joplin_published")
            self.ui._handle_queue_event(event)
        self.assertFalse(self.ui.joplin_publishing)
        self.assertEqual(self.ui.joplin_versions, {"wishlist": 1})
        self.assertIn("published 'wishlist v1' to Joplin", self.ui.status_var.get())
        self.assertIn("Auto-published 'wishlist v1' to 02 notes.", self.ui.console_lines[-1])
        notify.assert_called_once()
        self.assertEqual(notify.call_args.kwargs["joplin_status"], "Published 'wishlist v1' to 02 notes")
        self.assertEqual(self.ui.joplin_status_var.get(), "Published 'wishlist v1' to 02 notes.")

    def test_auto_publish_appends_alternates_to_wishlist_alternatives_note(self):
        DeferredThread.jobs.clear()
        self.ui.joplin_token_var.set("token")
        output = (
            "## bathroom — $17.03 total\n\n"
            "- [Widget](https://example.com/p/1) — $10.00 -> $15.00 delivered\n"
            "    - (&) 1 -> [Widget Alt](https://example.com/p/2) — $5.00 -> $9.00 delivered\n"
        )
        published = {"id": "note1", "title": "wishlist v1"}
        notebook = {"id": "nb1", "title": "02 notes"}

        def fake_publish(base_url, token, target, base_name, body, versions):
            versions[base_name] = 1
            return published, "wishlist v1", notebook

        with patch.object(app, "publish_markdown_to_joplin", side_effect=fake_publish), \
             patch.object(app, "sync_wishlist_alternatives",
                          return_value={"status": "Updated 'wishlist alternates': 1 new, 4 total",
                                        "added": 1, "title": "wishlist alternates", "created": False}) as sync, \
             patch.object(app, "record_history", return_value={"points": 0}), \
             patch.object(self.ui, "refresh_history"), \
             patch.object(self.ui, "_notify_research_complete") as notify:
            self._research_done(output)
            DeferredThread.jobs.pop()()
            sync.assert_called_once()
            args = sync.call_args.args
            self.assertEqual(args[:3], ("http://127.0.0.1:41184", "token", "02 notes"))
            self.assertEqual(len(args[3]), 1)
            self.assertEqual(args[3][0]["url"], "https://example.com/p/2")
            self.assertEqual(args[3][0]["section"], "bathroom")
            event = self.ui.bus.get_nowait()
            self.assertEqual(event[0], "joplin_published")
            self.ui._handle_queue_event(event)
        self.assertIn("Updated 'wishlist alternates': 1 new, 4 total", "\n".join(self.ui.console_lines))
        self.assertIn("Updated 'wishlist alternates': 1 new, 4 total", notify.call_args.kwargs["joplin_status"])

    def test_auto_publish_failure_notifies_without_modal_error(self):
        DeferredThread.jobs.clear()
        self.ui.joplin_token_var.set("token")
        output = "- [Widget](https://example.com/p/1) — $10.00 delivered\n"
        with patch.object(app, "publish_markdown_to_joplin", side_effect=RuntimeError("Joplin returned HTTP 500: boom")), \
             patch.object(app, "record_history", return_value={"points": 0}), \
             patch.object(self.ui, "refresh_history"), \
             patch.object(self.ui, "_notify_research_complete") as notify, \
             patch.object(app.messagebox, "showerror") as showerror:
            self._research_done(output)
            DeferredThread.jobs.pop()()
            event = self.ui.bus.get_nowait()
            self.assertEqual(event[0], "joplin_error")
            self.ui._handle_queue_event(event)
            showerror.assert_not_called()
        self.assertFalse(self.ui.joplin_publishing)
        self.assertIn("auto-publish failed", self.ui.status_var.get())
        self.assertIn("Auto-publish failed: Joplin returned HTTP 500: boom", self.ui.console_lines[-1])
        notify.assert_called_once()
        self.assertEqual(notify.call_args.kwargs["joplin_status"], "Publish failed: Joplin returned HTTP 500: boom")

    def test_auto_publish_skipped_when_joplin_is_not_configured(self):
        DeferredThread.jobs.clear()
        self.ui.joplin_token_var.set("")
        output = "- [Widget](https://example.com/p/1) — $10.00 delivered\n"
        with patch.object(app, "publish_markdown_to_joplin") as publish, \
             patch.object(app, "record_history", return_value={"points": 0}), \
             patch.object(self.ui, "refresh_history"), \
             patch.object(self.ui, "_notify_research_complete") as notify:
            self._research_done(output)
        publish.assert_not_called()
        self.assertEqual(DeferredThread.jobs, [])
        notify.assert_called_once()
        self.assertIn("missing API token", notify.call_args.kwargs["joplin_status"])
        self.assertIn("Auto-publish skipped: missing API token.", self.ui.console_lines[-1])

    def test_auto_publish_respects_toggle_and_empty_output(self):
        DeferredThread.jobs.clear()
        output = "- [Widget](https://example.com/p/1) — $10.00 delivered\n"
        with patch.object(app, "publish_markdown_to_joplin") as publish, \
             patch.object(app, "record_history", return_value={"points": 0}), \
             patch.object(self.ui, "refresh_history"), \
             patch.object(self.ui, "_notify_research_complete") as notify:
            self.ui.joplin_token_var.set("token")
            self.ui.joplin_auto_publish_var.set(False)
            self._research_done(output)
            publish.assert_not_called()
            self.assertEqual(notify.call_args.kwargs["joplin_status"], "Not published — auto-publish is turned off")
            self.ui.joplin_auto_publish_var.set(True)
            notify.reset_mock()
            self._research_done("") 
            publish.assert_not_called()
            self.assertEqual(notify.call_args.kwargs["joplin_status"], "Not published — output was empty")
        self.assertEqual(DeferredThread.jobs, [])

    def test_auto_publish_queues_while_another_joplin_publish_is_running(self):
        DeferredThread.jobs.clear()
        self.ui.joplin_token_var.set("token")
        self.ui.joplin_publishing = True
        output = "- [Widget](https://example.com/p/1) — $10.00 delivered\n"
        with patch.object(app, "record_history", return_value={"points": 0}), \
             patch.object(self.ui, "refresh_history"), \
             patch.object(self.ui, "_notify_research_complete") as notify:
            self._research_done(output)
            self.assertEqual(len(self.ui._pending_auto_publish), 1)
            self.assertEqual(DeferredThread.jobs, [])
            notify.assert_not_called()
            self.ui._handle_queue_event(("joplin_published", {"id": "manual"}, "manual v1", {"title": "02 notes"}, {}))
            self.assertEqual(len(self.ui._pending_auto_publish), 0)
            self.assertTrue(self.ui.joplin_publishing)
            self.assertEqual(len(DeferredThread.jobs), 1)
            self.assertIn("queued until the current Joplin publish finishes", self.ui.console_lines[-2])
            DeferredThread.jobs.clear()
            self.ui.joplin_publishing = False

    def test_auto_publish_toggle_persists_in_settings(self):
        self.ui.joplin_auto_publish_var.set(False)
        self.ui._save_preferences()
        self.assertEqual(self.ui.settings["joplin_auto_publish"], False)
        self.assertEqual(self.save.call_args[0][0]["joplin_auto_publish"], False)

    def test_telegram_research_notification_includes_joplin_status(self):
        with patch.object(app.notifications, "send_message") as send:
            app.notifications.notify_research_complete(
                "tok", "chat", product_count=2, sections=1, warnings=0,
                provider="Local model", joplin_status="Published 'wishlist v2' to 02 notes",
            )
        text = send.call_args.args[2]
        self.assertIn("Wishlist research finished", text)
        self.assertIn("Joplin: Published 'wishlist v2' to 02 notes", text)
        with patch.object(app.notifications, "send_message") as send:
            app.notifications.notify_research_complete(
                "tok", "chat", product_count=2, sections=1, warnings=0, provider="Local model",
            )
        self.assertNotIn("Joplin:", send.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
