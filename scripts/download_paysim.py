"""Download the PaySim dataset from Kaggle into data/raw/.

Needs a Kaggle API token in ~/.kaggle/kaggle.json (Kaggle > Settings > API > Create New Token)
or the KAGGLE_USERNAME / KAGGLE_KEY environment variables.

    uv run --extra data python scripts/download_paysim.py
"""

import argparse
from pathlib import Path

DATASET = "ealaxi/paysim1"


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, default=Path("data/raw"))
    args = parser.parse_args()

    from kaggle.api.kaggle_api_extended import KaggleApi  # imported late: it authenticates on import

    api = KaggleApi()
    api.authenticate()
    args.out.mkdir(parents=True, exist_ok=True)
    api.dataset_download_files(DATASET, path=str(args.out), unzip=True, quiet=False)
    for f in sorted(args.out.glob("*.csv")):
        print(f"{f}  {f.stat().st_size / 1e6:,.0f} MB")


if __name__ == "__main__":
    main()
