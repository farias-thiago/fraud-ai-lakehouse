"""LLM extraction of customer disputes, matching to transactions and feedback labels (job task).

1. Extraction (LLM): every dispute without an extraction for the current prompt version is sent to ai_query, newest
   first, capped per run. The LLM copies the amount verbatim (`amount_text`) and a tested Python parser turns it
   into `amount_value` (the LLM's own number, `claimed_amount`, is kept for comparison). Two cheap checks in SQL
   flag invented values: `amount_text` must appear in the message, and so must the day of the extracted date.
2. Matching (SQL, no LLM): candidate transactions of the same customer in the 7 days before the message; the best
   one by amount, date and type agreement. match_status tells how much agreed.
3. Feedback (SQL): disputes that claim fraud and matched a transaction become feedback labels, flagged when the
   model had NOT alerted on that transaction: the examples the model needs most.
"""

import argparse
import json
import time
import uuid

from fraud_lakehouse.llm.amounts import parse_amount
from fraud_lakehouse.llm.dispute_prompt import INSTRUCTIONS, RESULT_DDL, SCHEMA, prompt_id
from fraud_lakehouse.llm.triage import DEFAULT_MODEL, sql_literal

FRAUD_CLAIMS = "('UNAUTHORIZED_TRANSACTION', 'ACCOUNT_TAKEOVER')"
COLUMNS = [
    "run_id",
    "dispute_id",
    "customer_id",
    "received_at",
    "extracted_at",
    "llm_model",
    "prompt_id",
    "message",
    "is_dispute",
    "claim_type",
    "claimed_amount",
    "amount_text",
    "amount_value",
    "transaction_date",
    "transaction_type",
    "language",
    "urgency",
    "summary_en",
    "amount_grounded",
    "date_grounded",
    "response_chars",
    "error",
]


def create_table_sql(gold: str) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {gold}.dispute_extraction (
  run_id STRING, dispute_id STRING, customer_id STRING, received_at TIMESTAMP, extracted_at TIMESTAMP,
  llm_model STRING, prompt_id STRING, message STRING,
  is_dispute BOOLEAN, claim_type STRING, claimed_amount DOUBLE, transaction_date DATE, transaction_type STRING,
  language STRING, urgency STRING, summary_en STRING,
  amount_grounded BOOLEAN, date_grounded BOOLEAN, response_chars INT, error STRING,
  amount_text STRING, amount_value DOUBLE)
COMMENT 'LLM extraction of free-text customer disputes (ai_query, structured output) with grounding checks'"""


def migrate_sql(gold: str, existing: set[str]) -> list[str]:
    """Columns added after the first version of the table (prompt v3)."""
    new = [
        f"{c} {t}" for c, t in (("amount_text", "STRING"), ("amount_value", "DOUBLE")) if c not in existing
    ]
    return [f"ALTER TABLE {gold}.dispute_extraction ADD COLUMNS ({', '.join(new)})"] if new else []


def extract_sql(bronze: str, gold: str, model: str, limit: int, run_id: str) -> str:
    pid = prompt_id()
    return f"""INSERT INTO {gold}.dispute_extraction ({", ".join(COLUMNS)})
WITH candidates AS (
  SELECT d.dispute_id, d.customer_id, d.received_at, d.message,
    to_json(named_struct('received_at', d.received_at, 'message', d.message)) AS context
  FROM {bronze}.disputes_raw d
  LEFT ANTI JOIN {gold}.dispute_extraction e ON e.dispute_id = d.dispute_id AND e.prompt_id = '{pid}'
  ORDER BY d.received_at DESC
  LIMIT {int(limit)}
),
answered AS (
  SELECT *, ai_query('{model}', concat({sql_literal(INSTRUCTIONS)}, context),
                     responseFormat => {sql_literal(json.dumps(SCHEMA))}, failOnError => false) AS r
  FROM candidates
),
parsed AS (
  -- some answers carry the string "null" instead of a JSON null; treat it (and "") as no amount
  SELECT * EXCEPT (j0),
    named_struct('amount_text', nullif(nullif(trim(j0.amount_text), ''), 'null')) AS n,
    j0 AS j
  FROM (SELECT *, from_json(r.result, '{RESULT_DDL}') AS j0 FROM answered)
)
SELECT
  '{run_id}', dispute_id, customer_id, received_at, current_timestamp(), '{model}', '{pid}', message,
  j.is_dispute, j.claim_type, j.claimed_amount, n.amount_text, parse_amount(n.amount_text, lower(j.language)),
  try_to_date(j.transaction_date), j.transaction_type, lower(j.language), j.urgency, j.summary_en,
  n.amount_text IS NULL OR instr(lower(message), lower(n.amount_text)) > 0,
  j.transaction_date IS NULL OR instr(message, CAST(day(try_to_date(j.transaction_date)) AS STRING)) > 0,
  length(r.result), r.errorMessage
FROM parsed"""


def normalize_existing_sql(gold: str) -> str:
    """Apply the "null" string fix to rows extracted before it existed (no new LLM call)."""
    return f"""UPDATE {gold}.dispute_extraction
SET amount_text = NULL, amount_grounded = true
WHERE lower(trim(amount_text)) IN ('null', '')"""


def matches_view_sql(gold: str, silver: str) -> str:
    return f"""CREATE OR REPLACE VIEW {gold}.dispute_matches
COMMENT 'Each dispute (latest extraction) matched to the most likely transaction of the same customer'
AS
WITH e AS (
  SELECT * FROM {gold}.dispute_extraction
  WHERE prompt_id = (SELECT max_by(prompt_id, extracted_at) FROM {gold}.dispute_extraction) AND is_dispute
),
c AS (
  SELECT e.dispute_id, t.transaction_id, t.type, t.amount, t.event_ts,
    e.amount_value IS NOT NULL AND abs(t.amount - e.amount_value) <= greatest(0.06 * t.amount, 1) AS amount_match,
    e.transaction_date IS NOT NULL AND to_date(t.event_ts) = e.transaction_date AS date_match,
    e.transaction_type = t.type AS type_match
  FROM e JOIN {silver}.transactions t
    ON t.name_orig = e.customer_id AND t.event_ts <= e.received_at AND t.event_ts >= e.received_at - INTERVAL 7 DAYS
),
best AS (
  SELECT * FROM c
  QUALIFY row_number() OVER (PARTITION BY dispute_id
    ORDER BY CAST(amount_match AS INT) + CAST(date_match AS INT) + CAST(type_match AS INT) DESC, event_ts DESC) = 1
)
SELECT e.dispute_id, e.customer_id, e.received_at, e.claim_type, e.amount_value, e.transaction_date,
  b.transaction_id, b.amount AS transaction_amount, b.event_ts AS transaction_ts,
  CASE WHEN b.transaction_id IS NULL THEN 'NO_MATCH'
       WHEN b.amount_match AND b.date_match THEN 'EXACT'
       WHEN b.amount_match OR b.date_match THEN 'PARTIAL'
       ELSE 'CUSTOMER_ONLY' END AS match_status
FROM e LEFT JOIN best b USING (dispute_id)"""


def feedback_view_sql(gold: str) -> str:
    return f"""CREATE OR REPLACE VIEW {gold}.feedback_labels
COMMENT 'Customer-reported fraud matched to a transaction; model_missed marks the examples the model did not alert on'
AS
SELECT m.transaction_id, 'customer_dispute' AS source, m.dispute_id, m.claim_type, m.received_at AS reported_at,
  m.match_status, s.score, s.is_alert AS model_alerted, NOT s.is_alert AS model_missed
FROM {gold}.dispute_matches m
JOIN {gold}.scored_transactions s USING (transaction_id)
WHERE m.claim_type IN {FRAUD_CLAIMS} AND m.match_status <> 'NO_MATCH'"""


def log_sql(gold: str, ops: str, model: str, run_id: str, seconds: float) -> str:
    instr_chars = len(INSTRUCTIONS) + len(json.dumps(SCHEMA))
    return f"""INSERT INTO {ops}.llm_calls
SELECT '{run_id}', min(extracted_at), 'dispute_extraction', '{model}', '{prompt_id()}', count(*),
  count_if(error IS NOT NULL), count_if(NOT amount_grounded OR NOT date_grounded), {seconds:.1f},
  CAST(sum({instr_chars} + length(message) + 40) / 4 AS BIGINT), CAST(sum(coalesce(response_chars, 0)) / 4 AS BIGINT)
FROM {gold}.dispute_extraction WHERE run_id = '{run_id}'
HAVING count(*) > 0"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--bronze-schema", required=True)
    parser.add_argument("--silver-schema", required=True)
    parser.add_argument("--gold-schema", required=True)
    parser.add_argument("--ops-schema", required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--limit", type=int, default=500, help="max disputes sent to the LLM per run")
    args = parser.parse_args()

    from pyspark.sql import SparkSession

    from fraud_lakehouse.llm.triage import create_tables_sql

    spark = SparkSession.builder.getOrCreate()
    c = args.catalog
    bronze, silver, gold, ops = (
        f"{c}.{s}" for s in (args.bronze_schema, args.silver_schema, args.gold_schema, args.ops_schema)
    )
    spark.sql(create_tables_sql(gold, ops)[1])  # ops.llm_calls
    spark.sql(create_table_sql(gold))
    existing = {f.name for f in spark.table(f"{gold}.dispute_extraction").schema.fields}
    for stmt in migrate_sql(gold, existing):
        spark.sql(stmt)
    spark.udf.register("parse_amount", parse_amount, "double")

    run_id = uuid.uuid4().hex[:12]
    start = time.time()
    spark.sql(extract_sql(bronze, gold, args.model, args.limit, run_id))
    seconds = time.time() - start
    spark.sql(normalize_existing_sql(gold))
    spark.sql(log_sql(gold, ops, args.model, run_id, seconds))
    spark.sql(matches_view_sql(gold, silver))
    spark.sql(feedback_view_sql(gold))

    row = spark.sql(f"SELECT * FROM {ops}.llm_calls WHERE run_id = '{run_id}'").collect()
    if row:
        r = row[0]
        print(
            f"run {run_id}: {r.rows} disputes extracted in {r.seconds:.0f}s, {r.errors} errors, "
            f"{r.ungrounded} with an ungrounded amount or date ({prompt_id()})"
        )
    else:
        print(f"run {run_id}: nothing to extract for {prompt_id()}")


if __name__ == "__main__":
    main()
