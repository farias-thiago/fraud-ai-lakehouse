"""Prompt and output schema of the LLM dispute extraction (versioned like the triage prompt)."""

import hashlib
import json

PROMPT_VERSION = "dispute-v3"
# v2: v1 filled a missing date with the received date (28 of 500) and once computed "half" of an amount
# v3: the LLM also copies the amount verbatim (`amount_text`); code converts it (v2 misread 4.3% of amounts)

INSTRUCTIONS = """You read customer messages sent to a mobile-money app and extract structured fields.
You receive JSON with `received_at` (UTC timestamp) and `message` (free text, any language).

Rules:
- `is_dispute`: true only if the customer contests a specific transaction (not for general questions).
- `claim_type`: UNAUTHORIZED_TRANSACTION (the customer says they did not make it), ACCOUNT_TAKEOVER (someone got into
  the account, changed the PIN or password), WRONG_AMOUNT (they made it but the amount is wrong), OTHER, or
  NOT_A_DISPUTE.
- `claimed_amount`: the transaction amount exactly as written in the message, as a plain number (9.839,64 -> 9839.64,
  "about 9.8k" -> 9800). For a wrong-amount complaint, the amount that was charged. Never compute a new value
  (no halves, no sums). null if the message gives no amount.
- `amount_text`: the amount copied character by character from the message, including words such as "about",
  "unos", "k", "mil", "mille" or "Tausend" (for example "138.373,64", "about 9.8k", "unos 10 mil"). null if the
  message gives no amount.
- `transaction_date`: YYYY-MM-DD of the date written in the message, using the year of `received_at`. `received_at`
  is when the message arrived, never the transaction date: if the message itself has no date, return null.
- `transaction_type`: TRANSFER or CASH_OUT if the message says so (in any language), otherwise UNKNOWN.
- `language`: ISO 639-1 code of the message.
- `urgency`: HIGH if money is gone or the account is compromised, MEDIUM for a wrong amount, LOW otherwise.
- `summary_en`: one sentence in English, at most 25 words.

Message:
"""

CLAIM_TYPES = ["UNAUTHORIZED_TRANSACTION", "ACCOUNT_TAKEOVER", "WRONG_AMOUNT", "OTHER", "NOT_A_DISPUTE"]
TX_TYPES = ["TRANSFER", "CASH_OUT", "UNKNOWN"]
URGENCY = ["LOW", "MEDIUM", "HIGH"]

SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "dispute_extraction",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "is_dispute": {"type": "boolean"},
                "claim_type": {"type": "string", "enum": CLAIM_TYPES},
                "claimed_amount": {"type": ["number", "null"]},
                "amount_text": {"type": ["string", "null"]},
                "transaction_date": {"type": ["string", "null"]},
                "transaction_type": {"type": "string", "enum": TX_TYPES},
                "language": {"type": "string"},
                "urgency": {"type": "string", "enum": URGENCY},
                "summary_en": {"type": "string"},
            },
            "required": [
                "is_dispute",
                "claim_type",
                "claimed_amount",
                "amount_text",
                "transaction_date",
                "transaction_type",
                "language",
                "urgency",
                "summary_en",
            ],
            "additionalProperties": False,
        },
    },
}

RESULT_DDL = (
    "is_dispute BOOLEAN, claim_type STRING, claimed_amount DOUBLE, amount_text STRING, transaction_date STRING, "
    "transaction_type STRING, language STRING, urgency STRING, summary_en STRING"
)


def prompt_id() -> str:
    payload = INSTRUCTIONS + json.dumps(SCHEMA, sort_keys=True)
    return f"{PROMPT_VERSION}@{hashlib.sha256(payload.encode()).hexdigest()[:12]}"
