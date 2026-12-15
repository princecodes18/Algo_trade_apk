// Headline pop-up: clicking a headline anywhere in the app opens an explainer in the same
// window (what kind of news it is, what it touches and how those moved, the terms in it with
// places to learn more) plus a link to the original article. Rules only: no AI service.
(() => {
  "use strict";
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const TAG = { RESULTS: "badge-info", POLICY: "badge-warn", NEWS: "badge-off" };
  const num = (x, d = 2) => Number(x).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const pct = (x) => (x === null || x === undefined ? "—" : `<span class="${x > 0 ? "pos" : x < 0 ? "neg" : ""}">${x > 0 ? "+" : ""}${num(Math.abs(x) < 0.005 ? 0 : x)}%</span>`);
  const ago = (iso) => {
    const h = (Date.now() - Date.parse(iso)) / 3600000;
    return h < 1 ? `${Math.max(1, Math.round(h * 60))} min ago` : h < 48 ? `${Math.round(h)} h ago` : `${Math.round(h / 24)} days ago`;
  };
  const safeUrl = (u) => (typeof u === "string" && u.startsWith("https://") ? u : "");
  const hm = (t) => new Date(t * 1000).toISOString().slice(11, 16); // IST wall clock stored as UTC

  // One headline as a list item. `context` says where it is listed: "market", "sector:<label>"
  // or "stock:<SYMBOL>", so the explainer knows the underlying.
  function item(h, context) {
    const link = safeUrl(h.link);
    return `<li><span class="badge ${TAG[h.tag] || "badge-off"}">${esc((h.tag || "news").toLowerCase())}</span> `
      + `<a href="${esc(link || "#")}" class="news-open" target="_blank" rel="noopener noreferrer" title="Explain this headline"`
      + ` data-title="${esc(h.title)}" data-source="${esc(h.source)}" data-time="${esc(h.time)}" data-link="${esc(link)}"`
      + ` data-tag="${esc(h.tag)}" data-context="${esc(context || "market")}">${esc(h.title)}</a>`
      + ` <span class="muted small">${esc(h.source)} · ${h.time ? ago(h.time) : ""}</span></li>`;
  }
  function list(items, context, empty = "No headlines.") {
    return (items || []).length ? items.map((h) => item(h, context)).join("") : `<li class="muted">${esc(empty)}</li>`;
  }

  // ------------------------------------------------------------- dialog
  let dlg = null, seq = 0;
  function dialog() {
    if (dlg) return dlg;
    dlg = document.createElement("dialog");
    dlg.className = "modal news-modal";
    dlg.setAttribute("aria-labelledby", "np-title");
    dlg.innerHTML = `
      <header class="modal-head">
        <div class="modal-title"><span class="muted small" id="np-meta"></span></div>
        <span class="nav-spacer"></span>
        <a class="btn btn-primary btn-inline" id="np-open" target="_blank" rel="noopener noreferrer" hidden>Read the full article ↗</a>
        <button class="icon-btn" id="np-close" type="button" title="Close (Esc)">
          <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>
          <span class="sr-only">Close</span>
        </button>
      </header>
      <div class="news-body" id="np-body" aria-live="polite"></div>`;
    document.body.appendChild(dlg);
    dlg.querySelector("#np-close").addEventListener("click", () => dlg.close());
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); }); // click on the backdrop
    return dlg;
  }

  function render(d, src) {
    const body = dlg.querySelector("#np-body");
    const tone = d.tone || {};
    const toneWords = [...(tone.positive || []), ...(tone.negative || [])];
    const events = (d.events || []).map((e) => `<div class="np-event"><h4>${esc(e.name)}</h4><p>${esc(e.text)}</p></div>`).join("");
    const since = (s) => (s ? `${pct(s.pct)} <span class="muted small">${hm(s.from_t)}→${hm(s.to_t)}</span>` : '<span class="muted">—</span>');
    const rows = (d.assets || []).map((a) => {
      const label = a.kind === "stock"
        ? `<a href="/research?sym=${encodeURIComponent(a.sym)}"><strong>${esc(a.sym)}</strong></a>${window.ChartPopup ? window.ChartPopup.button(a.sym, a.name) : ""} <span class="muted small">${esc(a.name || "")}</span>`
        : `<strong>${esc(a.label)}</strong> <span class="muted small">${esc(a.index)}</span>`;
      return `<tr><td>${label}<div class="muted small">${esc(a.why)}</div></td><td class="num">${pct(a.pct)}</td>`
        + `<td class="num">${pct(a.vs_nifty)}</td><td class="num">${a.kind === "stock" ? since(a.since) : '<span class="muted">—</span>'}</td></tr>`;
    }).join("");
    const m = d.market || {};
    const ses = d.session || {};
    const dayCol = ses.live || !ses.date ? "Today" : `${new Date(`${ses.date}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short" })} session`;
    const breadth = m.adv !== null && m.adv !== undefined ? `<span class="pos">${m.adv} up</span> · <span class="neg">${m.dec} down</span> (Nifty 500)` : "";
    const terms = (d.terms || []).map((t) => `<div class="np-term"><dt>${esc(t.term)}</dt><dd><p>${esc(t.meaning)}</p>`
      + `<p class="muted"><strong>Why it matters:</strong> ${esc(t.why)}</p>`
      + `<p class="small">Learn more: ${(t.learn || []).filter((l) => safeUrl(l.url)).map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.label)} ↗</a>`).join(" · ")}</p></dd></div>`).join("");
    const learn = (d.learn_more || []).filter((l) => safeUrl(l.url)).map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.label)} ↗</a>`).join(" · ");
    body.innerHTML = `
      <h2 class="np-title" id="np-title">${esc(d.title)}</h2>
      <p class="np-tone"><span class="badge ${tone.label === "positive" ? "badge-info" : tone.label === "negative" ? "badge-warn" : "badge-off"}">headline tone: ${esc(tone.label || "neutral")}</span>
        ${toneWords.length ? `<span class="muted small">words: ${esc(toneWords.join(", "))}</span>` : ""}</p>
      <section class="np-sec"><h3 class="or-sub">What this kind of news usually means</h3>${events}</section>
      <section class="np-sec"><h3 class="or-sub">What it touches, and how those moved</h3>
        <p class="muted small">${esc(d.session_note || "")}</p>
        <div class="table-wrap"><table class="np-assets">
          <thead><tr><th>Underlying</th><th class="num">${esc(dayCol)}</th><th class="num">Against Nifty</th><th class="num" title="From the minute the headline came out to the latest recorded minute (today only, when the since-the-open chart has the stock)">Since the headline</th></tr></thead>
          <tbody>${rows}<tr class="np-market"><td><strong>Nifty 50</strong><div class="muted small">the market${breadth ? " · " + breadth : ""}</div></td><td class="num">${pct(m.pct)}</td><td class="num">—</td><td class="num">${since(m.since)}</td></tr></tbody>
        </table></div></section>
      ${terms ? `<section class="np-sec"><h3 class="or-sub">Terms in this headline</h3><dl class="np-terms">${terms}</dl></section>` : ""}
      <section class="np-sec"><h3 class="or-sub">Learn the basics</h3><p class="small">${learn}</p></section>
      <p class="hint">${esc(d.caveat || "")}</p>`;
    const open = dlg.querySelector("#np-open");
    const link = safeUrl(d.link) || safeUrl(src.link);
    open.hidden = !link;
    if (link) open.href = link;
  }

  async function show(src) {
    const d = dialog();
    const mine = ++seq;
    d.querySelector("#np-meta").innerHTML = `<span class="badge ${TAG[src.tag] || "badge-off"}">${esc((src.tag || "news").toLowerCase())}</span> `
      + `${esc(src.source)}${src.time ? " · " + esc(new Date(src.time).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })) : ""}`;
    d.querySelector("#np-body").innerHTML = `<h2 class="np-title" id="np-title">${esc(src.title)}</h2><p class="muted">Explaining…</p>`;
    const open = d.querySelector("#np-open");
    open.hidden = !safeUrl(src.link);
    if (safeUrl(src.link)) open.href = src.link;
    if (!d.open) d.showModal();
    try {
      const q = new URLSearchParams({ title: src.title, source: src.source || "", time: src.time || "", link: src.link || "", context: src.context || "market" });
      const r = await fetch(`/api/news/explain?${q}`);
      const body = await r.json();
      if (!r.ok) throw new Error(body.error || `HTTP ${r.status}`);
      if (mine === seq) render(body, src);
    } catch (e) {
      if (mine === seq) d.querySelector("#np-body").insertAdjacentHTML("beforeend", `<p class="alert alert-error">${esc(e.message)}</p>`);
    }
  }

  document.addEventListener("click", (e) => {
    const a = e.target.closest("a.news-open");
    if (!a || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return; // let ctrl/middle-click open the article
    e.preventDefault();
    show({ ...a.dataset });
  });

  window.NewsPopup = { item, list, show };
})();
