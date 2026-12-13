"""SQL of every dataset in the fraud dashboard (kept apart so it can be tested on the warehouse)."""

G = "fraud_lakehouse.gold"
S = "fraud_lakehouse.silver"
ops = "fraud_lakehouse.ops"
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

LATEST = f"prompt_id = (SELECT max_by(prompt_id, triaged_at) FROM {G}.alert_triage)"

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
    "llm_kpi": (
        "LLM triage headline",
        f"""
SELECT
  count(*) AS triaged,
  count_if(error IS NOT NULL) / count(*) AS error_rate,
  count_if(size(ungrounded_evidence) > 0) / count(*) AS ungrounded_rate,
  count_if(recommended_action = 'RELEASE') / count(*) AS released_share,
  avg(CASE WHEN risk_level IN ('HIGH', 'CRITICAL') THEN is_fraud END) AS escalation_precision,
  max(split(prompt_id, '@')[0]) AS prompt_version
FROM {G}.alert_triage
WHERE {LATEST} AND {TEST}""",
    ),
    "llm_actions": (
        "Fraud share by recommended action",
        f"""
SELECT recommended_action, count(*) AS alerts, avg(is_fraud) AS fraud_share,
  CASE recommended_action WHEN 'BLOCK_AND_CONTACT_CUSTOMER' THEN 1 WHEN 'HOLD_FOR_REVIEW' THEN 2
    WHEN 'MONITOR' THEN 3 ELSE 4 END AS ord
FROM {G}.alert_triage
WHERE {LATEST} AND {TEST}
GROUP BY 1""",
    ),
    "llm_vs_score": (
        "Releasing alerts: LLM vs lowest score",
        f"""
WITH t AS (
  SELECT *, row_number() OVER (ORDER BY score, amount) AS rk,
    count_if(recommended_action = 'RELEASE') OVER () AS k
  FROM {G}.alert_triage WHERE {LATEST} AND {TEST})
SELECT 'Released by the LLM' AS policy,
  sum(CASE WHEN recommended_action = 'RELEASE' THEN is_fraud * amount END) / 1e6 AS missed_fraud_m,
  sum(CASE WHEN recommended_action = 'RELEASE' THEN is_fraud END) AS missed_frauds
FROM t
UNION ALL
SELECT 'Same number, lowest scores', sum(CASE WHEN rk <= k THEN is_fraud * amount END) / 1e6,
  sum(CASE WHEN rk <= k THEN is_fraud END)
FROM t""",
    ),
    "llm_runs": (
        "LLM triage runs",
        f"""
SELECT started_at, split(prompt_id, '@')[0] AS prompt_version, rows, ungrounded, errors,
  round(seconds) AS seconds, round(est_input_tokens / rows) AS input_tokens_per_alert,
  round(est_output_tokens / rows) AS output_tokens_per_alert
FROM {ops}.llm_calls
WHERE task = 'alert_triage'
ORDER BY started_at DESC""",
    ),
    "disp_kpi": (
        "Disputes headline",
        f"""
WITH e AS (SELECT * FROM {G}.dispute_extraction
           WHERE prompt_id = (SELECT max_by(prompt_id, extracted_at) FROM {G}.dispute_extraction))
SELECT
  (SELECT count(*) FROM e) AS messages,
  (SELECT count_if(is_dispute) FROM e) AS disputes,
  (SELECT count_if(match_status <> 'NO_MATCH') / count(*) FROM {G}.dispute_matches) AS matched_share,
  (SELECT count(*) FROM {G}.feedback_labels) AS fraud_reports,
  (SELECT count_if(model_missed) FROM {G}.feedback_labels) AS reports_model_missed,
  (SELECT count_if(NOT amount_grounded OR NOT date_grounded) / count(*) FROM e) AS ungrounded_rate""",
    ),
    "disp_claims": (
        "Disputes by claim type and language",
        f"""
SELECT claim_type, language, count(*) AS messages
FROM {G}.dispute_extraction
WHERE prompt_id = (SELECT max_by(prompt_id, extracted_at) FROM {G}.dispute_extraction)
GROUP BY 1, 2""",
    ),
    "disp_eval": (
        "Extraction accuracy by prompt version (synthetic ground truth)",
        f"""
SELECT split(e.prompt_id, '@')[0] AS prompt_version, f.field, 1 - avg(f.ok) AS error_rate
FROM {G}.dispute_extraction e
JOIN {ops}.dispute_truth t USING (dispute_id)
LATERAL VIEW inline(array(
  named_struct('field', 'Amount', 'ok', CASE WHEN (t.written_amount IS NULL AND coalesce(e.amount_value, e.claimed_amount) IS NULL)
    OR abs(coalesce(e.amount_value, e.claimed_amount) - t.written_amount) <= 0.005 * t.written_amount + 0.01
    THEN 1 ELSE 0 END),
  named_struct('field', 'Date', 'ok', CASE WHEN (NOT t.states_date AND e.transaction_date IS NULL)
    OR (t.states_date AND e.transaction_date = date_add(DATE'2025-01-01', CAST(floor((t.step - 1) / 24) AS INT)))
    THEN 1 ELSE 0 END),
  named_struct('field', 'Claim type', 'ok', CASE WHEN e.claim_type = t.claim_type THEN 1 ELSE 0 END)
)) f
WHERE e.prompt_id NOT LIKE 'dispute-v1%'
GROUP BY 1, 2""",
    ),
}
