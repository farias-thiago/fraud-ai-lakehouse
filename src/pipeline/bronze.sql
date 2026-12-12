-- Bronze: raw hourly files from the landing volume, ingested incrementally with Auto Loader.
-- Columns are kept as they arrive; schema hints fix the types; anything unexpected goes to _rescued_data.

CREATE OR REFRESH STREAMING TABLE ${catalog}.${bronze_schema}.transactions_raw
COMMENT 'PaySim transactions as they land, one file per simulated hour, plus file and ingest metadata'
TBLPROPERTIES ('quality' = 'bronze')
AS SELECT
  *,
  _metadata.file_name AS _source_file,
  _metadata.file_modification_time AS _file_modified_at,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '/Volumes/${catalog}/${landing_schema}/raw/incoming/transactions',
  format => 'csv',
  header => true,
  schemaHints => 'step INT, type STRING, amount DOUBLE, nameOrig STRING, oldbalanceOrg DOUBLE,
                  newbalanceOrig DOUBLE, nameDest STRING, oldbalanceDest DOUBLE, newbalanceDest DOUBLE,
                  isFraud INT, isFlaggedFraud INT',
  rescuedDataColumn => '_rescued_data'
);

CREATE OR REFRESH STREAMING TABLE ${catalog}.${bronze_schema}.customer_events_raw
COMMENT 'Synthetic customer CDC events (UPSERT / DELETE), one file per simulated hour'
TBLPROPERTIES ('quality' = 'bronze', 'contains_pii' = 'true')
AS SELECT
  *,
  _metadata.file_name AS _source_file,
  current_timestamp() AS _ingested_at
FROM STREAM read_files(
  '/Volumes/${catalog}/${landing_schema}/raw/incoming/customers',
  format => 'csv',
  header => true,
  schemaHints => 'customer_id STRING, full_name STRING, email STRING, phone STRING, country STRING,
                  kyc_risk_tier STRING, operation STRING, event_step INT, sequence_num BIGINT,
                  event_ts TIMESTAMP',
  rescuedDataColumn => '_rescued_data'
);
