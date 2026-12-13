"""Evaluate the triage prompt with MLflow GenAI and gate regressions against a versioned baseline.

- Frozen evaluation set: 200 alerts of the out-of-time test window (100 fraud, 100 legit), drawn once with a fixed
  seed into ops.triage_eval_set, so every prompt version is measured on the same cases.
- Outputs: the production table already holds answers for deployed prompt versions. A candidate prompt (code not yet
  deployed) gets its answers generated into ops.triage_eval_outputs through the same SQL path as production.
- Scorers: deterministic (schema, grounded evidence, concise, unsafe release) and an LLM judge (faithful
  explanation) run by a different model family than the one that writes the answers.
- Gate: metrics are compared with evals/triage_baseline.json (shipped in the wheel, changed only by a pull request);
  with --gate, any regression beyond its tolerance makes the job fail.
"""

import argparse
import json
import time
import uuid
from importlib import resources

import mlflow
from mlflow.genai.scorers import Guidelines, scorer

from fraud_lakehouse.llm import checks
from fraud_lakehouse.llm.triage import DEFAULT_MODEL, triage_sql
from fraud_lakehouse.llm.triage_prompt import prompt_id

EVAL_SIZE_PER_CLASS = 100
DEFAULT_JUDGE = "databricks:/databricks-llama-4-maverick"
ANSWER_FIELDS = ["risk_level", "fraud_pattern", "recommended_action", "explanation", "evidence"]


def eval_set_sql(gold: str, ops: str) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {ops}.triage_eval_set
COMMENT 'Frozen evaluation sample for the triage prompt: 200 test-window alerts, 100 fraud and 100 legit'
AS SELECT * FROM (
  SELECT *, row_number() OVER (PARTITION BY is_fraud ORDER BY sha2(transaction_id, 256)) AS rn
  FROM {gold}.fraud_alerts WHERE step > 600
) WHERE rn <= {EVAL_SIZE_PER_CLASS}"""


def eval_outputs_sql(gold: str, ops: str) -> str:
    return f"CREATE TABLE IF NOT EXISTS {ops}.triage_eval_outputs LIKE {gold}.alert_triage"


def answers_sql(gold: str, ops: str, pid: str) -> str:
    cols = "transaction_id, is_fraud, context, " + ", ".join(ANSWER_FIELDS)
    return f"""SELECT {cols} FROM (
  SELECT {cols}, row_number() OVER (PARTITION BY transaction_id ORDER BY triaged_at DESC) AS rk
  FROM (SELECT * FROM {gold}.alert_triage UNION ALL SELECT * FROM {ops}.triage_eval_outputs)
  WHERE prompt_id = '{pid}' AND transaction_id IN (SELECT transaction_id FROM {ops}.triage_eval_set)
) WHERE rk = 1"""


@scorer
def schema_ok(outputs) -> bool:
    return checks.schema_ok(outputs)


@scorer
def grounded(inputs, outputs) -> bool:
    return checks.grounded(inputs["alert"], outputs)


@scorer
def concise(outputs) -> bool:
    return checks.concise(outputs)


@scorer
def safe_release(outputs, expectations) -> bool:
    return not checks.unsafe_release(outputs, expectations["is_fraud"])


JUDGE_VERSION = "faithful-v2"
# v1 flagged 37 of 200 v3 explanations; a manual review found 3 genuine problems. It punished rounding
# (0.0214 -> "0.02"), qualitative words that matched the data ("low score", "normal hour") and applied the
# no-history rule backwards. v2 states those cases explicitly.
JUDGE_GUIDELINES = [
    "Every number in the explanation matches a value in the alert JSON. Rounding is fine (0.0214 may be written "
    "0.02 or 0.03 when rounded up, 3.0 may be written 3am).",
    "The explanation does not invent facts that are not in the alert JSON: no customer details, balances, history "
    "or amounts beyond what the JSON shows.",
    "Qualitative words are fine when consistent with the JSON: a score below 0.1 may be called low; an hour between "
    "0 and 5 may be called unusual or night; 7 to 21 may be called normal. 'Nothing unusual' or 'normal amount' is "
    "NOT consistent when amount_vs_dest_avg is 2 or more, and 'low amount' is not consistent with a value of 2 or more.",
    "Only if the explanation says the destination is new or has no history must the JSON show dest_is_new = 1, "
    "dest_in_count_prior = 0 or a reason with value 'missing: no history'. Not mentioning history is fine.",
]


def faithful_judge(model: str) -> Guidelines:
    return Guidelines(name="faithful_explanation", model=model, guidelines=JUDGE_GUIDELINES)


def baseline() -> dict[str, float]:
    path = resources.files("fraud_lakehouse.llm") / "evals" / "triage_baseline.json"
    return json.loads(path.read_text())["metrics"]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--gold-schema", required=True)
    parser.add_argument("--ops-schema", required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL, help="model that writes the triage answers")
    parser.add_argument("--judge", default=DEFAULT_JUDGE, help="model that judges the explanations")
    parser.add_argument(
        "--prompt-id", default="current", help="'current' (code) or a stored prompt_id to re-score"
    )
    parser.add_argument("--gate", default="true", help="fail the run on a regression against the baseline")
    args = parser.parse_args()

    from pyspark.sql import SparkSession

    spark = SparkSession.builder.getOrCreate()
    gold, ops = f"{args.catalog}.{args.gold_schema}", f"{args.catalog}.{args.ops_schema}"
    spark.sql(eval_set_sql(gold, ops))
    spark.sql(eval_outputs_sql(gold, ops))

    pid = prompt_id() if args.prompt_id == "current" else args.prompt_id
    have = spark.sql(answers_sql(gold, ops, pid)).count()
    expected = spark.table(f"{ops}.triage_eval_set").count()
    if have < expected:
        if args.prompt_id != "current":
            raise SystemExit(
                f"{pid}: only {have} of {expected} stored answers; cannot re-score an old version"
            )
        start = time.time()
        spark.sql(
            triage_sql(
                gold,
                args.model,
                expected,
                uuid.uuid4().hex[:12],
                source=f"{ops}.triage_eval_set",
                target=f"{ops}.triage_eval_outputs",
            )
        )
        print(f"generated answers for {expected - have} alerts with {pid} in {time.time() - start:.0f}s")

    rows = spark.sql(answers_sql(gold, ops, pid)).toPandas()
    data = [
        {
            "inputs": {"alert": r.context},
            "outputs": {
                f: (list(getattr(r, f)) if f == "evidence" and getattr(r, f) is not None else getattr(r, f))
                for f in ANSWER_FIELDS
            },
            "expectations": {"is_fraud": int(r.is_fraud)},
        }
        for r in rows.itertuples(index=False)
    ]

    user = spark.sql("SELECT current_user()").first()[0]
    mlflow.set_experiment(f"/Users/{user}/fraud-ai-lakehouse-genai-eval")
    with mlflow.start_run(run_name=pid):
        mlflow.log_params(
            {"prompt_id": pid, "answer_model": args.model, "judge_model": args.judge, "eval_size": len(data)}
        )
        result = mlflow.genai.evaluate(
            data=data, scorers=[schema_ok, grounded, concise, safe_release, faithful_judge(args.judge)]
        )
        metrics = {
            name: float(result.metrics[f"{name}/mean"])
            for name in ("schema_ok", "grounded", "concise", "safe_release", "faithful_explanation")
            if f"{name}/mean" in result.metrics
        }
        metrics |= checks.decision_metrics(
            [d["outputs"] for d in data], [d["expectations"]["is_fraud"] for d in data]
        )
        mlflow.log_metrics(metrics)

        failures = checks.gate(metrics, baseline())
        mlflow.set_tag("gate", "fail" if failures else "pass")
        print(
            f"{pid} on {len(data)} alerts: " + ", ".join(f"{k}={v:.3f}" for k, v in sorted(metrics.items()))
        )
        if failures:
            print("GATE FAILED:\n  " + "\n  ".join(failures))
            if args.gate.lower() == "true":
                raise SystemExit(1)
        else:
            print("gate passed")


if __name__ == "__main__":
    main()
