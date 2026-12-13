"""PII governance as code: classification tags and column masks in Unity Catalog (job task, idempotent).

Classification (UC column tag `pii`):
  direct           identifies a person: full name, email, phone                      -> masked
  free_text        customer-written text that may contain anything personal         -> masked
  pseudonymous_id  account ids (C123..., M456...): personal data, but not identifying -> tagged; join keys stay usable
  quasi_identifier country: identifying only in combination                          -> tagged

Masks show the real value only to members of `pii_readers`. The pipeline identity must be a member: Lakeflow reads
these columns (the SCD2 merge compares them) and masked values would create false changes. Free Edition only has
workspace-local groups, so the masks use is_member(); on a full account use is_account_group_member() with account
groups, which also allows GRANTs per group (UC rejects grants to workspace-local groups).

Runs at the end of the hourly job, so a table created or rebuilt by the pipeline never stays unmasked.
"""

import argparse
from dataclasses import dataclass

READERS_GROUP = "pii_readers"


@dataclass(frozen=True)
class MaskFn:
    name: str
    comment: str
    masked_expr: str  # SQL over the argument `v`


MASKS = {
    "email": MaskFn(
        "mask_email", "first letter and domain", "concat(left(v, 1), '***@', split_part(v, '@', 2))"
    ),
    "phone": MaskFn("mask_phone", "last four digits", "concat('***-***-', right(v, 4))"),
    "name": MaskFn(
        "mask_name",
        "initials",
        "concat_ws(' ', transform(split(v, ' '), p -> concat(left(p, 1), '.')))",
    ),
    "text": MaskFn("mask_text", "length only", "concat('[redacted: ', CAST(length(v) AS STRING), ' chars]')"),
}

# (schema key, table, column, pii class, mask key or None)
COLUMNS: list[tuple[str, str, str, str, str | None]] = [
    *[
        (schema, table, col, "direct", mask)
        for schema, table in (
            ("bronze", "customer_events_raw"),
            ("silver", "customer_events"),
            ("silver", "dim_customer"),
        )
        for col, mask in (("full_name", "name"), ("email", "email"), ("phone", "phone"))
    ],
    *[
        (schema, table, "country", "quasi_identifier", None)
        for schema, table in (
            ("bronze", "customer_events_raw"),
            ("silver", "customer_events"),
            ("silver", "dim_customer"),
        )
    ],
    ("bronze", "disputes_raw", "message", "free_text", "text"),
    ("gold", "dispute_extraction", "message", "free_text", "text"),
    ("gold", "dispute_extraction", "summary_en", "free_text", "text"),
    *[
        (schema, table, "customer_id", "pseudonymous_id", None)
        for schema, table in (
            ("bronze", "customer_events_raw"),
            ("silver", "customer_events"),
            ("silver", "dim_customer"),
            ("bronze", "disputes_raw"),
            ("gold", "dispute_extraction"),
            ("ops", "dispute_truth"),
        )
    ],
    *[
        (schema, table, col, "pseudonymous_id", None)
        for schema, table, cols in (
            ("bronze", "transactions_raw", ("nameOrig", "nameDest")),
            ("silver", "transactions", ("name_orig", "name_dest")),
            ("silver", "transactions_quarantine", ("name_orig", "name_dest")),
            ("gold", "transaction_features", ("name_orig", "name_dest")),
            ("gold", "scored_transactions", ("name_orig", "name_dest")),
            ("gold", "fraud_alerts", ("name_orig", "name_dest")),
        )
        for col in cols
    ],
]


def function_sql(catalog: str, ops: str) -> list[str]:
    return [
        f"""CREATE OR REPLACE FUNCTION {catalog}.{ops}.{fn.name}(v STRING) RETURNS STRING
COMMENT 'PII mask ({fn.comment}); the real value for members of {READERS_GROUP}'
RETURN CASE WHEN v IS NULL OR is_member('{READERS_GROUP}') THEN v ELSE {fn.masked_expr} END"""
        for fn in MASKS.values()
    ]


def column_sql(catalog: str, schemas: dict[str, str], ops: str) -> list[tuple[str, str]]:
    """(table, statement) pairs; tables that do not exist yet are skipped by the caller."""
    out = []
    for schema_key, table, col, pii_class, mask in COLUMNS:
        fq = f"{catalog}.{schemas[schema_key]}.{table}"
        out.append((fq, f"ALTER TABLE {fq} ALTER COLUMN `{col}` SET TAGS ('pii' = '{pii_class}')"))
        if mask:
            out.append(
                (fq, f"ALTER TABLE {fq} ALTER COLUMN `{col}` SET MASK {catalog}.{ops}.{MASKS[mask].name}")
            )
    for fq in sorted({fq for fq, _ in out}):
        out.append((fq, f"ALTER TABLE {fq} SET TAGS ('contains_pii' = 'true')"))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--catalog", required=True)
    for key in ("bronze", "silver", "gold", "ops"):
        parser.add_argument(f"--{key}-schema", required=True)
    args = parser.parse_args()

    from pyspark.sql import SparkSession

    spark = SparkSession.builder.getOrCreate()
    schemas = {k: getattr(args, f"{k}_schema") for k in ("bronze", "silver", "gold", "ops")}
    for stmt in function_sql(args.catalog, schemas["ops"]):
        spark.sql(stmt)
    applied = skipped = 0
    for table, stmt in column_sql(args.catalog, schemas, schemas["ops"]):
        if not spark.catalog.tableExists(table):
            skipped += 1
            continue
        spark.sql(stmt)
        applied += 1
    print(
        f"governance: {len(MASKS)} mask functions, {applied} column/table statements applied, {skipped} skipped"
    )


if __name__ == "__main__":
    main()
