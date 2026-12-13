"""Replay PaySim as if it arrived hour by hour.

The prepared dataset sits in <volume>/staging/{customers,transactions,disputes}/. Each run copies the next N hours
(steps) into <volume>/incoming/..., which Auto Loader watches. Customer events of an hour land before that
hour's transactions, so a transaction never arrives before its customer.

A feed added later (disputes) is back-filled: for hours that already arrived, its missing files are copied too.

The state is the incoming folder itself: the next step is the first staging step not yet in incoming/.
Re-running after a failure copies the missing files again and never duplicates (same file name = same file).
"""

import argparse
import re
import shutil
from pathlib import Path

FEEDS = {"customers": "csv", "transactions": "csv", "disputes": "json"}  # copy order inside one step
STEP_RE = re.compile(r"_step_(\d{4})\.(csv|json)$")


def _steps(folder: Path) -> set[int]:
    if not folder.exists():
        return set()
    return {int(m.group(1)) for f in folder.iterdir() if (m := STEP_RE.search(f.name))}


def pending_steps(volume: Path) -> list[int]:
    """Steps in staging whose transactions file is not in incoming yet, in order."""
    staged = _steps(volume / "staging" / "transactions")
    arrived = _steps(volume / "incoming" / "transactions")
    return sorted(staged - arrived)


def _copy(volume: Path, feed: str, step: int) -> bool:
    src = volume / "staging" / feed / f"{feed}_step_{step:04d}.{FEEDS[feed]}"
    dst_dir = volume / "incoming" / feed
    if not src.exists() or (dst_dir / src.name).exists():  # an hour can have no file for a feed
        return False
    dst_dir.mkdir(parents=True, exist_ok=True)
    tmp = dst_dir / f".{src.name}.tmp"
    shutil.copyfile(src, tmp)
    tmp.rename(dst_dir / src.name)  # Auto Loader skips dot files, so it never reads half a file
    return True


def backfill(volume: Path) -> int:
    """Copy files of any feed for hours that already arrived (a feed added after the replay started)."""
    arrived = sorted(_steps(volume / "incoming" / "transactions"))
    return sum(_copy(volume, feed, step) for step in arrived for feed in FEEDS)


def replay(volume: Path, hours: int) -> list[int]:
    """Back-fill late feeds, then copy the next `hours` steps from staging to incoming. Returns the new steps."""
    if hours < 1:
        raise ValueError("hours must be >= 1")
    backfill(volume)
    batch = pending_steps(volume)[:hours]
    for step in batch:
        for feed in FEEDS:
            _copy(volume, feed, step)
    return batch


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--volume", type=Path, required=True, help="/Volumes/<catalog>/<schema>/raw")
    parser.add_argument("--hours", type=int, default=24)
    args = parser.parse_args()

    copied = replay(args.volume, args.hours)
    left = len(pending_steps(args.volume))
    if copied:
        print(f"replayed steps {copied[0]}..{copied[-1]} ({len(copied)} hours); {left} hours left")
    else:
        print("nothing to replay: every staged hour is already in incoming/")


if __name__ == "__main__":
    main()
