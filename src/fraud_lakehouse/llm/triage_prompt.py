"""Prompt and output schema of the LLM alert triage (versioned: a new version re-triages alerts)."""

import hashlib
import json

PROMPT_VERSION = "triage-v4"
# v2: null fields are never evidence; rounded numbers; at most 40 words
# v3: a model reason whose value is missing is sent as "missing: no history" (the absence is the signal), so the
#     LLM can cite it truthfully; v2 cited the absent field in 2.1% of answers
# v4: the evaluation gate found 11 of 200 v3 explanations inconsistent with their alert: 4 large amounts copied
#     with a wrong digit, 7 "no unusual evidence" while the amount was 2.9x to 50x the destination average

INSTRUCTIONS = """You are a fraud analyst triaging alerts raised by a machine learning model on mobile-money \
transactions (transfers and cash-outs).
You receive one alert as JSON: the transaction, the history of the destination account before this transaction,
the model score (0 to 1, alert threshold given) and the model's top reasons (features that raised the score, with
their values and SHAP contributions).

Rules:
- Use only the evidence in the JSON. Do not invent customer details, history or amounts.
- A null or missing value means the information does not exist (for example, a destination never seen before has
  no average amount). Never cite a null or missing field as evidence of an anomaly. A model reason whose value is
  "missing: no history" means the absence of history itself raised the score: you may cite it as such.
- `evidence` must list only field names that appear in the JSON with a non-null value.
- `explanation`: at most 40 words, plain English, citing the decisive evidence with its value. Round numbers:
  amounts to two or three significant digits (1,290,224.10 -> "1.29 million", 54,652.30 -> "55,000"), never all their
  digits; ratios to one decimal; the score to two decimals.
- Before writing that nothing is unusual, read `amount_vs_dest_avg`: when it is 2 or more, the amount IS unusual for
  that destination; say so ("about 4x what the destination usually receives").
- Typical fraud: a transfer to a destination account followed by a cash-out, often at night, often a large amount
  for what the destination usually receives. A destination that receives many transfers can be a mule account.
- If the evidence is weak (score close to the threshold, nothing unusual), say so and choose a low risk level.

Alert:
"""

RISK_LEVELS = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
PATTERNS = ["MULE_ACCOUNT", "NEW_DESTINATION", "UNUSUAL_HOUR", "AMOUNT_ANOMALY", "LIKELY_LEGIT", "OTHER"]
ACTIONS = ["BLOCK_AND_CONTACT_CUSTOMER", "HOLD_FOR_REVIEW", "MONITOR", "RELEASE"]

SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "alert_triage",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "risk_level": {"type": "string", "enum": RISK_LEVELS},
                "fraud_pattern": {"type": "string", "enum": PATTERNS},
                "recommended_action": {"type": "string", "enum": ACTIONS},
                "explanation": {"type": "string"},
                "evidence": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["risk_level", "fraud_pattern", "recommended_action", "explanation", "evidence"],
            "additionalProperties": False,
        },
    },
}

# Spark DDL used to parse the JSON the model returns
RESULT_DDL = "risk_level STRING, fraud_pattern STRING, recommended_action STRING, explanation STRING, evidence ARRAY<STRING>"

# Context sent to the LLM: what the champion model saw (no balance fields, see README) plus its reasons.
CONTEXT_COLUMNS = [
    "type",
    "amount",
    "event_ts",
    "hour_of_day",
    "dest_is_new",
    "dest_in_count_prior",
    "dest_in_count_24h",
    "dest_in_amount_24h",
    "amount_vs_dest_avg",
    "score",
    "decision_threshold",
]


def prompt_hash() -> str:
    payload = INSTRUCTIONS + json.dumps(SCHEMA, sort_keys=True) + ",".join(CONTEXT_COLUMNS)
    return hashlib.sha256(payload.encode()).hexdigest()[:12]


def prompt_id() -> str:
    """Version label stored with every triage row, e.g. triage-v1@3f9a2c1d4b5e."""
    return f"{PROMPT_VERSION}@{prompt_hash()}"
