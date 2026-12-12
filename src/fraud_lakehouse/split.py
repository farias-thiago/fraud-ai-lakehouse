"""Split the PaySim CSV into one file per hour (`step`), so the lakehouse can ingest it as hourly arrivals."""

from pathlib import Path

import pandas as pd

from fraud_lakehouse.timeline import step_file_name

PAYSIM_COLUMNS = [
    "step",
    "type",
    "amount",
    "nameOrig",
    "oldbalanceOrg",
    "newbalanceOrig",
    "nameDest",
    "oldbalanceDest",
    "newbalanceDest",
    "isFraud",
    "isFlaggedFraud",
]

PAYSIM_DTYPES = {
    "step": "int32",
    "type": "string",
    "amount": "float64",
    "nameOrig": "string",
    "oldbalanceOrg": "float64",
    "newbalanceOrig": "float64",
    "nameDest": "string",
    "oldbalanceDest": "float64",
    "newbalanceDest": "float64",
    "isFraud": "int8",
    "isFlaggedFraud": "int8",
}


def read_paysim(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=PAYSIM_DTYPES)
    missing = set(PAYSIM_COLUMNS) - set(df.columns)
    if missing:
        raise ValueError(f"{path} is missing PaySim columns: {sorted(missing)}")
    return df[PAYSIM_COLUMNS]


def split_by_step(
    df: pd.DataFrame, out_dir: Path, prefix: str = "transactions", step_col: str = "step"
) -> dict[int, int]:
    """Write one CSV per step, keeping the source columns unchanged (bronze stays raw).

    Returns {step: row_count} so the caller can reconcile against the source.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[int, int] = {}
    for step, part in df.groupby(step_col, sort=True):
        part.to_csv(out_dir / step_file_name(prefix, int(step)), index=False)
        counts[int(step)] = len(part)
    return counts


def first_seen_accounts(df: pd.DataFrame) -> pd.DataFrame:
    """First step in which each originating account sends a transaction."""
    return (
        df.groupby("nameOrig", sort=True)["step"]
        .min()
        .rename("first_step")
        .rename_axis("customer_id")
        .reset_index()
    )
