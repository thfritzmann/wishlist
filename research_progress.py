"""Progress messages usable by text callbacks, Tk queues and the phone API."""
from __future__ import annotations


class ProgressUpdate(str):
    def __new__(cls, message, *, stage="working", completed=None, total=None, state="running"):
        obj = super().__new__(cls, str(message))
        obj.stage = str(stage)
        obj.total = max(0, int(total)) if total is not None else None
        obj.completed = max(0, int(completed)) if completed is not None else None
        if obj.total is not None and obj.completed is not None:
            obj.completed = min(obj.completed, obj.total)
        obj.state = str(state)
        return obj

    def snapshot(self):
        return dict(message=str(self), stage=self.stage, completed=self.completed,
                    total=self.total, state=self.state)


def report(callback, message, **fields):
    event = ProgressUpdate(message, **fields)
    if callback is not None:
        callback(event)
    return event


class ProgressView:
    """Only call from the Tk thread; background workers send queue messages."""
    def __init__(self, parent, idle):
        import tkinter as tk
        from tkinter import ttk
        self.frame = ttk.Frame(parent)
        self.text = tk.StringVar(value=idle)
        ttk.Label(self.frame, textvariable=self.text, style="Sub.TLabel").pack(anchor="w")
        self.bar = ttk.Progressbar(self.frame, mode="determinate", maximum=100,
                                   style="Accent.Horizontal.TProgressbar")
        self.bar.pack(fill="x", pady=(5, 0))
        self.spinning = False

    def pack(self, **kwargs):
        self.frame.pack(**kwargs)

    def update(self, event):
        if not isinstance(event, ProgressUpdate):
            event = ProgressUpdate(event)
        self.text.set(str(event))
        determinate = event.total is not None and event.completed is not None and event.total > 0
        terminal = event.state in {"complete", "error", "skipped", "cancelled"}
        if determinate or terminal:
            self.bar.stop()
            self.spinning = False
            self.bar.configure(mode="determinate", maximum=100)
            value = event.completed / event.total * 100 if determinate else 0
            if event.state in {"error", "skipped", "cancelled"}:
                value = 0
            self.bar.configure(value=value)
        elif not self.spinning:
            self.bar.configure(mode="indeterminate", value=0)
            self.bar.start(16)
            self.spinning = True

    def finish(self, message, *, state="complete"):
        self.update(ProgressUpdate(message, state=state, completed=1 if state == "complete" else 0, total=1))
