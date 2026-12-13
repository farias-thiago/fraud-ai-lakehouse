"""Score every transaction with the @champion model, inside the pipeline.

The model is loaded by alias, so promoting a new version in Unity Catalog changes what the next pipeline
update uses without touching this code. The decision threshold is read from the champion's version tag
(set by the training job from the cost curve), so model and threshold always travel together.
The input columns come from the model signature: the pipeline sends exactly what the model was trained on.
On a fresh deployment there is no champion yet: the scoring tables are skipped until the first training run.
"""

import mlflow
from mlflow import MlflowClient
from pyspark import pipelines as dp
from pyspark.sql import functions as F

CATALOG = spark.conf.get("catalog")  # noqa: F821  (spark is provided by the pipeline runtime)
GOLD = f"{CATALOG}.{spark.conf.get('gold_schema')}"  # noqa: F821
MODEL = f"{CATALOG}.{spark.conf.get('ml_schema')}.fraud_model"  # noqa: F821

mlflow.set_registry_uri("databricks-uc")


def _champion():
    """The @champion version, or None before the first training run (fresh deployment)."""
    try:
        return MlflowClient().get_model_version_by_alias(MODEL, "champion")
    except Exception as exc:  # no registered model or no alias yet
        print(
            f"gold_scoring: no @champion for {MODEL} yet ({type(exc).__name__}); scoring tables are skipped"
        )
        return None


def define_scoring(champion) -> None:
    MODEL_VERSION = int(champion.version)
    THRESHOLD = float(champion.tags["decision_threshold"])
    MODEL_URI = f"models:/{MODEL}@champion"
    INPUTS = mlflow.models.get_model_info(MODEL_URI).signature.inputs.input_names()

    score = mlflow.pyfunc.spark_udf(
        spark,  # noqa: F821
        MODEL_URI,
        result_type="score double, top_reasons string",
        env_manager="local",
    )

    @dp.materialized_view(
        name=f"{GOLD}.scored_transactions",
        comment="Every transaction with the champion model score, decision and top SHAP reasons",
        table_properties={"quality": "gold"},
        cluster_by=["step"],
    )
    def scored_transactions():
        features = spark.read.table(f"{GOLD}.transaction_features")  # noqa: F821
        result = score(F.struct(*[F.col(c) for c in INPUTS]))
        keys = [
            "transaction_id",
            "step",
            "event_ts",
            "type",
            "amount",
            "name_orig",
            "name_dest",
            "is_fraud",
            "is_flagged_fraud",
        ]
        return features.select(
            *keys,
            *[c for c in INPUTS if c not in keys],
            result["score"].alias("score"),
            result["top_reasons"].alias("top_reasons"),
            (result["score"] >= F.lit(THRESHOLD)).alias("is_alert"),
            F.lit(MODEL_VERSION).alias("model_version"),
            F.lit(THRESHOLD).alias("decision_threshold"),
        )

    @dp.materialized_view(
        name=f"{GOLD}.fraud_alerts",
        comment="Transactions the champion model flags (score >= decision threshold); input of the LLM triage",
        table_properties={"quality": "gold"},
    )
    def fraud_alerts():
        return spark.read.table(f"{GOLD}.scored_transactions").where("is_alert")  # noqa: F821


_c = _champion()
if _c is not None:
    define_scoring(_c)
