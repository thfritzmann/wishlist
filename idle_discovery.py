"""GUI-owned idle discovery; workers never touch Tk and foreground work wins."""
from __future__ import annotations

import re
import threading
import time


class IdleDiscovery:
    def __init__(self, root, bus, *, busy, snapshot, enabled, status,
                 discover=None, thread_factory=None, clock=time.monotonic,
                 check_sources=None, check_snapshot=None, on_complete=None, on_schedule=None):
        self.root, self.bus = root, bus
        self.busy, self.snapshot, self.enabled, self.status = busy, snapshot, enabled, status
        self.discover = discover
        self.check_sources = check_sources
        self.check_snapshot = check_snapshot
        self.on_complete = on_complete
        self.on_schedule = on_schedule
        self.source_check_after = 0.0
        self.thread_factory = thread_factory or threading.Thread
        self.clock = clock
        self.running = self.closed = False
        self.cancel = threading.Event()
        self.timer = None
        self.token = 0
        self.pending = {}
        self.sequence = 0
        self.dispatching = False
        self.next_run = self.clock() + 45

    def start(self):
        self._schedule(45000)
        self._announce_schedule(max(0.0, self.next_run - self.clock()))

    def _announce_schedule(self, seconds):
        if self.on_schedule is None:
            return
        try:
            self.on_schedule(seconds)
        except Exception:
            pass

    def _schedule(self, milliseconds):
        if self.closed:
            return
        if self.timer is not None:
            try:
                self.root.after_cancel(self.timer)
            except Exception:
                pass
        self.timer = self.root.after(milliseconds, self._tick)

    def defer(self, key, callback, *, priority=100):
        """Called on Tk's thread before foreground work acquires its busy flag."""
        if self.closed:
            return True
        if self.dispatching or not self.running and not self.pending:
            return False
        self.sequence += 1
        self.pending[key] = (priority, self.sequence, callback)
        self.cancel.set()
        self.status('Pausing site discovery for your current task…')
        self._announce_schedule(None)
        self._schedule(100)
        return True

    def changed(self):
        if self.closed:
            return
        if not self.enabled():
            self.cancel.set()
            self.status('Site discovery is off.')
        else:
            self.next_run = self.clock() + 30
            self.status('Site discovery will resume when the app is idle.')
            self._announce_schedule(max(0.0, self.next_run - self.clock()))
        self._schedule(100 if self.pending else 30000)

    def _tick(self):
        self.timer = None
        if self.closed:
            return
        if self.running:
            self._schedule(1000 if self.pending else 30000)
            return
        if self.pending:
            if not self.busy():
                key = min(self.pending, key=lambda key: (-self.pending[key][0], self.pending[key][1]))
                _, _, callback = self.pending.pop(key)
                try:
                    self.dispatching = True
                    callback()
                finally:
                    self.dispatching = False
                    self._schedule(1000 if self.pending else 30000)
                return
            self._schedule(1000)
            return
        if not self.enabled() or self.busy() or self.clock() < self.next_run:
            self._schedule(30000)
            return
        try:
            snapshot = dict(self.snapshot())
        except Exception:
            self.status('Site discovery could not read its settings; it will retry later.')
            self.next_run = self.clock() + 300
            self._schedule(30000)
            return
        # Deterministic categories avoid leaving an uncancellable model request
        # active after a transport timeout. No cloud or local inference is used.
        snapshot.update(model='', max_candidates=3, max_new=3, max_seconds=90)
        source_settings = None
        if self.check_sources is not None:
            try:
                source_settings = dict(self.check_snapshot() or {}) if self.check_snapshot is not None else {}
            except Exception:
                source_settings = {}
        self.running = True
        self.cancel = threading.Event()
        self.token += 1
        token, cancelled = self.token, self.cancel
        check_allowed = self.clock() >= self.source_check_after
        self.status('Looking for categorized shopping sites…')

        def worker():
            try:
                if cancelled.is_set():
                    report = {'status': 'cancelled'}
                else:
                    discover = self.discover
                    if discover is None:
                        import site_catalog
                        discover = site_catalog.discover_once
                    report = discover(**snapshot, cancelled=cancelled.is_set,
                                      progress=lambda event: self.bus.put(('discovery_progress', token, event)))
                    if not isinstance(report, dict):
                        report = {'status': 'error'}
                    if (self.check_sources is not None and check_allowed and not cancelled.is_set()
                            and report.get('status') != 'cancelled'):
                        added_sites = report.get('added_sites')
                        if not isinstance(added_sites, list):
                            added_sites = []
                        try:
                            checks = self.check_sources(
                                added_sites, cancelled=cancelled.is_set,
                                progress=lambda event: self.bus.put(('discovery_progress', token, event)),
                                settings=source_settings)
                            if isinstance(checks, dict) and checks:
                                report['source_checks'] = checks
                        except Exception:
                            report['source_checks'] = {'error': 'New-source price check failed.'}
            except Exception:
                report = {'status': 'error'}
            self.bus.put(('discovery_done', token, report))

        try:
            self.thread_factory(target=worker, daemon=True).start()
        except Exception:
            self.running = False
            self.status('Site discovery is unavailable; it will retry later.')
            self.next_run = self.clock() + 300
        self._schedule(30000)

    def handle_event(self, item):
        if not item or item[0] not in {'discovery_progress', 'discovery_done'}:
            return False
        if self.closed or item[1] != self.token or not self.running:
            return True
        if item[0] == 'discovery_progress':
            if not self.cancel.is_set():
                event = item[2] if isinstance(item[2], dict) else {}
                if event.get('stage') == 'source_check':
                    host = event.get('host')
                    if isinstance(host, str) and re.fullmatch(r'[a-z0-9.-]{1,253}', host):
                        self.status(f'Checking new source {host} for better prices…')
                    else:
                        self.status('Checking new sources for better prices…')
                else:
                    checked = event.get('checked')
                    self.status(f'Checking shopping sites: {checked}/3…' if type(checked) is int and 0 <= checked <= 3
                                else 'Looking for categorized shopping sites…')
            return True
        self.running = False
        self.next_run = self.clock() + 300
        report = item[2] if isinstance(item[2], dict) else {}
        checks = report.get('source_checks') if isinstance(report.get('source_checks'), dict) else {}
        retry_after = checks.get('retry_after')
        if checks.get('throttled') and isinstance(retry_after, (int, float)) and retry_after > 0:
            self.source_check_after = self.clock() + float(retry_after)
        if self.cancel.is_set() or report.get('status') == 'cancelled':
            self.status('Site discovery paused for your current task.' if self.enabled() else 'Site discovery is off.')
        elif report.get('status') == 'rate_limited':
            # The search provider throttles automated queries; wait longer than the
            # normal five minutes before asking it again.
            self.next_run = self.clock() + 1800
            self.status('The search provider is rate-limiting site discovery; it will retry later.')
        elif report.get('status') in {'error', 'budget_exhausted'} and not report.get('added'):
            saved = checks.get('alternatives_added')
            if type(saved) is not int or saved <= 0:
                saved = checks.get('history_added')
            if type(saved) is int and saved > 0:
                self.status(f'Found {saved} better price(s) at new sources and added them to wishlist alternatives.')
            else:
                self.status('Site discovery could not complete; it will retry later.')
        else:
            count = report.get('added')
            count = count if type(count) is int and 0 <= count <= 3 else 0
            saved = checks.get('alternatives_added')
            if type(saved) is not int or saved <= 0:
                saved = checks.get('history_added')
            if type(saved) is int and saved > 0:
                self.status(f'Added {count} screened shopping site(s). Found {saved} better price(s) added to wishlist alternatives.')
            else:
                self.status(f'Added {count} screened shopping site(s). Delivery and merchant safety remain unverified.')
        if (checks.get('throttled') and not self.cancel.is_set()
                and report.get('status') not in {'rate_limited', 'cancelled'}):
            self.status('Site discovery continues; new-source price checks are paused for catalog rate limiting.')
        if self.on_complete is not None and not self.cancel.is_set() and report.get('status') != 'cancelled':
            try:
                self.on_complete(report)
            except Exception:
                pass
        delay = 0 if self.pending else 30000
        self._schedule(delay)
        self._announce_schedule(max(0.0, self.next_run - self.clock()))
        return True

    def close(self):
        # Mark closed before cancellation: queued late results cannot restart work.
        self.closed = True
        self.cancel.set()
        self.pending.clear()
        if self.timer is not None:
            try:
                self.root.after_cancel(self.timer)
            except Exception:
                pass
            self.timer = None
