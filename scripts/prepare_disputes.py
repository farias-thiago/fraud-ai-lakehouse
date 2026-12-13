"""Generate synthetic customer disputes for the PaySim transactions.

Writes data/staging/disputes/disputes_step_XXXX.json (what the pipeline ingests) and
data/staging/truth/disputes_truth.csv (evaluation only, never read by the pipeline or the LLM).

    uv run python scripts/prepare_disputes.py --source data/raw/<paysim file>.csv
"""

import argparse
from pathlib import Path

from fraud_lakehouse.disputes import generate_disputes, write_disputes
from fraud_lakehouse.split import read_paysim


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("data/staging"))
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    tx = read_paysim(args.source)
    messages, truth = generate_disputes(tx, seed=args.seed)
    counts = write_disputes(messages, args.out / "disputes")
    (args.out / "truth").mkdir(parents=True, exist_ok=True)
    truth.to_csv(args.out / "truth" / "disputes_truth.csv", index=False)
    print(f"{len(messages):,} messages in {len(counts)} hourly files")
    print(truth.groupby(["claim_type", "is_fraud"], dropna=False).size().to_string())
    print(truth["language"].value_counts().to_string())


if __name__ == "__main__":
    main()
