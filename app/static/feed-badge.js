// Live-feed status badge ([data-feed-badge] in the navbar and the chart's status bar).
// Shows whether Dhan's live feed is connected; when it is not, the charts keep polling Dhan.
(() => {
  "use strict";
  const els = () => document.querySelectorAll("[data-feed-badge]");
  if (!els().length) return;
  const EVERY_MS = 15000;
  const LOOK = {
    live: ["badge-on", "Feed: live"],
    connecting: ["badge-warn", "Feed: connecting"],
    reconnecting: ["badge-warn", "Feed: reconnecting"],
    error: ["badge-warn", "Feed: error"],
    closed: ["badge-off", "Feed: market closed"],
    signed_out: ["badge-off", "Feed: signed out"],
    off: ["badge-off", "Feed: off"],
    idle: ["badge-off", "Feed: starting"],
  };
  let timer = null;

  function paint(s) {
    const [cls, text] = LOOK[s.state] || ["badge-off", `Feed: ${s.state}`];
    let tip = s.detail || "";
    if (s.state === "live") {
      tip += s.since ? ` · connected since ${s.since} IST` : "";
      if (s.last_tick_age_s !== null && s.last_tick_age_s !== undefined) tip += ` · last tick ${s.last_tick_age_s} s ago`;
    } else {
      tip += (tip ? ". " : "") + "Charts use Dhan's 1-minute candles, refreshed every 15 s.";
    }
    els().forEach((el) => {
      el.className = `badge ${cls} feed-badge`;
      el.textContent = text;
      el.title = tip;
      el.hidden = false;
    });
  }
  async function poll() {
    clearTimeout(timer);
    try {
      const r = await fetch("/api/feed/status", { cache: "no-store" });
      if (r.ok) paint(await r.json());
    } catch (e) { /* app restarting: try again later */ }
    timer = setTimeout(poll, EVERY_MS);
  }
  // the chart page's stream carries the state too: use it instead of waiting for the next poll
  document.addEventListener("feedstate", (e) => paint(e.detail));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  poll();
})();
