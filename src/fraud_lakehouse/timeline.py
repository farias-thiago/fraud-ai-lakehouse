"""PaySim counts time in `step`s: step 1 is the first hour of a 30-day simulation (743 steps).

The dataset has no calendar dates, so we anchor step 1 to a fixed instant to get real timestamps.
"""

from datetime import UTC, datetime, timedelta

BASE_TS = datetime(2025, 1, 1, tzinfo=UTC)
FIRST_STEP = 1
LAST_STEP = 743


def step_to_ts(step: int) -> datetime:
    """Start of the hour that a PaySim step represents."""
    if step < FIRST_STEP:
        raise ValueError(f"step must be >= {FIRST_STEP}, got {step}")
    return BASE_TS + timedelta(hours=step - FIRST_STEP)


def step_file_name(prefix: str, step: int) -> str:
    """File name for one hour of data, zero-padded so files sort in arrival order."""
    return f"{prefix}_step_{step:04d}.csv"
