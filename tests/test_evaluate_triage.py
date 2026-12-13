from fraud_lakehouse.llm.evaluate_triage import (
    JUDGE_PROMPT,
    JUDGE_VERSION,
    answers_sql,
    eval_set_sql,
    judge_sql,
)


def test_judge_only_runs_on_missing_verdicts_for_this_version():
    sql = judge_sql("c.gold", "c.ops", "triage-v3@x", "m")
    assert "LEFT ANTI JOIN c.ops.triage_judgements" in sql
    assert f"j.judge_version = '{JUDGE_VERSION}'" in sql
    assert "j.error IS NULL" in sql  # failed calls are retried on the next run


def test_judge_never_sees_the_label():
    sql = judge_sql("c.gold", "c.ops", "triage-v3@x", "m")
    judged_input = sql[sql.index("concat(") : sql.index("responseFormat")]
    assert "is_fraud" not in judged_input
    assert "is_fraud" not in JUDGE_PROMPT


def test_eval_set_is_frozen_and_balanced():
    sql = eval_set_sql("c.gold", "c.ops")
    assert sql.startswith("CREATE TABLE IF NOT EXISTS c.ops.triage_eval_set")
    assert "PARTITION BY is_fraud" in sql and "step > 600" in sql


def test_answers_read_production_and_candidate_outputs():
    sql = answers_sql("c.gold", "c.ops", "p")
    assert "c.gold.alert_triage" in sql and "c.ops.triage_eval_outputs" in sql
