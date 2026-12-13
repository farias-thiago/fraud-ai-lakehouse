"""LLM triage of model alerts with ai_query, as a job task after the pipeline update.

Why a job task and not a materialized view: a view would call the LLM again for every alert on every refresh.
Here each run only sends alerts that have no triage yet for the current prompt version (the cache key), newest
hour first and then the highest expected loss (score x amount), up to --limit alerts per run.

Each row stores the structured answer, the context the LLM saw, and `ungrounded_evidence`: fields the LLM cited
that are not in the context with a non-null value (a hallucination check computed in SQL, not by the LLM).
`is_fraud` is stored for evaluation only and is never part of the prompt.
Every run appends one row to ops.llm_calls (rows, errors, ungrounded answers, seconds, estimated tokens).
"""

import argparse
import json
import time
import uuid

from fraud_lakehouse.llm.triage_prompt import CONTEXT_COLUMNS, INSTRUCTIONS, RESULT_DDL, SCHEMA, prompt_id

DEFAULT_MODEL = "databricks-meta-llama-3-3-70b-instruct"
REASONS_DDL = "ARRAY<STRUCT<feature: STRING, value: DOUBLE, contribution: DOUBLE>>"


def sql_literal(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def context_expr() -> str:
    """JSON the LLM receives. to_json drops null fields, so a missing transaction value is simply absent; a model
    reason with a missing value says so explicitly, because for the model the absence is the signal."""
    fields = ", ".join(f"'{c}', {c}" for c in CONTEXT_COLUMNS)
    reasons = (
        f"transform(from_json(top_reasons, '{REASONS_DDL}'), x -> named_struct('feature', x.feature, "
        "'value', coalesce(CAST(round(x.value, 4) AS STRING), 'missing: no history'), "
        "'contribution', x.contribution))"
    )
    return f"to_json(named_struct({fields}, 'top_reasons', {reasons}))"


def create_tables_sql(gold: str, ops: str) -> list[str]:
    return [
        f"""CREATE TABLE IF NOT EXISTS {gold}.alert_triage (
  run_id STRING, transaction_id STRING, step INT, triaged_at TIMESTAMP, llm_model STRING, prompt_id STRING,
  score DOUBLE, amount DECIMAL(18,2), is_fraud INT, context STRING,
  risk_level STRING, fraud_pattern STRING, recommended_action STRING, explanation STRING,
  evidence ARRAY<STRING>, ungrounded_evidence ARRAY<STRING>, response_chars INT, error STRING)
COMMENT 'LLM triage of model alerts (ai_query, structured output); is_fraud kept for evaluation only'""",
        f"""CREATE TABLE IF NOT EXISTS {ops}.llm_calls (
  run_id STRING, started_at TIMESTAMP, task STRING, llm_model STRING, prompt_id STRING, rows INT, errors INT,
  ungrounded INT, seconds DOUBLE, est_input_tokens BIGINT, est_output_tokens BIGINT)
COMMENT 'One row per LLM batch: volume, failures, hallucination checks, latency and estimated tokens'""",
    ]


def allowed_evidence_expr() -> str:
    """SQL array of the fields an answer may cite: non-null context fields plus the model's reasons."""
    reasons = "from_json(get_json_object(context, '$.top_reasons'), 'ARRAY<STRUCT<feature: STRING>>')"
    return f"array_union(map_keys(from_json(context, 'MAP<STRING, STRING>')), transform({reasons}, x -> x.feature))"


def triage_sql(
    gold: str, model: str, limit: int, run_id: str, source: str | None = None, target: str | None = None
) -> str:
    """Triage alerts of `source` (default gold.fraud_alerts) into `target` (default gold.alert_triage).
    The evaluation job reuses it with its frozen sample and its own output table: same prompt, same path."""
    pid = prompt_id()
    source = source or f"{gold}.fraud_alerts"
    target = target or f"{gold}.alert_triage"
    allowed = allowed_evidence_expr()
    return f"""INSERT INTO {target}
WITH candidates AS (
  SELECT a.transaction_id, a.step, a.score, a.amount, a.is_fraud, {context_expr()} AS context
  FROM {source} a
  LEFT ANTI JOIN {target} t
    ON t.transaction_id = a.transaction_id AND t.prompt_id = '{pid}'
  ORDER BY a.step DESC, a.score * a.amount DESC
  LIMIT {int(limit)}
),
answered AS (
  SELECT *, ai_query('{model}', concat({sql_literal(INSTRUCTIONS)}, context),
                     responseFormat => {sql_literal(json.dumps(SCHEMA))}, failOnError => false) AS r
  FROM candidates
),
parsed AS (SELECT *, from_json(r.result, '{RESULT_DDL}') AS j FROM answered)
SELECT
  '{run_id}', transaction_id, step, current_timestamp(), '{model}', '{pid}', score, amount, is_fraud, context,
  j.risk_level, j.fraud_pattern, j.recommended_action, j.explanation, j.evidence,
  CASE WHEN j.evidence IS NOT NULL THEN array_except(j.evidence, {allowed}) END,
  length(r.result), r.errorMessage
FROM parsed"""


def log_sql(gold: str, ops: str, model: str, run_id: str, seconds: float) -> str:
    instr_chars = len(INSTRUCTIONS) + len(json.dumps(SCHEMA))
    return f"""INSERT INTO {ops}.llm_calls
SELECT '{run_id}', min(triaged_at), 'alert_triage', '{model}', '{prompt_id()}', count(*),
  count_if(error IS NOT NULL), count_if(size(ungrounded_evidence) > 0), {seconds:.1f},
  CAST(sum({instr_chars} + length(context)) / 4 AS BIGINT), CAST(sum(coalesce(response_chars, 0)) / 4 AS BIGINT)
FROM {gold}.alert_triage WHERE run_id = '{run_id}'
HAVING count(*) > 0"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--gold-schema", required=True)
    parser.add_argument("--ops-schema", required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--limit", type=int, default=300, help="max alerts sent to the LLM per run")
    args = parser.parse_args()

    from pyspark.sql import SparkSession

    spark = SparkSession.builder.getOrCreate()
    gold, ops = f"{args.catalog}.{args.gold_schema}", f"{args.catalog}.{args.ops_schema}"
    for stmt in create_tables_sql(gold, ops):
        spark.sql(stmt)

    run_id = uuid.uuid4().hex[:12]
    start = time.time()
    spark.sql(triage_sql(gold, args.model, args.limit, run_id))
    seconds = time.time() - start
    spark.sql(log_sql(gold, ops, args.model, run_id, seconds))

    row = spark.sql(f"SELECT * FROM {ops}.llm_calls WHERE run_id = '{run_id}'").collect()
    if row:
        r = row[0]
        print(
            f"run {run_id}: {r.rows} alerts triaged in {r.seconds:.0f}s, {r.errors} errors, "
            f"{r.ungrounded} with ungrounded evidence, ~{r.est_input_tokens:,} input tokens ({prompt_id()})"
        )
    else:
        print(f"run {run_id}: nothing to triage for {prompt_id()}")


if __name__ == "__main__":
    main()
