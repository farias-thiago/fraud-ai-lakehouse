"""Model inputs: which columns of gold.transaction_features the model uses and how they are encoded.

The same function prepares data for training (pandas) and for scoring inside the pipeline (pandas batches
handed to the model by mlflow.pyfunc.spark_udf), so training and serving cannot drift apart.
"""

import numpy as np
import pandas as pd

# PaySim only has fraud in these two types; other types are not scored (score 0, reason "type_not_scored").
SCORED_TYPES = ("TRANSFER", "CASH_OUT")

# Features that exist only because the simulator does not update balances consistently. They are very
# predictive on PaySim and probably much less so on real data, so we also train a model without them.
BALANCE_ERROR_FEATURES = ["orig_balance_error", "dest_balance_error"]

BASE_FEATURES = [
    "is_transfer",
    "log_amount",
    "hour_of_day",
    "old_balance_orig",
    "old_balance_dest",
    "amount_to_orig_balance",
    "orig_drained",
    "dest_is_merchant",
    "dest_in_count_24h",
    "dest_in_amount_24h",
    "dest_in_count_prior",
    "dest_is_new",
    "amount_vs_dest_avg",
    "orig_tx_count_prior",
    "kyc_risk_tier_level",
]

ALL_FEATURES = BASE_FEATURES + BALANCE_ERROR_FEATURES

# PaySim's fraud script always moves the full origin balance (amount == old balance), and legit transactions
# never do. Any feature derived from the origin balance carries that signature, so this variant uses none of
# them: only the transaction itself and the behaviour of the destination account.
BALANCE_DERIVED_FEATURES = [
    "old_balance_orig",
    "old_balance_dest",
    "amount_to_orig_balance",
    "orig_drained",
    *BALANCE_ERROR_FEATURES,
]
BEHAVIOR_FEATURES = [f for f in ALL_FEATURES if f not in BALANCE_DERIVED_FEATURES]

VARIANTS = {
    "full": ALL_FEATURES,
    "no_balance_errors": BASE_FEATURES,
    "behavior_only": BEHAVIOR_FEATURES,
}

# raw columns the model needs from gold.transaction_features
INPUT_COLUMNS = [
    "type",
    "amount_d",
    "hour_of_day",
    "old_balance_orig",
    "old_balance_dest",
    "amount_to_orig_balance",
    "orig_drained",
    "orig_balance_error",
    "dest_balance_error",
    "dest_is_merchant",
    "dest_in_count_24h",
    "dest_in_amount_24h",
    "dest_in_count_prior",
    "dest_is_new",
    "amount_vs_dest_avg",
    "orig_tx_count_prior",
    "kyc_risk_tier",
]

_TIER_LEVEL = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


def prepare(raw: pd.DataFrame, features: list[str] = ALL_FEATURES) -> pd.DataFrame:
    """Encode raw feature columns into the numeric matrix the model expects (NaN stays NaN for LightGBM)."""
    x = pd.DataFrame(index=raw.index)
    x["is_transfer"] = (raw["type"] == "TRANSFER").astype("int8")
    x["log_amount"] = np.log1p(raw["amount_d"].astype("float64").clip(lower=0))
    for col in (
        "hour_of_day",
        "old_balance_orig",
        "old_balance_dest",
        "amount_to_orig_balance",
        "orig_drained",
        "orig_balance_error",
        "dest_balance_error",
        "dest_is_merchant",
        "dest_in_count_24h",
        "dest_in_amount_24h",
        "dest_in_count_prior",
        "dest_is_new",
        "amount_vs_dest_avg",
        "orig_tx_count_prior",
    ):
        x[col] = pd.to_numeric(raw[col], errors="coerce").astype("float64")
    x["kyc_risk_tier_level"] = raw["kyc_risk_tier"].map(_TIER_LEVEL).astype("float64")
    return x[features]
