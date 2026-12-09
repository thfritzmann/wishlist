"""A dependency-free line chart for the price-history tab.

Tkinter's Canvas is enough for the one chart this app needs, which keeps the
packaged build small (no matplotlib, no numpy).
"""

from __future__ import annotations

import tkinter as tk
from datetime import datetime

BG = "#ffffff"
GRID = "#e3e8ee"
AXIS = "#8b97a6"
TEXT = "#202a35"
MUTED = "#5d6b7a"
ORIGINAL = "#1f6fd0"
SAME = "#12855f"
ALTERNATIVE = "#c9761b"

PAD_LEFT = 64
PAD_RIGHT = 20
PAD_TOP = 34
PAD_BOTTOM = 42


def format_money(value: float | None) -> str:
    return "n/a" if value is None else f"${value:,.2f}"


def _nice_step(span: float, ticks: int = 4) -> float:
    if span <= 0:
        return 1.0
    rough = span / max(1, ticks)
    magnitude = 10 ** int(f"{rough:e}".split("e")[1])
    for factor in (1, 2, 2.5, 5, 10):
        candidate = factor * magnitude
        if candidate >= rough:
            return max(candidate, 0.01)
    return rough


def _short_date(stamp: str) -> str:
    text = str(stamp or "")
    try:
        return datetime.fromisoformat(text).strftime("%b %d")
    except ValueError:
        return text[:10]


class PriceChart(tk.Canvas):
    """Delivered-total line chart drawn on a plain Tk canvas."""

    def __init__(self, master, **kwargs) -> None:
        super().__init__(master, background=BG, highlightthickness=0, **kwargs)
        self._points: list[dict] = []
        self._title = ""
        self._empty_message = "Run research to start building price history."
        self.bind("<Configure>", lambda _event: self._redraw())

    def show(self, points: list[dict], title: str = "") -> None:
        self._points = [point for point in points if point.get("total") is not None]
        self._title = title
        self._redraw()

    def show_empty(self, message: str = "") -> None:
        self._points = []
        self._title = ""
        self._empty_message = message or "Run research to start building price history."
        self._redraw()

    # ------------------------------------------------------------------ draw

    def _redraw(self) -> None:
        self.delete("all")
        width = max(140, self.winfo_width())
        height = max(110, self.winfo_height())
        left, right = PAD_LEFT, width - PAD_RIGHT
        top, bottom = PAD_TOP, height - PAD_BOTTOM
        if right <= left or bottom <= top:
            return

        if self._title:
            self.create_text(left, 12, text=self._title, anchor="w", fill=TEXT,
                             font=("Segoe UI", 10, "bold"))

        if not self._points:
            self.create_text(width / 2, height / 2, text=self._empty_message, fill=MUTED,
                             width=max(200, width - 80), justify="center", font=("Segoe UI", 10))
            return

        totals = [float(point["total"]) for point in self._points]
        lowest, highest = min(totals), max(totals)
        if highest - lowest < 0.01:
            lowest, highest = lowest - 1.0, highest + 1.0
        step = _nice_step(highest - lowest)
        axis_low = max(0.0, (int(lowest / step)) * step - step)
        axis_high = (int(highest / step) + 1) * step
        if axis_high <= axis_low:
            axis_high = axis_low + step

        def y_for(value: float) -> float:
            ratio = (value - axis_low) / (axis_high - axis_low)
            return bottom - ratio * (bottom - top)

        tick = axis_low
        while tick <= axis_high + 1e-6:
            y = y_for(tick)
            self.create_line(left, y, right, y, fill=GRID, dash=(2, 4))
            self.create_text(left - 8, y, text=format_money(tick), anchor="e",
                             fill=AXIS, font=("Segoe UI", 8))
            tick += step

        self.create_line(left, top, left, bottom, fill=AXIS)
        self.create_line(left, bottom, right, bottom, fill=AXIS)

        count = len(self._points)
        spacing = 0 if count <= 1 else (right - left) / (count - 1)

        def x_for(index: int) -> float:
            return left + spacing * index

        label_every = max(1, count // 6)
        for index, point in enumerate(self._points):
            if count <= 6 or index % label_every == 0 or index == count - 1:
                self.create_text(x_for(index), bottom + 14,
                                 text=_short_date(point.get("captured_at", "")),
                                 fill=AXIS, font=("Segoe UI", 8))

        self._draw_series([point.get("same") for point in self._points], x_for, y_for, SAME, dashed=True)
        self._draw_series([point.get("alternative") for point in self._points], x_for, y_for,
                          ALTERNATIVE, dashed=True)
        self._draw_series(totals, x_for, y_for, ORIGINAL)

        last = totals[-1]
        marker_y = y_for(last)
        last_x = x_for(count - 1)
        self.create_oval(last_x - 4, marker_y - 4, last_x + 4, marker_y + 4, fill=ORIGINAL, outline=BG)
        label = format_money(last)
        if count > 1:
            label += f"  ({last - totals[-2]:+,.2f})"
        self.create_text(last_x, marker_y - 14, text=label,
                         anchor="e" if last_x > right - 90 else "w",
                         fill=ORIGINAL, font=("Segoe UI", 9, "bold"))

        summary = (f"{count} observation{'s' if count != 1 else ''} · low {format_money(min(totals))} · "
                   f"high {format_money(max(totals))}")
        self.create_text(left, top - 12, text=summary, anchor="w", fill=MUTED, font=("Segoe UI", 8))

        legend_y = height - 16
        self._legend(left, legend_y, ORIGINAL, "original")
        self._legend(left + 82, legend_y, SAME, "same product")
        self._legend(left + 196, legend_y, ALTERNATIVE, "alternative")

    def _draw_series(self, values, x_for, y_for, colour: str, dashed: bool = False) -> None:
        coords = [(x_for(index), y_for(float(value)))
                  for index, value in enumerate(values) if value is not None]
        if not coords:
            return
        if len(coords) > 1:
            self.create_line([value for pair in coords for value in pair], fill=colour,
                             width=2, dash=(4, 3) if dashed else ())
        for x, y in coords:
            self.create_oval(x - 3, y - 3, x + 3, y + 3, fill=colour, outline=BG)

    def _legend(self, x: float, y: float, colour: str, text: str) -> None:
        self.create_line(x, y, x + 16, y, fill=colour, width=2)
        self.create_text(x + 22, y, text=text, anchor="w", fill=MUTED, font=("Segoe UI", 8))
