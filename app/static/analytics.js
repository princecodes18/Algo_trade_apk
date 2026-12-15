// Dashboard: risk analysis & performance analytics from the trading journal (/api/journal/analytics).
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const card = $("analytics");
  if (!card) return;
  let range = "30d";

  const inr = (x, d = 2) => (x === null || x === undefined ? "—"
    : `${x < 0 ? "-" : ""}₹${Math.abs(x).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d })}`);
  const signed = (x, d = 2) => (x === null || x === undefined ? "—" : `${x > 0 ? "+" : ""}${inr(x, d)}`);
  const short = (x) => (x === null || x === undefined ? "—" : Math.abs(x) >= 1000 ? `₹${(x / 1000).toFixed(1)}k` : inr(x, 0));
  const num = (x, d = 2) => (x === null || x === undefined ? "—" : Number(x).toFixed(d));
  const cls = (x) => (x > 0 ? "pos" : x < 0 ? "neg" : "");
  const set = (id, html, c = "") => { $(id).innerHTML = html; $(id).className = c; };
  const day = (iso) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "2-digit", month: "short" });

  function curve(a) {
    const svg = $("an-curve");
    const pts = [{ n: 0, cum: 0 }, ...(a.curve || [])];
    if (pts.length < 2) { svg.innerHTML = ""; $("an-curve-x").innerHTML = ""; return; }
    const W = 600, H = 200, L = 56, R = 8, T = 10, B = 10;
    const vals = pts.map((p) => p.cum);
    let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
    if (hi === lo) hi = lo + 1;
    const x = (i) => L + (i / (pts.length - 1)) * (W - L - R);
    const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const ticks = [hi, (hi + lo) / 2, lo, 0].filter((v, i, arr) => arr.indexOf(v) === i);
    const grid = ticks.map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="an-grid-line${v === 0 ? " zero" : ""}"/>`
      + `<text x="${L - 8}" y="${y(v) + 4}" text-anchor="end" class="an-axis">${short(v)}</text>`).join("");
    const line = pts.map((p, i) => `${x(i).toFixed(1)},${y(p.cum).toFixed(1)}`).join(" ");
    const area = `${x(0)},${y(0)} ${line} ${x(pts.length - 1)},${y(0)}`;
    const pk = a.peak_trade ? `<circle cx="${x(a.peak_trade)}" cy="${y(a.peak)}" r="4" class="an-peak"/>` : "";
    const last = pts.length - 1;
    svg.innerHTML = `${grid}<polygon points="${area}" class="an-area"/><polyline points="${line}" class="an-line"/>${pk}`
      + `<circle cx="${x(last)}" cy="${y(pts[last].cum)}" r="3.5" class="an-last"/>`;
    const lastT = a.curve[a.curve.length - 1];
    $("an-curve-x").innerHTML = `<span>Trade #1</span>${a.peak_trade ? `<span>Peak (trade #${a.peak_trade})</span>` : ""}`
      + `<span>Trade #${lastT.n} (${day(lastT.date)})</span>`;
  }

  function render(a) {
    $("an-error").hidden = true;
    const none = !a.trades;
    $("an-summary").innerHTML = none ? "no journaled trades in this period"
      : `${a.trades} trade${a.trades === 1 ? "" : "s"} · net <span class="${cls(a.net)}">${signed(a.net)}</span>`;
    set("an-winrate", none ? "—" : `${num(a.win_rate, 1)}%`);
    $("an-winrate-sub").textContent = none ? "" : `${a.wins}W · ${a.losses}L`;
    set("an-pf", a.profit_factor === null || none ? "—" : num(a.profit_factor), a.profit_factor >= 1 ? "pos" : a.profit_factor ? "neg" : "");
    $("an-pf-sub").textContent = none ? "" : `${short(a.gross_win)} / ${short(a.gross_loss)}`;
    set("an-exp", none ? "—" : signed(a.expectancy), cls(a.expectancy));
    $("an-exp-sub").textContent = none ? "" : a.avg_r === null ? "per trade" : `Avg ${a.avg_r > 0 ? "+" : ""}${num(a.avg_r)}R / trade`;
    set("an-sharpe", a.sharpe === null || none ? "—" : num(a.sharpe));
    $("an-sharpe-sub").textContent = none ? "" : a.sharpe === null ? `needs 5+ journaled days (${a.days || 0})` : `Annualised · ${a.days} days`;
    set("an-dd", none ? "—" : a.max_dd_pct !== null ? `-${num(a.max_dd_pct)}%` : inr(-a.max_dd), a.max_dd ? "neg" : "");
    $("an-dd-sub").textContent = none ? "" : a.max_dd_pct !== null ? `${inr(-a.max_dd)} from the peak` : "from the peak";
    set("an-payoff", a.payoff === null || none ? "—" : `${num(a.payoff)}×`);
    $("an-payoff-sub").textContent = none ? "" : `${short(a.avg_win)} / ${a.avg_loss ? "-" + short(a.avg_loss) : "—"}`;

    $("an-curve-meta").innerHTML = none ? ""
      : `<span class="muted">Peak</span> <span class="pos">${signed(a.peak)}</span> · <span class="muted">Now</span> <span class="${cls(a.net)}">${signed(a.net)}</span>`;
    curve(a);

    const capPct = (p) => (p === null || p === undefined ? "" : ` (${num(Math.abs(p))}% cap.)`);
    set("an-var", a.var95 === null || none ? `<span class="muted">needs 5+ journaled days</span>` : `${inr(a.var95)}${capPct(a.var95_pct)}`, a.var95 < 0 ? "neg" : "");
    set("an-kelly", a.half_kelly_pct === null || none ? "—"
      : a.half_kelly_pct === 0 ? "0% (no edge in this sample)"
      : `${num(a.half_kelly_pct, 1)}% of capital${a.small_sample ? " (small sample)" : ""}`);
    set("an-risk", a.risk_per_trade ? `${inr(a.risk_per_trade)}${capPct(a.risk_per_trade_pct)}` : "—");
    set("an-streaks", none ? "—" : `Best ${a.best_streak}W · Worst ${a.worst_streak}L`);
    set("an-recovery", a.recovery === null || none ? "—" : num(a.recovery));
    const lim = $("an-limit");
    lim.hidden = none || a.var95 === null;
    lim.textContent = a.within_limit ? "Within limits" : "VaR above daily loss limit";
    lim.className = `badge ${a.within_limit ? "badge-on" : "badge-exit"}`;
    const w = none ? 0 : (a.wins / a.trades) * 100, l = none ? 0 : (a.losses / a.trades) * 100;
    $("an-wins-label").textContent = none ? "" : `Wins ${num(w, 1)}% (${short(a.avg_win)} avg)`;
    $("an-losses-label").textContent = none ? "" : `Losses ${num(l, 1)}% (${a.avg_loss ? "-" + short(a.avg_loss) : "—"} avg)`;
    $("an-wins-bar").style.width = `${w}%`;
    $("an-losses-bar").style.width = `${l}%`;
    $("an-note").textContent = `From the Net P&L in your trading journal${a.small_sample && !none ? `; ${a.trades} trades is a small sample, so treat these figures as rough` : ""}. `
      + "Sharpe and VaR use journaled days only. A description of past trades: not a forecast, a sizing instruction or advice.";
  }

  async function load() {
    const q = new URLSearchParams({ range, capital: card.dataset.capital || "" });
    try {
      const r = await fetch(`${card.dataset.api}?${q}`, { cache: "no-store" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      render(await r.json());
    } catch (e) {
      $("an-error").hidden = false;
      $("an-error").textContent = `Could not load the analytics: ${e.message}`;
    }
  }

  card.querySelectorAll(".seg-btn").forEach((b) => b.addEventListener("click", () => {
    range = b.dataset.range;
    card.querySelectorAll(".seg-btn").forEach((x) => {
      x.classList.toggle("active", x === b);
      x.setAttribute("aria-pressed", String(x === b));
    });
    load();
  }));
  document.addEventListener("journal:changed", load); // the journal pop-up announces saves
  load();
})();
