import json

import pandas as pd

from fraud_lakehouse.disputes import Rates, format_amount, format_date, generate_disputes, write_disputes


def _tx(n_fraud=200, n_legit=20000):
    rows = []
    for i in range(n_fraud):
        rows.append((1 + i % 700, "TRANSFER" if i % 2 else "CASH_OUT", 1000.0 + i, f"CF{i}", 1))
    for i in range(n_legit):
        rows.append((1 + i % 700, "CASH_OUT", 50.0 + i, f"CL{i}", 0))
    rows.append((5, "PAYMENT", 10.0, "CP1", 0))
    return pd.DataFrame(rows, columns=["step", "type", "amount", "nameOrig", "isFraud"])


def test_amount_formats_follow_the_language():
    assert format_amount(9839.64, "en", 0) == "$9,839.64"
    assert format_amount(9839.64, "es", 0) == "9.839,64"
    assert format_amount(9839.64, "fr", 0) == "9 839,64"
    assert format_amount(9839.64, "de", 1) == "9839.64"
    assert format_amount(9839.64, "en", 2) == "about 9.8k"


def test_date_mentions_day_and_hour():
    assert format_date(28, "en") == " on Jan 2 around 3:00"
    assert "Januar" in format_date(28, "de")


def test_roughly_sixty_percent_of_frauds_are_reported():
    _, truth = generate_disputes(_tx(), rates=Rates(not_a_dispute=10))
    reported = truth[(truth["is_fraud"] == 1)]
    assert 100 <= len(reported) <= 140
    assert set(reported["claim_type"]) <= {"UNAUTHORIZED_TRANSACTION", "ACCOUNT_TAKEOVER"}


def test_only_transfers_and_cash_outs_are_disputed():
    _, truth = generate_disputes(_tx(), rates=Rates(not_a_dispute=10))
    assert set(truth["type"].dropna()) <= {"TRANSFER", "CASH_OUT"}
    assert (truth["claim_type"] == "NOT_A_DISPUTE").sum() == 10


def test_messages_never_leak_the_truth():
    messages, _ = generate_disputes(_tx(), rates=Rates(not_a_dispute=5))
    for m in messages:
        assert set(m) == {"dispute_id", "customer_id", "channel", "received_at", "message", "received_step"}
        assert "fraud" not in m["message"].lower()


def test_dispute_arrives_after_the_transaction():
    _, truth = generate_disputes(_tx(), rates=Rates(not_a_dispute=0))
    assert (truth["received_step"] >= truth["step"]).all()
    assert truth["received_step"].max() <= 743


def test_generation_is_deterministic():
    a, _ = generate_disputes(_tx(), seed=3)
    b, _ = generate_disputes(_tx(), seed=3)
    assert a == b


def test_write_disputes_one_jsonl_file_per_received_hour(tmp_path):
    messages, _ = generate_disputes(_tx(), rates=Rates(not_a_dispute=5))
    counts = write_disputes(messages, tmp_path)
    assert sum(counts.values()) == len(messages)
    first = next(iter(sorted(tmp_path.glob("*.json"))))
    row = json.loads(first.read_text().splitlines()[0])
    assert "received_step" not in row


def test_unauthorized_templates_do_not_describe_an_account_takeover():
    from fraud_lakehouse.disputes import UNAUTHORIZED

    words = ("access", "permiso", "utilise", "zugriff", "pin", "password")
    for templates in UNAUTHORIZED.values():
        for t in templates:
            assert not any(w in t.lower() for w in words), t


def test_written_value_matches_what_the_text_says():
    from fraud_lakehouse.disputes import written_value

    assert written_value(9839.64, "en", 0) == 9839.64
    assert written_value(9839.64, "en", 2) == 9800.0
    assert written_value(9839.64, "es", 2) == 10000.0


def test_truth_keeps_every_field_it_is_given():
    _, truth = generate_disputes(_tx(), rates=Rates(not_a_dispute=3))
    assert truth["written_amount"].notna().sum() > 0
    assert truth.loc[truth["stated_amount"].isna(), "written_amount"].isna().all()
