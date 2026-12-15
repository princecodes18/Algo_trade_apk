// Research page: stock search with suggestions and the company note.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const root = $("rs-app");
  if (!root) return;
  const PAGE = root.dataset.page;
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const num = (x, d = 2) => (x === null || x === undefined ? "—" : Number(x).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const pct = (x) => (x === null || x === undefined ? "—" : `${x > 0 ? "+" : ""}${num(Math.abs(x) < 0.005 ? 0 : x)}%`);
  const cls = (x) => (x > 0 ? "pos" : x < 0 ? "neg" : "");

  // ------------------------------------------------------------ search
  const q = $("rs-q"), list = $("rs-suggest");
  let timer = null, picks = [], active = -1;
  function go(sym) { window.location.href = `${PAGE}?sym=${encodeURIComponent(sym.trim().toUpperCase())}`; }
  function show() {
    list.innerHTML = picks.map((p, i) => `<li role="option" id="rs-opt-${i}" class="${i === active ? "active" : ""}" data-sym="${esc(p.sym)}" aria-selected="${i === active}">`
      + `<strong>${esc(p.sym)}</strong> <span class="muted small">${esc(p.name || "")}${p.fno ? " · F&amp;O" : ""}</span></li>`).join("");
    list.hidden = !picks.length;
  }
  q.addEventListener("input", () => {
    clearTimeout(timer);
    const v = q.value.trim();
    if (v.length < 2) { picks = []; show(); return; }
    timer = setTimeout(async () => {
      try { picks = await (await fetch(`/api/research/search?q=${encodeURIComponent(v)}`)).json(); } catch (e) { picks = []; }
      active = -1; show();
    }, 200);
  });
  q.addEventListener("keydown", (e) => {
    if (!picks.length) return;
    if (e.key === "ArrowDown") { active = Math.min(picks.length - 1, active + 1); show(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { active = Math.max(0, active - 1); show(); e.preventDefault(); }
    else if (e.key === "Escape") { picks = []; show(); }
  });
  list.addEventListener("mousedown", (e) => { const li = e.target.closest("li"); if (li) go(li.dataset.sym); });
  $("rs-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const v = active >= 0 && picks[active] ? picks[active].sym : q.value;
    if (v.trim()) go(v);
  });

  // -------------------------------------------------------------- note
  function render(n) {
    const qt = n.quote || {};
    $("rs-note").hidden = false;
    $("rs-title").textContent = `${qt.name || n.sym} (${n.sym})`;
    $("rs-chart").innerHTML = window.ChartPopup ? window.ChartPopup.button(n.sym, qt.name) : "";
    $("rs-class").textContent = [qt.macro, qt.sector, qt.industry, qt.basic].filter(Boolean).join(" › ") + (qt.listed ? ` · listed ${qt.listed}` : "");
    $("rs-index").hidden = !qt.index;
    $("rs-index").textContent = qt.index || "";
    $("rs-ltp").textContent = `₹${num(qt.ltp)}`;
    $("rs-pct").innerHTML = `<span class="${cls(qt.pct)}">${pct(qt.pct)}</span>`;
    $("rs-asof").textContent = qt.as_of || "";
    const r52 = n.range52 || {};
    const peTxt = qt.pe ? `${num(qt.pe, 1)}${qt.sector_pe ? ` vs ${num(qt.sector_pe, 1)} sector` : ""}` : "—";
    $("rs-chips").innerHTML = [
      ["Market cap", `₹${num(qt.mcap_cr, 0)} cr`],
      ["P/E", peTxt],
      ["52-week range", `${num(qt.low52)} – ${num(qt.high52)}`],
      ["From 52w high / low", `${pct(r52.from_high)} / ${pct(r52.from_low)}`],
      ["Delivery (today)", qt.delivery_pct ? `${num(qt.delivery_pct, 1)}%` : "—"],
      ["Daily volatility (NSE)", qt.daily_vol ? `${num(qt.daily_vol)}%` : "—"],
    ].map(([k, v]) => `<div class="risk-status-chip"><dt>${k}</dt><dd>${v}</dd></div>`).join("");
    $("rs-summary").innerHTML = (n.summary || []).map((l) => `<li>${esc(l)}</li>`).join("");

    const res = n.results || [];
    $("rs-res-note").textContent = res.length ? `${res[res.length - 1].kind} · NSE filings` : "";
    const top = Math.max(...res.map((r) => r.income || 0), 1);
    $("rs-results").innerHTML = res.slice().reverse().map((r) => `<tr><td>${esc(r.label)}${r.kind === "Standalone" ? ' <span class="muted small">standalone</span>' : ""}</td>`
      + `<td class="num">${num(r.income, 0)}</td><td class="rs-trend"><span style="width:${Math.max(0, (r.income || 0) / top * 100).toFixed(1)}%"></span></td><td class="num">${num(r.pbt, 0)}</td><td class="num ${cls(r.profit)}">${num(r.profit, 0)}</td>`
      + `<td class="num">${r.margin === null ? "—" : num(r.margin, 1) + "%"}</td><td class="num">${num(r.eps)}</td></tr>`).join("") || '<tr><td colspan="7" class="muted">No filings found.</td></tr>';
    const t = n.ttm || {};
    $("rs-ttm").innerHTML = [
      ["Last 4 quarters: income", t.income === null ? "—" : `₹${num(t.income, 0)} cr`],
      ["Profit", t.profit === null ? "—" : `₹${num(t.profit, 0)} cr`],
      ["Net margin", t.margin === null ? "—" : `${num(t.margin, 1)}% (typical ~${t.margin_norm}%)`],
      ["Income vs a year earlier", `<span class="${cls(t.g_income)}">${pct(t.g_income)}</span>`],
      ["Profit vs a year earlier", `<span class="${cls(t.g_profit)}">${pct(t.g_profit)}</span>`],
    ].map(([k, v]) => `<div class="risk-status-chip"><dt>${k}</dt><dd>${v}</dd></div>`).join("");

    const li = (xs, empty) => (xs || []).length ? xs.map((x) => `<li>${esc(x)}</li>`).join("") : `<li class="muted">${empty}</li>`;
    $("rs-good").innerHTML = li(n.good, "Nothing stands out in the numbers.");
    $("rs-watch").innerHTML = li(n.watch, "No obvious weak spot in the numbers.");
    $("rs-what").textContent = n.what || "";
    const EFFECT = { 1: ["Helps when it rises", "pos"], "-1": ["Hurts when it rises", "neg"], 0: ["Matters either way", "muted"] };
    $("rs-drivers").innerHTML = (n.drivers || []).map((d) => {
      const [txt, c] = EFFECT[d.effect] || ["", ""];
      return `<li><span>${esc(d.name)}</span><span class="${c}">${txt}${d.why ? ` (${esc(d.why)})` : ""}</span></li>`;
    }).join("");
    if (n.wiki && n.wiki.text) {
      $("rs-wiki").hidden = false;
      $("rs-wiki").innerHTML = `<span class="rs-wiki-label">Background · Wikipedia</span>${esc(n.wiki.text)}${n.wiki.url && n.wiki.url.startsWith("https://") ? ` <a href="${esc(n.wiki.url)}" target="_blank" rel="noopener noreferrer">Wikipedia</a>` : ""}`;
    }
    $("rs-peer-index").textContent = qt.sector_index || "";
    $("rs-peers").innerHTML = (n.peers || []).map((p) => `<tr class="${p.sym === n.sym ? "rs-self" : ""}"><td><a href="${PAGE}?sym=${encodeURIComponent(p.sym)}"><strong>${esc(p.sym)}</strong></a>${window.ChartPopup ? window.ChartPopup.button(p.sym, p.name) : ""} <span class="muted small">${esc(p.name)}</span></td>`
      + `<td class="num">${num(p.ltp)}</td><td class="num ${cls(p.pct)}">${pct(p.pct)}</td><td class="num ${cls(p.m1)}">${pct(p.m1)}</td>`
      + `<td class="num ${cls(p.y1)}">${pct(p.y1)}</td><td class="num">${pct(p.from_high52)}</td></tr>`).join("") || '<tr><td colspan="6" class="muted">No sector index on file for this stock.</td></tr>';
    $("rs-news").innerHTML = window.NewsPopup.list(n.news, `stock:${n.sym}`);
    const built = n.built ? new Date(n.built * 1000).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "";
    $("rs-sources").innerHTML = `Sources: ${esc((n.sources || []).join(", "))}. Built ${esc(built)} (kept 12 hours). <a href="#" id="rs-refresh">Rebuild now</a>.`;
    $("rs-refresh").addEventListener("click", (e) => { e.preventDefault(); load(true); });
  }

  async function load(fresh = false) {
    const sym = root.dataset.sym;
    if (!sym) return;
    $("rs-error").hidden = true;
    $("rs-title").textContent = `Loading ${sym}…`;
    $("rs-note").hidden = false;
    try {
      const r = await fetch(`/api/research/${encodeURIComponent(sym)}${fresh ? "?fresh=1" : ""}`);
      const n = await r.json();
      if (!r.ok) throw new Error(n.error || `HTTP ${r.status}`);
      render(n);
    } catch (e) {
      $("rs-note").hidden = true;
      $("rs-error").hidden = false;
      $("rs-error").textContent = e.message;
    }
  }
  load();
})();
