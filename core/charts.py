"""Inline SVG line charts for the cards, drawn here so the cards need no scripting."""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from html import escape

NICE_STEPS = (1, 2, 2.5, 5)
WHOLE_STEPS = (1, 2, 5)
"""Patterns of axis tick steps: for any quantity, and for counts that have no fractions."""

MAX_TICKS = 6
"""Number of intervals an axis gets at most."""

PAD_LEFT, PAD_RIGHT, PAD_TOP, PAD_BOTTOM = 46, 66, 26, 42
"""Space around the plot for tick labels, axis titles and the labels at a line's right end."""


def _steps(mantissas: Sequence[float]) -> list[float]:
    return [mantissa * 10.0**exponent for exponent in range(-9, 18) for mantissa in mantissas]


def fmt_tick(value: float) -> str:
    """``2.5``, ``0.5``, ``1000``: an axis label without a trailing ``.0``."""
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def nice_ceiling(value: float, *, mantissas: Sequence[float] = NICE_STEPS, min_step: float = 0.0) -> tuple[float, float]:
    """``(step, top)``: the finest round step from ``min_step`` up whose multiples reach ``value``.

    At most ``MAX_TICKS`` intervals are used; ``top`` is the smallest multiple of ``step``
    that is not below ``value``.
    """
    target = max(float(value), 0.0)
    if not math.isfinite(target):
        raise ValueError("value must be finite")
    if not target:
        return 1.0, 1.0
    for step in _steps(mantissas):
        if step < min_step:
            continue
        ticks = math.ceil(target / step - 1e-9)
        if ticks <= MAX_TICKS:
            return step, float(f"{step * ticks:.10g}")
    raise ValueError("value is out of range")  # pragma: no cover - every finite value finds a step


def count_ceiling(value: float) -> tuple[float, float]:
    """``nice_ceiling`` for a count such as a number of summons: whole-number steps only."""
    return nice_ceiling(value, mantissas=WHOLE_STEPS, min_step=1.0)


def line_chart(
    points: Sequence[tuple[float, float]],
    *,
    x_max: float,
    y_max: float,
    x_step: float,
    y_step: float,
    reference: tuple[float, str] | None = None,
    marks: Sequence[tuple[float, float]] = (),
    end_label: str = "",
    x_title: str = "",
    y_title: str = "",
    width: int = 712,
    height: int = 310,
    lead: Sequence[tuple[float, float]] = (),
    split: float | None = None,
) -> str:
    """Markup of a line chart as an inline ``<svg>``.

    Draws the grid with tick labels, the line through ``points`` with a dot at each of
    ``marks``, a ring and ``end_label`` at the last point, and ``reference`` (a
    ``(level, label)`` pair) as a dashed line. Points above ``y_max`` are cut off at the
    top edge of the plot.

    ``lead`` are coordinates drawn before ``points`` as a thin dashed line with small
    hollow dots, for a stretch that is known per banner rather than per pull. ``split`` is
    the x where that stretch ends: a thin vertical line marks it.
    """
    left, top = PAD_LEFT, PAD_TOP
    right, bottom = width - PAD_RIGHT, height - PAD_BOTTOM
    plot_w, plot_h = right - left, bottom - top

    def across(x: float) -> float:
        return left + plot_w * x / x_max

    def along(y: float) -> float:
        return bottom - plot_h * y / y_max

    def at(x: float, y: float) -> str:
        return f"{across(x):.1f},{along(y):.1f}"

    parts: list[str] = []
    for index in range(round(y_max / y_step) + 1):
        value = index * y_step
        y = along(value)
        parts.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}"/>')
        parts.append(f'<text class="tick" x="{left - 8}" y="{y + 4:.1f}" text-anchor="end">{fmt_tick(value)}</text>')
    intervals = round(x_max / x_step)
    # At the card's 28px type size, a five-digit count plus its thousands separator
    # fills a 100-unit interval. Thin labels only, keeping the plot and both ends fixed.
    label_width = len(fmt_tick(x_max)) * 17 + 12
    stride = max(1, math.ceil(label_width * intervals / plot_w))
    for index in range(intervals + 1):
        if 0 < index < intervals and (index % stride or intervals - index < stride):
            continue
        value = index * x_step
        parts.append(f'<text class="tick" x="{across(value):.1f}" y="{bottom + 19}" text-anchor="middle">{fmt_tick(value)}</text>')
    if y_title:
        parts.append(f'<text class="axis" x="{left}" y="14">{escape(y_title)}</text>')
    if x_title:
        parts.append(f'<text class="axis" x="{(left + right) / 2:.1f}" y="{height - 8}" text-anchor="middle">{escape(x_title)}</text>')

    ref_y: float | None = None
    if reference is not None:
        level, label = reference
        ref_y = along(min(level, y_max))
        parts.append(f'<line class="ref" x1="{left}" y1="{ref_y:.1f}" x2="{right}" y2="{ref_y:.1f}"/>')
        parts.append(f'<text class="ref-label" x="{right + 8}" y="{ref_y + 4:.1f}">{escape(label)}</text>')

    clip = uuid.uuid4().hex[:8]
    parts.append(f'<clipPath id="{clip}"><rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}"/></clipPath>')
    if split is not None and 0 < split < x_max:
        parts.append(f'<line class="split" x1="{across(split):.1f}" y1="{top}" x2="{across(split):.1f}" y2="{bottom}"/>')
    parts.append(f'<g clip-path="url(#{clip})">')
    if lead:
        parts.append(f'<polyline class="lead" points="{" ".join(at(x, y) for x, y in lead)}"/>')
        parts.extend(f'<circle class="lead-mark" cx="{across(x):.1f}" cy="{along(y):.1f}" r="2.8"/>' for x, y in lead)
    parts.append(f'<polyline class="line" points="{" ".join(at(x, y) for x, y in points)}"/>')
    parts.extend(f'<circle class="mark" cx="{across(x):.1f}" cy="{along(y):.1f}" r="3.5"/>' for x, y in marks)
    parts.append("</g>")

    if points:
        last_x, last_y = points[-1]
        label_y = along(last_y)
        parts.append(f'<circle class="end" cx="{across(last_x):.1f}" cy="{label_y:.1f}" r="5"/>')
        if end_label:
            # the end label keeps its distance from the reference label
            if ref_y is not None and abs(label_y - ref_y) < 15:
                label_y = ref_y + (15 if label_y >= ref_y else -15)
            label_y = min(max(label_y, top + 6), bottom - 2)
            parts.append(f'<text class="end-label" x="{right + 8}" y="{label_y + 4:.1f}">{escape(end_label)}</text>')
    return (
        f'<svg class="line-chart" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
        f'aria-label="{escape(x_title)} / {escape(y_title)}">' + "".join(parts) + "</svg>"
    )
