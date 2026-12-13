"""Deterministic checks on triage answers and the regression gate (pure Python, unit-tested).

The same grounding rule runs in SQL at triage time (ungrounded_evidence) and here in the evaluation, so the two
can never disagree about what "grounded" means.
"""

import json
import math
import re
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


NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?:\s*(million|thousand|k|m)\b)?", re.I)
SCALE = {"million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}
# "usual amount" alone is not a claim of normality: "12x usual amount" says the opposite
CALM = re.compile(r"\b(nothing unusual|no unusual|not unusual|normal amount)\b", re.I)
LOW_AMOUNT = re.compile(r"\blow amount\b", re.I)


def _context_numbers(ctx: dict) -> list[float]:
    values = [v for k, v in ctx.items() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    for r in ctx.get("top_reasons") or []:
        for key in ("value", "contribution"):
            try:
                values.append(float(r.get(key)))
            except (TypeError, ValueError):
                pass
    return values


def _tolerance(text: str) -> float:
    """Half a unit of the last digit written: '1,638,875' -> 0.5, '964,000' -> 500, '0.03' -> 0.005."""
    digits = text.replace(",", "")
    if "." in digits:
        return 0.5 * 10 ** -len(digits.split(".")[1])
    stripped = digits.rstrip("0")
    return 0.5 * 10 ** (len(digits) - len(stripped)) if stripped else 0.5


def consistent_claims(context_json: str, explanation: str) -> tuple[bool, str]:
    """Rule-checkable faithfulness: every number matches the context at the precision it is written, and the text
    never calls an amount normal (or low) when it is at least twice what the destination usually receives."""
    ctx = json.loads(context_json)
    text = explanation or ""
    values = _context_numbers(ctx)
    for match in NUMBER.finditer(text):
        scale = SCALE.get((match.group(2) or "").lower(), 1.0)
        n = float(match.group(1).replace(",", "")) * scale
        tol = _tolerance(match.group(1)) * scale + 1e-9
        if not any(math.isclose(n, v, abs_tol=tol) for v in values):
            return False, f"{match.group(1)} does not match any value in the alert"
    ratio = ctx.get("amount_vs_dest_avg")
    if isinstance(ratio, (int, float)) and ratio >= 2:
        if CALM.search(text):
            return False, f"calls it unremarkable while the amount is {ratio:.1f}x the destination average"
        if LOW_AMOUNT.search(text):
            return False, f"calls the amount low while it is {ratio:.1f}x the destination average"
    return True, "consistent"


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
# The LLM judge (faithful_explanation) is advisory: it is logged, and its agreement with consistent_claims is
# measured, but it does not gate until that agreement is high enough to trust (see README).
GATE = [
    Rule("schema_ok", True, 0.0),
    Rule("grounded", True, 0.01),
    Rule("consistent_claims", True, 0.02),
    Rule("concise", True, 0.05),
    Rule("block_precision", True, 0.03),
    # 100 frauds in the eval set: 0.01 is one more released fraud, and a released fraud is the costliest mistake
    Rule("fraud_released_share", False, 0.01),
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
        if worse > r.tolerance + 1e-9:  # an explicit margin: the result never depends on float rounding
            failures.append(f"{r.metric}: {c:.3f} vs baseline {b:.3f} (tolerance {r.tolerance:.2f})")
    return failures
