#!/usr/bin/env bash
# Upload data/staging/ to the landing volume, where the replay job picks files up hour by hour.
#   scripts/upload_to_volume.sh <catalog> <landing_schema>
# Uses the Databricks CLI auth of the current shell (DATABRICKS_CONFIG_PROFILE or env vars).
set -euo pipefail

CATALOG="${1:?catalog}"
SCHEMA="${2:?landing schema}"
VOLUME="dbfs:/Volumes/${CATALOG}/${SCHEMA}/raw"

for d in transactions customers disputes; do
  if [ -d "data/staging/${d}" ]; then
    databricks fs cp -r --overwrite "data/staging/${d}" "${VOLUME}/staging/${d}"
  fi
done
databricks fs cp --overwrite data/staging/manifest.json "${VOLUME}/staging/manifest.json"
# ground truth of the synthetic disputes: evaluation only, outside the folders the pipeline reads
if [ -f data/staging/truth/disputes_truth.csv ]; then
  databricks fs cp --overwrite data/staging/truth/disputes_truth.csv "${VOLUME}/truth/disputes_truth.csv"
fi
databricks fs ls "${VOLUME}/staging"
