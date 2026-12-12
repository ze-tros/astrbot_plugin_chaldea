"""Unit tests for the inline SVG line chart."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.charts import count_ceiling, fmt_tick, line_chart, nice_ceiling  # noqa: E402


def chart(**options: object) -> str:
    """A 712x310 chart whose plot spans x 46..646 and y 26..268, with a line through three points."""
    base: dict[str, object] = {"points": [(1, 0.0), (2, 1.0), (4, 0.5)], "x_max": 4, "y_max": 2, "x_step": 2, "y_step": 1}
    base.update(options)
    return line_chart(**base)  # type: ignore[arg-type]


class NiceCeilingTests(unittest.TestCase):
    def test_finest_step_within_six_intervals(self) -> None:
        self.assertEqual(nice_ceiling(2.255), (0.5, 2.5))
        self.assertEqual(nice_ceiling(2.8), (0.5, 3.0))
        self.assertEqual(nice_ceiling(4.0), (1.0, 4.0))
        self.assertEqual(nice_ceiling(9.1), (2.0, 10.0))
        self.assertEqual(nice_ceiling(16.7), (5.0, 20.0))
        self.assertEqual(nice_ceiling(100), (20.0, 100.0))

    def test_float_noise_never_adds_an_interval(self) -> None:
        self.assertEqual(nice_ceiling(0.6), (0.1, 0.6))
        self.assertEqual(nice_ceiling(2.8000000000000003), (0.5, 3.0))

    def test_zero_negative_and_unfinite(self) -> None:
        self.assertEqual(nice_ceiling(0), (1.0, 1.0))
        self.assertEqual(nice_ceiling(-3), (1.0, 1.0))
        for bad in (float("inf"), float("nan")):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                nice_ceiling(bad)

    def test_counts_only_get_whole_number_steps(self) -> None:
        self.assertEqual(count_ceiling(754), (200.0, 800.0))
        self.assertEqual(count_ceiling(13), (5.0, 15.0))
        self.assertEqual(count_ceiling(3), (1.0, 3.0))
        self.assertEqual(count_ceiling(1), (1.0, 1.0))

    def test_tick_labels_drop_the_trailing_zero(self) -> None:
        labels = [fmt_tick(value) for value in (2.5, 3.0, 0.5, 0.25, 2500, 12500)]
        self.assertEqual(labels, ["2.5", "3", "0.5", "0.25", "2,500", "12,500"])


class LineChartTests(unittest.TestCase):
    def test_points_map_onto_the_plot(self) -> None:
        svg = chart()
        self.assertIn('<polyline class="line" points="196.0,268.0 346.0,147.0 646.0,207.5"/>', svg)
        self.assertIn('<circle class="end" cx="646.0" cy="207.5" r="5"/>', svg)
        self.assertIn('<svg class="line-chart" viewBox="0 0 712 310" width="712" height="310"', svg)

    def test_grid_tick_labels_and_axis_titles(self) -> None:
        svg = chart(x_title="累计抽数（抽）", y_title="出率（%）")
        self.assertIn('<line class="grid" x1="46" y1="268.0" x2="646" y2="268.0"/>', svg)
        self.assertIn('<text class="tick" x="38" y="272.0" text-anchor="end">0</text>', svg)
        self.assertIn('<text class="tick" x="38" y="151.0" text-anchor="end">1</text>', svg)
        self.assertIn('<text class="tick" x="346.0" y="287" text-anchor="middle">2</text>', svg)
        self.assertEqual((svg.count('class="grid"'), svg.count('class="tick"')), (3, 6), "three rows, three columns")
        self.assertIn('<text class="axis" x="46" y="14">出率（%）</text>', svg)
        self.assertIn('<text class="axis" x="346.0" y="302" text-anchor="middle">累计抽数（抽）</text>', svg)

    def test_reference_line_marks_and_end_label(self) -> None:
        svg = chart(reference=(1.0, "期望 1%"), marks=[(2, 1.0)], end_label="0.500%")
        self.assertIn('<line class="ref" x1="46" y1="147.0" x2="646" y2="147.0"/>', svg)
        self.assertIn('<text class="ref-label" x="654" y="151.0">期望 1%</text>', svg)
        self.assertIn('<circle class="mark" cx="346.0" cy="147.0" r="3.5"/>', svg)
        self.assertIn('<text class="end-label" x="654" y="211.5">0.500%</text>', svg)
        self.assertEqual(chart().count('class="ref"'), 0)

    def test_large_pull_counts_keep_readable_axis_labels_and_the_last_tick(self) -> None:
        svg = chart(x_max=300_000, x_step=50_000)
        self.assertEqual(svg.count('text-anchor="middle"'), 4)
        self.assertIn('>100,000</text>', svg)
        self.assertIn('>300,000</text>', svg)
        self.assertNotIn('>250,000</text>', svg)

    def test_end_label_keeps_clear_of_the_reference_label(self) -> None:
        above = chart(points=[(1, 0.0), (4, 1.05)], reference=(1.0, "期望 1%"), end_label="1.050%")
        self.assertIn('<text class="end-label" x="654" y="136.0">1.050%</text>', above)
        below = chart(points=[(1, 0.0), (4, 0.96)], reference=(1.0, "期望 1%"), end_label="0.960%")
        self.assertIn('<text class="end-label" x="654" y="166.0">0.960%</text>', below)

    def test_points_above_the_axis_are_clipped_and_text_is_escaped(self) -> None:
        svg = chart(points=[(1, 5.0), (4, 1.0)], x_title="< pulls >")
        self.assertRegex(
            svg,
            r'<clipPath id="[0-9a-f]{8}"><rect x="46" y="26" width="600" height="242"/></clipPath>'
            r'<g clip-path="url\(#[0-9a-f]{8}\)"><polyline class="line" points="196.0,-337.0 646.0,147.0"/></g>',
        )
        self.assertIn("&lt; pulls &gt;", svg)
        self.assertNotIn("< pulls >", svg)

    def test_lead_in_is_dashed_with_hollow_dots_before_the_line(self) -> None:
        svg = line_chart(
            [(100, 1.0), (200, 1.5)],
            x_max=1000,
            y_max=5,
            x_step=200,
            y_step=1,
            lead=[(50, 0.8), (100, 1.0)],
        )
        lead, line = svg.split('<polyline class="line"')
        self.assertIn('<polyline class="lead" points="76.0,229.3 106.0,219.6"/>', lead, "inside the clipped group, before the line")
        self.assertEqual(lead.count('class="lead-mark"'), 2)
        self.assertIn('<circle class="lead-mark" cx="76.0" cy="229.3" r="2.8"/>', lead)
        self.assertEqual(line.count("lead"), 0)
        # no lead: exactly the markup of before
        self.assertNotIn("lead", line_chart([(1, 1)], x_max=2, y_max=2, x_step=1, y_step=1))
        # the divider between the estimated stretch and the recorded one
        divided = line_chart([(1, 1)], x_max=1000, y_max=2, x_step=200, y_step=1, split=940)
        self.assertIn('<line class="split" x1="610.0" y1="26" x2="610.0" y2="268"/>', divided)
        for outside in (0, 1000, None, -5):
            with self.subTest(split=outside):
                self.assertNotIn("split", line_chart([(1, 1)], x_max=1000, y_max=2, x_step=200, y_step=1, split=outside))

    def test_without_points_there_is_no_end_marker(self) -> None:
        svg = chart(points=[], end_label="x")
        self.assertIn('<polyline class="line" points=""/>', svg)
        self.assertNotIn('class="end"', svg)
        self.assertNotIn("x</text>", svg)


if __name__ == "__main__":
    unittest.main()
