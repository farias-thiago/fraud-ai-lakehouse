"""Render the "Risk Intelligence" report: an interactive, self-contained HTML snapshot of the fraud lakehouse.

The page carries small datasets pulled from the warehouse (a transaction cube, one row per triaged alert, one row
per customer message, the extraction errors) and recomputes every KPI and chart in the browser as filters change:
filter bars, Power BI-style cross-filtering on click and tooltips (engine.js, spec.js, Apache ECharts embedded).

Before writing the page, the default view is computed in Node with the same JavaScript and compared with the SQL
numbers of the AI/BI dashboard (dashboards/queries.py); any difference stops the build.

    python dashboards/report/build_report.py --warehouse-id <id> [--profile <cli profile>]

Colors: teal is the model (or the current prompt), gray what it is compared with, amber a warning. Both themes
were checked with a palette validator (lightness, CVD separation, contrast); the gray is neutral on purpose.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from queries import DATASETS, READABLE_REASON, RULE, TEST, G  # noqa: E402

OUT = HERE / "risk-intelligence.html"
ECHARTS = HERE / "vendor" / "echarts-6.1.0.min.js"
ENGINE, SPEC = HERE / "engine.js", HERE / "spec.js"
OPS = "fraud_lakehouse.ops"
assert TEST == "step > 600", "the window definitions below assume the test window starts after step 600"

WINDOW = "CASE WHEN step > 600 THEN 'test' WHEN step > 500 THEN 'validation' ELSE 'train' END"
BAND = """CASE WHEN amount < 1e3 THEN 1 WHEN amount < 1e4 THEN 2 WHEN amount < 1e5 THEN 3
  WHEN amount < 1e6 THEN 4 WHEN amount < 1e7 THEN 5 ELSE 6 END"""
LATEST_DISPUTE = f"prompt_id = (SELECT max_by(prompt_id, extracted_at) FROM {G}.dispute_extraction)"

# datasets embedded in the page
CUBES = {
    "tx": f"""
SELECT CAST(date(event_ts) AS STRING) AS day, {WINDOW} AS win, type, {BAND} AS band,
  CASE WHEN is_alert THEN {READABLE_REASON} ELSE 'n/a' END AS reason,
  CAST(is_alert AS INT) AS alert, is_fraud AS fraud, CAST({RULE} AS INT) AS rule,
  count(*) AS n, CAST(sum(amount) AS DOUBLE) AS amount
FROM {G}.scored_transactions GROUP BY ALL""",
    "triage": f"""
SELECT split(t.prompt_id, '@')[0] AS prompt, t.risk_level AS risk, t.recommended_action AS action,
  t.score, t.is_fraud AS fraud, CAST(t.amount AS DOUBLE) AS amount,
  CAST(size(t.ungrounded_evidence) > 0 AS INT) AS ungrounded, CAST(t.error IS NOT NULL AS INT) AS failed,
  CAST(date(s.event_ts) AS STRING) AS day, s.type
FROM {G}.alert_triage t JOIN {G}.scored_transactions s USING (transaction_id)
WHERE t.{TEST}""",
    "msg": f"""
SELECT e.language, coalesce(e.claim_type, 'NONE') AS claim, CAST(e.is_dispute AS INT) AS is_dispute,
  CAST(date(e.received_at) AS STRING) AS day,
  coalesce(m.match_status, CASE WHEN e.is_dispute THEN 'NO_MATCH' ELSE 'N/A' END) AS match,
  CAST(f.dispute_id IS NOT NULL AS INT) AS report, CAST(coalesce(f.model_missed, false) AS INT) AS missed,
  CAST(NOT e.amount_grounded OR NOT e.date_grounded AS INT) AS ungrounded
FROM (SELECT * FROM {G}.dispute_extraction WHERE {LATEST_DISPUTE}) e
LEFT JOIN {G}.dispute_matches m USING (dispute_id)
LEFT JOIN {G}.feedback_labels f USING (dispute_id)""",
    "evalc": f"""
SELECT split(e.prompt_id, '@')[0] AS prompt, f.field, e.language, count(*) AS n, CAST(sum(1 - f.ok) AS INT) AS errors
FROM {G}.dispute_extraction e
JOIN {OPS}.dispute_truth t USING (dispute_id)
LATERAL VIEW inline(array(
  named_struct('field', 'Amount', 'ok', CASE WHEN (t.written_amount IS NULL AND coalesce(e.amount_value, e.claimed_amount) IS NULL)
    OR abs(coalesce(e.amount_value, e.claimed_amount) - t.written_amount) <= 0.005 * t.written_amount + 0.01
    THEN 1 ELSE 0 END),
  named_struct('field', 'Date', 'ok', CASE WHEN (NOT t.states_date AND e.transaction_date IS NULL)
    OR (t.states_date AND e.transaction_date = date_add(DATE'2025-01-01', CAST(floor((t.step - 1) / 24) AS INT)))
    THEN 1 ELSE 0 END),
  named_struct('field', 'Claim type', 'ok', CASE WHEN e.claim_type = t.claim_type THEN 1 ELSE 0 END)
)) f
WHERE e.prompt_id NOT LIKE 'dispute-v1%'
GROUP BY ALL""",
}
STATIC = {
    "windows": f"""
SELECT {WINDOW} AS win, CAST(min(date(event_ts)) AS STRING) AS first_day, CAST(max(date(event_ts)) AS STRING) AS last_day
FROM {G}.scored_transactions GROUP BY 1""",
    "latest_prompt": f"SELECT split(max_by(prompt_id, triaged_at), '@')[0] AS p FROM {G}.alert_triage",
    "matches": f"SELECT count(*) AS disputes, count_if(match_status <> 'NO_MATCH') AS matched FROM {G}.dispute_matches",
    "volume": f"SELECT count(*) AS transactions FROM {G}.scored_transactions",
}
# SQL numbers the default view must reproduce, plus the unfiltered blocks
REFERENCE = ["cmp", "llm_cmp", "disp_kpi", "dq", "llm_runs"]


# ── warehouse ────────────────────────────────────────────────────────────────────────────────────────────────────


def run_sql(sql: str, warehouse: str, profile: str | None) -> list[dict]:
    body = {"warehouse_id": warehouse, "statement": sql, "wait_timeout": "50s"}
    cmd = ["databricks", "api", "post", "/api/2.0/sql/statements", "--json", json.dumps(body)]
    if profile:
        cmd += ["--profile", profile]
    r = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
    if r["status"]["state"] != "SUCCEEDED":
        raise RuntimeError(f"{r['status']}\n{sql}")
    if r["manifest"].get("truncated") or r["manifest"].get("total_chunk_count", 1) > 1:
        raise RuntimeError("result larger than one chunk; the report expects small datasets")
    cols = r["manifest"]["schema"]["columns"]
    return [
        {c["name"]: cast(v, c["type_name"]) for c, v in zip(cols, row, strict=True)}
        for row in r["result"].get("data_array", [])
    ]


def cast(value: str | None, kind: str):
    if value is None:
        return None
    if kind in {"INT", "LONG", "SHORT", "BYTE"}:
        return int(value)
    if kind in {"DOUBLE", "FLOAT", "DECIMAL"}:
        return float(value)
    if kind == "BOOLEAN":
        return value == "true"
    return value


def columnar(rows: list[dict]) -> dict:
    """Rows → {cols, rows}: the page stays small and the engine rebuilds objects once."""
    cols = list(rows[0]) if rows else []
    return {"cols": cols, "rows": [[r[c] for c in cols] for r in rows]}


# ── formatting (pure, unit-tested) ──────────────────────────────────────────────────────────────────────────────


def money(x: float) -> str:
    return f"${x / 1e6:,.1f}M"


def pct(x: float, places: int = 1) -> str:
    """Share as a percentage; an exact zero is shown as 0%, not 0.00%."""
    return "0%" if x == 0 else f"{x * 100:.{places}f}%"


def rel_change(value: float, base: float) -> str:
    """'↓ 64.5%' style relative change of value against base (same rule as fmt.rel in engine.js)."""
    ch = value / base - 1
    return f"{'↑' if ch >= 0 else '↓'} {abs(ch) * 100:.1f}%"


def pts_change(value: float, base: float) -> str:
    """'↑ 11.8 pp' style difference between two shares (same rule as fmt.pts in engine.js)."""
    d = (value - base) * 100
    return f"{'↑' if d >= 0 else '↓'} {abs(d):.1f} pp"


def day_label(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d:%b} {d.day}"


def window_label(first: str, last: str) -> str:
    a, b = datetime.fromisoformat(first), datetime.fromisoformat(last)
    return (
        f"{a:%b} {a.day}–{b.day}, {b.year}"
        if a.month == b.month
        else f"{day_label(first)} – {day_label(last)}"
    )


def close(a: float | None, b: float | None, tol: float = 1e-9) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=tol, abs_tol=1e-9)


# ── static blocks (not filtered) ────────────────────────────────────────────────────────────────────────────────


def bars(rows: list[tuple[str, float, str, str]], top: float | None = None) -> str:
    top = top or max(v for _, v, _, _ in rows) or 1
    return (
        '<div class="bars">'
        + "".join(
            f'<div class="barrow"><span>{escape(label)}</span><div class="track">'
            f'<i style="width:{max(v, 0) / top * 100:.2f}%;background:var(--{colour})"></i></div><b>{escape(shown)}</b></div>'
            for label, v, shown, colour in rows
        )
        + "</div>"
    )


def table(head: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th>{escape(h)}</th>" for h in head)
    tr = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tablewrap"><table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


def runs_html(runs: list[dict]) -> str:
    def when(ts: str) -> str:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M UTC")

    return table(
        ["Run", "Prompt", "Alerts", "Ungrounded", "Errors", "Seconds", "Input tokens / alert", "Output tokens / alert"],
        [[when(r["started_at"]), r["prompt_version"], f"{r['rows']:,}", f"{r['ungrounded']:,}", f"{r['errors']:,}",
          f"{r['seconds']:,.0f}", f"{r['input_tokens_per_alert']:,.0f}", f"{r['output_tokens_per_alert']:,.0f}"]
         for r in runs],
    )  # fmt: skip


def dq_html(dq: list[dict]) -> str:
    readable = {
        "positive_amount (hard: quarantined)": "Positive amount (hard, quarantined)",
        "orig_balance_consistent (soft)": "Origin balance consistency (soft)",
        "dest_balance_consistent (soft)": "Destination balance consistency (soft)",
    }
    rows = sorted(dq, key=lambda r: -r["failed_share"])
    return bars(
        [(readable.get(r["rule"], r["rule"]), r["failed_share"], f"{pct(r['failed_share'])} · {r['failed_rows']:,} rows",
          "warn" if "soft" in r["rule"] else "mutedbar") for r in rows],
        top=1,
    )  # fmt: skip


# ── page shells ─────────────────────────────────────────────────────────────────────────────────────────────────


def panel(title: str, sub: str, body: str, wide: bool = False) -> str:
    return f'<article class="panel{" wide" if wide else ""}"><h3>{escape(title)}</h3><p>{escape(sub)}</p>{body}</article>'


def chart(cid: str, height: int = 280) -> str:
    return f'<div class="echart" id="{cid}" style="height:{height}px"></div>'


def ai_note(text: str) -> str:
    return f'<div class="ai"><b>AI in the pipeline</b><p>{text}</p></div>'


def page(pid: str, eyebrow: str, title: str, sub: str, body: str, ai: str = "", filters: bool = True) -> str:
    return (
        f'<section id="{pid}" class="page"><header><div class="eyebrow">{eyebrow}</div>'
        f"<h1>{escape(title)}</h1><p>{escape(sub)}</p></header>{ai_note(ai) if ai else ''}"
        f"{'<div class=filters></div>' if filters else ''}{body}</section>"
    )


def kpi_row(*ids: str) -> str:
    return '<div class="kpis">' + "".join(f'<article class="kpi" id="{i}"></article>' for i in ids) + "</div>"


def overview(d: dict) -> str:
    w = {r["win"]: r for r in d["windows"]}
    n = d["volume"][0]["transactions"]
    body = (
        kpi_row("k_cost", "k_caught", "k_alerts")
        + '<div class="grid">'
        + panel("Expected cost comparison", "Missed fraud value + $25 per alert · current filters", chart("c_cost", 170))
        + panel("Detection quality", "Model vs rule · current filters", chart("c_quality", 170))
        + '</div><div class="grid">'
        + panel("Fraud cases vs model flags", "Per day, whole month (the window filter does not apply), test window shaded · click a day", chart("c_flags"))
        + panel("Fraud value caught by amount", "The rule misses the largest frauds · click a band", chart("c_band"))
        + '</div><div class="grid">'
        + panel("Top SHAP reasons", "Alerts by the feature that pushed the score most · click a reason", chart("c_reason"))
        + panel("Alerts by type", "Only transfers and cash-outs can be fraud in PaySim · click a type", chart("c_type"))
        + '</div><div class="grid">'
        + panel("Model vs full-balance rule", "Test and validation windows, other filters applied", '<div id="b_scorecard"></div>')
        + panel("Data quality rules", "Share of rows failing each rule · not affected by filters", dq_html(d["dq"]))
        + "</div>"
    )  # fmt: skip
    return page(
        "overview",
        "RISK INTELLIGENCE / OVERVIEW",
        "Fraud detection",
        f"Opens on the out-of-time test window ({window_label(w['test']['first_day'], w['test']['last_day'])}) · "
        f"{n / 1e6:.2f}M PaySim transactions scored by the champion LightGBM model.",
        body,
        "A <b>LightGBM model scores every transaction inside the Lakeflow pipeline</b> as it lands, and SHAP names "
        "the feature behind each alert. The threshold was chosen on validation, within a 3% alert budget, then frozen.",
    )


def triage(d: dict) -> str:
    body = (
        kpi_row("k_esc", "k_rel", "k_ground")
        + '<div class="grid">'
        + panel("Fraud share by recommended action", "Calibration: how much of each action is really fraud · click an action", chart("c_action"))
        + panel("Alerts by risk level", "Risk level the LLM assigned · click a level", chart("c_risk"))
        + '</div><div class="grid">'
        + panel("Fraud value let through", "Released by the LLM vs the same number with the lowest model scores", chart("c_released", 170))
        + panel("Ungrounded answers by prompt version", "Answers citing a field outside their context · click a version", chart("c_prompt", 220))
        + "</div>"
        + panel("LLM triage runs", "ops.llm_calls, newest first · not affected by filters", '<div id="b_runs"></div>', wide=True)
    )  # fmt: skip
    return page(
        "triage",
        "RISK INTELLIGENCE / TRIAGE",
        "LLM alert triage",
        "Every alert of the test window, triaged by each prompt version; v4 is the one in production.",
        body,
        "An <b>LLM triages every alert inside the pipeline</b> (Databricks ai_query with a JSON schema): it reads the "
        "model's features and SHAP reasons, never the balances or the label, and returns a risk level, a pattern, an "
        "action and the evidence for it. Answers citing a field outside that context are flagged as ungrounded.",
    )


def disputes(d: dict) -> str:
    body = (
        kpi_row("k_match", "k_disp", "k_missed")
        + '<div class="grid">'
        + panel("Customer claim types", "Extracted by the LLM, all languages · click a claim type", chart("c_claim"))
        + panel("Messages by language", "Language detected by the LLM · click a language", chart("c_lang"))
        + '</div><div class="grid">'
        + panel("Match status", "Disputes matched to a transaction in SQL · click a status", chart("c_match"))
        + panel("Amount extraction error", "Synthetic ground truth by prompt version · follows the language filter", chart("c_amount", 170))
        + "</div>"
        + panel("Extraction error by field", "Error rate against the synthetic ground truth · follows the language filter", '<div id="b_fields"></div>', wide=True)
    )  # fmt: skip
    return page(
        "disputes",
        "RISK INTELLIGENCE / DISPUTES",
        "Customer disputes",
        "Free-text messages in four languages; fraud reports the model missed go to investigation, not straight into retraining.",
        body,
        "An <b>LLM extracts each dispute inside the pipeline</b>: claim type, amount (copied as written; a tested "
        "parser converts it), date and language, with each value checked against the message text. SQL then matches "
        "the dispute to a transaction by customer, date and amount.",
    )


def guide(d: dict, generated: str) -> str:
    w = {r["win"]: r for r in d["windows"]}
    test = window_label(w["test"]["first_day"], w["test"]["last_day"])
    val = window_label(w["validation"]["first_day"], w["validation"]["last_day"])
    steps = [
        ("01 / DETECT", "LightGBM", "Scores every PaySim transaction inside the pipeline and explains each alert with SHAP."),
        ("02 / PRIORITIZE", "LLM triage", "Reads the model's features and SHAP reasons and recommends an action for each alert."),
        ("03 / INVESTIGATE", "Customer disputes", "Extracts claims from free text in four languages and matches them to transactions in SQL."),
    ]  # fmt: skip
    cards = "".join(
        f'<div class="step"><small>{escape(k)}</small><b>{escape(t)}</b><span>{escape(x)}</span></div>'
        for k, t, x in steps
    )
    terms = [
        ("Filters and cross-filtering", "Each page has its own filters. Clicking a bar or a point filters the rest of "
         "the page, as in Power BI; the clicked chart keeps all its categories and highlights the selection. Click again "
         "to clear, Ctrl/⌘-click to select several. The chips under the filter bar show what is applied."),
        ("Expected cost", "Fraud value the model misses plus $25 for every alert an analyst reviews. It is a modeled "
         "evaluation cost used to choose the threshold and compare policies, not realized savings."),
        ("Fraud value caught", "Share of the total fraud amount that was flagged. Different from recall, which counts "
         "fraud cases: missing one large fraud costs more than missing many small ones."),
        ("Recall and precision", "Recall is the share of fraud cases flagged; precision is the share of alerts that are "
         "fraud. The rule wins on both by count, yet the model catches more fraud value and costs less."),
        ("Full-balance rule", "The strongest simple baseline: flag a transfer or cash-out that moves the whole origin "
         "balance. PaySim splits large frauds into 10M transfers that do not empty the account, which is what the rule misses."),
        ("Threshold and alert budget", "The score threshold is the lowest-cost point within an alert budget of 3% of "
         "scored transactions, chosen on the validation window and then frozen for the test."),
        ("Evaluation windows", f"Train Jan 1–21, validation {val}, out-of-time test {test}. The overview opens on the "
         "test window; choosing train shows in-sample numbers, which flatter the model."),
        ("Top SHAP reason", "Only alerts have one, so the reason filter applies to the alert charts (reasons and types) "
         "and leaves cost, recall and fraud value untouched."),
        ("Grounding and LLM recommendations", "An answer is ungrounded when it cites a field that is not in its "
         "context. The LLM sees the model's features and SHAP reasons, never the balances or the label. Its "
         "recommendations are not executed actions, and zero ungrounded answers in this sample does not guarantee future runs."),
        ("Released alerts", "Alerts the LLM recommends releasing. The comparison releases the same number of alerts "
         "with the lowest model scores, recomputed for whatever is filtered, so both policies remove the same workload."),
        ("Soft vs hard data quality rules", "The hard rule (positive amount) quarantines failing rows. Soft rules "
         "(balance consistency) only warn: PaySim balances often do not add up, so a warning rate is not an incident rate."),
        ("Disputes and investigation", "The LLM copies the amount as written and a tested parser converts it; SQL "
         "matches each dispute by customer, date and amount. Fraud reports on transactions the model did not flag go to "
         "investigation: customer reports are noisy labels (friendly fraud), so they are not used for retraining as they are."),
        ("Colors", "Teal is the model or the current prompt, gray what it is compared with, amber a warning. Arrows give "
         "the direction of every change, so no meaning depends on color alone."),
        ("Data and scope", "PaySim is a public synthetic mobile-money dataset; disputes are synthetic with a known "
         f"ground truth. This page is a snapshot of the warehouse on {generated}, not live monitoring."),
    ]  # fmt: skip
    items = "".join(
        f"<details open><summary>{escape(t)}</summary><p>{escape(x)}</p></details>" for t, x in terms
    )
    body = (
        f'<article class="panel"><h3>Solution at a glance</h3><div class="steps">{cards}</div></article>'
        '<article class="panel"><h3>Metric reference</h3>'
        '<input id="search" type="search" placeholder="Search definitions..." aria-label="Search definitions">'
        f'<div id="terms">{items}</div><p id="noterm" hidden>No definition matches.</p></article>'
    )
    return page("guide", "KNOWLEDGE / METHODOLOGY", "Information & rules",
                "How the evaluation works, what each metric means and how to use the filters.", body, filters=False)  # fmt: skip


CSS = """*{box-sizing:border-box}
:root{--bg:#0c1418;--surface:#142126;--border:#293a40;--text:#edf3f2;--muted:#9bacb2;--accent:#2ab5a0;--mutedbar:#5d6d76;--warn:#c8933f}
body.light{--bg:#eef3f2;--surface:#fff;--border:#d5e0de;--text:#172c31;--muted:#52686e;--accent:#00806b;--mutedbar:#8b9da4;--warn:#996014}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 Inter,system-ui,-apple-system,'Segoe UI',sans-serif;font-variant-numeric:tabular-nums}
aside{position:fixed;inset:0 auto 0 0;width:238px;background:var(--surface);border-right:1px solid var(--border);padding:25px 16px;display:flex;flex-direction:column;gap:12px;z-index:5}
.brand{font-size:19px;font-weight:750;line-height:1.2;margin:0 8px 24px}.brand small{display:block;font-size:11px;letter-spacing:2px;color:var(--accent);margin-top:10px}
nav{display:grid;gap:6px}
nav button,#theme{font:inherit;color:var(--muted);background:none;border:1px solid transparent;border-radius:7px;padding:12px;text-align:left;cursor:pointer}
nav button:hover,nav button.active,#theme:hover{background:var(--bg);color:var(--text);border-color:var(--border)}nav button.active{border-left:3px solid var(--accent)}
.bottom{margin-top:auto}.bottom small{line-height:1.6}
main{margin-left:238px;padding:28px 36px;max-width:1900px}
.top{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--border);padding-bottom:16px;margin-bottom:28px;color:var(--muted);font-size:13px}
header{margin-bottom:18px}h1{font-size:34px;letter-spacing:-1.1px;margin:4px 0 6px}p{color:var(--muted);margin:0;font-size:14px}
.eyebrow{font-size:11px;letter-spacing:2px;color:var(--accent);font-weight:700}
.ai{border:1px solid var(--border);border-left:3px solid var(--accent);background:var(--surface);border-radius:10px;padding:12px 16px;margin-bottom:16px}
.ai>b{display:block;font-size:10.5px;letter-spacing:2px;text-transform:uppercase;color:var(--accent);margin-bottom:4px}.ai p{color:var(--text);font-size:14px}.ai p b{color:var(--accent);font-weight:650}
.filters{position:sticky;top:0;z-index:4;background:var(--bg);padding:10px 0 8px;margin-bottom:12px;border-bottom:1px solid var(--border)}
.controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.fl{position:relative;font-size:13px}.ddb{display:flex;gap:8px;align-items:center;font:inherit;font-size:13px;background:var(--surface);color:var(--text);border:1px solid var(--border);border-radius:7px;padding:7px 11px;cursor:pointer}
.ddb span{color:var(--muted)}.ddb b{font-weight:600}
.ddp{display:none;position:absolute;top:calc(100% + 4px);left:0;min-width:210px;max-height:320px;overflow:auto;background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:6px;box-shadow:0 12px 32px rgba(0,0,0,.25);z-index:6}
.ddp.open{display:block}.opt{display:flex;gap:8px;align-items:center;width:100%;padding:6px 8px;border-radius:5px;cursor:pointer;color:var(--text);font:inherit;font-size:13px;background:none;border:0;text-align:left}
.opt:hover{background:var(--bg)}.opt.all{color:var(--accent);font-weight:600}.opt input{accent-color:var(--accent)}
.range{display:flex;gap:6px;align-items:center;background:var(--surface);border:1px solid var(--border);border-radius:7px;padding:4px 8px}.range span{color:var(--muted)}.range i{color:var(--muted);font-style:normal}
.range input{font:inherit;font-size:12.5px;color:var(--text);background:transparent;border:0;color-scheme:dark}body.light .range input{color-scheme:light}
.reset{font:inherit;font-size:13px;color:var(--muted);background:none;border:1px dashed var(--border);border-radius:7px;padding:7px 11px;cursor:pointer;margin-left:auto}.reset:hover{color:var(--text)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px;min-height:24px;align-items:center}.hint{font-size:12px;color:var(--muted)}
.chip{display:inline-flex;gap:6px;align-items:center;font-size:12px;background:color-mix(in srgb,var(--accent) 14%,transparent);color:var(--text);border:1px solid color-mix(in srgb,var(--accent) 45%,transparent);border-radius:999px;padding:3px 4px 3px 10px}
.chip button{font:inherit;font-size:11px;color:var(--muted);background:none;border:0;cursor:pointer;padding:0 5px}.chip button:hover{color:var(--text)}
.kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin-bottom:16px}
.kpi,.panel{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:20px 22px;min-width:0}
.kpi:first-child{border-top:3px solid var(--accent)}.kpi>span{font-weight:600;color:var(--muted);font-size:15px}
.kpi strong{display:block;font-size:clamp(32px,3.2vw,46px);letter-spacing:-1.7px;line-height:1.2;margin:10px 0}
.delta{font-size:14px;font-weight:650;margin-bottom:6px;color:var(--muted)}.good{color:var(--accent)}.warn{color:var(--warn)}
small{color:var(--muted);font-size:12px}.spark{width:100%;height:44px;margin-top:12px;display:block}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-bottom:16px}.panel{margin-bottom:16px}.grid .panel{margin:0}
h3{font-size:17px;margin:0 0 3px;letter-spacing:-.3px}.echart{width:100%;margin-top:12px}
.bars{display:grid;gap:18px;margin:22px 0 6px}
.barrow{display:grid;grid-template-columns:minmax(105px,1.25fr) minmax(50px,1fr) 128px;gap:12px;align-items:center;font-size:13px}.barrow b{text-align:right;font-size:14px}
.track{height:12px;background:var(--border);border-radius:3px;overflow:hidden}.track i{display:block;height:100%;border-radius:3px}
.tablewrap{overflow:auto;margin-top:16px}table{border-collapse:collapse;width:100%;white-space:nowrap;font-size:13px}
th,td{padding:10px 8px;text-align:right;border-bottom:1px solid var(--border)}th{color:var(--muted);font-size:12px;background:var(--bg)}th:first-child,td:first-child{text-align:left}
.page[hidden]{display:none}
.navlabel{font-size:10.5px;letter-spacing:2px;color:var(--muted);font-weight:700;margin:14px 10px 2px}
.badge{border:1px solid var(--border);border-radius:5px;padding:3px 8px;font-size:10.5px;letter-spacing:1.5px;font-weight:700;color:var(--text);margin-right:10px}
.steps{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:18px}
.step{border:1px solid var(--border);border-radius:8px;padding:14px 16px;display:grid;gap:4px}.step b{font-size:15px}.step span{color:var(--muted);font-size:13px}
#search{width:100%;margin:18px 0 8px;padding:11px 12px;border:1px solid var(--border);border-radius:7px;background:var(--bg);color:var(--text);font:inherit;font-size:14px}
details{border-bottom:1px solid var(--border);padding:14px 0}details p{margin-top:8px;font-size:13.5px}
summary{cursor:pointer;font-weight:650;font-size:14px}summary::marker{color:var(--accent)}
@media(max-width:1000px){aside{width:190px}main{margin-left:190px;padding:24px}.grid,.steps{grid-template-columns:1fr}.kpi{padding:16px}}
@media(max-width:720px){aside{position:static;width:auto;padding:14px}.brand{margin:0}.brand small{display:none}nav{display:flex;overflow:auto}nav button{white-space:nowrap}.bottom,.navlabel{display:none}main{margin:0;padding:16px}.kpis{grid-template-columns:1fr}.top{margin-bottom:16px}h1{font-size:28px}.reset{margin-left:0}}"""

BOOT = """const SPEC=makeSpec(DATA,ReportEngine.core);const app=ReportEngine.mount(DATA,SPEC);
const buttons=[...document.querySelectorAll("[data-page]")];
function show(id){document.querySelectorAll(".page").forEach(p=>p.hidden=p.id!==id);buttons.forEach(b=>{b.classList.toggle("active",b.dataset.page===id);b.setAttribute("aria-current",b.dataset.page===id?"page":"false")});if(SPEC.pages[id])app.show(id);scrollTo(0,0)}
buttons.forEach(b=>b.onclick=()=>show(b.dataset.page));
const q=new URLSearchParams(location.search);
const t=document.querySelector("#theme");
function label(){t.textContent=document.body.classList.contains("light")?"☾  Dark mode":"☼  Light mode"}
if(q.get("theme")==="light")document.body.classList.add("light");label();
t.onclick=()=>{document.body.classList.toggle("light");label();app.renderAll()};
show(q.get("page")||"overview");
const s=document.querySelector("#search");
s.oninput=()=>{const v=s.value.trim().toLowerCase();let n=0;
document.querySelectorAll("#terms details").forEach(e=>{const hit=e.textContent.toLowerCase().includes(v);e.hidden=!hit;n+=hit});
document.querySelector("#noterm").hidden=n>0};"""

CHECK = """const {core}=require(process.argv[2]);const {makeSpec}=require(process.argv[3]);
const DATA=JSON.parse(require("fs").readFileSync(process.argv[4],"utf8"));const SPEC=makeSpec(DATA,core);const out={};
for(const [pid,page] of Object.entries(SPEC.pages)){const st=core.defaults(page);
for(const k of page.kpis||[])out[k.id]=k.compute(core.getter(DATA,page,st,k),core).raw}
process.stdout.write(JSON.stringify(out));"""


def default_view(data: dict) -> dict:
    """Run the page's own JavaScript in Node on the default filters and return every KPI's raw values."""
    with tempfile.TemporaryDirectory() as tmp:
        data_path, check = Path(tmp) / "data.json", Path(tmp) / "check.js"
        data_path.write_text(json.dumps(data))
        check.write_text(CHECK)
        out = subprocess.run(["node", str(check), str(ENGINE), str(SPEC), str(data_path)],
                             capture_output=True, text=True, check=True).stdout  # fmt: skip
    return json.loads(out)


def expected_view(ref: dict) -> dict:
    """The same KPIs from the SQL of the AI/BI dashboard."""
    c, t, k, m = ref["cmp"][0], ref["llm_cmp"][0], ref["disp_kpi"][0], ref["matches"][0]
    return {
        "k_cost": {"model": c["cost_model"], "rule": c["cost_rule"]},
        "k_caught": {"model": c["caught_model"], "rule": c["caught_rule"]},
        "k_alerts": {"model": c["alerts_model"], "rule": c["alerts_rule"]},
        "k_esc": {"escalated": t["escalated_fraud_share"], "all": t["alert_fraud_share"]},
        "k_rel": {"llm": t["released_fraud_llm"], "score": t["released_fraud_score"]},
        "k_ground": {"ungrounded": t["ungrounded_rate"], "failed": t["error_rate"]},
        "k_match": {"matched": m["matched"], "disputes": m["disputes"]},
        "k_disp": {"disputes": k["disputes"], "messages": k["messages"]},
        "k_missed": {"missed": k["reports_model_missed"], "reports": k["fraud_reports"]},
    }


def mismatches(actual: dict, expected: dict) -> list[str]:
    return [
        f"{kpi}.{key}: page {actual.get(kpi, {}).get(key)} vs SQL {v}"
        for kpi, vals in expected.items()
        for key, v in vals.items()
        if not close(actual.get(kpi, {}).get(key), v)
    ]


def render(data: dict, ref: dict, generated: str) -> str:
    def buttons(items):
        return "".join(f'<button data-page="{p}">{icon} &nbsp; {label}</button>' for p, icon, label in items)

    nav = (
        '<div class="navlabel">ANALYTICS</div>'
        + buttons([("overview", "◫", "Fraud detection"), ("triage", "◇", "LLM triage"), ("disputes", "▤", "Customer disputes")])
        + '<div class="navlabel">KNOWLEDGE</div>'
        + buttons([("guide", "ⓘ", "Information & rules")])
    )  # fmt: skip
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Fraud AI Lakehouse | Risk Intelligence</title><style>{CSS}</style></head><body>"
        '<aside><div class="brand">◈ &nbsp;Fraud AI<br>Lakehouse<small>RISK INTELLIGENCE</small></div>'
        f'<nav>{nav}</nav><div class="bottom"><small>Databricks · Unity Catalog<br>Snapshot of {generated}</small>'
        "</div></aside><main>"
        f'<div class="top"><span><span class="badge">EVALUATION SNAPSHOT</span>{generated} · Not live monitoring</span>'
        '<button id="theme"></button></div>'
        f"{overview(ref)}{triage(ref)}{disputes(ref)}{guide(ref, generated)}</main>"
        f"<script>{ECHARTS.read_text()}</script><script>{ENGINE.read_text()}</script><script>{SPEC.read_text()}</script>"
        f"<script>const DATA={payload};</script><script>{BOOT}</script></body></html>\n"
    )


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("--warehouse-id", required=True)
    a.add_argument("--profile", help="Databricks CLI profile (default: the CLI's own default)")
    a.add_argument("--out", type=Path, default=OUT)
    args = a.parse_args()
    sql = lambda q: run_sql(q, args.warehouse_id, args.profile)  # noqa: E731
    ref = {name: sql(DATASETS[name][1]) for name in REFERENCE} | {name: sql(q) for name, q in STATIC.items()}
    generated = datetime.now(UTC).strftime("%b %d, %Y").replace(" 0", " ")
    cubes = {name: sql(q) for name, q in CUBES.items()}
    data = {
        "datasets": {name: columnar(rows) for name, rows in cubes.items()},
        "static": {
            "windows": {r["win"]: r for r in ref["windows"]},
            "latest_prompt": ref["latest_prompt"][0]["p"],
            "reasons": sorted({r["reason"] for r in cubes["tx"] if r["reason"] != "n/a"}),
            "claims": sorted({r["claim"] for r in cubes["msg"]}),
            "runs_html": runs_html(ref["llm_runs"]),
        },
    }
    bad = mismatches(default_view(data), expected_view(ref))
    if bad:
        raise SystemExit("default view does not reproduce the SQL numbers:\n  " + "\n  ".join(bad))
    args.out.write_text(render(data, ref, generated))
    print(f"wrote {args.out} ({args.out.stat().st_size / 1e6:.1f} MB); default view = SQL on all 9 KPIs")


if __name__ == "__main__":
    main()
