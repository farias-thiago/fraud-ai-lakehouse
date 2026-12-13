"""Genie space as code: the tables, business instructions and sample questions of the fraud Genie space.

python genie/space.py > /tmp/space.json
databricks genie update-space <space_id> --serialized-space "$(cat /tmp/space.json)"
"""

import json
import uuid

NAMESPACE = uuid.UUID("6f1c2a5e-0b7d-4c1e-9a8f-2d3b4c5d6e7f")


def _id(text: str) -> str:
    """Stable 32-hex id per item, so re-deploying does not create duplicates."""
    return uuid.uuid5(NAMESPACE, text).hex


TABLES = ["fraud_lakehouse.gold.fraud_analytics"]

INSTRUCTIONS = """\
This space answers questions about a fraud detection platform built on the PaySim mobile-money dataset
(one simulated month, January 2025). Use the table fraud_analytics.
- Fraud means is_fraud = 1. Only TRANSFER and CASH_OUT transactions can be fraud and are scored by the model.
- An alert is is_alert = true. Precision = frauds among alerts / alerts. Recall = frauds alerted / all frauds.
- Report model quality (precision, recall, fraud caught) on window_name = 'test' unless the user asks otherwise:
  the training window would flatter the model.
- "Fraud caught" or "fraud value flagged" means the sum of amount where is_fraud = 1 and is_alert = true.
- Triage columns describe the LLM review of each alert; they are null for transactions that were not alerts.
- Show amounts rounded to whole units and percentages with one decimal.
"""

SAMPLE_QUESTIONS = [
    "What share of the fraud value did the model flag in the test window?",
    "How many frauds per day did the model miss in the last week of January?",
    "What is the precision of alerts the LLM recommended to block?",
    "Which hours of the day have the highest fraud rate among transfers and cash-outs?",
    "How many alerts did the LLM recommend to release, and how many of them were fraud?",
]


def build() -> dict:
    return {
        "version": 2,
        "config": {"sample_questions": [{"id": _id(q), "question": [q]} for q in SAMPLE_QUESTIONS]},
        "data_sources": {"tables": [{"identifier": t} for t in TABLES]},
        "instructions": {"text_instructions": [{"id": _id("main"), "content": [INSTRUCTIONS]}]},
    }


if __name__ == "__main__":
    print(json.dumps(build()))
