/* Interactive report engine: filters, cross-filtering on click, tooltips and themes over small embedded datasets.
 *
 * A report supplies DATA (columnar datasets) and SPEC (pages with filters, KPIs, charts and custom blocks).
 * The core (filtering and measures) has no DOM, so build_report.py runs it in Node to check that the default view
 * reproduces the SQL numbers exactly. The UI part draws with Apache ECharts (Apache-2.0), embedded in the page.
 *
 * Cross-filtering works like Power BI: clicking a bar or a point filters every other visual of the page; the
 * clicked chart keeps all its categories and highlights the selection. Click again to clear, Ctrl/⌘-click to add.
 */
(function (root) {
  "use strict";

  // ── core ────────────────────────────────────────────────────────────────────────────────────────────────────
  function rows(ds) {
    if (ds._rows) return ds._rows;
    const n = ds.cols.length;
    // text columns may come dictionary-encoded (an index into ds.dicts[col]) to keep the page small
    const dicts = ds.cols.map((c) => (ds.dicts && ds.dicts[c]) || null);
    ds._rows = ds.rows.map((r) => {
      const o = {};
      for (let i = 0; i < n; i++) o[ds.cols[i]] = dicts[i] ? dicts[i][r[i]] : r[i];
      return o;
    });
    return ds._rows;
  }

  const sum = (rs, f) => rs.reduce((a, r) => a + (f(r) || 0), 0);
  const count = (rs, f) => rs.reduce((a, r) => a + (f(r) ? 1 : 0), 0);
  const ratio = (a, b) => (b ? a / b : null);

  function groupBy(rs, key, measures) {
    const out = new Map();
    for (const r of rs) {
      const k = r[key];
      if (!out.has(k)) out.set(k, []);
      out.get(k).push(r);
    }
    return [...out.entries()].map(([k, group]) => {
      const o = { key: k };
      for (const [name, f] of Object.entries(measures)) o[name] = f(group);
      return o;
    });
  }

  function defaults(page) {
    const state = {};
    for (const f of page.filters || []) {
      if (f.type === "range") state[f.id] = { from: null, to: null };
      else state[f.id] = new Set(f.default || []);
    }
    return state;
  }

  function isActive(f, v) {
    return f.type === "range" ? Boolean(v.from || v.to) : v.size > 0;
  }

  /* Rows of a dataset for one visual: every active filter on that dataset applies, except the visual's own
   * cross-filter dimension (so it can show the other categories) and the filters it ignores; a filter with a
   * scope applies only to the visuals listed in it. `override` replaces a filter's value (e.g. another window). */
  function filtered(data, page, state, dataset, visual, override) {
    const ignore = new Set([...(visual.ignore || []), visual.cross].filter(Boolean));
    // an override always wins: a value replaces the filter (a visual that ignores the window filter can still
    // ask for one window), null removes it (like DAX REMOVEFILTERS); otherwise a filter applies when it is
    // active, not ignored by the visual and in scope for it
    const active = (page.filters || []).filter(
      (f) =>
        f.datasets.includes(dataset) &&
        (override && f.id in override
          ? override[f.id] !== null
          : !ignore.has(f.id) && (!f.scope || f.scope.includes(visual.id)) && isActive(f, state[f.id]))
    );
    const all = rows(data.datasets[dataset]);
    if (!active.length) return all;
    return all.filter((r) =>
      active.every((f) => {
        const v = override && f.id in override ? override[f.id] : state[f.id];
        const x = r[f.col];
        if (f.type === "range") return (!v.from || x >= v.from) && (!v.to || x <= v.to);
        return (v instanceof Set ? v : new Set(v)).has(x);
      })
    );
  }

  function getter(data, page, state, visual) {
    const get = (dataset, override) => filtered(data, page, state, dataset, visual, override);
    get.state = state; // KPIs that compare periods need the selected values (e.g. the year for YoY)
    return get;
  }

  // ── formatting ──────────────────────────────────────────────────────────────────────────────────────────────
  const fmt = {
    money(v) {
      if (v == null) return "—";
      const a = Math.abs(v);
      if (a >= 1e9) return `$${(v / 1e9).toFixed(1)}B`;
      if (a >= 1e6) return `$${(v / 1e6).toFixed(1)}M`;
      if (a >= 1e3) return `$${(v / 1e3).toFixed(a < 1e4 ? 2 : 1)}K`; // $1.99K, $15.7K
      return `$${v.toFixed(0)}`;
    },
    pct(v, d = 1) {
      return v == null ? "—" : v === 0 ? "0%" : `${(v * 100).toFixed(d)}%`;
    },
    int(v) {
      return v == null ? "—" : Math.round(v).toLocaleString("en-US");
    },
    compact(v) {
      if (v == null) return "—";
      const a = Math.abs(v);
      if (a >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
      if (a >= 1e4) return `${(v / 1e3).toFixed(1)}K`;
      return Math.round(v).toLocaleString("en-US");
    },
    rel(v, base) {
      if (v == null || !base) return "—";
      const c = v / base - 1;
      return `${c >= 0 ? "↑" : "↓"} ${Math.abs(c * 100).toFixed(1)}%`;
    },
    pts(v, base) {
      if (v == null || base == null) return "—";
      const d = (v - base) * 100;
      return `${d >= 0 ? "↑" : "↓"} ${Math.abs(d).toFixed(1)} pp`;
    },
  };

  function spark(vals) {
    const v = vals.filter((x) => x != null);
    if (v.length < 2) return "";
    const lo = Math.min(...v), hi = Math.max(...v), span = hi - lo || 1;
    const pts = v.map((x, i) => `${((i * 260) / (v.length - 1)).toFixed(1)},${(4 + ((hi - x) / span) * 44).toFixed(1)}`).join(" ");
    return `<svg class="spark" viewBox="0 0 260 52" preserveAspectRatio="none" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="var(--accent)" stroke-width="2.5" vector-effect="non-scaling-stroke"/></svg>`;
  }

  const core = { rows, sum, count, ratio, groupBy, defaults, filtered, getter, fmt, spark };

  // ── UI ──────────────────────────────────────────────────────────────────────────────────────────────────────
  function mount(DATA, SPEC) {
    const doc = document;
    const css = (name) => getComputedStyle(doc.body).getPropertyValue(`--${name}`).trim();
    const charts = {};
    const state = {};
    for (const [id, page] of Object.entries(SPEC.pages)) state[id] = defaults(page);

    function values(page, f) {
      if (f.values) return f.values;
      const seen = new Set();
      for (const ds of f.datasets) for (const r of rows(DATA.datasets[ds])) seen.add(r[f.col]);
      return [...seen].filter((v) => v != null).sort();
    }

    function label(f, v) {
      return f.labels && f.labels[v] ? f.labels[v] : String(v);
    }

    function filterBar(pageId) {
      const page = SPEC.pages[pageId];
      const bar = doc.querySelector(`#${pageId} .filters`);
      if (!bar || !page.filters) return;
      const st = state[pageId];
      const controls = page.filters
        .filter((f) => !f.hidden)
        .map((f) => {
          if (f.type === "range") {
            const all = f.datasets.flatMap((ds) => rows(DATA.datasets[ds]).map((r) => r[f.col])).sort();
            const v = st[f.id];
            return `<label class="fl range"><span>${f.label}</span>
              <input type="date" data-f="${f.id}" data-end="from" min="${all[0]}" max="${all[all.length - 1]}" value="${v.from || ""}">
              <i>–</i><input type="date" data-f="${f.id}" data-end="to" min="${all[0]}" max="${all[all.length - 1]}" value="${v.to || ""}"></label>`;
          }
          const sel = st[f.id];
          const text = sel.size === 0 ? "All" : sel.size === 1 ? label(f, [...sel][0]) : `${sel.size} selected`;
          const opts = values(page, f)
            .map(
              (v) =>
                `<label class="opt"><input type="${f.single ? "radio" : "checkbox"}" name="${pageId}-${f.id}" data-f="${f.id}" value="${String(v)}"${sel.has(v) ? " checked" : ""}>${label(f, v)}</label>`
            )
            .join("");
          return `<div class="fl dd"><button class="ddb" data-dd="${f.id}"><span>${f.label}</span><b>${text}</b></button>
            <div class="ddp" data-p="${f.id}">${f.single ? "" : `<button class="opt all" data-all="${f.id}">All</button>`}${opts}</div></div>`;
        })
        .join("");
      const chips = page.filters
        .filter((f) => isActive(f, st[f.id]))
        .map((f) => {
          const v = st[f.id];
          const text =
            f.type === "range" ? `${v.from || "…"} → ${v.to || "…"}` : [...v].map((x) => label(f, x)).join(", ");
          return `<span class="chip">${f.label}: ${text}<button data-clear="${f.id}" aria-label="Clear ${f.label}">✕</button></span>`;
        })
        .join("");
      bar.innerHTML = `<div class="controls">${controls}<button class="reset" data-reset="1">Reset filters</button></div>
        <div class="chips">${chips || '<span class="hint">Click a bar or a point to filter the page; Ctrl/⌘-click adds to the selection.</span>'}</div>`;
    }

    function setFilter(pageId, fid, value, multi) {
      const f = SPEC.pages[pageId].filters.find((x) => x.id === fid);
      const st = state[pageId];
      if (f.type === "range") {
        const same = st[fid].from === value && st[fid].to === value;
        st[fid] = same ? { from: null, to: null } : { from: value, to: value };
      } else {
        const s = st[fid];
        if (f.single) st[fid] = new Set(s.has(value) && !f.default ? [] : [value]);
        else if (multi) s.has(value) ? s.delete(value) : s.add(value);
        else if (s.size === 1 && s.has(value)) s.clear();
        else st[fid] = new Set([value]);
      }
      render(pageId);
    }

    function kpiHtml(k, r) {
      if (r.html) return r.html; // a report can draw its own card
      const spark = r.spark && r.spark.length > 1 ? core.spark(r.spark) : "";
      return `<span>${k.title}</span><strong>${r.value}</strong><div class="delta ${r.tone || ""}">${r.delta || ""}</div>
        <small>${r.note || ""}</small>${spark}${spark ? `<small>${k.sparkLabel || "daily"}</small>` : ""}`;
    }

    function chartOption(pageId, c, get) {
      const st = state[pageId];
      const built = c.build(get, core);
      const cats = built.categories;
      const catLabel = built.catLabel || c.catLabel;
      const catValue = built.catValue || c.catValue;
      const sel = c.cross && st[c.cross] instanceof Set ? st[c.cross] : null;
      const selRange = c.cross && st[c.cross] && !(st[c.cross] instanceof Set) ? st[c.cross] : null;
      const picked = (cat) =>
        sel ? sel.size === 0 || sel.has(catValue ? catValue(cat) : cat) : selRange ? !selRange.from || selRange.from === cat : true;
      const text = css("muted"), line = css("border");
      const horizontal = c.kind === "hbar";
      const catAxis = {
        type: "category",
        data: cats.map((x) => (catLabel ? catLabel(x) : x)),
        // few categories: show every label (wrapping long ones); many (days): let ECharts thin them out
        axisLabel: cats.length <= 12
          ? { color: text, fontSize: 11, interval: 0, width: horizontal ? 176 : Math.max(60, 520 / Math.max(cats.length, 1)), overflow: horizontal ? "truncate" : "break" }
          : { color: text, fontSize: 11, interval: "auto", hideOverlap: true },
        axisLine: { lineStyle: { color: line } },
        axisTick: { show: false },
        inverse: horizontal,
      };
      const valAxis = {
        type: "value",
        axisLabel: { color: text, fontSize: 11, formatter: (v) => (built.axisFmt || built.fmt || fmt.compact)(v) },
        splitLine: { lineStyle: { color: line } },
        max: built.max,
      };
      const series = built.series.map((s) => ({
        name: s.name,
        type: c.kind === "line" ? "line" : "bar",
        stack: built.stack ? "total" : undefined,
        smooth: false,
        showSymbol: c.kind === "line" && cats.length < 40,
        symbolSize: 6,
        barMaxWidth: 34,
        lineStyle: { width: 2.4 },
        data: s.data.map((v, i) => ({
          value: v,
          itemStyle: { color: css(s.colors ? s.colors[i] : s.color), opacity: picked(cats[i]) ? 1 : 0.28, borderRadius: horizontal ? [0, 3, 3, 0] : [3, 3, 0, 0] },
        })),
        itemStyle: { color: css(s.color) },
        emphasis: { focus: "none" },
        markArea: s.markArea
          ? { silent: true, itemStyle: { color: css("accent"), opacity: 0.07 }, label: { color: text, fontSize: 10 }, data: s.markArea }
          : undefined,
        label: built.labels
          ? { show: true, position: horizontal ? "right" : "top", color: css("text"), fontSize: 11, formatter: (p) => (built.fmt || fmt.compact)(p.value) }
          : undefined,
      }));
      return {
        animationDuration: 250,
        // ECharts 6 no longer reserves room for axis labels: leave space for the longest category name
        grid: {
          left: horizontal ? Math.min(190, 14 + 6.6 * Math.max(...cats.map((x) => String(catLabel ? catLabel(x) : x).length), 4)) : 56,
          right: horizontal ? 70 : 16, top: built.series.length > 1 ? 34 : 14, bottom: 26,
        },
        legend: built.series.length > 1 ? { top: 0, right: 0, textStyle: { color: text, fontSize: 11 }, itemWidth: 12, itemHeight: 8 } : undefined,
        tooltip: {
          trigger: "axis",
          axisPointer: { type: c.kind === "line" ? "line" : "shadow" },
          backgroundColor: css("surface"),
          borderColor: line,
          textStyle: { color: css("text"), fontSize: 12 },
          formatter: (ps) => {
            const i = ps[0].dataIndex;
            const head = `<b>${ps[0].axisValueLabel}</b>`;
            const body = ps
              .map((p) => `${p.marker}${p.seriesName}: <b>${(built.fmt || fmt.compact)(p.value)}</b>`)
              .join("<br>");
            const extra = built.tooltipExtra ? `<br><span style="color:${text}">${built.tooltipExtra(cats[i])}</span>` : "";
            const hint = c.cross ? `<br><span style="color:${text};font-size:11px">Click to filter the page</span>` : "";
            return `${head}<br>${body}${extra}${hint}`;
          },
        },
        xAxis: horizontal ? valAxis : catAxis,
        yAxis: horizontal ? catAxis : valAxis,
        series,
      };
    }

    function render(pageId) {
      const page = SPEC.pages[pageId];
      filterBar(pageId);
      for (const k of page.kpis || []) {
        const el = doc.getElementById(k.id);
        if (el) el.innerHTML = kpiHtml(k, k.compute(getter(DATA, page, state[pageId], k), core));
      }
      for (const b of page.blocks || []) {
        const el = doc.getElementById(b.id);
        if (el) el.innerHTML = b.render(getter(DATA, page, state[pageId], b), core);
      }
      for (const c of page.charts || []) {
        const el = doc.getElementById(c.id);
        if (!el) continue;
        let ch = charts[c.id];
        if (!ch) {
          ch = charts[c.id] = root.echarts.init(el, null, { renderer: "svg" });
          if (c.cross)
            // a click anywhere in a category's band (not only on the bar) selects it, as in Power BI
            ch.getZr().on("click", (e) => {
              const px = [e.offsetX, e.offsetY];
              if (!ch.containPixel("grid", px)) return;
              const built = c.build(getter(DATA, page, state[pageId], c), core);
              const at = ch.convertFromPixel({ seriesIndex: 0 }, px);
              const i = Math.round(c.kind === "hbar" ? at[1] : at[0]);
              const cat = built.categories[i];
              if (cat === undefined) return;
              const ev = e.event || {};
              const value = built.catValue || c.catValue ? (built.catValue || c.catValue)(cat) : cat;
              setFilter(pageId, c.cross, value, ev.ctrlKey || ev.metaKey || ev.shiftKey);
            });
        }
        ch.setOption(chartOption(pageId, c, getter(DATA, page, state[pageId], c)), true);
      }
    }

    function resizeAll() {
      for (const ch of Object.values(charts)) ch.resize();
    }

    doc.addEventListener("click", (e) => {
      const t = e.target;
      const page = t.closest && t.closest(".page");
      if (!page) {
        doc.querySelectorAll(".ddp.open").forEach((p) => p.classList.remove("open"));
        return;
      }
      const pageId = page.id;
      const dd = t.closest("[data-dd]");
      if (dd) {
        const p = page.querySelector(`[data-p="${dd.dataset.dd}"]`);
        const open = p.classList.contains("open");
        page.querySelectorAll(".ddp.open").forEach((x) => x.classList.remove("open"));
        if (!open) p.classList.add("open");
        return;
      }
      if (t.dataset.all) {
        state[pageId][t.dataset.all] = new Set();
        render(pageId);
        return;
      }
      if (t.dataset.clear) {
        const f = SPEC.pages[pageId].filters.find((x) => x.id === t.dataset.clear);
        state[pageId][f.id] = f.type === "range" ? { from: null, to: null } : new Set();
        render(pageId);
        return;
      }
      if (t.dataset.reset) {
        state[pageId] = defaults(SPEC.pages[pageId]);
        render(pageId);
        return;
      }
      if (!t.closest(".ddp")) page.querySelectorAll(".ddp.open").forEach((x) => x.classList.remove("open"));
    });

    doc.addEventListener("change", (e) => {
      const t = e.target;
      const page = t.closest && t.closest(".page");
      if (!page || !t.dataset.f) return;
      const pageId = page.id;
      const f = SPEC.pages[pageId].filters.find((x) => x.id === t.dataset.f);
      if (f.type === "range") {
        state[pageId][f.id][t.dataset.end] = t.value || null;
      } else {
        const raw = t.value;
        const v = values(SPEC.pages[pageId], f).find((x) => String(x) === raw);
        const s = state[pageId][f.id];
        if (f.single) state[pageId][f.id] = new Set([v]);
        else t.checked ? s.add(v) : s.delete(v);
      }
      render(pageId);
      const p = page.querySelector(`[data-p="${f.id}"]`);
      if (p && !f.single && f.type !== "range") p.classList.add("open");
    });

    root.addEventListener("resize", resizeAll);
    return {
      render,
      renderAll() {
        for (const id of Object.keys(SPEC.pages)) if (!doc.getElementById(id).hidden) render(id);
      },
      show(id) {
        render(id);
        requestAnimationFrame(resizeAll);
      },
    };
  }

  root.ReportEngine = { core, mount };
  if (typeof module !== "undefined") module.exports = { core };
})(typeof window !== "undefined" ? window : globalThis);
