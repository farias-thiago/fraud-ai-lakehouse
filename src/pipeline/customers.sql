-- Customer dimension as SCD Type 2, built from the CDC feed with AUTO CDC.
-- Each UPSERT that changes an attribute closes the current version and opens a new one;
-- a DELETE (account closed) closes the current version. Ordering comes from event_ts (the generator puts every
-- event of a customer in a different hour), so late or out-of-order files are applied correctly and
-- __START_AT / __END_AT are real timestamps.

CREATE OR REFRESH STREAMING TABLE ${catalog}.${silver_schema}.customer_events
(
  CONSTRAINT has_customer_id EXPECT (customer_id IS NOT NULL) ON VIOLATION DROP ROW,
  CONSTRAINT valid_operation EXPECT (operation IN ('UPSERT', 'DELETE')) ON VIOLATION DROP ROW,
  CONSTRAINT upsert_has_attributes EXPECT (operation = 'DELETE' OR email IS NOT NULL)
)
COMMENT 'Validated customer CDC events'
TBLPROPERTIES ('quality' = 'silver', 'contains_pii' = 'true')
AS SELECT * EXCEPT (_rescued_data)
FROM STREAM ${catalog}.${bronze_schema}.customer_events_raw;

CREATE OR REFRESH STREAMING TABLE ${catalog}.${silver_schema}.dim_customer
COMMENT 'Customer dimension, SCD Type 2 (__START_AT / __END_AT); synthetic PII'
TBLPROPERTIES ('quality' = 'silver', 'contains_pii' = 'true');

CREATE FLOW dim_customer_cdc AS AUTO CDC INTO ${catalog}.${silver_schema}.dim_customer
FROM STREAM ${catalog}.${silver_schema}.customer_events
KEYS (customer_id)
APPLY AS DELETE WHEN operation = 'DELETE'
SEQUENCE BY event_ts
COLUMNS * EXCEPT (operation, event_step, sequence_num, _source_file, _ingested_at)
STORED AS SCD TYPE 2;
