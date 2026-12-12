"""SQL of every dataset in the fraud dashboard (kept apart so it can be tested on the warehouse)."""

G = "fraud_lakehouse.gold"
S = "fraud_lakehouse.silver"
TEST = "step > 600"  # out-of-time test window: model metrics are only shown here
SCORED = "type IN ('TRANSFER', 'CASH_OUT')"

READABLE_REASON = """CASE get_json_object(top_reasons, '$[0].feature')
      WHEN 'hour_of_day' THEN 'Hour of day'
      WHEN 'amount_vs_dest_avg' THEN 'Amount vs destination average'
      WHEN 'log_amount' THEN 'Amount'
      WHEN 'is_transfer' THEN 'Transaction type'
      WHEN 'dest_in_count_prior' THEN 'Destination history'
      WHEN 'dest_is_new' THEN 'New destination'
      WHEN 'dest_in_amount_24h' THEN 'Destination amount in, 24h'
      WHEN 'dest_in_count_24h' THEN 'Destination transfers in, 24h'
      ELSE get_json_object(top_reasons, '$[0].feature') END"""

DATASETS = {
    "kpi": (
        "Headline numbers",
        f"""
SELECT
  count(*) AS transactions,
  sum(is_fraud) AS fraud_cases,
  count_if(is_alert) AS alerts,
  count_if(is_alert AND {TEST} AND is_fraud = 1) / count_if(is_alert AND {TEST}) AS test_precision,
  count_if(is_alert AND {TEST} AND is_fraud = 1) / count_if(is_fraud = 1 AND {TEST}) AS test_recall,
  sum(CASE WHEN is_alert AND is_fraud = 1 AND {TEST} THEN amount END)
    / sum(CASE WHEN is_fraud = 1 AND {TEST} THEN amount END) AS test_fraud_amount_caught
FROM {G}.scored_transactions""",
    ),
    "daily": (
        "Daily volume, fraud and alerts",
        f"""
SELECT
  date(event_ts) AS day,
  count(*) AS transactions,
  sum(is_fraud) AS fraud_cases,
  count_if(is_alert) AS alerts,
  count_if(is_alert AND is_fraud = 1) AS fraud_caught,
  count_if(is_alert AND is_fraud = 1) / nullif(count_if(is_alert), 0) AS precision,
  count_if(is_alert AND is_fraud = 1) / nullif(sum(is_fraud), 0) AS recall
FROM {G}.scored_transactions
GROUP BY 1""",
    ),
    "reasons": (
        "Top reason of each alert",
        f"""
SELECT
  {READABLE_REASON} AS reason,
  count(*) AS alerts,
  avg(is_fraud) AS share_fraud
FROM {G}.fraud_alerts
GROUP BY 1""",
    ),
    "by_type": (
        "Fraud and alerts by type",
        f"""
SELECT type, count(*) AS transactions, sum(is_fraud) AS fraud_cases, count_if(is_alert) AS alerts
FROM {G}.scored_transactions
GROUP BY 1""",
    ),
    "dq": (
        "Data quality rules",
        f"""
WITH t AS (SELECT count(*) AS n FROM {S}.transactions),
q AS (SELECT count(*) AS n FROM {S}.transactions_quarantine)
SELECT 'positive_amount (hard: quarantined)' AS rule, q.n AS failed_rows, q.n / (t.n + q.n) AS failed_share
FROM t, q
UNION ALL
SELECT 'orig_balance_consistent (soft)', count_if(NOT (type = 'CASH_IN' OR old_balance_orig = 0
    OR abs(old_balance_orig - amount - new_balance_orig) < 0.01)), count_if(NOT (type = 'CASH_IN'
    OR old_balance_orig = 0 OR abs(old_balance_orig - amount - new_balance_orig) < 0.01)) / count(*)
FROM {S}.transactions
UNION ALL
SELECT 'dest_balance_consistent (soft)', count_if(NOT (name_dest LIKE 'M%' OR old_balance_dest = 0
    AND new_balance_dest = 0 OR abs(old_balance_dest + amount - new_balance_dest) < 0.01)),
  count_if(NOT (name_dest LIKE 'M%' OR old_balance_dest = 0 AND new_balance_dest = 0
    OR abs(old_balance_dest + amount - new_balance_dest) < 0.01)) / count(*)
FROM {S}.transactions""",
    ),
}
