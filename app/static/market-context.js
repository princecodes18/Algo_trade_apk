// Dashboard market context: NSE sectors vs Nifty, breadth, India VIX, regime and calendar.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  if (!$("market")) return;
  const OPEN_MS = 30000, CLOSED_MS = 300000;
  let data = null, range = "today", timer = null;

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const num = (x, d = 2) => (x === null || x === undefined ? "—" : Number(x).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const pct = (x) => {
    if (x === null || x === undefined) return "—";
    const v = Math.abs(x) < 0.005 ? 0 : x; // no "-0.00%"
    return `${v > 0 ? "+" : ""}${num(v)}%`;
  };
  const cls = (x) => (x > 0 ? "pos" : x < 0 ? "neg" : "");
  const day = (iso) => (iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" }) : "—");

  function chip(id, r, withLast = true) {
    $(id).innerHTML = r ? `${withLast ? num(r.last) + " " : ""}<span class="${cls(r.pct)}">${pct(r.pct)}</span>` : "—";
  }

  function renderSectors() {
    const rows = (data.sectors || []).slice();
    const nifty = (data.broad || {})["Nifty 50"] || {};
    const val = (s) => (range === "today" ? s.pct : s[range]);
    const rel = (s) => (range === "today" ? s.vs_nifty : s[range] !== null && nifty[range] !== undefined && nifty[range] !== null ? s[range] - nifty[range] : null);
    rows.sort((a, b) => (val(b) ?? -1e9) - (val(a) ?? -1e9));
    const scale = Math.max(0.5, ...rows.map((s) => Math.abs(rel(s) ?? 0)));
    $("mkt-beating").textContent = `${rows.filter((s) => (rel(s) ?? 0) > 0).length} of ${rows.length} beating`;
    $("mkt-sectors").innerHTML = rows.length
      ? rows.map((s) => {
          const r = rel(s);
          const w = r === null ? 0 : Math.min(50, (Math.abs(r) / scale) * 50);
          const bar = r === null ? "" : `<span class="mkt-bar-fill ${r >= 0 ? "up" : "down"}" style="width:${w}%"></span>`;
          const climb = range !== "today" || s.climb === undefined ? "—"
            : s.climb > 0 ? `<span class="pos">▲ ${s.climb}</span>` : s.climb < 0 ? `<span class="neg">▼ ${-s.climb}</span>` : "·";
          return `<tr><td>${esc(s.label)}</td><td class="num ${cls(val(s))}">${pct(val(s))}</td>`
            + `<td><div class="mkt-bar" title="${r === null ? "" : pct(r) + " against Nifty"}"><span class="mkt-bar-mid"></span>${bar}</div></td>`
            + `<td class="num">${climb}</td><td class="num">${s.adv ?? "—"} / ${s.dec ?? "—"}</td><td class="num">${s.pe === null || s.pe === undefined || isNaN(Number(s.pe)) ? (s.pe ?? "—") : num(s.pe, 1)}</td></tr>`;
        }).join("")
      : '<tr><td colspan="6" class="muted">No sector data.</td></tr>';
  }

  function render(d) {
    data = d;
    const cal = d.calendar || {};
    const st = $("mkt-status");
    st.textContent = cal.label || "—";
    st.className = `badge ${cal.open ? "badge-on" : cal.state === "holiday" ? "badge-exit" : "badge-off"}`;
    $("mkt-asof").textContent = d.as_of ? `NSE data ${d.as_of}${d.stale ? " (last good data)" : ""}` : "";
    $("mkt-error").hidden = !d.error;
    $("mkt-error").textContent = d.error ? `NSE: ${d.error}. Showing the last good data where there is any.` : "";

    const b = d.broad || {};
    chip("mkt-nifty", b["Nifty 50"]);
    chip("mkt-bank", b["Bank Nifty"]);
    chip("mkt-mid", b["Midcap 150"]);
    chip("mkt-small", b["Smallcap 250"]);
    chip("mkt-vix", d.vix);
    const br = d.breadth;
    if (br) {
      const tot = br.adv + br.dec + br.unch || 1;
      $("mkt-breadth").innerHTML = `<span class="pos">${br.adv} up</span> · <span class="neg">${br.dec} down</span>${br.unch ? ` · ${br.unch} flat` : ""}`;
      $("mkt-ad-up").style.width = `${(br.adv / tot) * 100}%`;
      $("mkt-ad-dn").style.width = `${(br.dec / tot) * 100}%`;
    } else {
      $("mkt-breadth").textContent = "—";
    }
    renderSectors();

    const rg = d.regime || {};
    if (rg.loading) {
      $("mkt-regime-label").textContent = "Loading daily candles…";
      setTimeout(load, 4000);
    } else if (rg.error) {
      $("mkt-regime-label").textContent = rg.error;
    } else {
      $("mkt-regime-label").textContent = rg.label || "—";
      $("mkt-trend").innerHTML = `<span class="${rg.trend === "up" ? "pos" : rg.trend === "down" ? "neg" : ""}">${esc(rg.trend)}</span> · close ${num(rg.close, 0)} vs EMA20 ${num(rg.ema20, 0)} / EMA50 ${num(rg.ema50, 0)}`;
      $("mkt-er").textContent = `${rg.trendiness} (${num(rg.er10)})`;
      $("mkt-vol").textContent = `${rg.volatility} · ATR ${num(rg.atr_pct)}% (${rg.atr_pctile}th pct.)`;
      const v = rg.vix;
      $("mkt-vixreg").innerHTML = v ? `${esc(v.level)} · ${num(v.close)} <span class="${cls(-v.chg5_pct)}">(${pct(v.chg5_pct)} in 5 days)</span>` : "—";
      $("mkt-regime-src").textContent = `Nifty as of ${day(rg.as_of)}${v ? `, VIX as of ${day(v.as_of)}` : ""} · ${rg.source || ""}`;
    }

    $("mkt-next").textContent = cal.open ? "now (open)" : day(cal.next_session);
    const ex = cal.expiries || {};
    $("mkt-exp-nifty").textContent = day(ex.NIFTY);
    $("mkt-exp-bank").textContent = day(ex.BANKNIFTY);
    $("mkt-exp-sensex").textContent = day(ex.SENSEX);
    $("mkt-hol").textContent = (cal.holidays || []).length ? cal.holidays.map((h) => `${day(h.date)} (${h.name})`).join(", ") : "none listed";
    $("mkt-cal-src").textContent = `${cal.source || ""}${cal.error ? " · " + cal.error : ""}. ${cal.expiry_note || ""}`;
    renderEvents(cal.events || {});
  }

  // Key market events (right rail): tag badges are never green or red (design system rule 3)
  const EVENT_TAG = { policy: ["Policy", "badge-exit"], expiry: ["Expiry", "badge-off"], macro: ["Macro", "badge-on"], global: ["Global", "badge-exit"] };
  function renderEvents(ev) {
    const items = ev.items || [];
    const when = (r) => `${new Date(r.date + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short" })} · ${r.time} IST`;
    $("mkt-events-month").textContent = items.length
      ? new Date(items[0].date + "T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" }) : "";
    $("mkt-events").innerHTML = items.length
      ? items.map((r) => {
          const [label, badge] = EVENT_TAG[r.tag] || [r.tag, "badge-off"];
          const title = r.source && r.source.startsWith("https://")
            ? `<a href="${esc(r.source)}" target="_blank" rel="noopener noreferrer">${esc(r.title)}</a>` : esc(r.title);
          return `<li><span class="ev-name">${title}</span><span class="badge ${badge}">${label}</span><span class="ev-when mono">${when(r)}</span></li>`;
        }).join("")
      : '<li class="muted small">No listed events in the next 45 days.</li>';
    $("mkt-events-src").textContent = ev.stale
      ? `The official dates in app/market/events.json end on ${day(ev.valid_until)}: add the next schedules.`
      : "Official RBI, Fed and MoSPI schedules; Fed dates are tentative until confirmed.";
  }

  async function load() {
    clearTimeout(timer);
    let next = CLOSED_MS;
    try {
      const r = await fetch("/api/market/context", { cache: "no-store" });
      const d = await r.json();
      render(d);
      if ((d.calendar || {}).open) next = OPEN_MS;
    } catch (e) {
      $("mkt-asof").textContent = "could not reach the app: retrying";
      next = OPEN_MS;
    }
    timer = setTimeout(load, next);
  }

  document.querySelectorAll("#market .seg-btn").forEach((b) => b.addEventListener("click", () => {
    range = b.dataset.range;
    document.querySelectorAll("#market .seg-btn").forEach((x) => {
      x.classList.toggle("active", x === b);
      x.setAttribute("aria-pressed", x === b ? "true" : "false");
    });
    if (data) renderSectors();
  }));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  load();
})();
