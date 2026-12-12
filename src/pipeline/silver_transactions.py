"""Silver transactions: typed, validated and deduplicated, with a quarantine table for rejected rows.

Rules come in two strengths:
- HARD rules drop the row from silver and route it to silver.transactions_quarantine with the failed rule names.
- SOFT rules only record a warning metric. PaySim is known for balance fields that do not add up (the simulator
  does not update balances for merchants, for example); we keep those rows and measure how often it happens.
"""

from pyspark import pipelines as dp
from pyspark.sql import functions as F

CATALOG = spark.conf.get("catalog")  # noqa: F821  (spark is provided by the pipeline runtime)
BRONZE = f"{CATALOG}.{spark.conf.get('bronze_schema')}"  # noqa: F821
SILVER = f"{CATALOG}.{spark.conf.get('silver_schema')}"  # noqa: F821
BASE_TS = "2025-01-01 00:00:00"  # step 1 = first hour; same anchor as fraud_lakehouse.timeline

TX_TYPES = "('CASH_IN', 'CASH_OUT', 'DEBIT', 'PAYMENT', 'TRANSFER')"

HARD_RULES = {
    "valid_step": "step BETWEEN 1 AND 743",
    "valid_type": f"type IN {TX_TYPES}",
    "positive_amount": "amount > 0",
    "has_accounts": "name_orig IS NOT NULL AND name_dest IS NOT NULL",
    "valid_label": "is_fraud IN (0, 1)",
    "no_rescued_data": "_rescued_data IS NULL",
}

SOFT_RULES = {
    "orig_balance_consistent": (
        "type = 'CASH_IN' OR old_balance_orig = 0 OR abs(old_balance_orig - amount - new_balance_orig) < 0.01"
    ),
    "dest_balance_consistent": (
        "name_dest LIKE 'M%' OR old_balance_dest = 0 AND new_balance_dest = 0 "
        "OR abs(old_balance_dest + amount - new_balance_dest) < 0.01"
    ),
}


def _typed():
    """Bronze stream renamed to snake_case, typed, with an event timestamp and a deterministic id."""
    return (
        spark.readStream.table(f"{BRONZE}.transactions_raw")  # noqa: F821
        .select(
            F.col("step").cast("int").alias("step"),
            F.col("type").alias("type"),
            F.col("amount").cast("decimal(18,2)").alias("amount"),
            F.col("nameOrig").alias("name_orig"),
            F.col("oldbalanceOrg").cast("decimal(18,2)").alias("old_balance_orig"),
            F.col("newbalanceOrig").cast("decimal(18,2)").alias("new_balance_orig"),
            F.col("nameDest").alias("name_dest"),
            F.col("oldbalanceDest").cast("decimal(18,2)").alias("old_balance_dest"),
            F.col("newbalanceDest").cast("decimal(18,2)").alias("new_balance_dest"),
            F.col("isFraud").cast("int").alias("is_fraud"),
            F.col("isFlaggedFraud").cast("int").alias("is_flagged_fraud"),
            "_rescued_data",
            "_source_file",
            "_ingested_at",
        )
        .withColumn("event_ts", F.timestamp_add("HOUR", F.col("step") - 1, F.to_timestamp(F.lit(BASE_TS))))
        .withColumn(
            "transaction_id",
            F.sha2(
                F.concat_ws(
                    "|",
                    "step",
                    "type",
                    "amount",
                    "name_orig",
                    "old_balance_orig",
                    "name_dest",
                    "old_balance_dest",
                ),
                256,
            ),
        )
    )


def _all(rules: dict[str, str]) -> str:
    return " AND ".join(f"({r})" for r in rules.values())


@dp.table(
    name=f"{SILVER}.transactions",
    comment="Validated PaySim transactions: snake_case, decimals, event_ts, deterministic transaction_id, deduped",
    table_properties={"quality": "silver"},
    cluster_by=["event_ts"],
)
@dp.expect_all_or_drop(HARD_RULES)
@dp.expect_all(SOFT_RULES)
def transactions():
    return _typed().withWatermark("event_ts", "2 hours").dropDuplicatesWithinWatermark(["transaction_id"])


@dp.table(
    name=f"{SILVER}.transactions_quarantine",
    comment="Rows rejected by a hard rule, with the names of the rules they failed",
    table_properties={"quality": "quarantine"},
)
def transactions_quarantine():
    failed = F.filter(
        F.array(
            *[F.when(~F.expr(f"coalesce({rule}, false)"), F.lit(name)) for name, rule in HARD_RULES.items()]
        ),
        lambda x: x.isNotNull(),
    )
    return _typed().where(f"NOT coalesce({_all(HARD_RULES)}, false)").withColumn("failed_rules", failed)
