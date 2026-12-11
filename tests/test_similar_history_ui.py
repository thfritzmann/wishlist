"""Exercise the actual UI construction and workers without Tk/OS/network access."""
from contextlib import ExitStack
import queue
import unittest
from unittest.mock import Mock, patch

import wishlist_app as app
import price_tracking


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

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.calls.append((name, args, kwargs))

    def configure(self, *args, **kwargs):
        self.options.update(kwargs)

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
        for name in ("Frame", "LabelFrame", "Label", "Button", "Entry", "Checkbutton", "Combobox", "Notebook", "Panedwindow", "Scrollbar", "Treeview", "Style"):
            self.stack.enter_context(patch.object(app.ttk, name, Widget))
        for name in ("StringVar", "BooleanVar"):
            self.stack.enter_context(patch.object(app.tk, name, Value))
        self.stack.enter_context(patch.object(app.tk, "Text", Widget))
        self.stack.enter_context(patch.object(app.chart, "PriceChart", Widget))
        self.stack.enter_context(patch.object(app, "load_settings", return_value={"pipeline": "legacy custom pipeline"}))
        self.save = self.stack.enter_context(patch.object(app, "save_settings"))
        self.stack.enter_context(patch.object(app.notifications, "load_secret", return_value=""))
        self.stack.enter_context(patch.object(app.wishlist_browser, "set_enabled"))
        self.stack.enter_context(patch.object(app.WishlistApp, "_browser_status_text", return_value="Ready"))
        self.listed = self.stack.enter_context(patch.object(price_tracking, "list_tracked", return_value=[]))
        self.stack.enter_context(patch.object(price_tracking, "get_settings", return_value={"enabled": True, "time": "07:00"}))
        self.state = self.stack.enter_context(patch.object(price_tracking, "status", return_value={"last_day": "", "status": "Ready"}))
        self.stack.enter_context(patch.object(app.price_history, "series", return_value=[]))
        self.stack.enter_context(patch.object(app.threading, "Thread", DeferredThread))
        self.stack.enter_context(patch.object(app.messagebox, "showinfo"))
        self.stack.enter_context(patch.object(app.messagebox, "showwarning"))
        self.stack.enter_context(patch.object(app.messagebox, "showerror"))
        DeferredThread.jobs = []
        self.ui = app.WishlistApp(Root())

    def test_actual_construction_has_three_tabs_no_deleted_widgets_and_daily_timers(self):
        self.assertEqual(self.ui.notebook.tabs, ["Research", "Joplin", "History"])
        self.assertFalse(hasattr(self.ui, "pipeline_text"))
        self.assertFalse(hasattr(self.ui, "pipeline_tab"))
        self.assertFalse(hasattr(self.ui, "schedule_tab"))
        callbacks = {(delay, callback.__name__) for delay, callback in self.ui.root.timers}
        self.assertIn((1500, "_initialize_daily_tracking"), callbacks)
        self.assertIn((60000, "_daily_tracking_tick"), callbacks)
        self.assertTrue(self.ui.tracking_enabled_var.get())
        self.assertEqual(self.ui.tracking_time_var.get(), "07:00")
        self.ui._save_preferences()
        self.assertNotIn("pipeline", self.save.call_args.args[0])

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
            DeferredThread.jobs.pop()()
        self.assertEqual(configure.call_args.args, (True, "07:00"))
        self.assertEqual(len(configure.call_args.kwargs["args"]), 1)
        self.assertEqual(check.call_args.kwargs["settings"]["zipcode"], "60646")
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


if __name__ == "__main__":
    unittest.main()
