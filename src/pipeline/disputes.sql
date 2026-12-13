-- Customer disputes: free-text messages (JSON lines, one file per hour), ingested with Auto Loader.
-- The LLM extraction runs as a job task on top of this table (src/fraud_lakehouse/llm/disputes.py).

CREATE OR REFRESH STREAMING TABLE ${catalog}.${bronze_schema}.disputes_raw
(
  CONSTRAINT has_ids EXPECT (dispute_id IS NOT NULL AND customer_id IS NOT NULL) ON VIOLATION DROP ROW,
  CONSTRAINT has_message EXPECT (length(message) > 0) ON VIOLATION DROP ROW
)
COMMENT 'Customer dispute messages as received (free text, several languages); synthetic, contains customer ids'
TBLPROPERTIES ('quality' = 'bronze', 'contains_pii' = 'true')
AS SELECT
  dispute_id,
  customer_id,
  channel,
  CAST(received_at AS TIMESTAMP) AS received_at,
  message,
  _metadata.file_name AS _source_file,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '/Volumes/${catalog}/${landing_schema}/raw/incoming/disputes',
  format => 'json',
  schemaHints => 'dispute_id STRING, customer_id STRING, channel STRING, received_at STRING, message STRING'
);

-- Ground truth of the synthetic disputes. EVALUATION ONLY: never joined into anything the LLM sees.
CREATE OR REFRESH MATERIALIZED VIEW ${catalog}.${ops_schema}.dispute_truth
COMMENT 'Ground truth of the synthetic disputes, used only to evaluate the LLM extraction'
AS SELECT
  dispute_id, customer_id, CAST(step AS INT) AS step, type, CAST(amount AS DECIMAL(18,2)) AS amount,
  CAST(is_fraud AS INT) AS is_fraud, claim_type, CAST(stated_amount AS DOUBLE) AS stated_amount,
  CAST(written_amount AS DOUBLE) AS written_amount, CAST(states_date AS BOOLEAN) AS states_date, language,
  CAST(received_step AS INT) AS received_step
FROM read_files('/Volumes/${catalog}/${landing_schema}/raw/truth/disputes_truth.csv', format => 'csv', header => true);
