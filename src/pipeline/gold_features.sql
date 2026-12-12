-- Point-in-time features for every transaction.
--
-- In PaySim almost every origin account sends a single transaction, but destination accounts receive many
-- (mule accounts collect transfers, then cash out). So most history features describe the destination.
-- Every window ends at "1 PRECEDING" step: a feature only uses hours strictly before the transaction's hour,
-- which keeps training and scoring free of future information.

CREATE OR REFRESH MATERIALIZED VIEW ${catalog}.${gold_schema}.transaction_features
COMMENT 'Point-in-time features per transaction (destination history, balance behaviour, customer as of event time)'
TBLPROPERTIES ('quality' = 'gold')
CLUSTER BY (step)
AS
WITH tx AS (
  SELECT
    transaction_id, step, event_ts, type, amount, name_orig, name_dest, is_fraud, is_flagged_fraud,
    old_balance_orig, new_balance_orig, old_balance_dest, new_balance_dest,

    -- destination history (strictly earlier hours)
    count(*) OVER dest_24h AS dest_in_count_24h,
    coalesce(sum(amount) OVER dest_24h, 0) AS dest_in_amount_24h,
    count(*) OVER dest_prior AS dest_in_count_prior,
    avg(amount) OVER dest_prior AS dest_avg_in_amount_prior,
    -- origin history (rarely > 0 in PaySim, kept for completeness)
    count(*) OVER orig_prior AS orig_tx_count_prior
  FROM ${catalog}.${silver_schema}.transactions
  WINDOW
    dest_24h   AS (PARTITION BY name_dest ORDER BY step RANGE BETWEEN 24 PRECEDING AND 1 PRECEDING),
    dest_prior AS (PARTITION BY name_dest ORDER BY step RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),
    orig_prior AS (PARTITION BY name_orig ORDER BY step RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
)
SELECT
  tx.transaction_id,
  tx.step,
  tx.event_ts,
  tx.type,
  tx.amount,
  tx.name_orig,
  tx.name_dest,
  tx.is_fraud,
  tx.is_flagged_fraud,
  hour(tx.event_ts) AS hour_of_day,
  CAST(tx.amount AS DOUBLE) AS amount_d,
  CAST(tx.old_balance_orig AS DOUBLE) AS old_balance_orig,
  CAST(tx.old_balance_dest AS DOUBLE) AS old_balance_dest,
  CAST(tx.amount / nullif(tx.old_balance_orig, 0) AS DOUBLE) AS amount_to_orig_balance,
  CAST(tx.old_balance_orig > 0 AND tx.new_balance_orig = 0 AND tx.amount >= tx.old_balance_orig AS INT)
    AS orig_drained,
  CAST(tx.old_balance_orig - tx.amount - tx.new_balance_orig AS DOUBLE) AS orig_balance_error,
  CAST(tx.old_balance_dest + tx.amount - tx.new_balance_dest AS DOUBLE) AS dest_balance_error,
  CAST(tx.name_dest LIKE 'M%' AS INT) AS dest_is_merchant,
  tx.dest_in_count_24h,
  CAST(tx.dest_in_amount_24h AS DOUBLE) AS dest_in_amount_24h,
  tx.dest_in_count_prior,
  CAST(tx.dest_in_count_prior = 0 AS INT) AS dest_is_new,
  CAST(tx.amount / nullif(tx.dest_avg_in_amount_prior, 0) AS DOUBLE) AS amount_vs_dest_avg,
  tx.orig_tx_count_prior,
  -- customer attributes valid at the time of the transaction (SCD2 range join)
  c.kyc_risk_tier,
  c.country
FROM tx
LEFT JOIN ${catalog}.${silver_schema}.dim_customer c
  ON c.customer_id = tx.name_orig
 AND tx.event_ts >= c.__START_AT
 AND (c.__END_AT IS NULL OR tx.event_ts < c.__END_AT);
