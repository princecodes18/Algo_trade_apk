// Markets page: "Since the open" chart. Each F&O stock's move from its open, minute by minute,
// with Nifty 50 as the reference line. Display only.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const el = $("mk-so-chart");
  const LWC = window.LightweightCharts;
  if (!el || !LWC) return;
  const RESEARCH = $("mk-app").dataset.researchUrl;
  const LIVE_MS = 30000, FILL_MS = 15000;
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const fmt = (v, scale) => (v === null || v === undefined ? "—"
    : scale === "norm" ? `${v > 0 ? "+" : ""}${v.toFixed(1)}×` : `${v > 0 ? "+" : ""}${v.toFixed(2)}%`);
  const rgba = (hex, a) => {
    const h = hex.replace("#", "");
    const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
  };

  let show = "ends", scale = "pct", session = null, data = null, timer = null, hover = null;
  const lines = new Map(); // sym -> { series, color, width }
  let niftyLine = null;

  const themed = () => ({ // colours from the current theme's tokens
    layout: { background: { color: "transparent" }, textColor: css("--muted"), fontFamily: css("--font") },
    grid: { vertLines: { visible: false }, horzLines: { color: css("--border") } },
    rightPriceScale: { borderColor: css("--border") },
    timeScale: { borderColor: css("--border"), timeVisible: true, secondsVisible: false },
  });
  const chart = LWC.createChart(el, {
    autoSize: true,
    ...themed(),
    crosshair: { mode: 0 },
    localization: { priceFormatter: (v) => fmt(v, scale) },
  });

  // ------------------------------------------------------------ helpers
  const valueOf = (s, v) => (scale === "norm" ? (s.vol ? v / s.vol : null) : v);
  function ranked() {
    const xs = (data.series || []).map((s) => ({ ...s, now: valueOf(s, s.pct) })).filter((s) => s.now !== null);
    xs.sort((a, b) => b.now - a.now);
    if (show === "strong") return xs.slice(0, 20);
    if (show === "weak") return xs.slice(-20).reverse();
    if (show === "all") return xs;
    return xs.length <= 20 ? xs : [...xs.slice(0, 10), ...xs.slice(-10).reverse()];
  }
  function styleFor(s, i, n) {
    if (show === "all") return { color: rgba(s.now >= 0 ? css("--pos") : css("--neg"), 0.35), width: 1 };
    const a = 0.95 - (0.55 * Math.min(i, n - 1)) / Math.max(n - 1, 1);
    return { color: rgba(s.now >= 0 ? css("--pos") : css("--neg"), a), width: i < 3 ? 2 : 1 };
  }
  function applyHover() {
    lines.forEach((l, sym) => {
      const on = !hover || hover === sym;
      l.series.applyOptions({ color: on ? (hover ? rgba(l.base, 1) : l.color) : rgba(l.base, 0.08), lineWidth: hover === sym ? 3 : l.width });
    });
    if (niftyLine) niftyLine.applyOptions({ color: hover && hover !== "NIFTY" ? rgba(css("--text"), 0.2) : css("--text") });
    document.querySelectorAll("#mk-so-legend li").forEach((li) => li.classList.toggle("active", li.dataset.sym === hover));
  }

  // -------------------------------------------------------------- draw
  function draw(fit = false) {
    lines.forEach((l) => chart.removeSeries(l.series));
    lines.clear();
    if (niftyLine) { chart.removeSeries(niftyLine); niftyLine = null; }
    const picks = ranked();
    picks.forEach((s, i) => {
      const st = styleFor(s, i, picks.length);
      const series = chart.addSeries(LWC.LineSeries, {
        color: st.color, lineWidth: st.width, priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: show !== "all", title: "",
      });
      series.setData(s.points.map(([t, v]) => ({ time: t, value: valueOf(s, v) })));
      lines.set(s.sym, { series, color: st.color, width: st.width, base: s.now >= 0 ? css("--pos") : css("--neg"), meta: s });
    });
    if (scale === "pct" && (data.nifty || []).length) {
      niftyLine = chart.addSeries(LWC.LineSeries, {
        color: css("--text"), lineWidth: 2, lineStyle: 2, priceLineVisible: false, lastValueVisible: true, title: "NIFTY",
      });
      niftyLine.setData(data.nifty.map(([t, v]) => ({ time: t, value: v })));
    }
    if (fit && data.t_open && data.t_close) {
      chart.timeScale().setVisibleRange({ from: data.t_open, to: data.t_close });
    }
    legend(picks);
    applyHover();
  }
  function legend(picks, at = null) {
    const val = (sym, fallback) => {
      if (at === null) return fallback;
      const l = sym === "NIFTY" ? { series: niftyLine } : lines.get(sym);
      const p = l && l.series ? at.seriesData.get(l.series) : null;
      return p && p.value !== undefined ? p.value : null;
    };
    const nLast = (data.nifty || []).length ? data.nifty[data.nifty.length - 1][1] : null;
    const rows = [];
    if (niftyLine) rows.push(`<li data-sym="NIFTY" class="mk-so-nifty"><span class="mk-so-sw" style="background:${css("--text")}"></span><strong>NIFTY 50</strong><span class="num">${fmt(val("NIFTY", nLast), "pct")}</span></li>`);
    picks.forEach((s) => {
      const l = lines.get(s.sym);
      rows.push(`<li data-sym="${esc(s.sym)}"><span class="mk-so-sw" style="background:${l.base}"></span>`
        + `<a href="${RESEARCH}?sym=${encodeURIComponent(s.sym)}" title="${esc(s.name)}">${esc(s.sym)}</a>`
        + `<span class="num ${s.now >= 0 ? "pos" : "neg"}">${fmt(val(s.sym, s.now), scale)}</span></li>`);
    });
    $("mk-so-legend").innerHTML = show === "all" && picks.length > 40
      ? (rows[0] && niftyLine ? rows[0] : "") + `<li class="muted small">${picks.length} stocks drawn. Hover a line to see which one.</li>`
      : rows.join("");
  }
  let legendPicks = [];
  chart.subscribeCrosshairMove((p) => {
    if (!data) return;
    if (show === "all") {
      // name the line nearest the cursor
      let best = null, gap = Infinity;
      if (p.point && p.time) {
        lines.forEach((l, sym) => {
          const v = p.seriesData.get(l.series);
          if (!v) return;
          const y = l.series.priceToCoordinate(v.value);
          if (y !== null && Math.abs(y - p.point.y) < gap) { gap = Math.abs(y - p.point.y); best = sym; }
        });
      }
      const next = gap < 12 ? best : null;
      if (next !== hover) { hover = next; applyHover(); }
      $("mk-so-pick").textContent = hover ? `${hover}: ${fmt(p.seriesData.get(lines.get(hover).series).value, scale)}` : "";
      return;
    }
    legendPicks = legendPicks.length ? legendPicks : ranked();
    legend(legendPicks, p.time ? p : null);
    applyHover();
  });
  el.addEventListener("click", () => { if (show === "all" && hover && hover !== "NIFTY") window.location.href = `${RESEARCH}?sym=${encodeURIComponent(hover)}`; });
  $("mk-so-legend").addEventListener("mouseover", (e) => {
    const li = e.target.closest("li[data-sym]");
    const sym = li ? li.dataset.sym : null;
    if (sym !== hover) { hover = sym; applyHover(); }
  });
  $("mk-so-legend").addEventListener("mouseleave", () => { hover = null; applyHover(); });

  // -------------------------------------------------------------- data
  function merge(inc) {
    const by = new Map(data.series.map((s) => [s.sym, s]));
    (inc.series || []).forEach((s) => {
      const cur = by.get(s.sym);
      if (!cur) { by.set(s.sym, s); return; }
      const pts = new Map(cur.points.map((p) => [p[0], p[1]]));
      s.points.forEach(([t, v]) => pts.set(t, v));
      cur.points = [...pts.entries()].sort((a, b) => a[0] - b[0]);
      cur.pct = s.pct;
      cur.vol = s.vol;
    });
    data.series = [...by.values()];
    const np = new Map((data.nifty || []).map((p) => [p[0], p[1]]));
    (inc.nifty || []).forEach(([t, v]) => np.set(t, v));
    data.nifty = [...np.entries()].sort((a, b) => a[0] - b[0]);
    Object.assign(data, { last_t: inc.last_t, backfill: inc.backfill, live: inc.live, error: inc.error, sessions: inc.sessions });
  }
  function note() {
    const b = data.backfill || {}, n = (data.series || []).length;
    const parts = [];
    if (b.running) parts.push(`Filling in the day from NSE: ${b.done} of ${b.total} stocks`);
    if (data.error) parts.push(`NSE: ${data.error}`);
    if (scale === "norm") {
      const ok = data.series.filter((s) => s.vol).length;
      parts.push(`Normal moves: the move since the open divided by NSE's daily volatility for the stock (${ok} of ${n} have a figure). Nifty has none, so its line is hidden.`);
    }
    $("mk-so-note").textContent = parts.join(" · ");
    $("mk-so-count").textContent = n || "—";
    $("mk-so-state").innerHTML = data.live ? '<span class="badge badge-on">live</span>' : `<span class="badge badge-off">${esc(data.session || "")}</span>`;
    const sel = $("mk-so-day");
    const days = data.sessions || [];
    if (sel.options.length !== days.length || [...sel.options].some((o, i) => o.value !== days[i])) {
      sel.innerHTML = days.map((d, i) => `<option value="${esc(d)}">${i === 0 ? `${esc(d)} (latest)` : esc(d)}</option>`).join("");
    }
    sel.value = session || days[0] || "";
    sel.hidden = days.length < 2;
  }
  async function load(full) {
    clearTimeout(timer);
    const q = new URLSearchParams();
    if (session) q.set("session", session);
    if (!full && data && data.last_t) q.set("since", String(data.last_t - 1));
    let next = null;
    try {
      const r = await fetch(`/api/markets/since-open?${q}`, { cache: "no-store" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
      // A backfill (rev) or a new session changes earlier minutes too: fetch everything again.
      if (!full && data && (d.rev !== data.rev || d.session !== data.session)) return load(true);
      const fresh = full || !data;
      if (fresh) data = d; else merge(d);
      legendPicks = [];
      draw(fresh);
      note();
      $("mk-so-empty").hidden = (data.series || []).length > 0;
      if (!session) next = data.live ? LIVE_MS : (data.backfill || {}).running ? FILL_MS : null;
    } catch (e) {
      $("mk-so-note").textContent = e.message;
      next = LIVE_MS;
    }
    if (next) timer = setTimeout(() => load(false), next);
  }

  // ----------------------------------------------------------- controls
  const seg = (attr, set) => document.querySelectorAll(`[${attr}]`).forEach((b) => b.addEventListener("click", () => {
    set(b.getAttribute(attr));
    document.querySelectorAll(`[${attr}]`).forEach((x) => { x.classList.toggle("active", x === b); x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
    hover = null;
    legendPicks = [];
    if (data) { draw(); note(); }
  }));
  seg("data-so-show", (v) => { show = v; $("mk-so-pick").textContent = ""; });
  seg("data-so-scale", (v) => { scale = v; chart.applyOptions({ localization: { priceFormatter: (x) => fmt(x, scale) } }); });
  $("mk-so-day").addEventListener("change", (e) => {
    const days = data ? data.sessions || [] : [];
    session = e.target.value === days[0] ? null : e.target.value;
    data = null;
    load(true);
  });
  document.addEventListener("themechange", () => { chart.applyOptions(themed()); if (data) draw(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && data && data.live && !session) load(false); });
  load(true);
})();
