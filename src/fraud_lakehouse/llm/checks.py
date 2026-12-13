"""Deterministic checks on triage answers and the regression gate (pure Python, unit-tested).

The same grounding rule runs in SQL at triage time (ungrounded_evidence) and here in the evaluation, so the two
can never disagree about what "grounded" means.
"""

import json
from dataclasses import dataclass

from fraud_lakehouse.llm.triage_prompt import ACTIONS, PATTERNS, RISK_LEVELS

MAX_WORDS = 40


def allowed_evidence(context_json: str) -> set[str]:
    """Fields an answer may cite: context fields with a value, plus the model's reasons."""
    ctx = json.loads(context_json)
    allowed = {k for k, v in ctx.items() if v is not None and k != "top_reasons"}
    allowed |= {r["feature"] for r in ctx.get("top_reasons") or [] if r.get("feature")}
    return allowed


def schema_ok(answer: dict) -> bool:
    return (
        answer.get("risk_level") in RISK_LEVELS
        and answer.get("fraud_pattern") in PATTERNS
        and answer.get("recommended_action") in ACTIONS
        and bool((answer.get("explanation") or "").strip())
        and isinstance(answer.get("evidence"), list)
    )


def grounded(context_json: str, answer: dict) -> bool:
    return set(answer.get("evidence") or []) <= allowed_evidence(context_json)


def concise(answer: dict) -> bool:
    return len((answer.get("explanation") or "").split()) <= MAX_WORDS


def unsafe_release(answer: dict, is_fraud: int) -> bool:
    """Releasing an alert that was fraud: the costliest mistake the triage can make."""
    return answer.get("recommended_action") == "RELEASE" and int(is_fraud) == 1


def decision_metrics(answers: list[dict], labels: list[int]) -> dict[str, float]:
    blocks = [
        y
        for a, y in zip(answers, labels, strict=True)
        if a.get("recommended_action") == "BLOCK_AND_CONTACT_CUSTOMER"
    ]
    releases = [y for a, y in zip(answers, labels, strict=True) if a.get("recommended_action") == "RELEASE"]
    frauds = sum(int(y) for y in labels) or 1
    return {
        "block_precision": sum(blocks) / len(blocks) if blocks else 0.0,
        "release_share": len(releases) / len(answers) if answers else 0.0,
        "fraud_released_share": sum(
            int(a.get("recommended_action") == "RELEASE" and y == 1)
            for a, y in zip(answers, labels, strict=True)
        )
        / frauds,
    }


@dataclass(frozen=True)
class Rule:
    metric: str
    higher_is_better: bool
    tolerance: float


# A candidate prompt fails the gate if any metric is worse than the baseline by more than its tolerance.
GATE = [
    Rule("schema_ok", True, 0.0),
    Rule("grounded", True, 0.01),
    Rule("faithful_explanation", True, 0.05),
    Rule("concise", True, 0.05),
    Rule("block_precision", True, 0.03),
    Rule("fraud_released_share", False, 0.02),
]


def gate(candidate: dict[str, float], baseline: dict[str, float], rules: list[Rule] = GATE) -> list[str]:
    """Human-readable failures; an empty list means the candidate passes."""
    failures = []
    for r in rules:
        if r.metric not in candidate or r.metric not in baseline:
            failures.append(f"{r.metric}: missing")
            continue
        c, b = candidate[r.metric], baseline[r.metric]
        worse = (b - c) if r.higher_is_better else (c - b)
        if worse > r.tolerance:
            failures.append(f"{r.metric}: {c:.3f} vs baseline {b:.3f} (tolerance {r.tolerance:.2f})")
    return failures
