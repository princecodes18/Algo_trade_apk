// Dashboard risk card: live day P&L, guard / kill switch status, two-step kill switch.
(() => {
  "use strict";

  const POLL_MS = 3000;
  const $ = (id) => document.getElementById(id);
  if (!$("risk")) return;

  const esc = (v) =>
    String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const inr = (v) => {
    if (v === null || v === undefined) return "—";
    const n = Number(v);
    return (n < 0 ? "-₹" : "₹") + Math.abs(n).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  };
  const pnlClass = (v) => (Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "");

  let last = null;

  function render(r) {
    last = r;
    const shown = r.net ?? r.pnl;
    $("r-pnl").textContent = inr(shown);
    $("r-pnl").className = `risk-pnl-value ${pnlClass(shown)}`;
    $("r-pnl-label").textContent = `Today's P&L (${r.net === null ? "Dhan, before charges" : "net: realised − margin used"})`;
    $("r-split").textContent = `realised ${inr(r.realized)} · open ${inr(r.unrealized)}${r.net === null ? "" : ` · margin used ${inr(r.margin_used)}`}`;
    $("r-meter").style.width = `${r.used_pct}%`;
    $("r-meter").className = r.used_pct >= 80 ? "hot" : r.used_pct >= 50 ? "warm" : "";
    $("r-buffer").textContent =
      r.buffer === null
        ? ""
        : r.buffer >= 0
          ? `${inr(r.buffer)} left before the −${inr(r.loss_limit)} limit (counted on Dhan's P&L)`
          : `${inr(-r.buffer)} beyond the −${inr(r.loss_limit)} limit (counted on Dhan's P&L)`;
    $("r-updated").textContent = r.updated ? `P&L updated ${r.updated}` : r.running ? "waiting for the first update" : "guard not running";
    $("r-kill").innerHTML = r.kill_active
      ? '<span class="badge badge-exit">ON</span> trading disabled for today'
      : r.kill_switch
        ? '<span class="badge badge-off">off</span>'
        : "—";
    $("r-guard").innerHTML = r.enabled
      ? `<span class="badge badge-on">on</span> at −${inr(r.loss_limit)}`
      : '<span class="badge badge-off">off</span>';
    const pe = r.pnl_exit || {};
    const peActive = String(pe.pnlExitStatus || "").toUpperCase() === "ACTIVE";
    $("r-pnlexit").innerHTML = peActive
      ? `<span class="badge badge-on">active</span> loss ${inr(Math.abs(Number(pe.loss) || 0))}${pe.enable_kill_switch || pe.enableKillSwitch ? " + kill switch" : ""}`
      : r.armed_today
        ? '<span class="badge badge-on">set today</span>'
        : '<span class="badge badge-off">not set</span>';
    $("r-open").textContent = r.open_positions.length;
    $("r-orders").textContent = r.pending_orders === null ? "—" : r.pending_orders;
    const ip = r.ip || {};
    $("r-ip").innerHTML = ip.match
      ? `<span class="badge badge-on">matches</span> ${esc(ip.whitelisted)}`
      : ip.match === false
        ? `<span class="badge badge-exit">mismatch</span> this PC ${esc(ip.public)}`
        : ip.whitelisted
          ? `${esc(ip.whitelisted)} · ${ip.error ? "can't check" : "checking"}`
          : "not set";
    $("r-ip").title = ip.public ? `This PC: ${ip.public} · whitelisted: ${ip.whitelisted || "not set"} · checked ${ip.checked}` : (ip.error || "");
    $("r-ipwarn").hidden = !r.ip_warning;
    $("r-ipwarn").textContent = r.ip_warning || "";

    $("r-error").hidden = !r.error;
    $("r-error").textContent = r.error || "";
    $("r-busy").hidden = !r.busy;
    $("r-busy").textContent = r.busy ? `Kill switch sequence running: ${r.step || "starting"}…` : "";
    $("kill-open").disabled = r.kill_active || r.busy;
    if (r.kill_active) $("kill-confirm").hidden = true;

    $("kc-orders").textContent = r.pending_orders ?? 0;
    $("kc-open").textContent = r.open_positions.length;
    $("kc-list").innerHTML = r.open_positions.length
      ? `: ${r.open_positions.map((p) => `${esc(p.symbol)} (${p.qty > 0 ? "+" : ""}${esc(p.qty)}, ${esc(p.product)}, ${inr(p.pnl)})`).join("; ")}`
      : "";

    if (r.events.length) {
      $("r-events").innerHTML = r.events
        .map((e) => `<li class="log-${esc(e.kind)}"><span class="mono muted">${esc(e.time)}</span> ${esc(e.msg)}</li>`)
        .join("");
    }
  }

  $("kill-open").addEventListener("click", () => {
    $("kill-confirm").hidden = false;
    $("kill-confirm").querySelector("button[type=submit]").focus();
  });
  $("kill-cancel").addEventListener("click", () => {
    $("kill-confirm").hidden = true;
  });

  async function poll() {
    try {
      const res = await fetch("/api/risk/status", { cache: "no-store" });
      if (res.ok) render(await res.json());
    } catch (e) {
      $("r-updated").textContent = "lost connection to the app: retrying";
    }
  }

  poll();
  setInterval(poll, POLL_MS);
})();
