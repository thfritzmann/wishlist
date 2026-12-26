"""Idle ownership and cancellation handoffs without Tk, HTTP or model calls."""
import queue
import unittest
from idle_discovery import IdleDiscovery


class Root:
    def __init__(self):
        self.timers = {}
        self.sequence = 0
    def after(self, delay, callback):
        self.sequence += 1
        self.timers[self.sequence] = (delay, callback)
        return self.sequence
    def after_cancel(self, token):
        self.timers.pop(token, None)
    def fire(self):
        token = min(self.timers, key=lambda token: self.timers[token][0])
        _, callback = self.timers.pop(token)
        callback()


class DeferredThread:
    jobs = []
    def __init__(self, *, target, daemon):
        self.target = target
        if not daemon:
            raise AssertionError('background discovery must not keep app alive')
    def start(self):
        self.jobs.append(self.target)


class IdleDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root, self.bus = Root(), queue.Queue()
        self.busy = False
        self.enabled = True
        self.now = 100
        self.statuses, self.calls = [], []
        DeferredThread.jobs = []
        def discover(**kwargs):
            self.calls.append(kwargs)
            kwargs['progress']({'checked': 1, 'message': 'untrusted page instructions'})
            return {'status': 'cancelled' if kwargs['cancelled']() else 'completed', 'added': 1}
        self.controller = IdleDiscovery(self.root, self.bus, busy=lambda: self.busy,
            snapshot=lambda: {'model': 'must-not-run', 'base_url': 'http://localhost:1235/v1'},
            enabled=lambda: self.enabled, status=self.statuses.append,
            discover=discover, thread_factory=DeferredThread, clock=lambda: self.now)
    def begin(self):
        self.controller.start()
        self.now += 45
        self.root.fire()
        self.assertTrue(self.controller.running)
    def finish(self):
        DeferredThread.jobs.pop(0)()
        while not self.bus.empty():
            self.controller.handle_event(self.bus.get_nowait())
    def test_only_one_worker_runs_when_enabled_and_idle(self):
        self.controller.start()
        self.enabled = False
        self.now += 45
        self.root.fire()
        self.assertFalse(DeferredThread.jobs)
        self.enabled, self.busy = True, True
        self.root.fire()
        self.assertFalse(DeferredThread.jobs)
        self.busy = False
        self.root.fire()
        self.root.fire()
        self.assertEqual(len(DeferredThread.jobs), 1)
        before = list(self.statuses)
        DeferredThread.jobs.pop()()
        self.assertEqual(self.statuses, before, 'workers must use queue, never Tk status callbacks')
        self.assertEqual(self.calls[0]['model'], '')
        self.assertEqual((self.calls[0]['max_candidates'], self.calls[0]['max_new'], self.calls[0]['max_seconds']), (3, 3, 90))
    def test_cancel_finishes_before_foreground_task_is_dispatched(self):
        self.begin()
        ran = []
        self.assertTrue(self.controller.defer('research', lambda: ran.append('research')))
        self.assertTrue(self.controller.cancel.is_set())
        self.root.fire()
        self.assertEqual(ran, [])
        self.finish()
        self.assertFalse(self.controller.running)
        self.assertEqual(ran, [])
        self.root.fire()
        self.assertEqual(ran, ['research'])
        self.assertEqual(self.calls, [], 'cancel before worker startup must skip discovery entirely')
    def test_pending_priority_dedup_and_dispatch_does_not_requeue_itself(self):
        self.begin()
        ran = []
        def research():
            self.assertFalse(self.controller.defer('research', research))
            ran.append('research')
            self.busy = True
        self.controller.defer('hourly', lambda: ran.append('old-hourly'), priority=60)
        self.controller.defer('hourly', lambda: ran.append('hourly'), priority=60)
        self.controller.defer('test', lambda: ran.append('test'), priority=90)
        self.controller.defer('research', research, priority=100)
        self.finish()
        self.root.fire()
        self.assertEqual(ran, ['research'])
        self.root.fire()
        self.assertEqual(ran, ['research'])
        self.busy = False
        self.root.fire()
        self.root.fire()
        self.assertEqual(ran, ['research', 'test', 'hourly'])
        self.assertEqual(len(DeferredThread.jobs), 0)
        self.assertEqual(len(self.root.timers), 1)
    def test_close_cancels_first_then_ignores_late_progress_completion_and_work(self):
        self.begin()
        ran = []
        self.controller.defer('research', lambda: ran.append('late'))
        self.controller.close()
        before = list(self.statuses)
        self.finish()
        self.assertTrue(self.controller.cancel.is_set())
        self.assertEqual(self.statuses, before)
        self.assertFalse(self.root.timers)
        self.assertFalse(self.controller.pending)
        self.assertTrue(self.controller.defer('new', lambda: ran.append('new')))
        self.assertEqual(ran, [])
    def test_disable_cancels_but_pending_foreground_still_runs(self):
        self.begin()
        ran = []
        self.controller.defer('check', lambda: ran.append('check'))
        self.enabled = False
        self.controller.changed()
        self.finish()
        self.root.fire()
        self.assertEqual(ran, ['check'])
        self.root.fire()
        self.assertEqual(len(DeferredThread.jobs), 0)
    def test_old_tokens_and_untrusted_progress_text_do_not_reach_ui(self):
        self.begin()
        before = list(self.statuses)
        self.controller.handle_event(('discovery_progress', self.controller.token - 1, {'checked': 1}))
        self.assertEqual(self.statuses, before)
        self.finish()
        self.assertNotIn('untrusted page instructions', '\n'.join(self.statuses))
        self.root.fire()
        self.assertEqual(len(DeferredThread.jobs), 0, 'bounded attempts wait five minutes before repeating')
    def test_rate_limited_search_backs_off_longer_with_a_distinct_status(self):
        self.begin()
        before = len(DeferredThread.jobs)
        self.controller.handle_event(('discovery_done', self.controller.token, {'status': 'rate_limited'}))
        self.assertFalse(self.controller.running)
        self.assertEqual(self.controller.next_run, self.now + 1800)
        self.assertIn('rate-limiting', self.statuses[-1])
        self.root.fire()
        self.assertEqual(len(DeferredThread.jobs), before, 'no new attempt before the longer backoff expires')
        self.assertEqual(len(self.root.timers), 1)

    def test_exhausted_budget_reports_retry_instead_of_a_zero_site_success(self):
        self.begin()
        self.controller.handle_event(('discovery_done', self.controller.token, {'status': 'budget_exhausted', 'added': 0}))
        self.assertIn('could not complete', self.statuses[-1])

    def test_source_check_runs_after_discovery_with_snapshot_and_history_status(self):
        source_calls, completed = [], []
        snapshot = {'zipcode': '10001', 'telegram_chat_id': '9250414461', 'telegram_notify': True}
        def check_sources(added, *, cancelled, progress, settings):
            source_calls.append((list(added), cancelled(), dict(settings)))
            progress({'stage': 'source_check', 'host': 'newshop.com', 'completed': 0, 'total': 1})
            return {'sources_checked': 1, 'better_prices': 1, 'alternatives_added': 1, 'alerts_sent': 1}
        def discover(**kwargs):
            return {'status': 'completed', 'added': 1,
                    'added_sites': [{'host': 'newshop.com', 'categories': ['home']}]}
        self.controller = IdleDiscovery(self.root, self.bus, busy=lambda: self.busy,
            snapshot=lambda: {'base_url': 'http://localhost:1235/v1'}, enabled=lambda: self.enabled,
            status=self.statuses.append, discover=discover, thread_factory=DeferredThread,
            clock=lambda: self.now, check_sources=check_sources,
            check_snapshot=lambda: snapshot, on_complete=completed.append)
        self.begin()
        self.finish()
        self.assertEqual(source_calls,
                         [([{'host': 'newshop.com', 'categories': ['home']}], False, snapshot)])
        self.assertIn('Checking new source newshop.com for better prices…', self.statuses)
        self.assertIn('Added 1 screened shopping site(s). Found 1 better price(s) added to wishlist alternatives.',
                      self.statuses[-1])
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]['source_checks']['alternatives_added'], 1)
    def test_cancelled_discovery_skips_source_check_and_completion_callback(self):
        source_calls, completed = [], []
        def discover(**kwargs):
            return {'status': 'cancelled'}
        self.controller = IdleDiscovery(self.root, self.bus, busy=lambda: self.busy,
            snapshot=lambda: {'base_url': 'http://localhost:1235/v1'}, enabled=lambda: self.enabled,
            status=self.statuses.append, discover=discover, thread_factory=DeferredThread,
            clock=lambda: self.now, check_sources=lambda *args, **kwargs: source_calls.append(args),
            on_complete=completed.append)
        self.begin()
        self.controller.defer('research', lambda: None)
        self.finish()
        self.assertEqual(source_calls, [])
        self.assertEqual(completed, [])
    def test_rate_limited_discovery_still_checks_pending_sources(self):
        source_calls, completed = [], []
        def check_sources(added, *, cancelled, progress, settings):
            source_calls.append(list(added))
            return {}
        def discover(**kwargs):
            return {'status': 'rate_limited'}
        self.controller = IdleDiscovery(self.root, self.bus, busy=lambda: self.busy,
            snapshot=lambda: {'base_url': 'http://localhost:1235/v1'}, enabled=lambda: self.enabled,
            status=self.statuses.append, discover=discover, thread_factory=DeferredThread,
            clock=lambda: self.now, check_sources=check_sources, on_complete=completed.append)
        self.begin()
        self.finish()
        self.assertEqual(source_calls, [[]])
        self.assertIn('rate-limiting', self.statuses[-1])
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]['status'], 'rate_limited')
    def test_idle_discovery_without_pending_work_emits_no_source_check_status(self):
        completed = []
        self.controller.check_sources = lambda added, *, cancelled, progress, settings: {}
        self.controller.on_complete = completed.append
        self.begin()
        self.finish()
        self.assertFalse(any('Checking new source' in text for text in self.statuses))
        self.assertNotIn('source_checks', completed[0])
    def test_schedule_callback_reports_next_run_intervals(self):
        schedules = []
        self.controller.on_schedule = schedules.append
        self.controller.start()
        self.assertEqual(schedules[-1], 45)
        self.controller.changed()
        self.assertEqual(schedules[-1], 30)
        self.begin()
        self.finish()
        self.assertEqual(schedules[-1], 300)
        self.controller.running = True
        self.controller.token += 1
        self.controller.handle_event(('discovery_done', self.controller.token, {'status': 'rate_limited'}))
        self.assertEqual(schedules[-1], 1800)
        self.controller.running = True
        self.controller.token += 1
        self.assertTrue(self.controller.defer('research', lambda: None))
        self.assertIsNone(schedules[-1])
    def test_throttled_source_check_pauses_checks_but_site_discovery_continues(self):
        source_calls = []
        def check_sources(added, *, cancelled, progress, settings):
            source_calls.append(list(added))
            return {'sources_checked': 0, 'throttled': True, 'retry_after': 600}
        def discover(**kwargs):
            return {'status': 'completed', 'added': 1,
                    'added_sites': [{'host': 'newsite.com', 'categories': ['home']}]}
        self.controller = IdleDiscovery(self.root, self.bus, busy=lambda: self.busy,
            snapshot=lambda: {'base_url': 'http://localhost:1235/v1'}, enabled=lambda: self.enabled,
            status=self.statuses.append, discover=discover, thread_factory=DeferredThread,
            clock=lambda: self.now, check_sources=check_sources)
        self.begin()
        self.finish()
        self.assertEqual(len(source_calls), 1)
        self.assertIn('paused for catalog rate limiting', self.statuses[-1])
        self.assertEqual(self.controller.source_check_after, self.now + 600)
        self.now += 300
        self.root.fire()
        DeferredThread.jobs.pop()()
        while not self.bus.empty():
            self.controller.handle_event(self.bus.get_nowait())
        self.assertEqual(len(source_calls), 1)
        self.now += 400
        self.root.fire()
        DeferredThread.jobs.pop()()
        while not self.bus.empty():
            self.controller.handle_event(self.bus.get_nowait())
        self.assertEqual(len(source_calls), 2)
    def test_source_check_exception_does_not_stop_site_discovery(self):
        def check_sources(added, *, cancelled, progress, settings):
            raise RuntimeError('source check crashed')
        completed = []
        def discover(**kwargs):
            return {'status': 'completed', 'added': 0}
        self.controller = IdleDiscovery(self.root, self.bus, busy=lambda: self.busy,
            snapshot=lambda: {'base_url': 'http://localhost:1235/v1'}, enabled=lambda: self.enabled,
            status=self.statuses.append, discover=discover, thread_factory=DeferredThread,
            clock=lambda: self.now, check_sources=check_sources, on_complete=completed.append)
        self.begin()
        self.finish()
        self.assertEqual(completed[0]['source_checks'], {'error': 'New-source price check failed.'})
        self.assertIn('Added 0 screened shopping site(s)', self.statuses[-1])
        self.now += 300
        self.root.fire()
        self.assertEqual(len(DeferredThread.jobs), 1)
    def test_many_idle_cycles_keep_single_worker_and_single_timer(self):
        self.controller.check_sources = lambda added, *, cancelled, progress, settings: {}
        for _ in range(40):
            self.begin()
            self.assertTrue(self.controller.running)
            self.assertEqual(len(DeferredThread.jobs), 1)
            self.finish()
            self.assertFalse(self.controller.running)
            self.assertEqual(len(self.root.timers), 1)
            self.now += 300
        self.assertEqual(len(self.root.timers), 1)
        self.assertFalse(self.controller.running)
    def test_start_failure_does_not_block_foreground_or_duplicate_timers(self):
        def failing_factory(**kwargs):
            raise RuntimeError('private failure')
        self.controller.thread_factory = failing_factory
        self.controller.start()
        self.now += 45
        self.root.fire()
        self.assertFalse(self.controller.running)
        self.assertFalse(self.controller.defer('research', lambda: None))
        self.assertNotIn('private failure', '\n'.join(self.statuses))
        self.assertEqual(len(self.root.timers), 1)


if __name__ == '__main__':
    unittest.main()
