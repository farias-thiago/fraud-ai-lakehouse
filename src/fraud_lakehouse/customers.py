"""Synthetic customer master for PaySim accounts, emitted as a CDC feed.

PaySim has no customer attributes, so this module creates them: name, email, phone, country and a
KYC risk tier.
All values are fake (example.com emails, 555 phone numbers). Each customer gets an UPSERT when first seen;
a sample later changes (UPSERT with new values) and a smaller sample closes the account (DELETE).
This gives the pipeline real PII to mask and real changes for an SCD Type 2 dimension.
"""

import numpy as np
import pandas as pd

from fraud_lakehouse.timeline import LAST_STEP, step_to_ts

FIRST_NAMES = np.array(
    [
        "Alex",
        "Amira",
        "Ben",
        "Chloe",
        "Daniel",
        "Elena",
        "Farah",
        "George",
        "Hana",
        "Ivan",
        "Jade",
        "Kenji",
        "Laura",
        "Mateo",
        "Nina",
        "Omar",
        "Priya",
        "Quinn",
        "Rosa",
        "Samuel",
        "Tara",
        "Umar",
        "Vera",
        "Wei",
        "Yara",
        "Zoe",
        "Lucas",
        "Mia",
        "Noah",
        "Olivia",
    ]
)
LAST_NAMES = np.array(
    [
        "Adams",
        "Bauer",
        "Chen",
        "Dubois",
        "Evans",
        "Fischer",
        "Garcia",
        "Haddad",
        "Ito",
        "Jensen",
        "Kowalski",
        "Larsen",
        "Moreau",
        "Novak",
        "Okafor",
        "Patel",
        "Quinn",
        "Rossi",
        "Smith",
        "Tanaka",
        "Usman",
        "Varga",
        "Weber",
        "Xu",
        "Young",
        "Zimmer",
        "Nolan",
        "Meyer",
        "Lopez",
        "Khan",
    ]
)
COUNTRIES = np.array(["US", "GB", "DE", "FR", "ES", "IT", "NL", "CA", "MX", "IN"])
COUNTRY_WEIGHTS = np.array([0.22, 0.14, 0.12, 0.10, 0.08, 0.08, 0.06, 0.08, 0.06, 0.06])
RISK_TIERS = np.array(["LOW", "MEDIUM", "HIGH"])
RISK_WEIGHTS = np.array([0.80, 0.15, 0.05])

CDC_COLUMNS = [
    "customer_id",
    "full_name",
    "email",
    "phone",
    "country",
    "kyc_risk_tier",
    "operation",
    "event_step",
    "sequence_num",
    "event_ts",
]


def _attributes(customer_ids: pd.Series, rng: np.random.Generator) -> pd.DataFrame:
    n = len(customer_ids)
    first = FIRST_NAMES[rng.integers(0, len(FIRST_NAMES), n)]
    last = LAST_NAMES[rng.integers(0, len(LAST_NAMES), n)]
    suffix = customer_ids.str[-6:].to_numpy()
    phone = rng.integers(0, 10_000_000, n)
    return pd.DataFrame(
        {
            "customer_id": customer_ids.to_numpy(),
            "full_name": pd.Series(first) + " " + pd.Series(last),
            "email": (
                pd.Series(first).str.lower()
                + "."
                + pd.Series(last).str.lower()
                + "."
                + suffix
                + "@example.com"
            ),
            "phone": "+1-555-"
            + pd.Series(phone // 10_000).astype(str).str.zfill(3)
            + "-"
            + pd.Series(phone % 10_000).astype(str).str.zfill(4),
            "country": rng.choice(COUNTRIES, n, p=COUNTRY_WEIGHTS),
            "kyc_risk_tier": rng.choice(RISK_TIERS, n, p=RISK_WEIGHTS),
        }
    )


def _later_step(after: np.ndarray, rng: np.random.Generator, last_step: int) -> np.ndarray:
    """A random step strictly after `after` and <= last_step (callers pass after < last_step)."""
    return rng.integers(after + 1, last_step + 1)


def generate_customer_cdc(
    first_seen: pd.DataFrame,
    seed: int = 42,
    change_rate: float = 0.02,
    close_rate: float = 0.001,
    last_step: int = LAST_STEP,
) -> pd.DataFrame:
    """Build the CDC events for every account in `first_seen` (columns customer_id, first_step).

    sequence_num = event_step * 10 + event order (0 insert, 1 change, 2 close), unique per customer and
    increasing in time, so AUTO CDC can order events.
    """
    rng = np.random.default_rng(seed)
    base = first_seen.sort_values("customer_id").reset_index(drop=True)

    inserts = _attributes(base["customer_id"].astype("string"), rng)
    inserts["operation"] = "UPSERT"
    inserts["event_step"] = base["first_step"].to_numpy()
    inserts["sequence_num"] = inserts["event_step"] * 10

    can_change = base["first_step"].to_numpy() < last_step
    eligible = np.flatnonzero(can_change)

    n_change = int(round(len(base) * change_rate))
    changed_idx = np.sort(rng.choice(eligible, size=min(n_change, len(eligible)), replace=False))
    changes = inserts.iloc[changed_idx].copy()
    changes["event_step"] = _later_step(base["first_step"].to_numpy()[changed_idx], rng, last_step)
    kind = rng.integers(0, 3, len(changes))  # 0 risk tier, 1 country + phone, 2 email
    new_attrs = _attributes(changes["customer_id"], rng)
    tier_moves = rng.choice(RISK_TIERS, len(changes), p=[0.2, 0.5, 0.3])
    changes["kyc_risk_tier"] = np.where(kind == 0, tier_moves, changes["kyc_risk_tier"])
    changes["country"] = np.where(kind == 1, new_attrs["country"].to_numpy(), changes["country"])
    changes["phone"] = np.where(kind == 1, new_attrs["phone"].to_numpy(), changes["phone"])
    changes["email"] = np.where(
        kind == 2,
        changes["email"].str.replace("@example.com", ".new@example.com", regex=False),
        changes["email"],
    )
    changes["sequence_num"] = changes["event_step"] * 10 + 1

    n_close = int(round(len(base) * close_rate))
    closed_idx = np.sort(rng.choice(eligible, size=min(n_close, len(eligible)), replace=False))
    last_event = base["first_step"].to_numpy().copy()
    last_event[changed_idx] = changes["event_step"].to_numpy()
    closed_idx = closed_idx[last_event[closed_idx] < last_step]
    closes = inserts.iloc[closed_idx][["customer_id"]].copy()
    for col in ("full_name", "email", "phone", "country", "kyc_risk_tier"):
        closes[col] = pd.NA
    closes["operation"] = "DELETE"
    closes["event_step"] = _later_step(last_event[closed_idx], rng, last_step)
    closes["sequence_num"] = closes["event_step"] * 10 + 2

    events = pd.concat([inserts, changes, closes], ignore_index=True)
    events["event_ts"] = (
        pd.Timestamp(step_to_ts(1)) + pd.to_timedelta(events["event_step"] - 1, unit="h")
    ).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        events[CDC_COLUMNS].sort_values(["event_step", "sequence_num", "customer_id"]).reset_index(drop=True)
    )
