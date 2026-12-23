"""Generate fraud_overview.lvdash.json (Databricks AI/BI dashboard) from dashboards/queries.py.

python dashboards/build_dashboard.py      # then: databricks bundle deploy -t prod

Design: light theme, one data color (blue) for the model, gray for what it is compared with, red only where
something is lost. Each KPI card shows the value, a comparison in gray under it (the full-balance rule, the
strongest simple alternative, or the model alone on the LLM page) and a daily trend over validation and test.
"""

import json
from pathlib import Path

from queries import DATASETS

PCT = {"type": "number-percent", "decimalPlaces": {"type": "max", "places": 1}}
INT = {"type": "number-plain", "abbreviation": "compact", "decimalPlaces": {"type": "max", "places": 1}}
COUNT = {"type": "number-plain", "abbreviation": "none", "decimalPlaces": {"type": "exact", "places": 0}}
USD = {
    "type": "number-currency",
    "currencyCode": "USD",
    "abbreviation": "compact",
    "decimalPlaces": {"type": "max", "places": 1},
}

BLUE, GRAY, RED, GREEN = "#416DC4", "#8A94A3", "#B33B49", "#087B59"
THEME = {
    "widgetHeaderAlignment": "LEFT",
    "canvasBackgroundColor": {"light": "#F5F6F8", "dark": "#101214"},
    "widgetBackgroundColor": {"light": "#FFFFFF", "dark": "#191C20"},
    "widgetBorderColor": {"light": "#DFE3E8", "dark": "#2B3037"},
    "fontColor": {"light": "#20252C", "dark": "#E8EAED"},
    "selectionColor": {"light": BLUE, "dark": "#648CEB"},
    "visualizationColors": [BLUE, GRAY, RED, GREEN],
}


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


def counter(name, ds, field, title, fmt, x, y, w=1, h=2, description=None, target=None):
    """A KPI value; `target` is (field, label): the comparison shown in gray under the value."""
    frame = {"showTitle": True, "title": title}
    if description:
        frame |= {"showDescription": True, "description": description}
    encodings = {"value": {"fieldName": field, "displayName": title, "format": fmt}}
    fields = [field]
    if target:
        encodings["target"] = {"fieldName": target[0], "displayName": target[1], "format": fmt}
        fields.append(target[0])
    return {
        "widget": {
            "name": name,
            "queries": query(ds, fields),
            "spec": {"version": 2, "widgetType": "counter", "encodings": encodings, "frame": frame},
        },
        "position": {"x": x, "y": y, "width": w, "height": h},
    }


def sparkline(name, ds, field, x, y, w=2, h=2):
    """Daily trend under a KPI card: no axes, no title, the card above names it."""
    hidden = {"hideLabels": True, "hideTitle": True}
    return {
        "widget": {
            "name": name,
            "queries": query(ds, ["day", field]),
            "spec": {
                "version": 3,
                "widgetType": "line",
                "encodings": {
                    "x": {"fieldName": "day", "scale": {"type": "temporal"}, "axis": hidden},
                    "y": {"fieldName": field, "scale": {"type": "quantitative"}, "axis": hidden},
                },
                "frame": {"showTitle": False},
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


def colored_bar(name, ds, x_enc, y_enc, color_enc, title, fields, pos, description=None, group=False):
    w = chart(name, ds, "bar", x_enc, y_enc, title, fields, pos, description)
    w["widget"]["spec"]["encodings"]["color"] = color_enc
    if group:
        w["widget"]["spec"]["mark"] = {"layout": "group"}
    return w


def header(name, title, body):
    return text(name, [f"## {title}\n", "\n", body + "\n"], 0, 0, 6, 2)


def overview_page() -> list:
    day = {"fieldName": "day", "scale": {"type": "temporal"}, "displayName": "Day"}
    rule = "gray: the full-balance rule"
    return [
        header(
            "title",
            "Fraud detection · out-of-time test window",
            "6.3M PaySim mobile-money transactions scored hour by hour inside a Lakeflow pipeline by the `@champion` "
            "LightGBM model. Every number below is on the **test window** (Jan 26–31), against the strongest simple "
            "rule: *the transaction moves the whole origin balance*. Expected cost = fraud value missed + $25 to "
            "review each alert. Trends run over validation and test (Jan 21–31).",
        ),
        counter(
            "kpi_cost",
            "cmp",
            "cost_model",
            "Expected cost",
            USD,
            0,
            2,
            2,
            3,
            description=f"missed fraud + $25 per alert · {rule}",
            target=("cost_rule", "Full-balance rule"),
        ),
        counter(
            "kpi_caught",
            "cmp",
            "caught_model",
            "Fraud value caught",
            PCT,
            2,
            2,
            2,
            3,
            description=f"share of fraud dollars flagged · {rule}",
            target=("caught_rule", "Full-balance rule"),
        ),
        counter(
            "kpi_alerts",
            "cmp",
            "alerts_model",
            "Alerts raised",
            COUNT,
            4,
            2,
            2,
            3,
            description=f"the price of catching more value · {rule}",
            target=("alerts_rule", "Full-balance rule"),
        ),
        sparkline("spark_cost", "cmp_daily", "cost", 0, 5),
        sparkline("spark_caught", "cmp_daily", "value_caught", 2, 5),
        sparkline("spark_alerts", "cmp_daily", "alerts", 4, 5),
        table(
            "scorecard",
            "scorecard",
            [
                ("metric", "Metric"),
                ("model_test", "Model · test"),
                ("rule_test", "Rule · test"),
                ("model_validation", "Model · validation"),
                ("rule_validation", "Rule · validation"),
            ],
            "Model vs full-balance rule, both windows",
            (0, 7, 6, 5),
        ),
        chart(
            "daily_caught",
            "daily",
            "line",
            day,
            {
                "scale": {"type": "quantitative"},
                "fields": [
                    {"fieldName": "fraud_caught", "displayName": "Flagged by the model"},
                    {"fieldName": "fraud_cases", "displayName": "Fraud cases"},
                ],
            },
            "Fraud cases vs fraud flagged by the model",
            ["day", "fraud_caught", "fraud_cases"],
            (0, 12, 3, 5),
            description="the gap is the fraud the model misses · train Jan 1–21, validation Jan 21–25, test Jan 26–31",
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
            (3, 12, 3, 5),
        ),
        chart(
            "daily_fraud",
            "daily",
            "bar",
            day,
            {"fieldName": "fraud_cases", "scale": {"type": "quantitative"}, "displayName": "Fraud cases"},
            "Fraud cases per day",
            ["day", "fraud_cases"],
            (0, 17, 3, 5),
            description="about 250 frauds a day all month, while legit volume drops from ~400K to ~20K a day after Jan 17",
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
            (3, 17, 3, 5),
            description="soft rules only warn: PaySim balances often do not add up",
        ),
    ]


def llm_page() -> list:
    return [
        header(
            "llm_title",
            "LLM triage of model alerts",
            "`ai_query` with a JSON-schema answer (risk level, pattern, action, explanation, evidence) for every alert "
            "of the test window. The LLM sees what the model saw plus its SHAP reasons, never the balances or the "
            "label. Gray numbers are the model alone, without the LLM.",
        ),
        counter(
            "llm_escalated",
            "llm_cmp",
            "escalated_fraud_share",
            "Fraud share in HIGH + CRITICAL",
            PCT,
            0,
            2,
            2,
            3,
            description="alerts the LLM escalates · gray: all model alerts",
            target=("alert_fraud_share", "All model alerts"),
        ),
        counter(
            "llm_released",
            "llm_cmp",
            "released_fraud_llm",
            "Fraud value in released alerts",
            USD,
            2,
            2,
            2,
            3,
            description="16% of alerts released · gray: same number by lowest score",
            target=("released_fraud_score", "Same number, lowest score"),
        ),
        counter(
            "llm_ungrounded",
            "llm_cmp",
            "ungrounded_rate",
            "Ungrounded answers",
            PCT,
            4,
            2,
            2,
            3,
            description="answers citing a field not in their context · gray: failed calls",
            target=("error_rate", "Failed calls"),
        ),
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
            (0, 5, 3, 5),
            description="calibration: how much of each action is really fraud",
        ),
        colored_bar(
            "llm_vs_score",
            "llm_vs_score",
            {
                "fieldName": "missed_fraud_m",
                "scale": {"type": "quantitative"},
                "displayName": "Fraud value let through (millions)",
            },
            {"fieldName": "policy", "scale": {"type": "categorical"}, "displayName": "Release policy"},
            {
                "fieldName": "policy",
                "scale": {
                    "type": "categorical",
                    "mappings": [
                        {"value": "Released by the LLM", "color": BLUE},
                        {"value": "Same number, lowest scores", "color": GRAY},
                    ],
                },
                "displayName": "Release policy",
            },
            "Fraud let through when releasing the same number of alerts",
            ["policy", "missed_fraud_m"],
            (3, 5, 3, 5),
            description="the alerts the LLM picks vs the same number with the lowest model score",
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
            (0, 10, 6, 5),
        ),
    ]


def disputes_page() -> list:
    return [
        header(
            "disp_title",
            "Customer disputes",
            "Free-text messages in English, Spanish, French and German. `ai_query` extracts the claim, the amount "
            "(copied verbatim, converted by a tested parser), the date and the language; SQL matches each dispute "
            "to a transaction. Fraud reports on transactions the model did **not** alert on go to an investigation "
            "queue: customer reports are noisy labels (friendly fraud), so they are not used for retraining as they are.",
        ),
        counter(
            "disp_disputes",
            "disp_kpi",
            "disputes",
            "Disputes extracted",
            COUNT,
            0,
            2,
            2,
            3,
            description="gray: messages received",
            target=("messages", "Messages"),
        ),
        counter(
            "disp_matched",
            "disp_kpi",
            "matched_share",
            "Matched to a transaction",
            PCT,
            2,
            2,
            2,
            3,
            description="by customer, date and amount",
        ),
        counter(
            "disp_missed",
            "disp_kpi",
            "reports_model_missed",
            "Reports the model missed",
            COUNT,
            4,
            2,
            2,
            3,
            description="sent to the investigation queue · gray: all fraud reports",
            target=("fraud_reports", "Fraud reports"),
        ),
        chart(
            "disp_claims",
            "disp_claims",
            "bar",
            {"fieldName": "messages", "scale": {"type": "quantitative"}, "displayName": "Messages"},
            {
                "fieldName": "claim_type",
                "scale": {"type": "categorical", "sort": {"by": "x-reversed"}},
                "displayName": "Claim type (extracted)",
            },
            "What customers write about",
            ["claim_type", "messages"],
            (0, 5, 3, 5),
            description="claim type extracted by the LLM, all four languages",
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
            {
                "fieldName": "prompt_version",
                "scale": {
                    "type": "categorical",
                    "mappings": [
                        {"value": "dispute-v3", "color": BLUE},
                        {"value": "dispute-v2", "color": GRAY},
                    ],
                },
                "displayName": "Prompt",
            },
            "Extraction error rate against the synthetic ground truth",
            ["field", "prompt_version", "error_rate"],
            (3, 5, 3, 5),
            description="v2: the LLM converts amounts itself (4.3% wrong); v3: it copies them and code converts (0.01%)",
            group=True,
        ),
    ]


def build() -> dict:
    pages = [
        ("overview", "Overview", overview_page()),
        ("llm", "LLM triage", llm_page()),
        ("disputes", "Disputes", disputes_page()),
    ]
    return {
        "datasets": [dataset(k, d, sql) for k, (d, sql) in DATASETS.items()],
        "pages": [
            {"name": n, "displayName": d, "layout": layout, "pageType": "PAGE_TYPE_CANVAS"}
            for n, d, layout in pages
        ],
        "uiSettings": {"theme": THEME},
    }


if __name__ == "__main__":
    out = Path(__file__).with_name("fraud_overview.lvdash.json")
    out.write_text(json.dumps(build(), indent=2) + "\n")
    print(f"wrote {out}")
