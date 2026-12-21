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
