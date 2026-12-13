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
        "faithful_explanation": 0.9,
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
