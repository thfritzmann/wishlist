"""Run-local option research and cooperative network budgets.

The deadline caps new work and the timeout passed to each network operation.
It does not forcibly interrupt OS DNS resolution or WebDriver startup/commands.
No state is shared between independent research runs or concurrent callers.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
import time


@dataclass(frozen=True)
class Limits:
    queries: int = 3
    candidate_pages: int = 6
    seconds: float = 60.0
    request_seconds: float = 10.0


DEFAULT_LIMITS = Limits()


@dataclass
class RunState:
    pages: dict = field(default_factory=dict)
    originals: dict = field(default_factory=dict)
    original_inputs: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    ambiguous_original_quantities: set = field(default_factory=set)
    progress: object = None


_RUN = ContextVar('wishlist_option_run', default=None)
_NETWORK = ContextVar('wishlist_option_network', default=None)


def current_run() -> RunState | None:
    return _RUN.get()


def within_run(function):
    """Nested local batches/tools/finalization reuse only their enclosing run."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        if _RUN.get() is not None:
            return function(*args, **kwargs)
        token = _RUN.set(RunState())
        try:
            return function(*args, **kwargs)
        finally:
            _RUN.reset(token)
    return wrapped


def remember_originals(evidence, zipcode: str, progress=None):
    state = current_run()
    if state is None:
        return
    if progress is not None:
        state.progress = progress
    for row in evidence:
        url = str(row.get('url') or '')
        if not url:
            continue
        # Preserve the complete supplied URL, including every variant parameter.
        quantity = max(1, int(row.get('quantity') or 1))
        state.originals[(url, zipcode, quantity)] = dict(row)
        state.pages[(url, zipcode)] = dict(row)


def original_for(url: str, zipcode: str):
    state = current_run()
    if state is None:
        return None
    rows = [row for (source, place, quantity), row in state.originals.items()
            if source == url and place == zipcode]
    # The tool has no requested-quantity argument. Ambiguous quantities are left
    # to finalization, which passes the explicit original evidence for each row.
    if len(rows) > 1:
        raise ValueError("This original URL has multiple requested quantities; explicit original evidence is required")
    return rows[0] if rows else None


@contextmanager
def network_budget(deadline: float, request_seconds: float):
    outer = _NETWORK.get()
    if outer is not None:
        deadline = min(deadline, outer[0])
        request_seconds = min(request_seconds, outer[1])
    token = _NETWORK.set((deadline, request_seconds))
    try:
        yield
    finally:
        _NETWORK.reset(token)


def network_limited() -> bool:
    return _NETWORK.get() is not None


def remaining_timeout(default: float) -> float:
    budget = _NETWORK.get()
    if budget is None:
        return default
    remaining = budget[0] - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Option research time budget reached')
    return min(default, budget[1], remaining)


def check_deadline():
    if network_limited():
        remaining_timeout(1.0)


def bounded_sleep(seconds: float):
    if seconds <= 0:
        return
    budget = _NETWORK.get()
    if budget is not None and seconds >= budget[0] - time.monotonic():
        raise TimeoutError('Option research time budget reached while waiting')
    time.sleep(seconds)
    check_deadline()
