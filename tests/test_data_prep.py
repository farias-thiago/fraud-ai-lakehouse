from datetime import UTC, datetime

import pandas as pd
import pytest

from fraud_lakehouse.customers import CDC_COLUMNS, generate_customer_cdc
from fraud_lakehouse.split import PAYSIM_COLUMNS, first_seen_accounts, split_by_step
from fraud_lakehouse.timeline import step_file_name, step_to_ts


def _paysim_sample() -> pd.DataFrame:
    rows = [
        (1, "PAYMENT", 9839.64, "C1231006815", 170136.0, 160296.36, "M1979787155", 0.0, 0.0, 0, 0),
        (1, "TRANSFER", 181.0, "C1305486145", 181.0, 0.0, "C553264065", 0.0, 0.0, 1, 0),
        (2, "CASH_OUT", 181.0, "C840083671", 181.0, 0.0, "C38997010", 21182.0, 0.0, 1, 0),
        (2, "PAYMENT", 11668.14, "C1231006815", 160296.36, 148628.22, "M1230701703", 0.0, 0.0, 0, 0),
        (5, "DEBIT", 5337.77, "C712410124", 41720.0, 36382.23, "C195600860", 41898.0, 40348.79, 0, 0),
    ]
    return pd.DataFrame(rows, columns=PAYSIM_COLUMNS)


def test_step_to_ts_anchors_step_one():
    assert step_to_ts(1) == datetime(2025, 1, 1, tzinfo=UTC)
    assert step_to_ts(25) == datetime(2025, 1, 2, tzinfo=UTC)


def test_step_to_ts_rejects_step_zero():
    with pytest.raises(ValueError):
        step_to_ts(0)


def test_step_file_names_sort_in_arrival_order():
    names = [step_file_name("transactions", s) for s in (10, 2, 743, 1)]
    assert sorted(names) == [step_file_name("transactions", s) for s in (1, 2, 10, 743)]


def test_split_by_step_keeps_every_row(tmp_path):
    df = _paysim_sample()
    counts = split_by_step(df, tmp_path)
    assert counts == {1: 2, 2: 2, 5: 1}
    written = pd.concat(pd.read_csv(f) for f in sorted(tmp_path.glob("*.csv")))
    assert len(written) == len(df)
    assert list(written.columns) == PAYSIM_COLUMNS


def test_first_seen_uses_earliest_step():
    seen = first_seen_accounts(_paysim_sample()).set_index("customer_id")["first_step"]
    assert seen["C1231006815"] == 1
    assert seen["C840083671"] == 2
    assert len(seen) == 4


def _accounts(n: int, last_step: int = 743) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "customer_id": [f"C{1_000_000_000 + i}" for i in range(n)],
            "first_step": [1 + (i % (last_step - 1)) for i in range(n)],
        }
    )


def test_cdc_has_one_insert_per_customer():
    events = generate_customer_cdc(_accounts(5_000))
    inserts = events[events["sequence_num"] % 10 == 0]
    assert list(events.columns) == CDC_COLUMNS
    assert inserts["customer_id"].is_unique
    assert len(inserts) == 5_000


def test_cdc_changes_and_closes_come_after_the_insert():
    events = generate_customer_cdc(_accounts(20_000), change_rate=0.05, close_rate=0.01)
    first = events.groupby("customer_id")["sequence_num"].transform("min")
    later = events[events["sequence_num"] > first]
    assert len(later) > 0
    assert (later["event_step"] <= 743).all()
    assert events.groupby("customer_id")["sequence_num"].apply(lambda s: s.is_unique).all()
    closes = events[events["operation"] == "DELETE"]
    assert len(closes) > 0
    assert closes["email"].isna().all()


def test_cdc_is_deterministic_for_a_seed():
    a = generate_customer_cdc(_accounts(2_000), seed=7)
    b = generate_customer_cdc(_accounts(2_000), seed=7)
    pd.testing.assert_frame_equal(a, b)


def test_cdc_pii_is_obviously_fake():
    events = generate_customer_cdc(_accounts(1_000))
    upserts = events[events["operation"] == "UPSERT"]
    assert upserts["email"].str.endswith("@example.com").all()
    assert upserts["phone"].str.match(r"^\+1-555-\d{3}-\d{4}$").all()


def test_event_ts_matches_step():
    events = generate_customer_cdc(_accounts(100))
    row = events.iloc[0]
    assert row["event_ts"] == step_to_ts(int(row["event_step"])).strftime("%Y-%m-%dT%H:%M:%SZ")
