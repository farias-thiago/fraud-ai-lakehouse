from pathlib import Path

import pytest

from fraud_lakehouse.replay import pending_steps, replay


def _stage(volume: Path, steps: list[int], customer_steps: list[int]) -> None:
    for feed, feed_steps in (("transactions", steps), ("customers", customer_steps)):
        d = volume / "staging" / feed
        d.mkdir(parents=True, exist_ok=True)
        for s in feed_steps:
            (d / f"{feed}_step_{s:04d}.csv").write_text(f"step\n{s}\n")


def _incoming(volume: Path, feed: str) -> list[str]:
    return sorted(p.name for p in (volume / "incoming" / feed).iterdir())


def test_replays_the_next_hours_in_order(tmp_path):
    _stage(tmp_path, [1, 2, 3, 10], [1, 3])
    assert replay(tmp_path, 2) == [1, 2]
    assert _incoming(tmp_path, "transactions") == ["transactions_step_0001.csv", "transactions_step_0002.csv"]
    assert _incoming(tmp_path, "customers") == ["customers_step_0001.csv"]
    assert replay(tmp_path, 5) == [3, 10]
    assert pending_steps(tmp_path) == []


def test_rerun_is_idempotent(tmp_path):
    _stage(tmp_path, [1, 2], [1])
    replay(tmp_path, 1)
    replay(tmp_path, 1)
    assert replay(tmp_path, 1) == []
    assert len(_incoming(tmp_path, "transactions")) == 2


def test_no_temp_files_left_behind(tmp_path):
    _stage(tmp_path, [1], [1])
    replay(tmp_path, 1)
    leftovers = [p for p in (tmp_path / "incoming").rglob(".*")]
    assert leftovers == []


def test_hours_must_be_positive(tmp_path):
    with pytest.raises(ValueError):
        replay(tmp_path, 0)


def test_a_feed_added_later_is_backfilled_for_arrived_hours(tmp_path):
    _stage(tmp_path, [1, 2, 3], [1])
    replay(tmp_path, 2)
    d = tmp_path / "staging" / "disputes"
    d.mkdir(parents=True)
    for s in (1, 3):
        (d / f"disputes_step_{s:04d}.json").write_text("{}\n")
    assert replay(tmp_path, 1) == [3]
    assert _incoming(tmp_path, "disputes") == ["disputes_step_0001.json", "disputes_step_0003.json"]
