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


def table(name, ds, columns, title, pos):
    return {
        "widget": {
            "name": name,
            "queries": query(ds, [c for c, _ in columns]),
            "spec": {
                "version": 2,
                "widgetType": "table",
                "encodings": {"columns": [{"fieldName": c, "displayName": d} for c, d in columns]},
                "frame": {"showTitle": True, "title": title},
            },
        },
        "position": dict(zip(("x", "y", "width", "height"), pos, strict=True)),
    }


def llm_page() -> list:
    return [
        text(
            "llm_title",
            [
                "## LLM triage of model alerts\n",
                "\n",
                "`ai_query` with a JSON-schema answer (risk level, pattern, action, explanation, evidence) for every alert "
                "of the out-of-time test window. The LLM sees what the model saw plus its SHAP reasons, never the "
                "balances or the label. `Ungrounded` = an answer citing a field that is not in its context.\n",
            ],
            0,
            0,
            6,
            2,
        ),
        counter("llm_triaged", "llm_kpi", "triaged", "Alerts triaged", INT, 0, 2),
        counter("llm_precision", "llm_kpi", "escalation_precision", "Fraud share in HIGH+", PCT, 1, 2),
        counter("llm_released", "llm_kpi", "released_share", "Alerts released", PCT, 2, 2),
        counter("llm_ungrounded", "llm_kpi", "ungrounded_rate", "Ungrounded answers", PCT, 3, 2),
        counter("llm_errors", "llm_kpi", "error_rate", "Failed calls", PCT, 4, 2),
        counter("llm_prompt", "llm_kpi", "prompt_version", "Prompt version", {"type": "string"}, 5, 2),
        chart(
            "llm_actions",
            "llm_actions",
            "bar",
            {
                "fieldName": "fraud_share",
                "scale": {"type": "quantitative"},
                "displayName": "Share that is fraud",
                "format": PCT,
            },
            {
                "fieldName": "recommended_action",
                "scale": {"type": "categorical", "sort": {"by": "x-reversed"}},
                "displayName": "Recommended action",
            },
            "Share of fraud by recommended action",
            ["recommended_action", "fraud_share"],
            (0, 4, 3, 5),
            description="calibration: how much of each action is really fraud",
        ),
        chart(
            "llm_vs_score",
            "llm_vs_score",
            "bar",
            {
                "fieldName": "missed_fraud_m",
                "scale": {"type": "quantitative"},
                "displayName": "Fraud value let through (millions)",
            },
            {
                "fieldName": "policy",
                "scale": {"type": "categorical"},
                "displayName": "Release policy",
            },
            "Releasing the same number of alerts: LLM vs lowest model score",
            ["policy", "missed_fraud_m"],
            (3, 4, 3, 5),
            description="releasing the alerts the LLM picks vs. the same number with the lowest model score",
        ),
        table(
            "llm_runs",
            "llm_runs",
            [
                ("started_at", "Run"),
                ("prompt_version", "Prompt"),
                ("rows", "Alerts"),
                ("ungrounded", "Ungrounded"),
                ("errors", "Errors"),
                ("seconds", "Seconds"),
                ("input_tokens_per_alert", "Input tokens / alert"),
                ("output_tokens_per_alert", "Output tokens / alert"),
            ],
            "LLM triage runs (ops.llm_calls), newest first",
            (0, 9, 6, 4),
        ),
    ]


def colored_bar(name, ds, x_enc, y_enc, color_enc, title, fields, pos, description=None, group=False):
    w = chart(name, ds, "bar", x_enc, y_enc, title, fields, pos, description)
    w["widget"]["spec"]["encodings"]["color"] = color_enc
    if group:
        w["widget"]["spec"]["mark"] = {"layout": "group"}
    return w


def disputes_page() -> list:
    return [
        text(
            "disp_title",
            [
                "## Customer disputes\n",
                "\n",
                "Free-text messages in English, Spanish, French and German. `ai_query` extracts the claim, the amount "
                "(copied verbatim, converted by a tested parser), the date, the language and a summary; SQL matches each "
                "dispute to a transaction. Fraud reports on transactions the model did **not** alert on go to an "
                "investigation queue: customer reports are noisy labels (friendly fraud), so they are not used for "
                "retraining as they are.\n",
            ],
            0,
            0,
            6,
            2,
        ),
        counter("disp_messages", "disp_kpi", "messages", "Messages", INT, 0, 2),
        counter("disp_disputes", "disp_kpi", "disputes", "Disputes", INT, 1, 2),
        counter("disp_matched", "disp_kpi", "matched_share", "Matched to a transaction", PCT, 2, 2),
        counter("disp_reports", "disp_kpi", "fraud_reports", "Fraud reports", INT, 3, 2),
        counter("disp_missed", "disp_kpi", "reports_model_missed", "Reports the model missed", INT, 4, 2),
        counter("disp_ungrounded", "disp_kpi", "ungrounded_rate", "Ungrounded answers", PCT, 5, 2),
        colored_bar(
            "disp_claims",
            "disp_claims",
            {"fieldName": "messages", "scale": {"type": "quantitative"}, "displayName": "Messages"},
            {
                "fieldName": "claim_type",
                "scale": {"type": "categorical", "sort": {"by": "x-reversed"}},
                "displayName": "Claim type (extracted)",
            },
            {"fieldName": "language", "scale": {"type": "categorical"}, "displayName": "Language"},
            "What customers write about, by language",
            ["claim_type", "language", "messages"],
            (0, 4, 3, 5),
        ),
        colored_bar(
            "disp_eval",
            "disp_eval",
            {"fieldName": "field", "scale": {"type": "categorical"}, "displayName": "Field"},
            {
                "fieldName": "error_rate",
                "scale": {"type": "quantitative"},
                "displayName": "Error rate",
                "format": PCT,
            },
            {"fieldName": "prompt_version", "scale": {"type": "categorical"}, "displayName": "Prompt"},
            "Extraction error rate against the synthetic ground truth",
            ["field", "prompt_version", "error_rate"],
            (3, 4, 3, 5),
            description="v2: the LLM converts amounts itself (4.3% wrong); v3: it copies them and code converts (0.01%)",
            group=True,
        ),
    ]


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
            {"name": "overview", "displayName": "Overview", "layout": layout, "pageType": "PAGE_TYPE_CANVAS"},
            {
                "name": "llm",
                "displayName": "LLM triage",
                "layout": llm_page(),
                "pageType": "PAGE_TYPE_CANVAS",
            },
            {
                "name": "disputes",
                "displayName": "Disputes",
                "layout": disputes_page(),
                "pageType": "PAGE_TYPE_CANVAS",
            },
        ],
    }


if __name__ == "__main__":
    out = Path(__file__).with_name("fraud_overview.lvdash.json")
    out.write_text(json.dumps(build(), indent=2) + "\n")
    print(f"wrote {out}")
