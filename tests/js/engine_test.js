// Engine core rules, run by tests/test_report.py through Node.
const assert = require("assert");
const { core } = require(process.argv[2]);
const data = { datasets: { tx: { cols: ["win", "band", "reason", "n"], rows: [
  ["test", 6, "Amount", 10], ["validation", 6, "Amount", 5], ["test", 1, "Hour of day", 100], ["train", 6, "n/a", 7],
] } } };
const page = { filters: [
  { id: "win", col: "win", datasets: ["tx"], default: ["test"] },
  { id: "band", col: "band", datasets: ["tx"] },
  { id: "reason", col: "reason", datasets: ["tx"], scope: ["alerts_chart"] },
] };
const n = (rs) => core.sum(rs, (r) => r.n);

// defaults: the window filter starts on test
let st = core.defaults(page);
assert.strictEqual(n(core.getter(data, page, st, { id: "kpi" })("tx")), 110);

// a visual's own cross-filter dimension does not filter it, so it keeps every category
st.band = new Set([6]);
assert.strictEqual(n(core.getter(data, page, st, { id: "kpi" })("tx")), 10);
assert.strictEqual(n(core.getter(data, page, st, { id: "band_chart", cross: "band" })("tx")), 110);

// regression: a visual that ignores the window filter still honours a window override and the other filters
const get = core.getter(data, page, st, { id: "scorecard", ignore: ["win"] });
assert.strictEqual(n(get("tx", { win: new Set(["test"]) })), 10);
assert.strictEqual(n(get("tx", { win: new Set(["validation"]) })), 5);
assert.strictEqual(n(get("tx")), 22);

// a scoped filter (top reason exists only for alerts) touches only the visuals in its scope
st = core.defaults(page);
st.reason = new Set(["Amount"]);
assert.strictEqual(n(core.getter(data, page, st, { id: "kpi" })("tx")), 110);
assert.strictEqual(n(core.getter(data, page, st, { id: "alerts_chart" })("tx")), 10);

// formatting shared with the Python side
assert.strictEqual(core.fmt.rel(173259950.77, 487753850.13), "↓ 64.5%");
assert.strictEqual(core.fmt.pts(0.9348, 0.8165), "↑ 11.8 pp");
assert.strictEqual(core.fmt.pct(0), "0%");
console.log("ok");
// an override with null removes a filter, like DAX REMOVEFILTERS
{
  const st2 = core.defaults(page);
  st2.band = new Set([6]);
  const g = core.getter(data, page, st2, { id: "kpi" });
  assert.strictEqual(n(g("tx", { win: null })), 22);
  assert.strictEqual(n(g("tx", { win: null, band: null })), 122);
}
console.log("ok (null override)");
// dictionary-encoded text columns decode to their values
{
  const ds = { cols: ["country", "n"], dicts: { country: ["Germany", "Online"] }, rows: [[1, 3], [0, 2]] };
  assert.deepStrictEqual(core.rows(ds), [{ country: "Online", n: 3 }, { country: "Germany", n: 2 }]);
}
console.log("ok (dicts)");
