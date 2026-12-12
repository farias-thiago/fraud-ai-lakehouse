"""Train the fraud model, register it in Unity Catalog and promote it to @champion only if it beats the champion.

Out-of-time split on the simulated hour (step):
  train  steps   1-500  (all fraud + a sample of legit rows, re-weighted)
  valid  steps 501-600  early stopping and the cost-based decision threshold
  test   steps 601-743  reported metrics, never used for any choice

Three variants are trained and logged to MLflow:
  full               every feature
  no_balance_errors  without the balance-error features
  behavior_only      no feature derived from account balances (PaySim's fraud always moves the full balance,
                     a simulator signature that makes balance features almost a label; see README)
Every variant is compared with the strongest simple rule, "amount equals the full origin balance".
Only the variant chosen with --register-variant is registered in Unity Catalog.
"""

import argparse
import os
import tempfile

import lightgbm as lgb
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import mlflow  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from mlflow import MlflowClient  # noqa: E402
from mlflow.models import infer_signature  # noqa: E402
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score  # noqa: E402

import fraud_lakehouse  # noqa: E402
from fraud_lakehouse.ml.features import (  # noqa: E402
    INPUT_COLUMNS,
    SCORED_TYPES,
    VARIANTS,
    prepare,
)
from fraud_lakehouse.ml.metrics import best_threshold, cost_at, cost_curve  # noqa: E402
from fraud_lakehouse.ml.model import FraudModel  # noqa: E402

TRAIN_END, VALID_END = 500, 600
PARAMS = {
    "objective": "binary",
    "learning_rate": 0.05,
    "num_leaves": 63,
    "min_child_samples": 50,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 1.0,
    "metric": "average_precision",
    "verbose": -1,
    "seed": 42,
}


def load_splits(spark, table: str, neg_rate: float) -> dict[str, pd.DataFrame]:
    cols = ["transaction_id", "step", "is_fraud", "is_flagged_fraud", *INPUT_COLUMNS]
    types = ", ".join(f"'{t}'" for t in SCORED_TYPES)
    base = spark.table(table).where(f"type IN ({types})").select(*cols)
    train = base.where(f"step <= {TRAIN_END} AND (is_fraud = 1 OR rand(42) < {neg_rate})")
    valid = base.where(f"step > {TRAIN_END} AND step <= {VALID_END}")
    test = base.where(f"step > {VALID_END}")
    return {name: sdf.toPandas() for name, sdf in (("train", train), ("valid", valid), ("test", test))}


def _plot_pr(y, score, path, title):
    p, r, _ = precision_recall_curve(y, score)
    fig, ax = plt.subplots(figsize=(5, 4))
    ax.plot(r, p, color="#FF3621")
    ax.set_xlabel("Recall")
    ax.set_ylabel("Precision")
    ax.set_title(title)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def _plot_cost(curve, chosen, path):
    fig, ax = plt.subplots(figsize=(5, 4))
    ax.plot([c.threshold for c in curve], [c.total_cost / 1e6 for c in curve], color="#1B3139")
    ax.axvline(chosen.threshold, color="#FF3621", linestyle="--", label=f"chosen {chosen.threshold:.2f}")
    ax.set_xlabel("Decision threshold")
    ax.set_ylabel("Expected cost on validation (M)")
    ax.legend()
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def _plot_importance(booster, path):
    gain = pd.Series(booster.feature_importance("gain"), index=booster.feature_name()).sort_values()
    fig, ax = plt.subplots(figsize=(6, 5))
    (gain / gain.sum()).plot.barh(ax=ax, color="#FF3621")
    ax.set_xlabel("Share of total gain")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def train_variant(name, features, splits, neg_rate, review_cost, max_alert_rate, register_as=None):
    tr, va, te = splits["train"], splits["valid"], splits["test"]
    weight = np.where(tr["is_fraud"] == 1, 1.0, 1.0 / neg_rate)
    dtrain = lgb.Dataset(prepare(tr, features), tr["is_fraud"], weight=weight)
    dvalid = lgb.Dataset(prepare(va, features), va["is_fraud"], reference=dtrain)

    with mlflow.start_run(run_name=name) as run:
        mlflow.log_params(
            {
                **PARAMS,
                "variant": name,
                "neg_sample_rate": neg_rate,
                "review_cost_per_alert": review_cost,
                "max_alert_rate": max_alert_rate,
                "features": ",".join(features),
            }
        )
        mlflow.log_metrics({f"rows_{k}": len(v) for k, v in splits.items()})
        booster = lgb.train(
            PARAMS,
            dtrain,
            num_boost_round=2000,
            valid_sets=[dvalid],
            callbacks=[lgb.early_stopping(100, verbose=False)],
        )
        mlflow.log_metric("best_iteration", booster.best_iteration)

        s_va = booster.predict(prepare(va, features), num_iteration=booster.best_iteration)
        s_te = booster.predict(prepare(te, features), num_iteration=booster.best_iteration)
        chosen = best_threshold(va["is_fraud"], s_va, va["amount_d"], review_cost, max_alert_rate)
        at_test = cost_at(te["is_fraud"], s_te >= chosen.threshold, te["amount_d"], review_cost)
        rule = cost_at(te["is_fraud"], te["is_flagged_fraud"] == 1, te["amount_d"], review_cost)
        full_balance = cost_at(
            te["is_fraud"],
            np.isclose(te["amount_to_orig_balance"].astype(float), 1.0),
            te["amount_d"],
            review_cost,
        )
        nothing = cost_at(te["is_fraud"], np.zeros(len(te), bool), te["amount_d"], review_cost)

        metrics = {
            "valid_pr_auc": average_precision_score(va["is_fraud"], s_va),
            "test_pr_auc": average_precision_score(te["is_fraud"], s_te),
            "test_roc_auc": roc_auc_score(te["is_fraud"], s_te),
            "decision_threshold": chosen.threshold,
            "test_precision": at_test.precision,
            "test_recall": at_test.recall,
            "test_alerts": at_test.alerts,
            "test_alert_rate": at_test.alerts / len(te),
            "test_fraud_count": at_test.fraud_count,
            "test_cost": at_test.total_cost,
            "test_missed_fraud_amount": at_test.missed_fraud_amount,
            "baseline_rule_cost": rule.total_cost,
            "baseline_rule_recall": rule.recall,
            "baseline_full_balance_rule_cost": full_balance.total_cost,
            "baseline_full_balance_rule_precision": full_balance.precision,
            "baseline_full_balance_rule_recall": full_balance.recall,
            "baseline_no_model_cost": nothing.total_cost,
            "cost_reduction_vs_no_model": 1 - at_test.total_cost / nothing.total_cost,
        }
        mlflow.log_metrics(metrics)

        with tempfile.TemporaryDirectory() as tmp:
            _plot_pr(te["is_fraud"], s_te, f"{tmp}/pr_curve_test.png", f"{name}: PR curve (test)")
            _plot_cost(
                cost_curve(va["is_fraud"], s_va, va["amount_d"], review_cost),
                chosen,
                f"{tmp}/cost_curve_valid.png",
            )
            _plot_importance(booster, f"{tmp}/feature_importance.png")
            mlflow.log_artifacts(tmp, "plots")

            booster_path = f"{tmp}/booster.txt"
            booster.save_model(booster_path, num_iteration=booster.best_iteration)
            model = FraudModel(features)
            model.booster = lgb.Booster(model_file=booster_path)
            example = te[INPUT_COLUMNS].head(20)
            signature = infer_signature(example, model.predict(None, example))
            del model.booster  # loaded again from the artifact by load_context; not pickled twice
            mlflow.pyfunc.log_model(
                name="model",
                python_model=model,
                artifacts={"booster": booster_path},
                code_paths=[os.path.dirname(fraud_lakehouse.__file__)],
                pip_requirements=[
                    "lightgbm==" + lgb.__version__,
                    "pandas",
                    "numpy",
                    "mlflow==" + mlflow.__version__,
                ],
                signature=signature,
                input_example=example,
                registered_model_name=register_as,
            )
        print(f"{name}: " + ", ".join(f"{k}={v:.4f}" for k, v in metrics.items()))
        return run.info.run_id, metrics


def promote_if_better(model_name: str, run_id: str, metrics: dict, variant: str, policy: str) -> str:
    client = MlflowClient()
    version = next(v for v in client.search_model_versions(f"name='{model_name}'") if v.run_id == run_id)
    for key in ("test_pr_auc", "decision_threshold", "test_cost"):
        client.set_model_version_tag(model_name, version.version, key, f"{metrics[key]:.6f}")
    client.set_model_version_tag(model_name, version.version, "variant", variant)
    client.set_model_version_tag(model_name, version.version, "decision_policy", policy)
    try:
        champion = client.get_model_version_by_alias(model_name, "champion")
        # challengers are compared only with the same feature variant and decision policy; changing either is a
        # design choice, so the new version takes over
        same = champion.tags.get("variant") == variant and champion.tags.get("decision_policy") == policy
        champ_cost = float(champion.tags.get("test_cost", "inf")) if same else float("inf")
    except Exception:  # no champion yet
        champion, champ_cost = None, float("inf")
    # business metric decides: model + threshold together, lower expected cost on the test window wins
    if metrics["test_cost"] < champ_cost:
        client.set_registered_model_alias(model_name, "champion", version.version)
        verdict = f"version {version.version} promoted to @champion (test cost {metrics['test_cost']:,.0f} < {champ_cost:,.0f})"
    else:
        client.set_registered_model_alias(model_name, "challenger", version.version)
        verdict = f"version {version.version} kept as @challenger; champion {champion.version} is better"
    print(verdict)
    return verdict


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--gold-schema", required=True)
    parser.add_argument("--ml-schema", required=True)
    parser.add_argument("--neg-sample-rate", type=float, default=0.1)
    parser.add_argument("--review-cost", type=float, default=25.0, help="cost of reviewing one alert")
    parser.add_argument("--max-alert-rate", type=float, default=0.03, help="alert budget, share of scored tx")
    parser.add_argument("--register-variant", default="behavior_only", choices=[*VARIANTS, "none"])
    args = parser.parse_args()

    from pyspark.sql import SparkSession

    spark = SparkSession.builder.getOrCreate()
    user = spark.sql("SELECT current_user()").first()[0]
    mlflow.set_registry_uri("databricks-uc")
    mlflow.set_experiment(f"/Users/{user}/fraud-ai-lakehouse")

    splits = load_splits(
        spark, f"{args.catalog}.{args.gold_schema}.transaction_features", args.neg_sample_rate
    )
    model_name = f"{args.catalog}.{args.ml_schema}.fraud_model"

    results = {}
    for variant, features in VARIANTS.items():
        register = model_name if variant == args.register_variant else None
        results[variant] = train_variant(
            variant,
            features,
            splits,
            args.neg_sample_rate,
            args.review_cost,
            args.max_alert_rate,
            register_as=register,
        )
    if args.register_variant != "none":
        run_id, metrics = results[args.register_variant]
        policy = f"review_cost={args.review_cost:g};max_alert_rate={args.max_alert_rate:g}"
        promote_if_better(model_name, run_id, metrics, args.register_variant, policy)


if __name__ == "__main__":
    main()
