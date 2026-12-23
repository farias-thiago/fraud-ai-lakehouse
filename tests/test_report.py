"""Formatting helpers of the static Risk Intelligence report (dashboards/report/build_report.py)."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "dashboards" / "report" / "build_report.py"
_spec = importlib.util.spec_from_file_location("build_report", _PATH)
report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report)


def test_relative_change_against_the_rule():
    assert report.rel_change(173_259_950.77, 487_753_850.13) == "↓ 64.5%"
    assert report.rel_change(2_497, 1_542) == "↑ 61.9%"


def test_point_change_between_shares():
    assert report.pts_change(0.9348, 0.8165) == "↑ 11.8 pp"
    assert report.pts_change(0.31, 0.45) == "↓ 14.0 pp"


def test_exact_zero_is_not_shown_with_decimals():
    # regression: a zero error rate rendered as "0.00%", which reads like a rounded non-zero value
    assert report.pct(0.0, 2) == "0%"
    assert report.pct(0.043193, 2) == "4.32%"
    assert report.pct(0.00004, 2) == "0.00%"


def test_money_in_millions():
    assert report.money(314_493_899.36) == "$314.5M"


def test_window_label():
    assert report.window_label("2025-01-26", "2025-01-31") == "Jan 26–31, 2025"
    assert report.window_label("2025-01-30", "2025-02-02") == "Jan 30 – Feb 2"


def test_sparkline_stays_inside_its_box():
    pts = [tuple(map(float, p.split(","))) for p in report.spark_points([3, 9, 1, 5]).split()]
    assert pts[0][0] == 0 and pts[-1][0] == pytest.approx(260)
    assert min(y for _, y in pts) == pytest.approx(4) and max(y for _, y in pts) == pytest.approx(48)


def test_flat_sparkline_does_not_divide_by_zero():
    assert len(report.spark_points([2, 2, 2]).split()) == 3


@pytest.mark.parametrize("top", [7, 320, 24_854, 1_000])
def test_ticks_cover_the_maximum(top):
    ticks = report.nice_ticks(top)
    assert ticks[0] == 0 and ticks[-1] >= top
