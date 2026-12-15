// Dashboard discipline card (app/discipline.py): today's trades against the daily rules,
// the pre-trade planner and the enforcement switch. Polls /api/discipline every 15 s.
(() => {
  "use strict";

  const POLL_MS = 15000;
  const $ = (id) => document.getElementById(id);
  const card = $("discipline");
  if (!card) return;

  const esc = (v) =>
    String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const inr = (v, dp = 0) => {
    if (v === null || v === undefined) return "—";
    const n = Number(v);
    return (n < 0 ? "-₹" : "₹") + Math.abs(n).toLocaleString("en-IN", { minimumFractionDigits: dp, maximumFractionDigits: dp });
  };
  const pnlClass = (v) => (Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "");
  const badge = (cls, text) => `<span class="badge ${cls}">${esc(text)}</span>`;

  let latest = null;

  function rulesText(r) {
    return (
      `Rules (after charges): stop for the day at a loss of ${inr(r.daily_loss_limit)}; once up ${inr(r.profit_lock_at)}, stop if profit falls back to ${inr(r.profit_floor)}. ` +
      `At most ${r.max_trades} trades a day, each flat to flat with one entry order and no adding. ` +
      `Never more than ${r.max_open_qty} qty open (${r.expiry_max_qty} on expiry days), never a call and a put together. ` +
      `Cooldown ${r.cooldown_after_loss_min} min after a loss, ${r.cooldown_after_two_losses_min} min after two in a row. ` +
      `Entries ${r.earliest_entry}–${r.last_entry} IST (earlier only if planned before ${r.market_open}), each with a setup, stop and target. ` +
      `Risk ${inr(r.risk_per_trade)} a trade, ${inr(r.max_risk)} at most, target ${r.reward_r}× the risk. ` +
      `Trades come from Dhan's trade book; charges are estimates.`
    );
  }

  function render(d) {
    latest = d;
    const s = d.status;
    $("dc-updated").textContent = d.updated ? `updated ${d.updated}` : "waiting for the trade book";
    $("dc-error").hidden = !d.error;
    $("dc-error").textContent = d.error || "";
    $("dc-rules").textContent = rulesText(d.rules);
    $("dc-enforce").checked = d.enforce;
    $("dc-mode").innerHTML = d.enforce ? badge("badge-exit", "enforced") : badge("badge-off", "shadow");
    $("dc-enforce-note").textContent = d.enforce
      ? d.enforce_off_from
        ? `On until the end of today; off from ${d.enforce_off_from}.`
        : "On: when a rule ends the day, the app exits positions and turns on Dhan's kill switch."
      : "Off: shadow mode, the app only shows and logs what it would do.";
    const lot = card.querySelector("[name=lot_size]");
    if (!lot.value && d.nifty_lot) lot.value = d.nifty_lot;
    const risk = card.querySelector("[name=risk]");
    risk.max = d.rules.max_risk;
    if (!risk.value) risk.value = d.rules.risk_per_trade;
    if (!s) return;

    $("dc-state").innerHTML = s.stop
      ? badge("badge-exit", "stop for today")
      : s.can_trade
        ? badge("badge-on", "trading allowed")
        : badge("badge-exit", s.wait || "limit used");
    $("dc-trades").textContent = `${s.trades_used} of ${s.trades_allowed}`;
    $("dc-losses").textContent = `${s.losses} of ${s.rules.max_losses}`;
    $("dc-booked").innerHTML = `<span class="${pnlClass(s.booked)}">${inr(s.booked)}</span>`;
    $("dc-charges").textContent = `${inr(s.charges)} · net ${inr(s.booked_net)}`;
    $("dc-floor").textContent = s.floor !== null ? `${inr(s.floor)} (peak ${inr(s.peak)})` : `from ${inr(s.rules.profit_lock_at)} up`;
    $("dc-breaks").textContent = s.breaks;

    const stopBox = $("dc-stop");
    stopBox.hidden = !s.stop;
    if (s.stop) {
      const when = s.stop.time ? ` at ${s.stop.time}` : "";
      stopBox.textContent = s.enforce
        ? `The day is over${when}: ${s.stop.reason}.`
        : `The day is over${when}: ${s.stop.reason}. Shadow mode: nothing was done to your account. Stop trading for today.`;
    }

    const rows = s.trades.map((t) => {
      const breaks = t.breaks.length
        ? `<ul class="dc-break-list">${t.breaks.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>`
        : '<span class="muted">none</span>';
      return `<tr>
        <td class="mono">${t.n}</td>
        <td>${esc(t.symbol)} <span class="muted small">${esc(t.side)}</span></td>
        <td class="mono">${esc(t.opened)}</td>
        <td class="mono">${t.closed ? esc(t.closed) : badge("badge-on", "open")}</td>
        <td class="num">${t.qty}</td>
        <td class="num ${pnlClass(t.pnl)}">${inr(t.pnl)}</td>
        <td class="num">${inr(t.charges)}</td>
        <td>${t.plan_id ? "yes" : '<span class="muted">no</span>'}</td>
        <td>${breaks}</td>
      </tr>`;
    });
    $("dc-rows").innerHTML = rows.length ? rows.join("") : '<tr><td colspan="9" class="muted">No trades yet today.</td></tr>';
  }

  async function load() {
    try {
      const r = await fetch(card.dataset.api, { headers: { Accept: "application/json" } });
      if (r.ok) render(await r.json());
    } catch (e) {
      /* offline: next poll */
    }
  }

  // ------------------------------------------------------------------ planner
  const form = $("dc-plan");
  const out = $("dc-result");

  function showPlan(res) {
    out.hidden = false;
    if (res.error && !res.plan) {
      out.innerHTML = `<p class="alert alert-error">${esc(res.error)}</p>`;
      return;
    }
    const p = res.plan;
    const warn = [...(p.warnings || []), ...(res.blocked ? [res.blocked] : []), ...(res.error ? [res.error] : [])];
    out.innerHTML = `
      <dl class="kv risk-status">
        <div class="risk-status-chip"><dt>Size</dt><dd>${p.lots} lot${p.lots === 1 ? "" : "s"} · ${p.qty} qty</dd></div>
        <div class="risk-status-chip"><dt>Risk</dt><dd>${inr(p.risk)}</dd></div>
        <div class="risk-status-chip"><dt>Target (${p.reward_r}R)</dt><dd>${inr(p.target, 2)} · ${inr(p.reward)}</dd></div>
        <div class="risk-status-chip"><dt>Charges (estimate)</dt><dd>${inr(p.charges)}</dd></div>
      </dl>
      ${warn.map((w) => `<p class="alert alert-warning">${esc(w)}</p>`).join("")}
      ${res.ticket ? `<p class="muted small">Plan saved at ${esc(res.ticket.created.slice(11, 16))}. A trade opened in the next 20 minutes${res.ticket.symbol ? ` in ${esc(res.ticket.symbol)}` : ""} counts as planned.</p>` : ""}`;
  }

  async function submitPlan(save) {
    const f = new FormData(form);
    const body = Object.fromEntries(f.entries());
    body.save = save;
    try {
      const r = await fetch(card.dataset.plan, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRF-Token": card.dataset.csrf },
        body: JSON.stringify(body),
      });
      showPlan(await r.json());
      if (save) load();
    } catch (e) {
      showPlan({ error: "Could not reach the app." });
    }
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    submitPlan(false);
  });
  $("dc-save").addEventListener("click", () => submitPlan(true));

  // -------------------------------------------------------------- enforcement
  $("dc-enforce-form").addEventListener("submit", (e) => {
    const on = $("dc-enforce").checked;
    if (on && !(latest && latest.enforce)) {
      const ok = window.confirm(
        "Enforce the rules on your live Dhan account?\n\nWhen a rule ends the day, the app will cancel pending orders, " +
          "exit open positions and turn on Dhan's kill switch for the rest of the day. " +
          "Turning enforcement off later only takes effect the next day."
      );
      if (!ok) {
        e.preventDefault();
        return;
      }
      e.target.querySelector("[name=confirm]").value = "yes";
    }
  });

  load();
  setInterval(load, POLL_MS);
})();
