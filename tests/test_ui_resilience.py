"""Optional history and queue recovery without creating a Tk root."""
import queue
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app
import price_tracking


class Value:
    def __init__(self, value=''):
        self.value = value

    def set(self, value):
        self.value = value

    def get(self):
        return self.value


class Root:
    def __init__(self):
        self.alive = True
        self.callbacks = []
        self.reported = []

    def winfo_exists(self):
        return self.alive

    def after(self, delay, callback):
        self.callbacks.append((delay, callback))

    def destroy(self):
        self.alive = False

    def report_callback_exception(self, *error):
        self.reported.append(error)


def fake_app():
    ui = object.__new__(app.WishlistApp)
    ui.root = Root()
    ui.bus = queue.Queue()
    ui.status_var = Value()
    ui.history_stats_var = Value()
    ui.history_caption_var = Value('old caption')
    ui.history_tree = MagicMock()
    ui.history_tree.get_children.return_value = []
    ui.history_chart = MagicMock()
    ui.history_rows = {'old': {'key': 'old'}}
    ui.companion = MagicMock()
    ui.companion.handle_event.return_value = False
    ui.research_progress = MagicMock()
    ui.tracking_progress = MagicMock()
    ui.research_button = MagicMock()
    ui.research_method_combo = MagicMock()
    ui.output_text = MagicMock()
    ui._set_output_mode = MagicMock()
    ui._notify_research_complete = MagicMock()
    ui._update_provider_fields = MagicMock()
    ui.model_var = Value('test-model')
    ui.document_path = None
    ui.last_input_markdown = ''
    ui.zip_var = Value('60646')
    ui.tax_var = Value('10.5')
    ui.tracking_status_var = Value()
    ui._save_preferences = MagicMock()
    ui.current_release = {'tag_name': 'v2.2.0'}
    ui.check_button = MagicMock()
    ui.install_button = MagicMock()
    return ui


class HistoryRecoveryTests(unittest.TestCase):
    def test_startup_history_product_failure_preserves_error_and_valid_empty_chart(self):
        ui = fake_app()
        with patch.object(price_tracking, 'list_tracked', side_effect=OSError('database unavailable')), patch.object(app.price_history, 'stats') as stats:
            ui.refresh_history()
        self.assertEqual(ui.history_rows, {})
        self.assertIn('database unavailable', ui.history_stats_var.value)
        self.assertIn('History unavailable', ui.history_caption_var.value)
        ui.history_chart.show_empty.assert_called_once()
        stats.assert_not_called()

    def test_tracking_status_failure_remains_visible(self):
        ui = fake_app()
        with patch.object(price_tracking, 'status', side_effect=OSError('corrupt tracking state')):
            ui._refresh_tracking_status()
        self.assertIn('corrupt tracking state', ui.tracking_status_var.value)

    def test_history_selection_database_or_chart_failure_is_optional(self):
        for failure in ('database', 'chart'):
            with self.subTest(failure=failure):
                ui = fake_app()
                ui.history_tree.selection.return_value = ['row0']
                ui.history_rows = {'row0': {'key': 'product', 'title': 'Product'}}
                if failure == 'chart':
                    ui.history_chart.show.side_effect = ValueError('chart error')
                with patch.object(app.price_history, 'series', side_effect=OSError('database error') if failure == 'database' else None, return_value=[{'total': 10}]):
                    ui._on_history_select()
                self.assertIn('History unavailable', ui.history_stats_var.value)
                ui.history_chart.show_empty.assert_called_once()

    def test_clear_history_failure_preserves_state(self):
        ui = fake_app()
        with patch.object(app.messagebox, 'askyesno', return_value=True), patch.object(app.price_history, 'clear', side_effect=OSError('locked')):
            ui.clear_history()
        self.assertIn('locked', ui.history_stats_var.value)
        self.assertIn('old', ui.history_rows)

    def test_clear_history_success_refreshes_and_reports(self):
        ui = fake_app()
        with patch.object(app.messagebox, 'askyesno', return_value=True) as ask, \
             patch.object(app.price_history, 'clear') as clear, \
             patch.object(ui, 'refresh_history') as refresh:
            ui.clear_history()
        ask.assert_called_once()
        self.assertIn('every tracked product', ask.call_args.args[1])
        clear.assert_called_once()
        refresh.assert_called_once()
        self.assertEqual(ui.status_var.value, 'All products cleared from History.')

    def test_clear_history_cancel_leaves_products_untouched(self):
        ui = fake_app()
        with patch.object(app.messagebox, 'askyesno', return_value=False), \
             patch.object(app.price_history, 'clear') as clear, \
             patch.object(ui, 'refresh_history') as refresh:
            ui.clear_history()
        clear.assert_not_called()
        refresh.assert_not_called()
        self.assertIn('old', ui.history_rows)


class QueueRecoveryTests(unittest.TestCase):
    def test_history_failure_during_completion_does_not_block_next_connection_result(self):
        ui = fake_app()
        ui.bus.put(('research_done', '- [P](https://example.com/p/1) — $10.00 -> $11.00 delivered', [], 'final', app.MODE_LOCAL))
        ui.bus.put(('api_test_done', app.MODE_LOCAL, 'test-model', 'ok'))
        with patch.object(app.price_history, 'record_run', side_effect=OSError('locked')), patch.object(price_tracking, 'list_tracked', side_effect=OSError('locked')), patch.object(app.messagebox, 'showinfo'):
            ui._poll_queue()
        self.assertFalse(ui.research_running)
        self.assertFalse(ui.test_running)
        self.assertIn('connection confirmed', ui.status_var.value)
        self.assertIn('locked', ui.history_stats_var.value)
        ui._notify_research_complete.assert_called_once()
        self.assertEqual([delay for delay, _ in ui.root.callbacks], [180])

    def test_failed_event_does_not_disable_following_event_or_rearm(self):
        ui = fake_app()
        ui.bus.put(('api_test_done',))  # Malformed result triggers a real dispatcher exception.
        ui.bus.put(('agent_progress', 'following event processed'))
        ui._poll_queue()
        self.assertEqual(ui.status_var.value, 'following event processed')
        self.assertEqual(len(ui.root.reported), 1)
        self.assertEqual([delay for delay, _ in ui.root.callbacks], [180])

    def test_successful_install_handoff_stops_polling_and_keeps_destroy_callback(self):
        ui = fake_app()
        ui.bus.put(('install_ready', Path('/unused-target'), Path('/unused-staged'), False))
        ui.bus.put(('agent_progress', 'must remain queued'))
        with patch.object(app, 'write_pending_update'), patch.object(app, 'schedule_install') as install:
            ui._poll_queue()
        install.assert_called_once()
        self.assertTrue(ui._queue_shutdown)
        self.assertEqual([delay for delay, _ in ui.root.callbacks], [1200])
        self.assertEqual(ui.bus.qsize(), 1)
        ui._poll_queue()
        self.assertEqual([delay for delay, _ in ui.root.callbacks], [1200])

    def test_failed_install_handoff_keeps_polling(self):
        ui = fake_app()
        staged = MagicMock()
        ui.bus.put(('install_ready', Path('/unused-target'), staged, False))
        ui.bus.put(('agent_progress', 'following event processed'))
        with patch.object(app, 'write_pending_update'), patch.object(app, 'schedule_install', side_effect=OSError('simulated install failure')), patch.object(app.messagebox, 'showerror'):
            ui._poll_queue()
        self.assertEqual(ui.status_var.value, 'following event processed')
        self.assertFalse(getattr(ui, '_queue_shutdown', False))
        self.assertEqual([delay for delay, _ in ui.root.callbacks], [180])
        ui.install_button.configure.assert_called_with(state='normal')

    def test_destroyed_root_is_not_rearmed(self):
        ui = fake_app()
        ui._handle_queue_event = lambda item: ui.root.destroy()
        ui.bus.put(('close',))
        ui._poll_queue()
        self.assertEqual(ui.root.callbacks, [])

    def test_root_destroy_race_does_not_raise(self):
        ui = fake_app()
        ui.root.winfo_exists = MagicMock(side_effect=app.tk.TclError('application has been destroyed'))
        ui._poll_queue()
        self.assertEqual(ui.root.callbacks, [])


if __name__ == '__main__':
    unittest.main()
