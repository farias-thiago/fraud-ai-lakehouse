"""Turn the PaySim CSV into hourly landing files for the lakehouse.

Writes to data/staging/:
  transactions/transactions_step_0001.csv ...  one file per PaySim step (hour), source columns unchanged
  customers/customers_step_0001.csv ...        synthetic customer CDC events that happen in that hour
  manifest.json                                row counts per step, to reconcile bronze with the source

    uv run python scripts/prepare_data.py --source data/raw/<paysim file>.csv
"""

import argparse
import json
from pathlib import Path

from fraud_lakehouse.customers import generate_customer_cdc
from fraud_lakehouse.split import first_seen_accounts, read_paysim, split_by_step


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--source", type=Path, required=True, help="PaySim CSV downloaded from Kaggle")
    parser.add_argument("--out", type=Path, default=Path("data/staging"))
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    df = read_paysim(args.source)
    print(f"source rows: {len(df):,}  steps: {df['step'].min()}..{df['step'].max()}")

    tx_counts = split_by_step(df, args.out / "transactions", prefix="transactions")

    events = generate_customer_cdc(first_seen_accounts(df), seed=args.seed)
    cust_counts = split_by_step(events, args.out / "customers", prefix="customers", step_col="event_step")

    manifest = {
        "source_file": args.source.name,
        "source_rows": len(df),
        "fraud_rows": int(df["isFraud"].sum()),
        "transaction_files": len(tx_counts),
        "transactions_per_step": tx_counts,
        "customer_events": len(events),
        "customer_events_by_operation": events["operation"].value_counts().to_dict(),
        "customer_events_per_step": cust_counts,
        "seed": args.seed,
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(
        f"transaction files: {len(tx_counts)}  customer events: {len(events):,} "
        f"{manifest['customer_events_by_operation']}"
    )


if __name__ == "__main__":
    main()
