"""Formatting helpers of the static Risk Intelligence report (dashboards/report/build_report.py)."""

import importlib.util
import shutil
import subprocess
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


def test_close_tolerates_float_noise_only():
    assert report.close(173259950.77, 173259950.77000001)
    assert not report.close(173259950.77, 173259951.77)
    assert report.close(None, None) and not report.close(None, 0.0)


def test_mismatches_name_the_kpi_that_differs():
    actual = {"k_cost": {"model": 1.0, "rule": 2.0}}
    assert report.mismatches(actual, {"k_cost": {"model": 1.0, "rule": 2.0}}) == []
    assert report.mismatches(actual, {"k_cost": {"model": 1.5, "rule": 2.0}}) == [
        "k_cost.model: page 1.0 vs SQL 1.5"
    ]


def test_columnar_round_trip():
    rows = [{"day": "2025-01-26", "n": 3}, {"day": "2025-01-27", "n": 4}]
    assert report.columnar(rows) == {"cols": ["day", "n"], "rows": [["2025-01-26", 3], ["2025-01-27", 4]]}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_engine_core_rules():
    engine = _PATH.with_name("engine.js")
    script = Path(__file__).with_name("js") / "engine_test.js"
    out = subprocess.run(["node", str(script), str(engine)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
