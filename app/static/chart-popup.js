// Stock chart pop-up: a small chart button next to a stock in any list opens the ICT chart
// for that stock in a dialog on the same page (the chart page in "embed" mode), with links to
// the full chart and the research note. Display only.
(() => {
  "use strict";
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const ICON = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">'
    + '<path d="M7 4v3M7 15v5M17 4v5M17 17v3"/><rect x="5" y="7" width="4" height="8" rx="1"/><rect x="15" y="9" width="4" height="8" rx="1"/></svg>';

  // The button for one stock. Put it next to the stock's name in a list.
  function button(sym, name) {
    return `<button type="button" class="chart-btn" data-chart-sym="${esc(sym)}" data-chart-name="${esc(name || "")}"`
      + ` title="ICT chart for ${esc(sym)}" aria-label="Open the ICT chart for ${esc(sym)}">${ICON}</button>`;
  }

  let dlg = null;
  function dialog() {
    if (dlg) return dlg;
    dlg = document.createElement("dialog");
    dlg.className = "modal chart-modal";
    dlg.setAttribute("aria-labelledby", "cp-title");
    dlg.innerHTML = `
      <header class="modal-head">
        <div class="modal-title"><h2 id="cp-title"></h2><span class="muted small" id="cp-name"></span></div>
        <span class="nav-spacer"></span>
        <a class="btn btn-inline" id="cp-research">Research</a>
        <a class="btn btn-inline" id="cp-full" target="_blank" rel="noopener">Open full chart ↗</a>
        <button class="icon-btn" id="cp-close" type="button" title="Close (Esc)">
          <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>
          <span class="sr-only">Close</span>
        </button>
      </header>
      <iframe class="chart-frame" id="cp-frame" title="ICT chart"></iframe>`;
    document.body.appendChild(dlg);
    dlg.querySelector("#cp-close").addEventListener("click", () => dlg.close());
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); }); // the backdrop
    // stop the chart's polling and live stream when the pop-up closes
    dlg.addEventListener("close", () => { dlg.querySelector("#cp-frame").src = "about:blank"; });
    return dlg;
  }

  function open(sym, name) {
    const d = dialog();
    const s = String(sym || "").trim().toUpperCase();
    if (!s) return;
    const q = encodeURIComponent(s);
    d.querySelector("#cp-title").textContent = s;
    d.querySelector("#cp-name").textContent = name || "";
    d.querySelector("#cp-research").href = `/research?sym=${q}`;
    d.querySelector("#cp-full").href = `/chart?symbol=${q}`;
    d.querySelector("#cp-frame").src = `/chart?symbol=${q}&embed=1`;
    if (!d.open) d.showModal();
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-chart-sym]");
    if (!b) return;
    e.preventDefault();
    e.stopPropagation(); // a row's own click (for example, open research) must not also fire
    open(b.dataset.chartSym, b.dataset.chartName);
  });

  window.ChartPopup = { button, open };
})();
