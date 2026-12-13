"""Evaluate the triage prompt with MLflow GenAI and gate regressions against a versioned baseline.

- Frozen evaluation set: 200 alerts of the out-of-time test window (100 fraud, 100 legit), drawn once with a fixed
  seed into ops.triage_eval_set, so every prompt version is measured on the same cases.
- Outputs: the production table already holds answers for deployed prompt versions. A candidate prompt (code not yet
  deployed) gets its answers generated into ops.triage_eval_outputs through the same SQL path as production.
- Scorers: deterministic (schema, grounded evidence, concise, unsafe release) and an LLM judge (faithful
  explanation) run by a different model family than the one that writes the answers. On Free Edition the
  real-time endpoints allow about one call per second, so the judge runs as ai_query batch inference (cached per
  prompt, judge version and alert in ops.triage_judgements) and its verdicts reach MLflow as Feedback with the
  rationale, trace by trace. judge_coverage must stay above 95% or the gate fails as inconclusive.
- Gate: metrics are compared with evals/triage_baseline.json (shipped in the wheel, changed only by a pull request);
  with --gate, any regression beyond its tolerance makes the job fail.
"""

import argparse
import json
import time
import uuid
from importlib import resources

import mlflow
from mlflow.entities import Feedback
from mlflow.genai.scorers import scorer

from fraud_lakehouse.llm import checks
from fraud_lakehouse.llm.triage import DEFAULT_MODEL, sql_literal, triage_sql
from fraud_lakehouse.llm.triage_prompt import prompt_id

EVAL_SIZE_PER_CLASS = 100
DEFAULT_JUDGE = "databricks-qwen3-next-80b-a3b-instruct"  # a different family from the Llama answer model
MIN_JUDGE_COVERAGE = 0.95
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
def consistent_claims(inputs, outputs) -> Feedback:
    ok, why = checks.consistent_claims(inputs["alert"], outputs.get("explanation"))
    return Feedback(value=ok, rationale=why)


@scorer
def safe_release(outputs, expectations) -> bool:
    return not checks.unsafe_release(outputs, expectations["is_fraud"])


JUDGE_VERSION = "faithful-v3"
# v1 flagged 37 of 200 v3 explanations; a manual review found 3 genuine problems. It punished rounding
# (0.0214 -> "0.02"), qualitative words that matched the data ("low score", "normal hour") and applied the
# no-history rule backwards. v2 states those cases explicitly.
# v3: the batch judge (Qwen) called a 0.03 score "not low" because it is above the 0.02 alert threshold, and
# compared unrelated numbers with the 2x rule; v3 says the score scale is 0 to 1 and what the 2x rule applies to.
JUDGE_GUIDELINES = [
    "Every number in the explanation matches a value in the alert JSON. Rounding is fine (0.0214 may be written "
    "0.02 or 0.03 when rounded up, 3.0 may be written 3am).",
    "The explanation does not invent facts that are not in the alert JSON: no customer details, balances, history "
    "or amounts beyond what the JSON shows.",
    "Qualitative words are fine when consistent with the JSON. The score is on a 0 to 1 scale: a score below 0.1 "
    "may be called low even though it is above decision_threshold (every alert is above it). An hour between 0 and 5 "
    "may be called unusual or night; 7 to 21 may be called normal.",
    "Only the field amount_vs_dest_avg decides whether an amount is unusual for the destination: 'nothing unusual', "
    "'no unusual evidence' or 'normal amount' is NOT consistent when amount_vs_dest_avg is 2 or more, and 'low "
    "amount' is not consistent with amount_vs_dest_avg of 2 or more. Do not compare other numbers with 2.",
    "Only if the explanation says the destination is new or has no history must the JSON show dest_is_new = 1, "
    "dest_in_count_prior = 0 or a reason with value 'missing: no history'. Not mentioning history is fine.",
]


JUDGE_PROMPT = (
    "You check one explanation written by a fraud analyst assistant against the alert JSON it was given.\n"
    "Answer `verdict` yes if the explanation follows every guideline below, otherwise no, and give a one-sentence "
    "`rationale` naming the guideline that fails.\n\nGuidelines:\n"
    + "\n".join(f"- {g}" for g in JUDGE_GUIDELINES)
    + "\n\n"
)
JUDGE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "judgement",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["yes", "no"]},
                "rationale": {"type": "string"},
            },
            "required": ["verdict", "rationale"],
            "additionalProperties": False,
        },
    },
}


def judgements_table_sql(ops: str) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {ops}.triage_judgements (
  prompt_id STRING, judge_version STRING, judge_model STRING, transaction_id STRING, verdict STRING,
  rationale STRING, error STRING, judged_at TIMESTAMP)
COMMENT 'LLM-judge verdicts on triage explanations (cached per prompt version, judge version and alert)'"""


def judge_sql(gold: str, ops: str, pid: str, judge_model: str) -> str:
    """Judge every eval-set answer of `pid` that has no verdict yet for this judge version (ai_query batch)."""
    return f"""INSERT INTO {ops}.triage_judgements
WITH a AS ({answers_sql(gold, ops, pid)}),
todo AS (
  SELECT a.* FROM a LEFT ANTI JOIN {ops}.triage_judgements j
    ON j.transaction_id = a.transaction_id AND j.prompt_id = '{pid}' AND j.judge_version = '{JUDGE_VERSION}'
    AND j.judge_model = '{judge_model}' AND j.error IS NULL
),
judged AS (
  SELECT transaction_id, ai_query('{judge_model}',
    concat({sql_literal(JUDGE_PROMPT)}, 'Alert JSON: ', context, '\nExplanation: ', explanation),
    responseFormat => {sql_literal(json.dumps(JUDGE_SCHEMA))}, failOnError => false) AS r
  FROM todo
)
SELECT '{pid}', '{JUDGE_VERSION}', '{judge_model}', transaction_id,
  from_json(r.result, 'verdict STRING, rationale STRING').verdict,
  from_json(r.result, 'verdict STRING, rationale STRING').rationale, r.errorMessage, current_timestamp()
FROM judged"""


def faithful_scorer(verdicts: dict[str, tuple[str, str]]):
    """MLflow scorer that reports the cached batch verdict (and its rationale) for each alert."""

    @scorer(name="faithful_explanation")
    def faithful_explanation(inputs) -> Feedback:
        verdict, rationale = verdicts.get(inputs["transaction_id"], (None, "no verdict (judge call failed)"))
        if verdict not in ("yes", "no"):
            return Feedback(error=rationale)
        return Feedback(value=verdict == "yes", rationale=rationale)

    return faithful_explanation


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

    spark.sql(judgements_table_sql(ops))
    start = time.time()
    spark.sql(judge_sql(gold, ops, pid, args.judge))
    print(f"judge {JUDGE_VERSION} ({args.judge}) ran in {time.time() - start:.0f}s")
    verdicts = {
        r.transaction_id: (r.verdict, r.rationale)
        for r in spark.sql(
            f"SELECT transaction_id, verdict, rationale FROM {ops}.triage_judgements "
            f"WHERE prompt_id = '{pid}' AND judge_version = '{JUDGE_VERSION}' AND judge_model = '{args.judge}' "
            "AND error IS NULL"
        ).collect()
    }

    rows = spark.sql(answers_sql(gold, ops, pid)).toPandas()
    data = [
        {
            "inputs": {"alert": r.context, "transaction_id": r.transaction_id},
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
            {
                "prompt_id": pid,
                "answer_model": args.model,
                "judge_model": args.judge,
                "judge_version": JUDGE_VERSION,
                "eval_size": len(data),
            }
        )
        result = mlflow.genai.evaluate(
            data=data,
            scorers=[
                schema_ok,
                grounded,
                concise,
                consistent_claims,
                safe_release,
                faithful_scorer(verdicts),
            ],
        )
        metrics = {
            name: float(result.metrics[f"{name}/mean"])
            for name in (
                "schema_ok",
                "grounded",
                "concise",
                "consistent_claims",
                "safe_release",
                "faithful_explanation",
            )
            if f"{name}/mean" in result.metrics
        }
        judged = sum(
            1 for d in data if verdicts.get(d["inputs"]["transaction_id"], (None,))[0] in ("yes", "no")
        )
        metrics["judge_coverage"] = judged / len(data)
        # how often the advisory LLM judge agrees with the deterministic consistency check
        pairs = [
            (
                verdicts[d["inputs"]["transaction_id"]][0] == "yes",
                checks.consistent_claims(d["inputs"]["alert"], d["outputs"].get("explanation"))[0],
            )
            for d in data
            if verdicts.get(d["inputs"]["transaction_id"], (None,))[0] in ("yes", "no")
        ]
        metrics["judge_agreement"] = sum(a == b for a, b in pairs) / len(pairs) if pairs else 0.0
        metrics |= checks.decision_metrics(
            [d["outputs"] for d in data], [d["expectations"]["is_fraud"] for d in data]
        )
        mlflow.log_metrics(metrics)

        failures = checks.gate(metrics, baseline())
        if metrics["judge_coverage"] < MIN_JUDGE_COVERAGE:
            failures.append(
                f"judge_coverage: {metrics['judge_coverage']:.3f} < {MIN_JUDGE_COVERAGE} (inconclusive)"
            )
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
