#!/usr/bin/env bash
# Create or refresh the curated view and update the Genie space from genie/space.py.
#   scripts/deploy_genie.sh <warehouse_id> <genie_space_id>
# Create the space once with: databricks genie create-space <warehouse_id> "$(python3 genie/space.py)" --title "Fraud AI Lakehouse"
set -euo pipefail
WAREHOUSE="${1:?warehouse id}"
SPACE="${2:?genie space id}"

python3 - "$WAREHOUSE" > /tmp/genie_view_request.json <<'PY'
import json, pathlib, sys
print(json.dumps({"warehouse_id": sys.argv[1], "wait_timeout": "50s",
                  "statement": pathlib.Path("genie/fraud_analytics.sql").read_text()}))
PY
databricks api post /api/2.0/sql/statements --json @/tmp/genie_view_request.json | python3 -c "import json,sys; print('view:', json.load(sys.stdin)['status']['state'])"
databricks genie update-space "$SPACE" --serialized-space "$(python3 genie/space.py)" > /dev/null
echo "genie space $SPACE updated"
