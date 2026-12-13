import json

from fraud_lakehouse.llm.dispute_prompt import CLAIM_TYPES, RESULT_DDL, SCHEMA, prompt_id
from fraud_lakehouse.llm.extract_disputes import extract_sql, feedback_view_sql, matches_view_sql


def test_schema_fields_match_the_ddl_and_allow_nulls():
    props = SCHEMA["json_schema"]["schema"]["properties"]
    assert props["claimed_amount"]["type"] == ["number", "null"]
    assert props["transaction_date"]["type"] == ["string", "null"]
    assert props["claim_type"]["enum"] == CLAIM_TYPES
    for field in SCHEMA["json_schema"]["schema"]["required"]:
        assert field in RESULT_DDL


def test_extraction_is_incremental_and_capped():
    sql = extract_sql("c.bronze", "c.gold", "m", 40, "r")
    assert "LEFT ANTI JOIN c.gold.dispute_extraction" in sql
    assert f"e.prompt_id = '{prompt_id()}'" in sql
    assert "LIMIT 40" in sql
    assert "failOnError => false" in sql


def test_extraction_never_sends_the_truth_or_the_transaction():
    sql = extract_sql("c.bronze", "c.gold", "m", 1, "r")
    context = sql[sql.index("to_json(named_struct(") : sql.index("AS context")]
    assert "received_at" in context and "message" in context
    for leaked in ("is_fraud", "dispute_truth", "amount", "transaction"):
        assert leaked not in context


def test_extraction_embeds_the_schema_as_valid_json():
    sql = extract_sql("c.bronze", "c.gold", "m", 1, "r")
    start = sql.index("responseFormat => '") + len("responseFormat => '")
    end = sql.index("', failOnError")
    assert json.loads(sql[start:end].replace("\\'", "'")) == SCHEMA


def test_matching_looks_only_at_the_same_customer_before_the_message():
    sql = matches_view_sql("c.gold", "c.silver")
    assert "t.name_orig = e.customer_id" in sql
    assert "t.event_ts <= e.received_at" in sql
    assert "'NO_MATCH'" in sql and "'EXACT'" in sql


def test_feedback_keeps_only_fraud_claims_and_flags_model_misses():
    sql = feedback_view_sql("c.gold")
    assert "UNAUTHORIZED_TRANSACTION" in sql and "ACCOUNT_TAKEOVER" in sql
    assert "NOT s.is_alert AS model_missed" in sql


def test_amount_comes_from_the_parser_and_is_checked_verbatim():
    sql = extract_sql("c.bronze", "c.gold", "m", 1, "r")
    assert "parse_amount(n.amount_text, lower(j.language))" in sql
    assert "instr(lower(message), lower(n.amount_text)) > 0" in sql
    assert "nullif(nullif(trim(j0.amount_text), ''), 'null')" in sql


def test_insert_lists_its_columns_in_table_order():
    from fraud_lakehouse.llm.extract_disputes import COLUMNS

    sql = extract_sql("c.bronze", "c.gold", "m", 1, "r")
    assert f"({', '.join(COLUMNS)})" in sql


def test_migration_adds_only_missing_columns():
    from fraud_lakehouse.llm.extract_disputes import migrate_sql

    assert migrate_sql("c.gold", {"amount_text", "amount_value"}) == []
    assert migrate_sql("c.gold", {"amount_text"}) == [
        "ALTER TABLE c.gold.dispute_extraction ADD COLUMNS (amount_value DOUBLE)"
    ]
