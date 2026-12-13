from fraud_lakehouse.governance import COLUMNS, MASKS, READERS_GROUP, column_sql, function_sql

SCHEMAS = {"bronze": "bronze", "silver": "silver", "gold": "gold", "ops": "ops"}


def test_every_direct_or_free_text_column_is_masked():
    for _, table, col, pii_class, mask in COLUMNS:
        if pii_class in ("direct", "free_text"):
            assert mask is not None, f"{table}.{col} is {pii_class} but not masked"


def test_ids_stay_usable_as_join_keys():
    for _, _, col, pii_class, mask in COLUMNS:
        if pii_class == "pseudonymous_id":
            assert mask is None, col


def test_mask_functions_reveal_only_to_the_readers_group():
    for stmt in function_sql("c", "ops"):
        assert f"is_member('{READERS_GROUP}')" in stmt
        assert "v IS NULL" in stmt
    assert len(function_sql("c", "ops")) == len(MASKS)


def test_column_statements_tag_mask_and_mark_tables():
    stmts = [s for _, s in column_sql("c", SCHEMAS, "ops")]
    assert "ALTER TABLE c.silver.dim_customer ALTER COLUMN `email` SET MASK c.ops.mask_email" in stmts
    assert "ALTER TABLE c.gold.dispute_extraction ALTER COLUMN `message` SET MASK c.ops.mask_text" in stmts
    assert (
        "ALTER TABLE c.silver.transactions ALTER COLUMN `name_orig` SET TAGS ('pii' = 'pseudonymous_id')"
        in stmts
    )
    assert "ALTER TABLE c.silver.dim_customer SET TAGS ('contains_pii' = 'true')" in stmts


def test_llm_inputs_carry_no_identifiers():
    """The triage context sent to the LLM must never include a classified column."""
    from fraud_lakehouse.llm.triage_prompt import CONTEXT_COLUMNS

    classified = {col for _, _, col, _, _ in COLUMNS}
    assert not classified & set(CONTEXT_COLUMNS)
