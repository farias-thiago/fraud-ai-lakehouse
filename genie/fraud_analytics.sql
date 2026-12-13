-- Curated view for the Genie space: one row per transaction, readable column names and comments, no personal data.
-- Genie answers from metadata, so every column says what it means and how to use it.

CREATE OR REPLACE VIEW fraud_lakehouse.gold.fraud_analytics (
  transaction_id COMMENT 'Deterministic id of the transaction',
  event_ts COMMENT 'When the transaction happened (UTC); the simulation covers January 2025',
  event_date COMMENT 'Calendar day of the transaction',
  hour_of_day COMMENT 'Hour of the day, 0-23',
  transaction_type COMMENT 'TRANSFER, CASH_OUT, PAYMENT, DEBIT or CASH_IN; only TRANSFER and CASH_OUT are scored',
  amount COMMENT 'Transaction amount',
  is_fraud COMMENT '1 if the transaction was fraud (ground truth label), else 0',
  fraud_score COMMENT 'Model score from 0 to 1 (champion LightGBM model)',
  is_alert COMMENT 'True when the score is at or above the decision threshold',
  model_version COMMENT 'Version of fraud_lakehouse.ml.fraud_model that scored the row',
  window_name COMMENT 'train (Jan 1-21), validation (Jan 21-25) or test (Jan 26-31); report model quality on test only',
  triage_risk_level COMMENT 'LLM triage risk level for alerts (LOW, MEDIUM, HIGH, CRITICAL); null if not triaged',
  triage_action COMMENT 'LLM recommended action: BLOCK_AND_CONTACT_CUSTOMER, HOLD_FOR_REVIEW, MONITOR or RELEASE',
  triage_pattern COMMENT 'LLM fraud pattern label',
  triage_explanation COMMENT 'Short LLM explanation of the alert, grounded in the model evidence'
)
COMMENT 'One row per transaction with the model score, the alert decision and the latest LLM triage. Curated for Genie: no personal data.'
AS
WITH t AS (
  SELECT * FROM fraud_lakehouse.gold.alert_triage
  WHERE prompt_id = (SELECT max_by(prompt_id, triaged_at) FROM fraud_lakehouse.gold.alert_triage)
)
SELECT s.transaction_id, s.event_ts, to_date(s.event_ts), s.hour_of_day, s.type, s.amount, s.is_fraud, s.score, s.is_alert,
  s.model_version,
  CASE WHEN s.step <= 500 THEN 'train' WHEN s.step <= 600 THEN 'validation' ELSE 'test' END,
  t.risk_level, t.recommended_action, t.fraud_pattern, t.explanation
FROM fraud_lakehouse.gold.scored_transactions s
LEFT JOIN t USING (transaction_id)
