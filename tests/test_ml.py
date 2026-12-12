import json

import lightgbm as lgb
import numpy as np
import pandas as pd
import pytest

from fraud_lakehouse.ml.features import ALL_FEATURES, BASE_FEATURES, INPUT_COLUMNS, prepare
from fraud_lakehouse.ml.metrics import best_threshold, cost_at
from fraud_lakehouse.ml.model import FraudModel, top_reasons


def _raw(n: int = 400, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    fraud = rng.random(n) < 0.2
    df = pd.DataFrame(
        {
            "type": np.where(rng.random(n) < 0.5, "TRANSFER", "CASH_OUT"),
            "amount_d": np.where(fraud, rng.uniform(50_000, 500_000, n), rng.uniform(10, 20_000, n)),
            "hour_of_day": rng.integers(0, 24, n),
            "old_balance_orig": rng.uniform(0, 500_000, n),
            "old_balance_dest": rng.uniform(0, 100_000, n),
            "amount_to_orig_balance": rng.uniform(0, 2, n),
            "orig_drained": fraud.astype(int),
            "orig_balance_error": rng.normal(0, 1, n),
            "dest_balance_error": rng.normal(0, 1, n),
            "dest_is_merchant": 0,
            "dest_in_count_24h": rng.integers(0, 5, n),
            "dest_in_amount_24h": rng.uniform(0, 1e5, n),
            "dest_in_count_prior": rng.integers(0, 20, n),
            "dest_is_new": rng.integers(0, 2, n),
            "amount_vs_dest_avg": rng.uniform(0, 5, n),
            "orig_tx_count_prior": 0,
            "kyc_risk_tier": rng.choice(["LOW", "MEDIUM", "HIGH", None], n),
        }
    )
    df["is_fraud"] = fraud.astype(int)
    return df


# ---------- features ----------


def test_prepare_returns_requested_columns_in_order():
    x = prepare(_raw(), BASE_FEATURES)
    assert list(x.columns) == BASE_FEATURES
    assert set(BASE_FEATURES) < set(ALL_FEATURES)


def test_prepare_encodes_type_amount_and_tier():
    raw = _raw(4)
    raw.loc[:, "type"] = ["TRANSFER", "CASH_OUT", "TRANSFER", "CASH_OUT"]
    raw.loc[:, "amount_d"] = [0.0, np.e - 1, 10.0, 100.0]
    raw.loc[:, "kyc_risk_tier"] = ["LOW", "HIGH", None, "MEDIUM"]
    x = prepare(raw)
    assert x["is_transfer"].tolist() == [1, 0, 1, 0]
    assert x["log_amount"].iloc[1] == pytest.approx(1.0)
    assert x["kyc_risk_tier_level"].iloc[0] == 0
    assert x["kyc_risk_tier_level"].iloc[1] == 2
    assert np.isnan(x["kyc_risk_tier_level"].iloc[2])


def test_input_columns_cover_every_feature_source():
    raw = _raw(10)[INPUT_COLUMNS]
    assert prepare(raw).shape == (10, len(ALL_FEATURES))


# ---------- cost and threshold ----------


def test_cost_counts_missed_fraud_and_reviews():
    y = np.array([1, 1, 0, 0])
    flagged = np.array([1, 0, 1, 0])
    amount = np.array([100.0, 300.0, 50.0, 10.0])
    r = cost_at(y, flagged, amount, review_cost_per_alert=5)
    assert r.missed_fraud_amount == 300
    assert r.review_cost == 10
    assert r.total_cost == 310
    assert r.precision == 0.5
    assert r.recall == 0.5


def test_best_threshold_flags_expensive_fraud():
    y = np.array([1, 0, 0, 0])
    score = np.array([0.6, 0.4, 0.3, 0.2])
    amount = np.array([1_000.0, 10.0, 10.0, 10.0])
    best = best_threshold(y, score, amount, review_cost_per_alert=5)
    assert 0.4 < best.threshold <= 0.6
    assert best.total_cost == 5
    assert best.alerts == 1


def test_best_threshold_prefers_no_alerts_when_reviews_cost_more_than_fraud():
    y = np.array([1, 0, 0, 0])
    score = np.array([0.6, 0.55, 0.55, 0.55])
    amount = np.array([1.0, 10.0, 10.0, 10.0])
    best = best_threshold(y, score, amount, review_cost_per_alert=50)
    assert best.alerts == 0
    assert best.total_cost == 1


# ---------- model wrapper ----------


def test_top_reasons_lists_positive_contributions_only():
    values = pd.DataFrame({"a": [1.0], "b": [2.0], "c": [3.0]})
    contribs = np.array([[0.5, -0.2, 0.1, 0.0]])  # last column is the bias
    reasons = json.loads(top_reasons(contribs, values, k=3)[0])
    assert [r["feature"] for r in reasons] == ["a", "c"]
    assert reasons[0]["value"] == 1.0


def test_model_scores_only_fraud_types_and_explains(tmp_path):
    raw = _raw(600)
    booster = lgb.train(
        {"objective": "binary", "verbose": -1, "num_leaves": 7},
        lgb.Dataset(prepare(raw), raw["is_fraud"]),
        num_boost_round=20,
    )
    model = FraudModel(ALL_FEATURES)
    model.booster = booster
    batch = raw[INPUT_COLUMNS].head(5).copy()
    batch.loc[batch.index[0], "type"] = "PAYMENT"
    out = model.predict(None, batch)
    assert list(out.columns) == ["score", "top_reasons"]
    assert out["score"].iloc[0] == 0
    assert json.loads(out["top_reasons"].iloc[0]) == [{"feature": "type_not_scored"}]
    assert out["score"].iloc[1:].between(0, 1).all()
    assert all(isinstance(json.loads(r), list) for r in out["top_reasons"])


def test_behavior_variant_has_no_balance_derived_feature():
    from fraud_lakehouse.ml.features import BALANCE_DERIVED_FEATURES, VARIANTS

    assert not set(VARIANTS["behavior_only"]) & set(BALANCE_DERIVED_FEATURES)
    assert set(VARIANTS["behavior_only"]) < set(VARIANTS["full"])


def test_threshold_grid_goes_below_one_percent():
    from fraud_lakehouse.ml.metrics import cost_curve

    thresholds = [c.threshold for c in cost_curve(np.array([1, 0]), np.array([0.5, 0.1]), np.ones(2), 1)]
    assert min(thresholds) <= 1e-4
    assert max(thresholds) >= 0.99


def test_alert_budget_caps_the_threshold():
    y = np.array([1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    score = np.linspace(0.9, 0.0, 10)
    amount = np.full(10, 1e6)
    unconstrained = best_threshold(y, score, amount, review_cost_per_alert=1)
    capped = best_threshold(y, score, amount, review_cost_per_alert=1, max_alert_rate=0.1)
    assert capped.alerts <= 1
    assert capped.threshold >= unconstrained.threshold
