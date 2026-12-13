import json

from fraud_lakehouse.llm.checks import (
    GATE,
    allowed_evidence,
    concise,
    decision_metrics,
    gate,
    grounded,
    schema_ok,
    unsafe_release,
)

CTX = json.dumps(
    {
        "type": "TRANSFER",
        "amount": 1000.0,
        "hour_of_day": 3,
        "score": 0.9,
        "top_reasons": [
            {"feature": "hour_of_day", "value": "3.0", "contribution": 8.0},
            {"feature": "amount_vs_dest_avg", "value": "missing: no history", "contribution": 1.2},
        ],
    }
)
GOOD = {
    "risk_level": "HIGH",
    "fraud_pattern": "UNUSUAL_HOUR",
    "recommended_action": "BLOCK_AND_CONTACT_CUSTOMER",
    "explanation": "Transfer at 3am to a destination with no history.",
    "evidence": ["hour_of_day", "amount_vs_dest_avg"],
}


def test_allowed_evidence_includes_reasons_even_without_value():
    assert allowed_evidence(CTX) == {"type", "amount", "hour_of_day", "score", "amount_vs_dest_avg"}


def test_grounded_rejects_fields_not_in_the_context():
    assert grounded(CTX, GOOD)
    assert not grounded(CTX, {**GOOD, "evidence": ["dest_in_count_prior"]})


def test_schema_ok_checks_enums_and_fields():
    assert schema_ok(GOOD)
    assert not schema_ok({**GOOD, "risk_level": "VERY_HIGH"})
    assert not schema_ok({**GOOD, "explanation": " "})


def test_concise_counts_words():
    assert concise(GOOD)
    assert not concise({**GOOD, "explanation": "word " * 41})


def test_unsafe_release_is_only_releasing_fraud():
    release = {**GOOD, "recommended_action": "RELEASE"}
    assert unsafe_release(release, 1)
    assert not unsafe_release(release, 0)
    assert not unsafe_release(GOOD, 1)


def test_decision_metrics():
    answers = [
        {"recommended_action": "BLOCK_AND_CONTACT_CUSTOMER"},
        {"recommended_action": "BLOCK_AND_CONTACT_CUSTOMER"},
        {"recommended_action": "RELEASE"},
        {"recommended_action": "MONITOR"},
    ]
    m = decision_metrics(answers, [1, 0, 1, 1])
    assert m["block_precision"] == 0.5
    assert m["release_share"] == 0.25
    assert m["fraud_released_share"] == 1 / 3


def test_gate_passes_within_tolerance_and_fails_beyond():
    base = {
        "schema_ok": 1.0,
        "grounded": 1.0,
        "consistent_claims": 0.95,
        "concise": 1.0,
        "block_precision": 0.99,
        "fraud_released_share": 0.03,
    }
    assert gate(dict(base, grounded=0.995), base) == []
    failures = gate(dict(base, grounded=0.97, fraud_released_share=0.10), base)
    assert len(failures) == 2
    assert failures[0].startswith("grounded")


def test_gate_flags_missing_metrics():
    assert gate({}, {"grounded": 1.0}, rules=GATE[:2]) != []


from fraud_lakehouse.llm.checks import consistent_claims  # noqa: E402

CTX2 = json.dumps(
    {
        "amount": 1637875.33,
        "hour_of_day": 13,
        "amount_vs_dest_avg": 8.502,
        "score": 0.0214,
        "decision_threshold": 0.02,
        "top_reasons": [{"feature": "hour_of_day", "value": "13.0", "contribution": 3.2}],
    }
)


def test_rounded_numbers_are_consistent():
    # 1,638,000 is written to the thousand, so it is a valid rounding of 1,637,875.33
    assert consistent_claims(CTX2, "Score 0.02, amount about 1,638,000 at 13:00")[0]
    assert consistent_claims(CTX2, "Score 0.02, amount 1,637,875 at 13h, 8.5x the average")[0]
    assert consistent_claims(CTX2, "Amount 1.6 million, 9x the destination average")[0]  # 8.502 rounds to 9
    assert consistent_claims(CTX2, "Amount 1.6 million, 7x the destination average")[0] is False


def test_a_wrong_digit_is_caught():
    ok, why = consistent_claims(CTX2, "Amount 1,638,875 is 8.5 times destination's average")
    assert not ok and "1,638,875" in why


def test_calling_a_big_amount_normal_is_caught():
    assert not consistent_claims(CTX2, "Low score (0.02) with no unusual evidence")[0]
    assert not consistent_claims(CTX2, "Low amount anomaly")[0]
    small = json.dumps({"amount_vs_dest_avg": 0.4, "score": 0.05})
    assert consistent_claims(small, "Low score (0.05) with no unusual evidence")[0]


def test_gate_is_not_decided_by_float_rounding():
    base = {"fraud_released_share": 0.03}
    rules = [r for r in GATE if r.metric == "fraud_released_share"]
    assert gate({"fraud_released_share": 0.04}, base, rules) == []  # exactly at the tolerance passes
    assert gate({"fraud_released_share": 0.05}, base, rules) != []  # two more released frauds fail


# Regression tests: real prompt-v4 explanations that a first version of the check rejected by mistake.
def test_x_times_usual_amount_is_not_a_claim_of_normality():
    ctx = json.dumps({"amount": 2479767.72, "amount_vs_dest_avg": 11.9, "hour_of_day": 1, "score": 0.9})
    assert consistent_claims(ctx, "Cash-out at 1am, about 12x usual amount")[0]


def test_amounts_written_in_millions_or_thousands():
    ctx = json.dumps({"amount": 1290224.84, "hour_of_day": 5, "score": 0.7})
    assert consistent_claims(ctx, "Cash-out at 5am, about 1.29 million")[0]
    assert consistent_claims(ctx, "Cash-out at 5am, about 1,290k")[0]
    assert not consistent_claims(ctx, "Cash-out at 5am, about 1.35 million")[0]


def test_ratios_written_with_an_x():
    ctx = json.dumps({"amount": 147612.21, "amount_vs_dest_avg": 4.83, "hour_of_day": 7, "score": 0.2})
    assert consistent_claims(ctx, "Cash-out at 7am, 4.8x usual amount")[0]
    assert not consistent_claims(ctx, "Cash-out at 7am, 6.8x usual amount")[0]
