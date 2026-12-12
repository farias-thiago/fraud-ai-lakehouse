import json

from fraud_lakehouse.llm.triage import context_expr, log_sql, sql_literal, triage_sql
from fraud_lakehouse.llm.triage_prompt import (
    ACTIONS,
    CONTEXT_COLUMNS,
    PATTERNS,
    RESULT_DDL,
    RISK_LEVELS,
    SCHEMA,
    prompt_id,
)
from fraud_lakehouse.ml.features import BALANCE_DERIVED_FEATURES


def test_llm_never_sees_balances_or_the_label():
    sent = set(CONTEXT_COLUMNS) | {"top_reasons"}
    assert not sent & set(BALANCE_DERIVED_FEATURES)
    assert "is_fraud" not in sent and "is_fraud" not in context_expr()


def test_schema_enums_match_the_ddl_fields():
    props = SCHEMA["json_schema"]["schema"]["properties"]
    assert props["risk_level"]["enum"] == RISK_LEVELS
    assert props["fraud_pattern"]["enum"] == PATTERNS
    assert props["recommended_action"]["enum"] == ACTIONS
    for field in SCHEMA["json_schema"]["schema"]["required"]:
        assert field in RESULT_DDL


def test_prompt_id_is_stable_and_versioned():
    assert prompt_id() == prompt_id()
    assert prompt_id().startswith("triage-v")


def test_sql_literal_escapes_quotes_and_backslashes():
    assert sql_literal("it's") == "'it\\'s'"
    assert sql_literal("a\\b") == "'a\\\\b'"


def test_triage_sql_only_sends_new_alerts_up_to_the_limit():
    sql = triage_sql("c.gold", "some-model", 25, "run1")
    assert "LEFT ANTI JOIN c.gold.alert_triage" in sql
    assert f"t.prompt_id = '{prompt_id()}'" in sql
    assert "LIMIT 25" in sql
    assert "failOnError => false" in sql
    assert "ORDER BY a.step DESC, a.score * a.amount DESC" in sql


def test_triage_sql_embeds_the_schema_as_valid_json():
    sql = triage_sql("c.gold", "m", 1, "r")
    start = sql.index("responseFormat => '") + len("responseFormat => '")
    end = sql.index("', failOnError")
    assert json.loads(sql[start:end].replace("\\'", "'")) == SCHEMA


def test_log_sql_skips_empty_runs():
    assert "HAVING count(*) > 0" in log_sql("c.gold", "c.ops", "m", "r", 1.0)


def test_missing_reason_values_are_explicit_in_the_context():
    assert "missing: no history" in context_expr()
