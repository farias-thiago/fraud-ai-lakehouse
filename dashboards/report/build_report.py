"""Render the "Risk Intelligence" report: a static, self-contained HTML snapshot of the dashboard.

It runs the dashboard's own SQL (dashboards/queries.py) on a SQL warehouse through the Databricks CLI, so every
number matches the AI/BI dashboard, and writes one HTML file with inline SVG charts, a light and a dark theme.

    python dashboards/report/build_report.py --warehouse-id <id> [--profile <cli profile>]

Colors: teal is the model (or the current prompt), gray what it is compared with, amber a warning. Both themes
were checked with a palette validator (lightness, CVD separation, contrast); the gray is neutral on purpose.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from queries import DATASETS, TEST, G  # noqa: E402

OUT = Path(__file__).with_name("risk-intelligence.html")

EXTRA = {
    "windows": f"""
SELECT CASE WHEN step > 600 THEN 'test' ELSE 'validation' END AS win,
  min(date(event_ts)) AS first_day, max(date(event_ts)) AS last_day
FROM {G}.scored_transactions WHERE step > 500 GROUP BY 1""",
    "matches": f"""
SELECT count(*) AS disputes, count_if(match_status <> 'NO_MATCH') AS matched FROM {G}.dispute_matches""",
    "volume": f"SELECT count(*) AS transactions FROM {G}.scored_transactions",
}
assert TEST == "step > 600", "the window query above assumes the test window starts after step 600"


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
        raise RuntimeError("result larger than one chunk; the report expects small aggregates")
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
    return value


# ── formatting (pure, unit-tested) ──────────────────────────────────────────────────────────────────────────────


def money(x: float) -> str:
    return f"${x / 1e6:,.1f}M"


def pct(x: float, places: int = 1) -> str:
    """Share as a percentage; an exact zero is shown as 0%, not 0.00%."""
    return "0%" if x == 0 else f"{x * 100:.{places}f}%"


def rel_change(value: float, base: float) -> str:
    """'↓ 64.5%' style relative change of value against base."""
    ch = value / base - 1
    return f"{'↑' if ch >= 0 else '↓'} {abs(ch) * 100:.1f}%"


def pts_change(value: float, base: float) -> str:
    """'↑ 11.8 pp' style difference between two shares."""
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


def spark_points(values: list[float], w: int = 260, h: int = 52, pad: int = 4) -> str:
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    step = w / (len(values) - 1)
    return " ".join(
        f"{i * step:.1f},{pad + (hi - v) / span * (h - 2 * pad):.1f}" for i, v in enumerate(values)
    )


def nice_ticks(top: float, n: int = 4) -> list[float]:
    raw = top / n
    mag = 10 ** (len(str(int(raw))) - 1)
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return [step * i for i in range(n + 1)] if step * n >= top else [step * i for i in range(n + 2)]


# ── components ──────────────────────────────────────────────────────────────────────────────────────────────────


def kpi(label: str, value: str, delta: str, tone: str, note: str, spark: list[float] | None = None) -> str:
    svg = ""
    if spark:
        svg = (
            '<svg class="spark" viewBox="0 0 260 52" preserveAspectRatio="none" aria-hidden="true">'
            f'<polyline points="{spark_points(spark)}" fill="none" stroke="var(--accent)" stroke-width="2.5" '
            'vector-effect="non-scaling-stroke"/></svg><small>daily, validation and test</small>'
        )
    return (
        f'<article class="kpi"><span>{escape(label)}</span><strong>{escape(value)}</strong>'
        f'<div class="delta {tone}">{escape(delta)}</div><small>{escape(note)}</small>{svg}</article>'
    )


def bars(rows: list[tuple[str, float, str, str]], top: float | None = None) -> str:
    """rows: (label, value, shown text, css color var)."""
    top = top or max(v for _, v, _, _ in rows) or 1
    out = []
    for label, v, shown, colour in rows:
        out.append(
            f'<div class="barrow"><span>{escape(label)}</span><div class="track">'
            f'<i style="width:{max(v, 0) / top * 100:.2f}%;background:var(--{colour})"></i></div>'
            f"<b>{escape(shown)}</b></div>"
        )
    return f'<div class="bars">{"".join(out)}</div>'


def panel(title: str, sub: str, body: str, insight: str = "") -> str:
    ins = f'<div class="insight">{insight}</div>' if insight else ""
    return f'<article class="panel"><h3>{escape(title)}</h3><p>{escape(sub)}</p>{body}{ins}</article>'


def table(head: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th>{escape(h)}</th>" for h in head)
    tr = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tablewrap"><table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


def daily_chart(days: list[str], series: list[tuple[list[float], str]], kind: str, title: str) -> str:
    """Line (several series) or bar (one series) chart over days, on a 700x245 canvas."""
    x0, x1, y0, y1 = 44, 684, 205, 12
    ticks = nice_ticks(max(max(s) for s, _ in series))
    top = ticks[-1]
    sy = lambda v: y0 - v / top * (y0 - y1)  # noqa: E731
    parts = []
    for t in ticks:
        parts.append(f'<path d="M{x0} {sy(t):.1f}H{x1}" stroke="var(--border)"/>')
        parts.append(f'<text x="{x0 - 9}" y="{sy(t) + 4:.1f}" text-anchor="end">{t:,.0f}</text>')
    n = len(days)
    if kind == "bar":
        slot = (x1 - x0) / n
        sx = lambda i: x0 + slot * i + slot / 2  # noqa: E731
    else:
        sx = lambda i: x0 + (x1 - x0) * i / (n - 1)  # noqa: E731
    for i, d in enumerate(days):
        if i % 7 == 0 and n - 1 - i >= 3 or i == n - 1:
            parts.append(f'<text x="{sx(i):.1f}" y="230" text-anchor="middle">{day_label(d)}</text>')
    if kind == "bar":
        values, colour = series[0]
        w = (x1 - x0) / n - 3
        for i, v in enumerate(values):
            parts.append(
                f'<rect x="{sx(i) - w / 2:.1f}" y="{sy(v):.1f}" width="{w:.1f}" height="{y0 - sy(v):.1f}" rx="2" '
                f'fill="var(--{colour})"><title>{day_label(days[i])}: {v:,.0f}</title></rect>'
            )
    else:
        for values, colour in series:
            pts = " ".join(f"{sx(i):.1f},{sy(v):.1f}" for i, v in enumerate(values))
            parts.append(
                f'<polyline points="{pts}" fill="none" stroke="var(--{colour})" stroke-width="2.5"/>'
            )
    return f'<svg class="chart" viewBox="0 0 700 245" role="img" aria-label="{escape(title)}">{"".join(parts)}</svg>'


# ── pages ───────────────────────────────────────────────────────────────────────────────────────────────────────


def overview(d: dict) -> str:
    c, w = d["cmp"][0], {r["win"]: r for r in d["windows"]}
    sc = {r["metric"]: r for r in d["scorecard"]}
    daily_cmp = sorted(d["cmp_daily"], key=lambda r: r["day"])
    test = window_label(w["test"]["first_day"], w["test"]["last_day"])
    val_cost = sc["Expected cost"]["model_validation"]
    val_caught = sc["Fraud value caught"]["model_validation"]
    val_alerts = sc["Alerts"]["model_validation"]
    kpis = "".join(
        [
            kpi(
                "Expected cost",
                money(c["cost_model"]),
                f"{rel_change(c['cost_model'], c['cost_rule'])} vs rule",
                "good" if c["cost_model"] < c["cost_rule"] else "warn",
                f"Rule: {money(c['cost_rule'])} · Validation: {val_cost}",
                [r["cost"] for r in daily_cmp],
            ),
            kpi(
                "Fraud value caught",
                pct(c["caught_model"]),
                f"{pts_change(c['caught_model'], c['caught_rule'])} vs rule",
                "good" if c["caught_model"] > c["caught_rule"] else "warn",
                f"Rule: {pct(c['caught_rule'])} · Validation: {val_caught}",
                [r["value_caught"] for r in daily_cmp],
            ),
            kpi(
                "Alerts raised",
                f"{c['alerts_model']:,}",
                f"{rel_change(c['alerts_model'], c['alerts_rule'])} vs rule",
                "warn" if c["alerts_model"] > c["alerts_rule"] else "good",
                f"Rule: {c['alerts_rule']:,} · Validation: {val_alerts}",
                [r["alerts"] for r in daily_cmp],
            ),
        ]
    )
    rec, prec = sc["Recall (frauds flagged)"], sc["Precision (alerts that are fraud)"]
    num = lambda s: float(s.rstrip("%")) / 100  # noqa: E731
    cost_panel = panel(
        "Expected cost comparison",
        "Missed fraud value + $25 per alert · test window",
        bars(
            [
                ("Champion model", c["cost_model"], money(c["cost_model"]), "accent"),
                ("Full-balance rule", c["cost_rule"], money(c["cost_rule"]), "mutedbar"),
            ]
        ),
        f"<b>{money(c['cost_rule'] - c['cost_model'])}</b> lower expected cost than the rule",
    )
    quality = panel(
        "Detection quality",
        "Test window · model vs rule",
        bars(
            [
                ("Model recall", num(rec["model_test"]), rec["model_test"], "accent"),
                ("Rule recall", num(rec["rule_test"]), rec["rule_test"], "mutedbar"),
                ("Model precision", num(prec["model_test"]), prec["model_test"], "accent"),
                ("Rule precision", num(prec["rule_test"]), prec["rule_test"], "mutedbar"),
            ],
            top=1,
        ),
        "The rule flags more frauds by count but misses the largest ones, so it costs more",
    )
    daily = sorted(d["daily"], key=lambda r: r["day"])
    days = [r["day"] for r in daily]
    flags = panel(
        "Fraud cases vs model flags",
        "Frauds per day and the ones the model flagged · the gap is what it misses",
        '<div class="legend"><i></i> Model flags <i class="gray"></i> Fraud cases</div>'
        + daily_chart(
            days,
            [([r["fraud_cases"] for r in daily], "mutedbar"), ([r["fraud_caught"] for r in daily], "accent")],
            "line",
            "Fraud cases and model flags per day",
        ),
    )
    reasons = sorted(d["reasons"], key=lambda r: -r["alerts"])
    shap = panel(
        "Top SHAP reasons",
        "Alerts by the feature that pushed the score most",
        bars([(r["reason"], r["alerts"], f"{r['alerts']:,}", "accent") for r in reasons]),
    )
    per_day = panel(
        "Fraud cases per day",
        "About 250 a day all month while legit volume drops after Jan 17",
        daily_chart(days, [([r["fraud_cases"] for r in daily], "accent")], "bar", "Fraud cases per day"),
    )
    dq_rows = sorted(d["dq"], key=lambda r: -r["failed_share"])
    readable = {
        "positive_amount (hard: quarantined)": "Positive amount (hard, quarantined)",
        "orig_balance_consistent (soft)": "Origin balance consistency (soft)",
        "dest_balance_consistent (soft)": "Destination balance consistency (soft)",
    }
    dq = panel(
        "Data quality rules",
        "Share of rows failing each rule · soft rules only warn",
        bars(
            [
                (
                    readable.get(r["rule"], r["rule"]),
                    r["failed_share"],
                    f"{pct(r['failed_share'])} · {r['failed_rows']:,} rows",
                    "warn" if "soft" in r["rule"] else "mutedbar",
                )
                for r in dq_rows
            ],
            top=1,
        ),
    )
    score = panel(
        "Model vs full-balance rule",
        "Test and validation windows",
        table(
            ["Metric", "Model · test", "Rule · test", "Model · validation", "Rule · validation"],
            [
                [r["metric"], r["model_test"], r["rule_test"], r["model_validation"], r["rule_validation"]]
                for r in sorted(d["scorecard"], key=lambda r: r["ord"])
            ],
        ),
    )
    n = d["volume"][0]["transactions"]
    return page(
        "overview",
        "Overview",
        "Fraud detection",
        f"Out-of-time test · {test} · {n / 1e6:.2f}M PaySim transactions scored by the champion LightGBM model.",
        f'<div class="kpis">{kpis}</div><div class="grid">{cost_panel}{quality}</div>'
        f'<div class="grid">{flags}{shap}</div><div class="grid">{per_day}{dq}</div>{score}',
    )


def triage(d: dict) -> str:
    c = d["llm_cmp"][0]
    released = c["released_fraud_llm"]
    by_score = c["released_fraud_score"]
    kpis = "".join(
        [
            kpi(
                "Fraud share · High + Critical",
                pct(c["escalated_fraud_share"]),
                f"{pts_change(c['escalated_fraud_share'], c['alert_fraud_share'])} vs all alerts",
                "good",
                f"All model alerts: {pct(c['alert_fraud_share'])} · {c['escalated']:,} escalated",
            ),
            kpi(
                "Fraud value in released alerts",
                money(released),
                f"{rel_change(released, by_score)} vs score-only release",
                "good" if released < by_score else "warn",
                f"Same number by lowest score: {money(by_score)}",
            ),
            kpi(
                "Ungrounded answers",
                pct(c["ungrounded_rate"], 0 if c["ungrounded_rate"] == 0 else 1),
                f"in {c['triaged']:,} alerts" if c["ungrounded_rate"] else f"none in {c['triaged']:,} alerts",
                "good" if c["ungrounded_rate"] == 0 else "warn",
                f"Failed calls: {pct(c['error_rate'], 0 if c['error_rate'] == 0 else 1)}",
            ),
        ]
    )
    order = sorted(d["llm_actions"], key=lambda r: r["ord"])
    tone = {"MONITOR": "warn", "RELEASE": "mutedbar"}
    actions = panel(
        "Fraud share by recommended action",
        "Calibration: how much of each action is really fraud",
        bars(
            [
                (
                    r["recommended_action"].replace("_", " ").capitalize().replace(" and ", " & "),
                    r["fraud_share"],
                    f"{pct(r['fraud_share'])} of {r['alerts']:,}",
                    tone.get(r["recommended_action"], "accent"),
                )
                for r in order
            ],
            top=1,
        ),
    )
    through = panel(
        "Fraud value let through",
        f"Releasing the same number of alerts · {pct(c['released_share'], 0)} of alerts",
        bars(
            [
                ("LLM release", released, money(released), "accent"),
                ("Lowest model scores", by_score, money(by_score), "mutedbar"),
            ]
        ),
        f"<b>{money(by_score - released)}</b> less fraud value released",
    )
    runs = d["llm_runs"]

    def when(ts: str) -> str:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M UTC")

    run_table = panel(
        "LLM triage runs",
        "ops.llm_calls · newest first",
        table(
            [
                "Run",
                "Prompt",
                "Alerts",
                "Ungrounded",
                "Errors",
                "Seconds",
                "Input tokens / alert",
                "Output tokens / alert",
            ],
            [
                [
                    when(r["started_at"]),
                    r["prompt_version"],
                    f"{r['rows']:,}",
                    f"{r['ungrounded']:,}",
                    f"{r['errors']:,}",
                    f"{r['seconds']:,.0f}",
                    f"{r['input_tokens_per_alert']:,.0f}",
                    f"{r['output_tokens_per_alert']:,.0f}",
                ]
                for r in runs
            ],
        ),
    )
    grounding = panel(
        "Grounding across prompt runs",
        "Ungrounded answers / alerts, from the run log",
        bars(
            [
                (
                    f"{r['prompt_version']} · {r['rows']:,} alerts",
                    r["ungrounded"] / r["rows"],
                    pct(r["ungrounded"] / r["rows"], 2 if r["ungrounded"] else 0),
                    "warn" if r["ungrounded"] else "accent",
                )
                for r in runs
            ]
        ),
    )
    return page(
        "triage",
        "Triage",
        "LLM alert triage",
        "ai_query answers in a JSON schema from the model's features and SHAP reasons, never the balances or the label.",
        f'<div class="kpis">{kpis}</div><div class="grid">{actions}{through}</div>{run_table}{grounding}',
    )


def disputes(d: dict) -> str:
    k, m = d["disp_kpi"][0], d["matches"][0]
    kpis = "".join(
        [
            kpi(
                "Transaction match rate",
                pct(m["matched"] / m["disputes"]),
                f"{m['matched']:,} of {m['disputes']:,} disputes",
                "good",
                "Matched by customer, date and amount",
            ),
            kpi(
                "Disputes extracted",
                f"{k['disputes']:,}",
                f"{pct(k['disputes'] / k['messages'])} of messages",
                "good",
                f"{k['messages']:,} messages received · {pct(k['ungrounded_rate'], 0)} ungrounded",
            ),
            kpi(
                "Reports the model missed",
                f"{k['reports_model_missed']:,}",
                f"{pct(k['reports_model_missed'] / k['fraud_reports'])} sent to investigation",
                "warn",
                f"{k['fraud_reports']:,} fraud reports in total",
            ),
        ]
    )
    claims = sorted(d["disp_claims"], key=lambda r: -r["messages"])
    claim_panel = panel(
        "Customer claim types",
        "All four languages · extracted by the LLM",
        bars(
            [
                (
                    r["claim_type"].replace("_", " ").capitalize(),
                    r["messages"],
                    f"{r['messages']:,}",
                    "mutedbar" if r["claim_type"] == "NOT_A_DISPUTE" else "accent",
                )
                for r in claims
            ]
        ),
    )
    ev = {(r["prompt_version"], r["field"]): r["error_rate"] for r in d["disp_eval"]}
    old, new = ev[("dispute-v2", "Amount")], ev[("dispute-v3", "Amount")]
    amount = panel(
        "Amount extraction error",
        "Synthetic ground truth · prompt comparison",
        bars(
            [
                ("dispute-v2 · LLM converts", old, pct(old, 2), "mutedbar"),
                ("dispute-v3 · tested parser", new, pct(new, 2), "accent"),
            ]
        ),
        f"<b>{pct(old, 2)} → {pct(new, 2)}</b> once code converts the amount",
    )
    fields = ["Amount", "Date", "Claim type"]
    field_table = panel(
        "Extraction error by field",
        "Error rate against the synthetic ground truth, per prompt version",
        table(
            ["Field", "dispute-v2", "dispute-v3"],
            [[f, pct(ev[("dispute-v2", f)], 2), pct(ev[("dispute-v3", f)], 2)] for f in fields],
        ),
    )
    return page(
        "disputes",
        "Disputes",
        "Customer disputes",
        "Free-text claims in four languages extracted by ai_query and matched to transactions in SQL. "
        "Fraud reports the model missed go to investigation, not straight into retraining.",
        f'<div class="kpis">{kpis}</div><div class="grid">{claim_panel}{amount}</div>{field_table}',
    )


def guide(d: dict) -> str:
    w = {r["win"]: r for r in d["windows"]}
    test = window_label(w["test"]["first_day"], w["test"]["last_day"])
    val = window_label(w["validation"]["first_day"], w["validation"]["last_day"])
    steps = [
        (
            "01 / DETECT",
            "LightGBM",
            "Scores every PaySim transaction inside the pipeline and explains each alert with SHAP.",
        ),
        (
            "02 / PRIORITIZE",
            "LLM triage",
            "Reads the model's features and SHAP reasons and recommends an action for each alert.",
        ),
        (
            "03 / INVESTIGATE",
            "Customer disputes",
            "Extracts claims from free text in four languages and matches them to transactions in SQL.",
        ),
    ]
    cards = "".join(
        f'<div class="step"><small>{escape(k)}</small><b>{escape(t)}</b><span>{escape(x)}</span></div>'
        for k, t, x in steps
    )
    terms = [
        (
            "Expected cost",
            "Fraud value the model misses plus $25 for every alert an analyst reviews. It is a modeled evaluation "
            "cost used to choose the threshold and compare policies, not realized savings.",
        ),
        (
            "Fraud value caught",
            "Share of the total fraud amount that was flagged. Different from recall, which counts fraud cases: "
            "missing one large fraud costs more than missing many small ones.",
        ),
        (
            "Recall and precision",
            "Recall is the share of fraud cases flagged; precision is the share of alerts that are fraud. The rule "
            "wins on both by count, yet the model catches more fraud value and costs less.",
        ),
        (
            "Full-balance rule",
            "The strongest simple baseline: flag a transfer or cash-out that moves the whole origin balance. PaySim "
            "splits large frauds into 10M transfers that do not empty the account, which is what the rule misses.",
        ),
        (
            "Threshold and alert budget",
            "The score threshold is the lowest-cost point within an alert budget of 3% of scored transactions, chosen "
            "on the validation window and then frozen for the test.",
        ),
        (
            "Evaluation windows",
            f"Train Jan 1–21, validation {val}, out-of-time test {test}. Model metrics use the test window only; "
            "the daily charts on the overview cover the whole month, so their early days are in-sample for the model.",
        ),
        (
            "Grounding and LLM recommendations",
            "An answer is ungrounded when it cites a field that is not in its context. The LLM sees the model's "
            "features and SHAP reasons, never the balances or the label. Its recommendations are not executed actions, "
            "and zero ungrounded answers in this sample does not guarantee future runs.",
        ),
        (
            "Released alerts",
            "Alerts the LLM recommends releasing. The comparison releases the same number of alerts with the lowest "
            "model scores, so both policies remove the same review workload.",
        ),
        (
            "Soft vs hard data quality rules",
            "The hard rule (positive amount) quarantines failing rows. Soft rules (balance consistency) only warn: "
            "PaySim balances often do not add up, so a warning rate is not an incident rate.",
        ),
        (
            "Disputes and investigation",
            "The LLM copies the amount as written and a tested parser converts it; SQL matches each dispute by "
            "customer, date and amount. Fraud reports on transactions the model did not flag go to investigation: "
            "customer reports are noisy labels (friendly fraud), so they are not used for retraining as they are.",
        ),
        (
            "Colors",
            "Teal is the model or the current prompt, gray what it is compared with, amber a warning. Arrows give the "
            "direction of every change, so no meaning depends on color alone.",
        ),
        (
            "Data and scope",
            "PaySim is a public synthetic mobile-money dataset; disputes are synthetic with a known ground truth. This "
            f"page is a snapshot of the warehouse on {d['generated']}, not live monitoring.",
        ),
    ]
    items = "".join(
        f"<details open><summary>{escape(t)}</summary><p>{escape(x)}</p></details>" for t, x in terms
    )
    body = (
        f'<article class="panel"><h3>Solution at a glance</h3><div class="steps">{cards}</div></article>'
        '<article class="panel"><h3>Metric reference</h3>'
        '<input id="search" type="search" placeholder="Search definitions..." aria-label="Search definitions">'
        f'<div id="terms">{items}</div><p id="noterm" hidden>No definition matches.</p></article>'
    )
    return page(
        "guide",
        "Information & rules",
        "Information & rules",
        "How the evaluation works, what each metric means and where its limits are.",
        body,
        eyebrow="KNOWLEDGE / METHODOLOGY",
    )


def page(pid: str, crumb: str, title: str, sub: str, body: str, eyebrow: str | None = None) -> str:
    return (
        f'<section id="{pid}" class="page"><header>'
        f'<div class="eyebrow">{eyebrow or "RISK INTELLIGENCE / " + crumb.upper()}</div>'
        f"<h1>{escape(title)}</h1><p>{escape(sub)}</p></header>{body}</section>"
    )


CSS = """*{box-sizing:border-box}
:root{--bg:#0c1418;--surface:#142126;--border:#293a40;--text:#edf3f2;--muted:#9bacb2;--accent:#2ab5a0;--mutedbar:#5d6d76;--warn:#c8933f}
body.light{--bg:#eef3f2;--surface:#fff;--border:#d5e0de;--text:#172c31;--muted:#52686e;--accent:#00806b;--mutedbar:#8b9da4;--warn:#996014}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 Inter,system-ui,-apple-system,'Segoe UI',sans-serif;font-variant-numeric:tabular-nums}
aside{position:fixed;inset:0 auto 0 0;width:238px;background:var(--surface);border-right:1px solid var(--border);padding:25px 16px;display:flex;flex-direction:column;gap:12px}
.brand{font-size:19px;font-weight:750;line-height:1.2;margin:0 8px 24px}.brand small{display:block;font-size:11px;letter-spacing:2px;color:var(--accent);margin-top:10px}
nav{display:grid;gap:6px}
button{font:inherit;color:var(--muted);background:none;border:1px solid transparent;border-radius:7px;padding:12px;text-align:left;cursor:pointer}
button:hover,button.active{background:var(--bg);color:var(--text);border-color:var(--border)}button.active{border-left:3px solid var(--accent)}
.bottom{margin-top:auto}.bottom small{line-height:1.6}
main{margin-left:238px;padding:28px 36px;max-width:1900px}
.top{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--border);padding-bottom:16px;margin-bottom:28px;color:var(--muted);font-size:13px}.top b{color:var(--accent)}
header{margin-bottom:24px}h1{font-size:34px;letter-spacing:-1.1px;margin:4px 0 6px}p{color:var(--muted);margin:0;font-size:14px}
.eyebrow{font-size:11px;letter-spacing:2px;color:var(--accent);font-weight:700}
.kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin-bottom:20px}
.kpi,.panel{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:22px;min-width:0}
.kpi:first-child{border-top:3px solid var(--accent)}.kpi>span{font-weight:600;color:var(--muted);font-size:15px}
.kpi strong{display:block;font-size:clamp(34px,3.4vw,48px);letter-spacing:-1.7px;line-height:1.25;margin:12px 0}
.delta{font-size:14px;font-weight:650;margin-bottom:7px;color:var(--muted)}.good{color:var(--accent)}.warn{color:var(--warn)}
small{color:var(--muted);font-size:12px}.spark{width:100%;height:48px;margin-top:15px;display:block}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-bottom:16px}.panel{margin-bottom:16px}.grid .panel{margin:0}
h3{font-size:18px;margin:0 0 4px;letter-spacing:-.3px}
.bars{display:grid;gap:20px;margin:25px 0 10px}
.barrow{display:grid;grid-template-columns:minmax(105px,1.25fr) minmax(50px,1fr) 128px;gap:12px;align-items:center;font-size:13px}.barrow b{text-align:right;font-size:14px}
.track{height:12px;background:var(--border);border-radius:3px;overflow:hidden}.track i{display:block;height:100%;border-radius:3px}
.insight{border-top:1px solid var(--border);margin-top:24px;padding-top:15px;color:var(--muted)}.insight b{color:var(--accent);font-size:23px;margin-right:8px}
.chart{width:100%;margin-top:15px}.chart text{fill:var(--muted);font-size:12px}
.legend{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:12px;margin-top:14px}.legend i{width:12px;height:3px;background:var(--accent)}.legend .gray{background:var(--mutedbar);margin-left:12px}
.tablewrap{overflow:auto;margin-top:20px}table{border-collapse:collapse;width:100%;white-space:nowrap;font-size:14px}
th,td{padding:13px 12px;text-align:right;border-bottom:1px solid var(--border)}th{color:var(--muted);font-size:12px;background:var(--bg)}th:first-child,td:first-child{text-align:left}
footer{color:var(--muted);font-size:12px;margin-top:24px}.page[hidden]{display:none}
.navlabel{font-size:10.5px;letter-spacing:2px;color:var(--muted);font-weight:700;margin:14px 10px 2px}
.badge{border:1px solid var(--border);border-radius:5px;padding:3px 8px;font-size:10.5px;letter-spacing:1.5px;font-weight:700;color:var(--text);margin-right:10px}
.steps{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:18px}
.step{border:1px solid var(--border);border-radius:8px;padding:14px 16px;display:grid;gap:4px}.step b{font-size:15px}.step span{color:var(--muted);font-size:13px}
#search{width:100%;margin:18px 0 8px;padding:11px 12px;border:1px solid var(--border);border-radius:7px;background:var(--bg);color:var(--text);font:inherit;font-size:14px}
details{border-bottom:1px solid var(--border);padding:14px 0}details p{margin-top:8px;font-size:13.5px}
summary{cursor:pointer;font-weight:650;font-size:14px}summary::marker{color:var(--accent)}
@media(max-width:1000px){aside{width:190px}main{margin-left:190px;padding:24px}.grid,.steps{grid-template-columns:1fr}.kpi{padding:16px}}
@media(max-width:720px){aside{position:static;width:auto;padding:14px}.brand{margin:0}.brand small{display:none}nav{display:flex;overflow:auto}nav button{white-space:nowrap}.bottom,.navlabel{display:none}main{margin:0;padding:16px}.kpis{grid-template-columns:1fr}.top{margin-bottom:16px}h1{font-size:28px}}"""

JS = """const buttons=[...document.querySelectorAll("[data-page]")];
function show(id){document.querySelectorAll(".page").forEach(p=>p.hidden=p.id!==id);buttons.forEach(b=>{b.classList.toggle("active",b.dataset.page===id);b.setAttribute("aria-current",b.dataset.page===id?"page":"false")});}
buttons.forEach(b=>b.onclick=()=>show(b.dataset.page));
const q=new URLSearchParams(location.search);show(q.get("page")||"overview");
const t=document.querySelector("#theme");
function label(){t.textContent=document.body.classList.contains("light")?"☾  Dark mode":"☼  Light mode"}
if(q.get("theme")==="light")document.body.classList.add("light");label();
t.onclick=()=>{document.body.classList.toggle("light");label()};
const s=document.querySelector("#search");
s.oninput=()=>{const v=s.value.trim().toLowerCase();let n=0;
document.querySelectorAll("#terms details").forEach(e=>{const hit=e.textContent.toLowerCase().includes(v);e.hidden=!hit;n+=hit});
document.querySelector("#noterm").hidden=n>0};"""


def render(d: dict, generated: str) -> str:
    def buttons(items):
        return "".join(f'<button data-page="{p}">{icon} &nbsp; {label}</button>' for p, icon, label in items)

    nav = (
        '<div class="navlabel">ANALYTICS</div>'
        + buttons(
            [
                ("overview", "◫", "Fraud detection"),
                ("triage", "◇", "LLM triage"),
                ("disputes", "▤", "Customer disputes"),
            ]
        )
        + '<div class="navlabel">KNOWLEDGE</div>'
        + buttons([("guide", "ⓘ", "Information & rules")])
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Fraud AI Lakehouse | Risk Intelligence</title><style>{CSS}</style></head><body>"
        '<aside><div class="brand">◈ &nbsp;Fraud AI<br>Lakehouse<small>RISK INTELLIGENCE</small></div>'
        f'<nav>{nav}</nav><div class="bottom"><small>Databricks · Unity Catalog<br>Snapshot of {generated}</small>'
        "</div></aside><main>"
        f'<div class="top"><span><span class="badge">EVALUATION SNAPSHOT</span>{generated} · Not live monitoring</span>'
        '<button id="theme"></button></div>'
        f"{overview(d)}{triage(d)}{disputes(d)}{guide(d | {'generated': generated})}"
        "<footer>Generated by dashboards/report/build_report.py from the same SQL as the AI/BI dashboard "
        f"(dashboards/queries.py), run on the warehouse on {generated}. Model metrics use the out-of-time test "
        "window only.</footer>"
        f"</main><script>{JS}</script></body></html>\n"
    )


NEEDED = [
    "cmp",
    "cmp_daily",
    "scorecard",
    "daily",
    "reasons",
    "dq",
    "llm_cmp",
    "llm_actions",
    "llm_runs",
    "disp_kpi",
    "disp_claims",
    "disp_eval",
]


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("--warehouse-id", required=True)
    a.add_argument("--profile", help="Databricks CLI profile (default: the CLI's own default)")
    a.add_argument("--out", type=Path, default=OUT)
    args = a.parse_args()
    data = {name: run_sql(DATASETS[name][1], args.warehouse_id, args.profile) for name in NEEDED}
    data |= {name: run_sql(sql, args.warehouse_id, args.profile) for name, sql in EXTRA.items()}
    generated = datetime.now(UTC).strftime("%b %d, %Y").replace(" 0", " ")
    args.out.write_text(render(data, generated))
    print(f"wrote {args.out} ({args.out.stat().st_size / 1e3:.0f} KB)")


if __name__ == "__main__":
    main()
