// Markets page: summary strip, sector tiles with drill-down, F&O movers and headlines.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const root = $("mk-app");
  if (!root) return;
  const RESEARCH = root.dataset.researchUrl;
  const OPEN_MS = 30000, CLOSED_MS = 300000;
  let ctx = null, movers = [], sort = "strong", sector = null, timer = null;

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const num = (x, d = 2) => (x === null || x === undefined ? "—" : Number(x).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const pct = (x) => {
    if (x === null || x === undefined) return "—";
    const v = Math.abs(x) < 0.005 ? 0 : x;
    return `${v > 0 ? "+" : ""}${num(v)}%`;
  };
  const cls = (x) => (x > 0 ? "pos" : x < 0 ? "neg" : "");
  const chartBtn = (s) => (window.ChartPopup ? window.ChartPopup.button(s.sym, s.name) : ""); // ICT chart pop-up
  const link = (s) => `<a href="${RESEARCH}?sym=${encodeURIComponent(s.sym)}" title="${esc(s.name)}"><strong>${esc(s.sym)}</strong></a>${chartBtn(s)}<span class="muted small mk-name">${esc(s.name)}</span>`;
  const range = (p) => (p === null || p === undefined ? "—"
    : `<div class="mk-range" title="${Math.round(p * 100)}% of the way from the day's low to its high"><span style="left:${Math.max(0, Math.min(100, p * 100))}%"></span></div>`);
  // headlines open the explainer pop-up (news-popup.js); context = where they are listed
  const newsItems = (items, context = "market") => window.NewsPopup.list(items, context);

  // ------------------------------------------------------------ summary
  function renderStrip(d) {
    ctx = d;
    const cal = d.calendar || {}, b = d.broad || {};
    $("mk-status").innerHTML = `<span class="badge ${cal.open ? "badge-on" : "badge-off"}">${esc(cal.label || "—")}</span>`;
    const ch = (id, r) => { $(id).innerHTML = r ? `${num(r.last)} <span class="${cls(r.pct)}">${pct(r.pct)}</span>` : "—"; };
    ch("mk-nifty", b["Nifty 50"]);
    ch("mk-bank", b["Bank Nifty"]);
    ch("mk-vix", d.vix);
    const br = d.breadth;
    if (br) {
      const tot = br.adv + br.dec + br.unch || 1;
      $("mk-breadth").innerHTML = `<span class="pos">${br.adv} up</span> · <span class="neg">${br.dec} down</span>`;
      $("mk-ad-up").style.width = `${(br.adv / tot) * 100}%`;
      $("mk-ad-dn").style.width = `${(br.dec / tot) * 100}%`;
    }
    const rg = d.regime || {};
    $("mk-regime").textContent = rg.label || (rg.loading ? "loading…" : rg.error ? "unavailable" : "—");
    $("mk-asof").textContent = d.as_of ? `NSE data ${d.as_of}${d.error ? " · " + d.error : ""}` : d.error || "";
    $("mk-tiles").innerHTML = (d.sectors || []).map((s) => `<button type="button" role="listitem" class="mk-tile ${s.label === sector ? "active" : ""}" data-sector="${esc(s.label)}">`
      + `<span class="mk-tile-name">${esc(s.label)}</span><span class="mk-tile-pct ${cls(s.pct)}">${pct(s.pct)}</span>`
      + `<span class="muted small">${s.vs_nifty === null ? "" : (s.vs_nifty >= 0 ? "ahead of" : "behind") + " Nifty " + num(Math.abs(s.vs_nifty)) + " pt"}</span></button>`).join("");
    if (!sector && d.sectors && d.sectors.length) openSector(d.sectors[0].label);
  }

  // ------------------------------------------------------------- sector
  async function openSector(label) {
    sector = label;
    document.querySelectorAll(".mk-tile").forEach((t) => t.classList.toggle("active", t.dataset.sector === label));
    $("mk-sector").hidden = false;
    $("mk-sector-title").textContent = label;
    $("mk-stocks").innerHTML = '<tr><td colspan="7" class="muted">Loading…</td></tr>';
    try {
      const d = await (await fetch(`/api/markets/sector?name=${encodeURIComponent(label)}`)).json();
      if (sector !== label) return;
      const s = d.summary || {}, i = d.inside || {};
      $("mk-sector-title").textContent = `${d.label} · ${d.index}`;
      $("mk-sector-chips").innerHTML = [
        ["Today", `<span class="${cls(s.pct)}">${pct(s.pct)}</span>`],
        ["Against Nifty", `<span class="${cls(s.vs_nifty)}">${pct(s.vs_nifty)}</span>`],
        ["1 week / 1 month", `${pct(s.w1)} / ${pct(s.m1)}`],
        ["Inside", `<span class="pos">${i.up} up</span> · <span class="neg">${i.down} down</span>`],
        ["Within 5% of 52w high", `${i.near_high} of ${i.n}`],
        ["Value traded", `₹${num(i.value_cr, 0)} cr`],
        ["P/E", s.pe ?? "—"],
      ].map(([k, v]) => `<div class="risk-status-chip"><dt>${k}</dt><dd>${v}</dd></div>`).join("");
      $("mk-stocks").innerHTML = (d.stocks || []).map((r) => `<tr><td>${link(r)}</td><td class="num">${num(r.ltp)}</td>`
        + `<td class="num ${cls(r.pct)}">${pct(r.pct)}</td><td class="num ${cls(r.from_open)}">${pct(r.from_open)}</td><td>${range(r.range_pos)}</td>`
        + `<td class="num">${num(r.value_cr, 1)}</td><td class="num">${pct(r.from_high52)}</td></tr>`).join("") || '<tr><td colspan="7" class="muted">No stocks.</td></tr>';
      $("mk-sector-news").innerHTML = newsItems((d.news || []).slice(0, 8), `sector:${d.label}`);
    } catch (e) {
      $("mk-stocks").innerHTML = `<tr><td colspan="7" class="muted">${esc(e.message)}</td></tr>`;
    }
  }
  $("mk-tiles").addEventListener("click", (e) => {
    const t = e.target.closest(".mk-tile");
    if (t) openSector(t.dataset.sector);
  });

  // ------------------------------------------------------------- movers
  function renderMovers() {
    const f = $("mk-filter").value.trim().toUpperCase();
    let rows = movers.filter((r) => !f || r.sym.includes(f) || (r.name || "").toUpperCase().includes(f));
    const key = (r) => (r.norm !== null && r.norm !== undefined ? r.norm : r.from_open ?? 0);
    if (sort === "strong") rows.sort((a, b) => key(b) - key(a));
    else if (sort === "weak") rows.sort((a, b) => key(a) - key(b));
    else if (sort === "active") rows.sort((a, b) => (b.value_cr || 0) - (a.value_cr || 0));
    else if (sort === "high") rows = rows.filter((r) => r.from_high52 !== null).sort((a, b) => b.from_high52 - a.from_high52);
    else if (sort === "low") rows = rows.filter((r) => r.high52 && r.low52).sort((a, b) => a.ltp / a.low52 - b.ltp / b.low52);
    $("mk-movers").innerHTML = rows.slice(0, 30).map((r) => `<tr><td>${link(r)}</td><td class="num">${num(r.ltp)}</td>`
      + `<td class="num ${cls(r.pct)}">${pct(r.pct)}</td><td class="num ${cls(r.from_open)}">${pct(r.from_open)}</td>`
      + `<td class="num ${cls(r.norm)}">${r.norm === null || r.norm === undefined ? "—" : (r.norm > 0 ? "+" : "") + num(r.norm, 1) + "×"}</td>`
      + `<td>${range(r.range_pos)}</td><td class="num">${num(r.value_cr, 1)}</td><td class="num">${pct(r.from_high52)}</td></tr>`).join("")
      || '<tr><td colspan="8" class="muted">No match.</td></tr>';
  }
  async function loadMovers() {
    try {
      const d = await (await fetch("/api/markets/movers")).json();
      movers = d.stocks || [];
      $("mk-mov-count").textContent = d.count || 0;
      $("mk-norm-note").textContent = d.error ? `NSE: ${d.error}`
        : d.vol_ready < d.count ? `Normal-move figures: ${d.vol_ready} of ${d.count} ready${d.vol_progress ? ` (fetching ${d.vol_progress})` : ""}; the rest rank by the raw move until then.`
        : "";
      renderMovers();
    } catch (e) {
      $("mk-movers").innerHTML = `<tr><td colspan="8" class="muted">${esc(e.message)}</td></tr>`;
    }
  }
  document.querySelectorAll('[data-sort]').forEach((b) => b.addEventListener("click", () => {
    sort = b.dataset.sort;
    document.querySelectorAll("[data-sort]").forEach((x) => { x.classList.toggle("active", x === b); x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
    renderMovers();
  }));
  $("mk-filter").addEventListener("input", renderMovers);

  // ---------------------------------------------------------------- load
  async function load() {
    clearTimeout(timer);
    let next = CLOSED_MS;
    try {
      const d = await (await fetch("/api/market/context", { cache: "no-store" })).json();
      renderStrip(d);
      if ((d.calendar || {}).open) next = OPEN_MS;
    } catch (e) {
      $("mk-asof").textContent = "could not reach the app: retrying";
      next = OPEN_MS;
    }
    loadMovers();
    if (sector && next === OPEN_MS) openSector(sector);
    timer = setTimeout(load, next);
  }
  // market headlines: loaded once (15-minute server cache); the refresh button fetches the latest now
  const newsBtn = $("mk-news-refresh");
  let lastFetched = null;
  async function loadNews(fresh = false) {
    newsBtn.disabled = true;
    newsBtn.classList.add("spinning");
    if (fresh) $("mk-news-asof").textContent = "Fetching the latest headlines…";
    try {
      const n = await (await fetch(`/api/markets/news${fresh ? "?refresh=1" : ""}`, { cache: "no-store" })).json();
      if (n.items.length || !$("mk-news").querySelector(".news-open")) $("mk-news").innerHTML = newsItems(n.items);
      const same = fresh && n.fetched && n.fetched === lastFetched; // fetched under 30 s ago: not asked again
      $("mk-news-asof").textContent = n.error && fresh
        ? `Could not fetch new headlines (${n.error}); showing the last ones`
        : `Google News · last 7 days${n.fetched ? ` · fetched ${n.fetched}` : ""}${same ? ", up to date" : ""}`;
      lastFetched = n.fetched;
    } catch (e) {
      if (!$("mk-news").querySelector(".news-open")) $("mk-news").innerHTML = '<li class="muted">Headlines unavailable.</li>';
      $("mk-news-asof").textContent = "Could not reach the app: try again";
    } finally {
      newsBtn.disabled = false;
      newsBtn.classList.remove("spinning");
    }
  }
  newsBtn.addEventListener("click", () => loadNews(true));
  loadNews();
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  load();
})();
