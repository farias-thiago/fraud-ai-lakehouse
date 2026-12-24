/* Pages of the Risk Intelligence report: filters, KPIs, charts and blocks over the embedded datasets.
 *   tx      transaction cube: day × window × type × amount band × top reason × alert × fraud × rule → n, amount
 *   triage  one row per triaged alert of the test window, every prompt version
 *   msg     one row per customer message (latest extraction prompt), with its match and fraud-report status
 *   evalc   extraction errors against the synthetic ground truth: prompt × field × language → n, errors
 * Every KPI returns `raw` values; build_report.py checks the default view against SQL before writing the page. */
function makeSpec(DATA, E) {
  const { sum, count, ratio, groupBy, fmt } = E;
  const REVIEW_COST = 25;
  const BANDS = { 1: "< $1K", 2: "$1K–10K", 3: "$10K–100K", 4: "$100K–1M", 5: "$1M–10M", 6: "≥ $10M" };
  const WINDOWS = { train: "Train", validation: "Validation", test: "Test" };
  const test = DATA.static.windows.test;

  // measures on transaction-cube rows
  const fraudValue = (rs) => sum(rs, (r) => (r.fraud ? r.amount : 0));
  const alerts = (rs, who) => sum(rs, (r) => (r[who] ? r.n : 0));
  const caughtValue = (rs, who) => sum(rs, (r) => (r.fraud && r[who] ? r.amount : 0));
  const cost = (rs, who) => sum(rs, (r) => (r.fraud && !r[who] ? r.amount : 0)) + REVIEW_COST * alerts(rs, who);
  const recall = (rs, who) => ratio(sum(rs, (r) => (r.fraud && r[who] ? r.n : 0)), sum(rs, (r) => (r.fraud ? r.n : 0)));
  const precision = (rs, who) => ratio(sum(rs, (r) => (r.fraud && r[who] ? r.n : 0)), alerts(rs, who));
  const byDay = (rs, f) => groupBy(rs, "day", { v: f }).sort((a, b) => (a.key < b.key ? -1 : 1)).map((g) => g.v);
  const tone = (better) => (better ? "good" : "warn");
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const dayLabel = (iso) => `${MONTHS[Number(iso.slice(5, 7)) - 1]} ${Number(iso.slice(8, 10))}`;

  const txFilters = [
    { id: "day", label: "Date", type: "range", col: "day", datasets: ["tx"] },
    { id: "win", label: "Window", col: "win", datasets: ["tx"], default: ["test"], values: ["train", "validation", "test"], labels: WINDOWS },
    { id: "type", label: "Type", col: "type", datasets: ["tx"] },
    { id: "band", label: "Amount", col: "band", datasets: ["tx"], values: [1, 2, 3, 4, 5, 6], labels: BANDS },
    // a top SHAP reason exists only for alerts, so it filters the alert visuals and nothing else
    { id: "reason", label: "Top reason", col: "reason", datasets: ["tx"], scope: ["c_reason", "c_type"],
      values: DATA.static.reasons },
  ];

  const overview = {
    filters: txFilters,
    kpis: [
      {
        id: "k_cost", title: "Expected cost", sparkLabel: "daily, filtered",
        compute(get) {
          const rs = get("tx"), val = get("tx", { win: new Set(["validation"]) });
          const m = cost(rs, "alert"), r = cost(rs, "rule");
          return { raw: { model: m, rule: r }, value: fmt.money(m), delta: `${fmt.rel(m, r)} vs rule`, tone: tone(m < r),
                   note: `Rule: ${fmt.money(r)} · Validation: ${fmt.money(cost(val, "alert"))}`, spark: byDay(rs, (g) => cost(g, "alert")) };
        },
      },
      {
        id: "k_caught", title: "Fraud value caught", sparkLabel: "daily, filtered",
        compute(get) {
          const rs = get("tx"), val = get("tx", { win: new Set(["validation"]) });
          const fv = fraudValue(rs), m = ratio(caughtValue(rs, "alert"), fv), r = ratio(caughtValue(rs, "rule"), fv);
          return { raw: { model: m, rule: r }, value: fmt.pct(m), delta: `${fmt.pts(m, r)} vs rule`, tone: tone(m > r),
                   note: `Rule: ${fmt.pct(r)} · Validation: ${fmt.pct(ratio(caughtValue(val, "alert"), fraudValue(val)))}`,
                   spark: byDay(rs, (g) => ratio(caughtValue(g, "alert"), fraudValue(g))) };
        },
      },
      {
        id: "k_alerts", title: "Alerts raised", sparkLabel: "daily, filtered",
        compute(get) {
          const rs = get("tx"), val = get("tx", { win: new Set(["validation"]) });
          const m = alerts(rs, "alert"), r = alerts(rs, "rule");
          return { raw: { model: m, rule: r }, value: fmt.int(m), delta: `${fmt.rel(m, r)} vs rule`, tone: m > r ? "warn" : "good",
                   note: `Rule: ${fmt.int(r)} · Validation: ${fmt.int(alerts(val, "alert"))}`, spark: byDay(rs, (g) => alerts(g, "alert")) };
        },
      },
    ],
    charts: [
      {
        id: "c_cost", kind: "hbar",
        build(get) {
          const rs = get("tx");
          return { categories: ["Champion model", "Full-balance rule"], fmt: fmt.money, labels: true,
                   series: [{ name: "Expected cost", color: "accent", colors: ["accent", "mutedbar"], data: [cost(rs, "alert"), cost(rs, "rule")] }] };
        },
      },
      {
        id: "c_quality", kind: "hbar",
        build(get) {
          const rs = get("tx");
          return { categories: ["Recall", "Precision"], fmt: fmt.pct, max: 1, labels: true,
                   series: [{ name: "Model", color: "accent", data: [recall(rs, "alert"), precision(rs, "alert")] },
                            { name: "Rule", color: "mutedbar", data: [recall(rs, "rule"), precision(rs, "rule")] }] };
        },
      },
      {
        id: "c_flags", kind: "line", cross: "day", ignore: ["win"],
        build(get) {
          const g = groupBy(get("tx"), "day", { fraud: (rs) => sum(rs, (r) => (r.fraud ? r.n : 0)),
                                                caught: (rs) => sum(rs, (r) => (r.fraud && r.alert ? r.n : 0)) })
            .sort((a, b) => (a.key < b.key ? -1 : 1));
          return { categories: g.map((x) => x.key), fmt: fmt.int, catLabel: dayLabel,
                   tooltipExtra: (d) => (d >= test.first_day && d <= test.last_day ? "out-of-time test window" : ""),
                   series: [{ name: "Fraud cases", color: "mutedbar", data: g.map((x) => x.fraud),
                              markArea: [[{ name: "test", xAxis: dayLabel(test.first_day) }, { xAxis: dayLabel(test.last_day) }]] },
                            { name: "Flagged by the model", color: "accent", data: g.map((x) => x.caught) }] };
        },
      },
      {
        id: "c_band", kind: "column", cross: "band",
        build(get) {
          const g = groupBy(get("tx"), "band", { fv: fraudValue, m: (rs) => caughtValue(rs, "alert"), r: (rs) => caughtValue(rs, "rule") })
            .sort((a, b) => a.key - b.key);
          const cats = g.map((x) => x.key);
          return { categories: cats, catLabel: (k) => BANDS[k], fmt: fmt.money,
                   tooltipExtra: (k) => { const x = g.find((y) => y.key === k);
                     return x && x.fv ? `share caught · model ${fmt.pct(x.m / x.fv)}, rule ${fmt.pct(x.r / x.fv)}` : ""; },
                   series: [{ name: "Caught by the model", color: "accent", data: g.map((x) => x.m) },
                            { name: "Caught by the rule", color: "mutedbar", data: g.map((x) => x.r) }] };
        },
      },
      {
        id: "c_reason", kind: "hbar", cross: "reason",
        build(get) {
          const g = groupBy(get("tx").filter((r) => r.alert), "reason", { n: (rs) => sum(rs, (r) => r.n),
                                                                            fr: (rs) => sum(rs, (r) => (r.fraud ? r.n : 0)) })
            .sort((a, b) => b.n - a.n);
          return { categories: g.map((x) => x.key), fmt: fmt.int, labels: true,
                   tooltipExtra: (k) => { const x = g.find((y) => y.key === k); return `${fmt.pct(x.fr / x.n)} of these alerts are fraud`; },
                   series: [{ name: "Alerts", color: "accent", data: g.map((x) => x.n) }] };
        },
      },
      {
        id: "c_type", kind: "column", cross: "type",
        build(get) {
          const g = groupBy(get("tx").filter((r) => r.alert), "type", { n: (rs) => sum(rs, (r) => r.n),
                                                                          fr: (rs) => sum(rs, (r) => (r.fraud ? r.n : 0)) })
            .sort((a, b) => b.n - a.n);
          return { categories: g.map((x) => x.key), fmt: fmt.int,
                   tooltipExtra: (k) => { const x = g.find((y) => y.key === k); return `precision ${fmt.pct(x.fr / x.n)}`; },
                   series: [{ name: "Alerts", color: "accent", data: g.map((x) => x.n) },
                            { name: "Alerts that are fraud", color: "mutedbar", data: g.map((x) => x.fr) }] };
        },
      },
    ],
    blocks: [
      {
        id: "b_scorecard", ignore: ["win"],
        render(get) {
          const w = (name) => get("tx", { win: new Set([name]) });
          const t = w("test"), v = w("validation");
          const row = (label, f) => `<tr><td>${label}</td>${[t, v].map((rs) => `<td>${f(rs, "alert")}</td><td>${f(rs, "rule")}</td>`).join("")}</tr>`;
          return `<div class="tablewrap"><table><thead><tr><th>Metric</th><th>Model · test</th><th>Rule · test</th><th>Model · validation</th><th>Rule · validation</th></tr></thead><tbody>
            ${row("Expected cost", (rs, who) => fmt.money(cost(rs, who)))}
            ${row("Fraud value caught", (rs, who) => fmt.pct(ratio(caughtValue(rs, who), fraudValue(rs))))}
            ${row("Recall (frauds flagged)", (rs, who) => fmt.pct(recall(rs, who)))}
            ${row("Precision (alerts that are fraud)", (rs, who) => fmt.pct(precision(rs, who)))}
            ${row("Alerts", (rs, who) => fmt.int(alerts(rs, who)))}</tbody></table></div>`;
        },
      },
    ],
  };

  // ── LLM triage ──
  const RISK = ["LOW", "MEDIUM", "HIGH", "CRITICAL"];
  const ACTION = ["BLOCK_AND_CONTACT_CUSTOMER", "HOLD_FOR_REVIEW", "MONITOR", "RELEASE"];
  const MATCH_LABELS = { EXACT: "Exact", PARTIAL: "Partial", CUSTOMER_ONLY: "Customer only", NO_MATCH: "No match", "N/A": "Not a dispute" };
  const MATCH_ORDER = ["EXACT", "PARTIAL", "CUSTOMER_ONLY", "NO_MATCH", "N/A"];
  const pretty = (s) => s.replaceAll("_", " ").toLowerCase().replace(/^./, (c) => c.toUpperCase()).replace(" and ", " & ");
  const released = (rs) => {
    const k = count(rs, (r) => r.action === "RELEASE");
    const llm = sum(rs, (r) => (r.action === "RELEASE" ? r.fraud * r.amount : 0));
    const low = [...rs].sort((a, b) => a.score - b.score || a.amount - b.amount).slice(0, k);
    return { k, llm, score: sum(low, (r) => r.fraud * r.amount), share: ratio(k, rs.length) };
  };
  const triage = {
    filters: [
      { id: "prompt", label: "Prompt", col: "prompt", datasets: ["triage"], single: true, default: [DATA.static.latest_prompt] },
      { id: "risk", label: "Risk level", col: "risk", datasets: ["triage"], values: RISK },
      { id: "action", label: "Action", col: "action", datasets: ["triage"], values: ACTION, labels: Object.fromEntries(ACTION.map((a) => [a, pretty(a)])) },
      { id: "type", label: "Type", col: "type", datasets: ["triage"] },
      { id: "day", label: "Date", type: "range", col: "day", datasets: ["triage"] },
    ],
    kpis: [
      {
        id: "k_esc", title: "Fraud share · High + Critical",
        compute(get) {
          const rs = get("triage");
          const esc = rs.filter((r) => r.risk === "HIGH" || r.risk === "CRITICAL");
          const e = ratio(sum(esc, (r) => r.fraud), esc.length), a = ratio(sum(rs, (r) => r.fraud), rs.length);
          return { raw: { escalated: e, all: a }, value: fmt.pct(e), delta: `${fmt.pts(e, a)} vs all alerts`, tone: tone(e > a),
                   note: `All alerts: ${fmt.pct(a)} · ${fmt.int(esc.length)} escalated of ${fmt.int(rs.length)}` };
        },
      },
      {
        id: "k_rel", title: "Fraud value in released alerts",
        compute(get) {
          const x = released(get("triage"));
          return { raw: { llm: x.llm, score: x.score }, value: fmt.money(x.llm), delta: `${fmt.rel(x.llm, x.score)} vs score-only release`,
                   tone: tone(x.llm <= x.score), note: `${fmt.int(x.k)} released (${fmt.pct(x.share, 0)}) · same number by lowest score: ${fmt.money(x.score)}` };
        },
      },
      {
        id: "k_ground", title: "Ungrounded answers",
        compute(get) {
          const rs = get("triage");
          const u = ratio(sum(rs, (r) => r.ungrounded), rs.length), f = ratio(sum(rs, (r) => r.failed), rs.length);
          return { raw: { ungrounded: u, failed: f }, value: fmt.pct(u, u ? 2 : 0), delta: u ? `${fmt.int(sum(rs, (r) => r.ungrounded))} of ${fmt.int(rs.length)} answers` : `none in ${fmt.int(rs.length)} answers`,
                   tone: u ? "warn" : "good", note: `Failed calls: ${fmt.pct(f, f ? 2 : 0)}` };
        },
      },
    ],
    charts: [
      {
        id: "c_action", kind: "hbar", cross: "action",
        build(get) {
          const g = groupBy(get("triage"), "action", { n: (rs) => rs.length, s: (rs) => ratio(sum(rs, (r) => r.fraud), rs.length) });
          const cats = ACTION.filter((a) => g.some((x) => x.key === a));
          return { categories: cats, catLabel: pretty, fmt: fmt.pct, max: 1, labels: true,
                   tooltipExtra: (a) => `${fmt.int(g.find((x) => x.key === a).n)} alerts`,
                   series: [{ name: "Share that is fraud", color: "accent", data: cats.map((a) => g.find((x) => x.key === a).s) }] };
        },
      },
      {
        id: "c_risk", kind: "column", cross: "risk",
        build(get) {
          const g = groupBy(get("triage"), "risk", { n: (rs) => rs.length, f: (rs) => sum(rs, (r) => r.fraud) });
          const cats = RISK.filter((k) => g.some((x) => x.key === k));
          const at = (k) => g.find((x) => x.key === k);
          return { categories: cats, fmt: fmt.int, tooltipExtra: (k) => `${fmt.pct(at(k).f / at(k).n)} are fraud`,
                   series: [{ name: "Alerts", color: "accent", data: cats.map((k) => at(k).n) },
                            { name: "Of which fraud", color: "mutedbar", data: cats.map((k) => at(k).f) }] };
        },
      },
      {
        id: "c_released", kind: "hbar",
        build(get) {
          const x = released(get("triage"));
          return { categories: ["Released by the LLM", "Same number, lowest scores"], fmt: fmt.money, labels: true,
                   series: [{ name: "Fraud value let through", color: "accent", colors: ["accent", "mutedbar"], data: [x.llm, x.score] }] };
        },
      },
      {
        id: "c_prompt", kind: "column", cross: "prompt",
        build(get) {
          const g = groupBy(get("triage"), "prompt", { u: (rs) => ratio(sum(rs, (r) => r.ungrounded), rs.length), n: (rs) => rs.length })
            .sort((a, b) => (a.key < b.key ? -1 : 1));
          return { categories: g.map((x) => x.key), fmt: (v) => fmt.pct(v, 2), labels: true,
                   tooltipExtra: (k) => `${fmt.int(g.find((x) => x.key === k).n)} answers`,
                   series: [{ name: "Ungrounded answers", color: "accent", data: g.map((x) => x.u) }] };
        },
      },
    ],
    blocks: [{ id: "b_runs", render: () => DATA.static.runs_html }],
  };

  // ── disputes ──
  const disputes = {
    filters: [
      { id: "language", label: "Language", col: "language", datasets: ["msg", "evalc"] },
      { id: "claim", label: "Claim type", col: "claim", datasets: ["msg"], labels: Object.fromEntries(DATA.static.claims.map((c) => [c, pretty(c)])) },
      { id: "match", label: "Match", col: "match", datasets: ["msg"], values: MATCH_ORDER, labels: MATCH_LABELS },
      { id: "is_dispute", label: "Dispute", col: "is_dispute", datasets: ["msg"], values: [1, 0], labels: { 1: "Yes", 0: "No" } },
      { id: "day", label: "Received", type: "range", col: "day", datasets: ["msg"] },
    ],
    kpis: [
      {
        id: "k_match", title: "Transaction match rate",
        compute(get) {
          const d = get("msg").filter((r) => r.is_dispute);
          const m = count(d, (r) => r.match !== "NO_MATCH");
          return { raw: { matched: m, disputes: d.length }, value: fmt.pct(ratio(m, d.length)), delta: `${fmt.int(m)} of ${fmt.int(d.length)} disputes`,
                   tone: "good", note: "Matched by customer, date and amount" };
        },
      },
      {
        id: "k_disp", title: "Disputes extracted",
        compute(get) {
          const rs = get("msg"), d = sum(rs, (r) => r.is_dispute);
          return { raw: { disputes: d, messages: rs.length }, value: fmt.int(d), delta: `${fmt.pct(ratio(d, rs.length))} of messages`, tone: "good",
                   note: `${fmt.int(rs.length)} messages · ${fmt.pct(ratio(sum(rs, (r) => r.ungrounded), rs.length), 0)} ungrounded` };
        },
      },
      {
        id: "k_missed", title: "Reports the model missed",
        compute(get) {
          const rs = get("msg"), rep = sum(rs, (r) => r.report), miss = sum(rs, (r) => r.missed);
          return { raw: { missed: miss, reports: rep }, value: fmt.int(miss), delta: `${fmt.pct(ratio(miss, rep))} sent to investigation`,
                   tone: "warn", note: `${fmt.int(rep)} fraud reports in total` };
        },
      },
    ],
    charts: [
      {
        id: "c_claim", kind: "hbar", cross: "claim",
        build(get) {
          const g = groupBy(get("msg"), "claim", { n: (rs) => rs.length }).sort((a, b) => b.n - a.n);
          return { categories: g.map((x) => x.key), catLabel: pretty, fmt: fmt.int, labels: true,
                   series: [{ name: "Messages", color: "accent", data: g.map((x) => x.n) }] };
        },
      },
      {
        id: "c_lang", kind: "column", cross: "language",
        build(get) {
          const g = groupBy(get("msg"), "language", { n: (rs) => rs.length, d: (rs) => sum(rs, (r) => r.is_dispute) }).sort((a, b) => b.n - a.n);
          return { categories: g.map((x) => x.key), fmt: fmt.int,
                   series: [{ name: "Messages", color: "accent", data: g.map((x) => x.n) },
                            { name: "Of which disputes", color: "mutedbar", data: g.map((x) => x.d) }] };
        },
      },
      {
        id: "c_match", kind: "column", cross: "match",
        build(get) {
          const g = groupBy(get("msg"), "match", { n: (rs) => rs.length });
          const cats = MATCH_ORDER.filter((k) => g.some((x) => x.key === k)).concat(g.map((x) => x.key).filter((k) => !MATCH_ORDER.includes(k)));
          return { categories: cats, catLabel: (k) => MATCH_LABELS[k] || k, fmt: fmt.int, labels: true,
                   series: [{ name: "Messages", color: "accent", data: cats.map((k) => g.find((x) => x.key === k).n) }] };
        },
      },
      {
        id: "c_amount", kind: "hbar",
        build(get) {
          const rs = get("evalc").filter((r) => r.field === "Amount");
          const g = groupBy(rs, "prompt", { e: (x) => ratio(sum(x, (r) => r.errors), sum(x, (r) => r.n)) }).sort((a, b) => (a.key < b.key ? -1 : 1));
          return { categories: g.map((x) => x.key), fmt: (v) => fmt.pct(v, 2), labels: true,
                   catLabel: (k) => (k === "dispute-v2" ? "dispute-v2 · LLM converts" : k === "dispute-v3" ? "dispute-v3 · tested parser" : k),
                   series: [{ name: "Amount error rate", color: "accent", data: g.map((x) => x.e) }] };
        },
      },
    ],
    blocks: [
      {
        id: "b_fields",
        render(get) {
          const rs = get("evalc");
          const prompts = [...new Set(rs.map((r) => r.prompt))].sort();
          const fields = ["Amount", "Date", "Claim type"];
          const rate = (f, p) => { const x = rs.filter((r) => r.field === f && r.prompt === p); return fmt.pct(ratio(sum(x, (r) => r.errors), sum(x, (r) => r.n)), 2); };
          return `<div class="tablewrap"><table><thead><tr><th>Field</th>${prompts.map((p) => `<th>${p}</th>`).join("")}</tr></thead><tbody>
            ${fields.map((f) => `<tr><td>${f}</td>${prompts.map((p) => `<td>${rate(f, p)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
        },
      },
    ],
  };

  return { pages: { overview, triage, disputes } };
}
if (typeof module !== "undefined") module.exports = { makeSpec };
