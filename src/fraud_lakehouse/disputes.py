"""Synthetic customer disputes: free-text messages about PaySim transactions, plus the ground truth.

Who writes:
- about 60% of fraud victims (TRANSFER / CASH_OUT with isFraud = 1), some hours after the transaction
- a small share of legit TRANSFER / CASH_OUT customers: "friendly fraud" (they claim it was not them) or a wrong
  amount complaint
- a few customers who are not disputing anything (limits, app questions)

Messages are in English, Spanish, French or German, with amounts and dates written in local styles; some omit the
amount or the date, and a few get the amount wrong. The pipeline and the LLM only ever see the message file; the
truth file (transaction, claim, amount, language) is used to evaluate the extraction.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from fraud_lakehouse.timeline import LAST_STEP, step_to_ts

LANGS = np.array(["en", "es", "fr", "de"])
LANG_WEIGHTS = np.array([0.55, 0.2, 0.15, 0.1])
MONTHS = {
    "en": "January",
    "es": "enero",
    "fr": "janvier",
    "de": "Januar",
}

UNAUTHORIZED = {
    "en": [
        "I did not make this {kind}{amount}{date}. Please reverse it.",
        "Hi, there is a {kind}{amount}{date} on my account that I don't recognise. It wasn't me!!",
        "urgent: money gone from my wallet{date}{amount}, never authorised anything",
    ],
    "es": [
        "Yo no hice esta {kind}{amount}{date}. Por favor anúlenla.",
        "Hola, aparece una {kind}{amount}{date} que no reconozco. No fui yo.",
    ],
    "fr": [
        "Je n'ai pas fait ce {kind}{amount}{date}. Merci de l'annuler.",
        "Bonjour, il y a un {kind}{amount}{date} que je ne reconnais pas. Ce n'est pas moi !",
    ],
    "de": [
        "Ich habe diese {kind}{amount}{date} nicht gemacht. Bitte stornieren Sie sie.",
        "Hallo, auf meinem Konto ist eine {kind}{amount}{date}, die ich nicht kenne. Das war ich nicht!",
    ],
}
TAKEOVER = {
    "en": ["Someone changed my PIN and then made a {kind}{amount}{date}. I can't log in anymore, help!"],
    "es": ["Alguien cambió mi PIN y luego hizo una {kind}{amount}{date}. Ya no puedo entrar, ayuda."],
    "fr": ["Quelqu'un a changé mon code puis a fait un {kind}{amount}{date}. Je ne peux plus me connecter."],
    "de": [
        "Jemand hat meine PIN geändert und dann eine {kind}{amount}{date} gemacht. Ich komme nicht mehr rein."
    ],
}
WRONG_AMOUNT = {
    "en": ["The {kind}{date} was charged as{amount} but I only sent half of that. Please fix it."],
    "es": ["La {kind}{date} salió por{amount} pero yo envié solo la mitad. Corríjanlo por favor."],
    "fr": ["Le {kind}{date} est passé pour{amount} alors que j'ai envoyé la moitié. Merci de corriger."],
    "de": [
        "Die {kind}{date} wurde mit{amount} gebucht, ich habe aber nur die Hälfte geschickt. Bitte korrigieren."
    ],
}
NOT_A_DISPUTE = {
    "en": ["How do I raise my daily transfer limit?", "Your app keeps logging me out, can you check?"],
    "es": ["¿Cómo subo el límite diario de transferencias?"],
    "fr": ["Comment augmenter ma limite de virement quotidienne ?"],
    "de": ["Wie kann ich mein tägliches Überweisungslimit erhöhen?"],
}
KIND = {
    "TRANSFER": {"en": "transfer", "es": "transferencia", "fr": "virement", "de": "Überweisung"},
    "CASH_OUT": {"en": "cash withdrawal", "es": "retirada de efectivo", "fr": "retrait", "de": "Barabhebung"},
}

TRUTH_COLUMNS = [
    "dispute_id",
    "transaction_id_hint",
    "customer_id",
    "step",
    "type",
    "amount",
    "is_fraud",
    "claim_type",
    "stated_amount",
    "written_amount",
    "states_date",
    "language",
    "received_step",
]


@dataclass(frozen=True)
class Rates:
    fraud_report: float = 0.6
    friendly_fraud: float = 0.0008  # share of legit TRANSFER/CASH_OUT customers who dispute anyway
    wrong_amount: float = 0.0004
    not_a_dispute: float = 300  # absolute number of messages
    omit_amount: float = 0.2
    omit_date: float = 0.15
    typo_amount: float = 0.05


def format_amount(value: float, lang: str, style: int) -> str:
    if style == 0:  # full, local separators
        whole, cents = f"{value:,.2f}".split(".")
        if lang in ("es", "de"):
            return whole.replace(",", ".") + "," + cents
        if lang == "fr":
            return whole.replace(",", " ") + "," + cents
        return f"${whole}.{cents}"
    if style == 1:  # plain number
        return f"{value:.2f}"
    k = value / 1000  # rounded, in thousands
    return {
        "en": f"about {k:.1f}k",
        "es": f"unos {k:.0f} mil",
        "fr": f"environ {k:.0f} mille",
        "de": f"ungefähr {k:.0f} Tausend",
    }[lang]


def format_date(step: int, lang: str) -> str:
    ts = step_to_ts(step)
    day, hour = ts.day, ts.hour
    return {
        "en": f" on Jan {day} around {hour}:00",
        "es": f" el {day} de {MONTHS['es']} hacia las {hour}:00",
        "fr": f" le {day} {MONTHS['fr']} vers {hour}h",
        "de": f" am {day}. {MONTHS['de']} gegen {hour} Uhr",
    }[lang]


def written_value(value: float, lang: str, style: int) -> float:
    """The number a reader gets from format_amount (rounded styles lose precision)."""
    if style < 2:
        return round(value, 2)
    return round(value / 1000, 1 if lang == "en" else 0) * 1000


def _amount_phrase(amount: float, lang: str, style: int) -> str:
    return {"en": " of ", "es": " de ", "fr": " de ", "de": " über "}[lang] + format_amount(
        amount, lang, style
    )


def generate_disputes(
    tx: pd.DataFrame, seed: int = 7, rates: Rates = Rates()
) -> tuple[list[dict], pd.DataFrame]:
    """tx needs columns step, type, amount, nameOrig, isFraud. Returns (messages, truth)."""
    rng = np.random.default_rng(seed)
    eligible = tx[tx["type"].isin(KIND.keys())].reset_index(drop=True)
    fraud = eligible[eligible["isFraud"] == 1]
    legit = eligible[eligible["isFraud"] == 0]

    picks = []
    for frame, claim, share in (
        (fraud, "UNAUTHORIZED_TRANSACTION", rates.fraud_report),
        (legit, "UNAUTHORIZED_TRANSACTION", rates.friendly_fraud),
        (legit, "WRONG_AMOUNT", rates.wrong_amount),
    ):
        chosen = frame.sample(frac=share, random_state=int(rng.integers(1 << 31)))
        picks.append(chosen.assign(claim_type=claim))
    picked = pd.concat(picks)
    # a quarter of the fraud reports describe an account takeover
    is_takeover = (picked["isFraud"] == 1) & (rng.random(len(picked)) < 0.25)
    picked.loc[is_takeover.to_numpy(), "claim_type"] = "ACCOUNT_TAKEOVER"

    messages, truth = [], []
    for i, row in enumerate(picked.itertuples(index=False)):
        lang = str(rng.choice(LANGS, p=LANG_WEIGHTS))
        templates = {
            "UNAUTHORIZED_TRANSACTION": UNAUTHORIZED,
            "ACCOUNT_TAKEOVER": TAKEOVER,
            "WRONG_AMOUNT": WRONG_AMOUNT,
        }[row.claim_type][lang]
        amount = float(row.amount)
        stated = written = None
        amount_text = ""
        if row.claim_type == "WRONG_AMOUNT" or rng.random() > rates.omit_amount:
            stated = amount
            if rng.random() < rates.typo_amount:
                stated = round(amount * float(rng.choice([0.1, 10.0, 0.9])), 2)
            style = int(rng.integers(0, 3))
            amount_text = _amount_phrase(stated, lang, style)
            written = written_value(stated, lang, style)
        states_date = row.claim_type == "WRONG_AMOUNT" or rng.random() > rates.omit_date
        date_text = format_date(int(row.step), lang) if states_date else ""
        text = str(rng.choice(templates)).format(
            kind=KIND[row.type][lang], amount=amount_text, date=date_text
        )
        received = int(min(row.step + rng.integers(1, 49), LAST_STEP))
        dispute_id = f"D{seed:02d}{i:06d}"
        messages.append(
            {
                "dispute_id": dispute_id,
                "customer_id": row.nameOrig,
                "channel": "app_chat",
                "received_at": step_to_ts(received).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "message": text,
                "received_step": received,
            }
        )
        truth.append(
            {
                "dispute_id": dispute_id,
                "transaction_id_hint": f"{row.nameOrig}|{row.step}|{amount:.2f}",
                "customer_id": row.nameOrig,
                "step": int(row.step),
                "type": row.type,
                "amount": amount,
                "is_fraud": int(row.isFraud),
                "claim_type": row.claim_type,
                "stated_amount": stated,
                "written_amount": written,
                "states_date": bool(states_date),
                "language": lang,
                "received_step": received,
            }
        )

    customers = eligible["nameOrig"].sample(n=int(rates.not_a_dispute), random_state=seed).tolist()
    for j, customer in enumerate(customers):
        lang = str(rng.choice(LANGS, p=LANG_WEIGHTS))
        received = int(rng.integers(1, LAST_STEP + 1))
        dispute_id = f"D{seed:02d}N{j:05d}"
        messages.append(
            {
                "dispute_id": dispute_id,
                "customer_id": customer,
                "channel": "app_chat",
                "received_at": step_to_ts(received).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "message": str(rng.choice(NOT_A_DISPUTE[lang])),
                "received_step": received,
            }
        )
        truth.append(
            {
                "dispute_id": dispute_id,
                "transaction_id_hint": None,
                "customer_id": customer,
                "step": None,
                "type": None,
                "amount": None,
                "is_fraud": None,
                "claim_type": "NOT_A_DISPUTE",
                "stated_amount": None,
                "written_amount": None,
                "states_date": False,
                "language": lang,
                "received_step": received,
            }
        )

    return messages, pd.DataFrame(truth, columns=TRUTH_COLUMNS)


def write_disputes(messages: list[dict], out_dir: Path) -> dict[int, int]:
    """One JSON-lines file per received hour, like the other feeds."""
    out_dir.mkdir(parents=True, exist_ok=True)
    by_step: dict[int, list[dict]] = {}
    for m in messages:
        by_step.setdefault(m["received_step"], []).append(
            {k: v for k, v in m.items() if k != "received_step"}
        )
    for step, rows in by_step.items():
        with open(out_dir / f"disputes_step_{step:04d}.json", "w") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    return {s: len(r) for s, r in sorted(by_step.items())}
