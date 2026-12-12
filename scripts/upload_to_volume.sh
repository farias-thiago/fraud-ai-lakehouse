#!/usr/bin/env bash
# Upload data/staging/ to the landing volume, where the replay job picks files up hour by hour.
#   scripts/upload_to_volume.sh <catalog> <landing_schema>
# Uses the Databricks CLI auth of the current shell (DATABRICKS_CONFIG_PROFILE or env vars).
set -euo pipefail

CATALOG="${1:?catalog}"
SCHEMA="${2:?landing schema}"
VOLUME="dbfs:/Volumes/${CATALOG}/${SCHEMA}/raw"

for d in transactions customers; do
  databricks fs cp -r --overwrite "data/staging/${d}" "${VOLUME}/staging/${d}"
done
databricks fs cp --overwrite data/staging/manifest.json "${VOLUME}/staging/manifest.json"
databricks fs ls "${VOLUME}/staging"
