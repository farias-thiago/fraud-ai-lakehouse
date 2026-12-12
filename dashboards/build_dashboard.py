"""Generate fraud_overview.lvdash.json (Databricks AI/BI dashboard) from dashboards/queries.py.

python dashboards/build_dashboard.py      # then: databricks bundle deploy -t prod
"""

import json
from pathlib import Path

from queries import DATASETS

PCT = {"type": "number-percent", "decimalPlaces": {"type": "max", "places": 1}}
INT = {"type": "number-plain", "abbreviation": "compact", "decimalPlaces": {"type": "max", "places": 1}}


def dataset(name, display, sql):
    return {
        "name": name,
        "displayName": display,
        "queryLines": [line + "\n" for line in sql.strip().splitlines()],
    }


def query(ds, fields):
    return [
        {
            "name": "main_query",
            "query": {
                "datasetName": ds,
                "fields": [{"name": f, "expression": f"`{f}`"} for f in fields],
                "disaggregated": True,
            },
        }
    ]


def text(name, lines, x, y, w, h):
    return {
        "widget": {"name": name, "multilineTextboxSpec": {"lines": lines}},
        "position": {"x": x, "y": y, "width": w, "height": h},
    }


def counter(name, ds, field, title, fmt, x, y, w=1, h=2, description=None):
    frame = {"showTitle": True, "title": title}
    if description:
        frame |= {"showDescription": True, "description": description}
    return {
        "widget": {
            "name": name,
            "queries": query(ds, [field]),
            "spec": {
                "version": 2,
                "widgetType": "counter",
                "encodings": {"value": {"fieldName": field, "displayName": title, "format": fmt}},
                "frame": frame,
            },
        },
        "position": {"x": x, "y": y, "width": w, "height": h},
    }


def chart(name, ds, kind, x_enc, y_enc, title, fields, pos, description=None):
    frame = {"showTitle": True, "title": title}
    if description:
        frame |= {"showDescription": True, "description": description}
    return {
        "widget": {
            "name": name,
            "queries": query(ds, fields),
            "spec": {"version": 3, "widgetType": kind, "encodings": {"x": x_enc, "y": y_enc}, "frame": frame},
        },
        "position": dict(zip(("x", "y", "width", "height"), pos, strict=True)),
    }


def build() -> dict:
    day = {"fieldName": "day", "scale": {"type": "temporal"}, "displayName": "Day"}
    layout = [
        text(
            "title",
            [
                "## Fraud AI Lakehouse\n",
                "\n",
                "6.3M PaySim mobile-money transactions replayed hour by hour and scored inside a Lakeflow pipeline "
                "by the `@champion` LightGBM model. Precision, recall and fraud amount caught are measured on the "
                "**out-of-time test window** (Jan 26–31) only: precision = share of alerts that are fraud, "
                "recall = share of frauds flagged.\n",
            ],
            0,
            0,
            6,
            2,
        ),
        counter("kpi_tx", "kpi", "transactions", "Transactions", INT, 0, 2),
        counter("kpi_fraud", "kpi", "fraud_cases", "Fraud cases", INT, 1, 2),
        counter("kpi_alerts", "kpi", "alerts", "Model alerts", INT, 2, 2),
        counter("kpi_precision", "kpi", "test_precision", "Precision (test)", PCT, 3, 2),
        counter("kpi_recall", "kpi", "test_recall", "Recall (test)", PCT, 4, 2),
        counter("kpi_amount", "kpi", "test_fraud_amount_caught", "Fraud amount caught (test)", PCT, 5, 2),
        chart(
            "daily_fraud",
            "daily",
            "bar",
            day,
            {"fieldName": "fraud_cases", "scale": {"type": "quantitative"}, "displayName": "Fraud cases"},
            "Fraud cases per day",
            ["day", "fraud_cases"],
            (0, 4, 3, 5),
            description="about 250 frauds a day all month, while legit volume drops from ~400K to ~20K a day after Jan 17",
        ),
        chart(
            "daily_caught",
            "daily",
            "line",
            day,
            {
                "scale": {"type": "quantitative"},
                "fields": [
                    {"fieldName": "fraud_cases", "displayName": "Fraud cases"},
                    {"fieldName": "fraud_caught", "displayName": "Flagged by the model"},
                ],
            },
            "Fraud cases vs. fraud flagged by the model",
            ["day", "fraud_cases", "fraud_caught"],
            (3, 4, 3, 5),
            description="the gap is the fraud the model misses; train Jan 1–21, validation Jan 21–25, test Jan 26–31",
        ),
        chart(
            "reasons",
            "reasons",
            "bar",
            {"fieldName": "alerts", "scale": {"type": "quantitative"}, "displayName": "Alerts"},
            {
                "fieldName": "reason",
                "scale": {"type": "categorical", "sort": {"by": "x-reversed"}},
                "displayName": "Top reason (SHAP)",
            },
            "Why the model alerts: top SHAP reason",
            ["reason", "alerts"],
            (0, 9, 3, 5),
        ),
        chart(
            "dq",
            "dq",
            "bar",
            {
                "fieldName": "failed_share",
                "scale": {"type": "quantitative"},
                "displayName": "Rows failing",
                "format": PCT,
            },
            {
                "fieldName": "rule",
                "scale": {"type": "categorical", "sort": {"by": "x-reversed"}},
                "displayName": "Rule",
            },
            "Data quality: rows failing each rule",
            ["rule", "failed_share"],
            (3, 9, 3, 5),
            description="soft rules only warn: PaySim balances often do not add up",
        ),
    ]
    return {
        "datasets": [dataset(k, d, sql) for k, (d, sql) in DATASETS.items()],
        "pages": [
            {"name": "overview", "displayName": "Overview", "layout": layout, "pageType": "PAGE_TYPE_CANVAS"}
        ],
    }


if __name__ == "__main__":
    out = Path(__file__).with_name("fraud_overview.lvdash.json")
    out.write_text(json.dumps(build(), indent=2) + "\n")
    print(f"wrote {out}")
