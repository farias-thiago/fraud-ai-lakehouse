"""Business metrics for the fraud model: expected cost and the decision threshold that minimises it.

A missed fraud costs its amount (the money is gone). Every alert costs a fixed review effort, whether it turns
out to be fraud or not. The best threshold is the one with the lowest total cost on the validation window,
which is usually far from 0.5 and far from the threshold that maximises F1.
"""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class CostResult:
    threshold: float
    total_cost: float
    missed_fraud_amount: float
    review_cost: float
    alerts: int
    true_positives: int
    fraud_count: int

    @property
    def precision(self) -> float:
        return self.true_positives / self.alerts if self.alerts else 0.0

    @property
    def recall(self) -> float:
        return self.true_positives / self.fraud_count if self.fraud_count else 0.0


def cost_at(
    y: np.ndarray, flagged: np.ndarray, amount: np.ndarray, review_cost_per_alert: float
) -> CostResult:
    y = np.asarray(y).astype(bool)
    flagged = np.asarray(flagged).astype(bool)
    amount = np.asarray(amount, dtype="float64")
    missed = float(amount[y & ~flagged].sum())
    alerts = int(flagged.sum())
    review = alerts * review_cost_per_alert
    return CostResult(
        threshold=float("nan"),
        total_cost=missed + review,
        missed_fraud_amount=missed,
        review_cost=review,
        alerts=alerts,
        true_positives=int((y & flagged).sum()),
        fraud_count=int(y.sum()),
    )


def cost_curve(
    y: np.ndarray,
    score: np.ndarray,
    amount: np.ndarray,
    review_cost_per_alert: float,
    grid: np.ndarray | None = None,
) -> list[CostResult]:
    if grid is None:
        # log-spaced below 0.01: when a missed fraud costs far more than a review, the best threshold is low
        grid = np.unique(np.concatenate([np.geomspace(1e-4, 0.01, 41), np.linspace(0.01, 0.99, 99)]))
    out = []
    for t in grid:
        r = cost_at(y, np.asarray(score) >= t, amount, review_cost_per_alert)
        out.append(CostResult(**{**r.__dict__, "threshold": float(t)}))
    return out


def best_threshold(
    y: np.ndarray,
    score: np.ndarray,
    amount: np.ndarray,
    review_cost_per_alert: float,
    max_alert_rate: float | None = None,
) -> CostResult:
    """Lowest-cost threshold within the alert budget; ties go to the higher threshold.

    Without a budget, a cheap review and expensive fraud push the threshold so low that most transactions
    become alerts, which no analyst team can handle. `max_alert_rate` caps alerts as a share of the scored
    transactions; if no threshold fits, the highest threshold of the grid is returned.
    """
    curve = cost_curve(y, score, amount, review_cost_per_alert)
    if max_alert_rate is not None:
        budget = max_alert_rate * len(np.asarray(y))
        within = [r for r in curve if r.alerts <= budget]
        curve = within or [max(curve, key=lambda r: r.threshold)]
    return min(curve, key=lambda r: (r.total_cost, -r.threshold))
