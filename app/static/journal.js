/* Trading journal: dashboard tile + pop-up (list of days · day detail · day form · screenshots).
 * One entry covers one trading day and holds that day's trades.
 * New entry: choose the day (and edit the saved checklist if needed), then add the trades.
 * Data: GET/POST /api/journal (app/journal_routes.py). Stored locally under data/journal.
 * All user text is inserted with textContent (never innerHTML).
 */
(() => {
  "use strict";
  const dlg = document.getElementById("journal-dialog");
  if (!dlg) return;
  const $ = (id) => document.getElementById(id);
  const csrf = dlg.dataset.csrf;
  const imgBase = dlg.dataset.imgBase; // ".../journal/image/"
  const maxImages = Number(dlg.dataset.maxImages || 8);
  const maxTrades = Number(dlg.dataset.maxTrades || 20);
  const listEl = $("jd-list");
  const pane = $("jd-pane");
  const formTpl = $("jd-form-tpl");
  const tradeTpl = $("jd-trade-tpl");
  const startTpl = $("jd-start-tpl");

  const TEXT_NAMES = ["time", "session", "instrument", "direction", "strategy", "bias", "market_state", "draw_on_liquidity",
    "news", "entry", "stop", "tp1", "tp2", "qty", "exit", "pnl", "rule_adherence", "execution_quality", "lessons", "notes"];
  const CARRY = ["bias", "market_state", "news"]; // day-wide context copied into a new trade

  let entries = []; // day entries, newest first
  let checklist = []; // the saved checklist new entries start with
  let selected = null; // day entry id
  let dirty = false;

  // ------------------------------------------------------------------ helpers
  const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
  const inr = (v) => (v === null || v === undefined ? "—" : inrFmt.format(v));
  const num = (v) => (v === null || v === undefined ? "—" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 }));
  const pnlClass = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "flat");
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const longDate = (d) =>
    new Date(`${d}T00:00:00`).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
  function el(tag, attrs = {}, ...children) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) n.append(c.nodeType ? c : document.createTextNode(c));
    return n;
  }
  async function api(url, opts = {}) {
    const r = await fetch(url, { ...opts, headers: { "X-CSRF-Token": csrf, ...(opts.headers || {}) } });
    let body = {};
    try { body = await r.json(); } catch (e) { /* non-JSON error */ }
    if (!r.ok) {
      const err = new Error(body.error || `Request failed (${r.status})`);
      err.body = body;
      throw err;
    }
    return body;
  }
  const todayIST = () => new Date(Date.now() + 19800000).toISOString().slice(0, 10);
  const nowIST = () => new Date(Date.now() + 19800000).toISOString().slice(11, 16);

  // ------------------------------------------------------------------ data
  async function load() {
    const d = await api("/api/journal");
    entries = d.entries;
    checklist = d.checklist;
    renderSummary(d.summary);
    renderList();
  }

  function renderSummary(s) {
    $("jd-summary").textContent = s.count
      ? `${plural(s.days, "day")} · ${plural(s.count, "trade")} · ${s.wins} won · ${s.losses} lost · net ${inr(s.net)}`
      : "No trades journaled yet";
    // dashboard tile
    $("jt-count").textContent = s.count;
    $("jt-count").nextElementSibling.textContent = `trade${s.count === 1 ? "" : "s"} journaled`;
    const meta = $("jt-meta");
    meta.replaceChildren();
    if (s.count) {
      meta.append(`${s.wins} won · ${s.losses} lost · net `, el("span", { class: pnlClass(s.net), text: inr(s.net) }));
    } else {
      meta.append(el("span", { class: "muted", text: "Journal each trading day with its trades." }));
    }
    const last = $("jt-last");
    last.replaceChildren();
    if (s.last) {
      last.append(`Last: ${s.last.date} · ${plural(s.last.trade_count, "trade")}`);
      if (s.last.net !== null && s.last.net !== undefined) last.append(" · ", el("span", { class: pnlClass(s.last.net), text: inr(s.last.net) }));
    }
  }

  function renderList() {
    listEl.replaceChildren();
    if (!entries.length) {
      listEl.append(el("li", { class: "journal-empty muted", text: "Your journaled days will appear here." }));
      return;
    }
    for (const d of entries) {
      const instruments = [...new Set(d.trades.map((t) => t.instrument))];
      const item = el("button", { type: "button", class: "journal-item" + (d.id === selected ? " active" : ""), onclick: () => select(d.id) },
        el("span", { class: "ji-top" },
          el("span", { class: "ji-date", text: longDate(d.date) }),
          d.net !== null ? el("span", { class: `ji-pnl ${pnlClass(d.net)}`, text: inr(d.net) }) : null),
        el("span", { class: "ji-inst", text: `${plural(d.trade_count, "trade")} · ${d.wins} won · ${d.losses} lost` }),
        el("span", { class: "ji-sub" },
          el("span", { class: "muted", text: instruments.slice(0, 3).join(", ") + (instruments.length > 3 ? ` +${instruments.length - 3}` : "") }),
          d.image_count ? el("span", { class: "muted", text: `🖼 ${d.image_count}` }) : null));
      listEl.append(el("li", {}, item));
    }
  }

  // ------------------------------------------------------------------ views
  function confirmLeave() {
    return !dirty || window.confirm("Discard the changes to this entry?");
  }

  function select(id) {
    if (!confirmLeave()) return;
    selected = id;
    dirty = false;
    renderList();
    const d = entries.find((x) => x.id === id);
    if (d) showDetail(d); else showEmpty();
  }

  function showEmpty() {
    pane.replaceChildren(el("div", { class: "journal-placeholder" },
      el("p", { class: "muted", text: entries.length ? "Select a day on the left, or start a new entry." : "No days journaled yet." }),
      el("button", { type: "button", class: "btn btn-primary btn-inline", text: "+ New entry", onclick: () => openStart() })));
  }

  function kv(label, value, cls) {
    return [el("dt", { text: label }), el("dd", { class: cls || null, text: value === "" || value === null || value === undefined ? "—" : value })];
  }

  function tradeBlock(t, n, items) {
    const done = new Set(t.checklist || []);
    const shots = el("div", { class: "jd-shots" },
      t.images.length
        ? t.images.map((name) => el("button", { type: "button", class: "jd-shot", title: "View full size", onclick: () => openLightbox(imgBase + name) },
            el("img", { src: imgBase + name, alt: `Screenshot of ${t.instrument}`, loading: "lazy" })))
        : el("p", { class: "muted small", text: "No screenshots attached." }));
    return el("article", { class: "jd-trade" },
      el("header", { class: "jd-detail-head" },
        el("div", {},
          el("span", { class: "muted small mono", text: `Trade ${n} · ${t.trade_id}${t.source_id ? " · from Dhan" : ""}` }),
          el("h4", { class: "jd-trade-name", text: t.instrument }),
          el("span", { class: "muted small", text: [t.time, t.session].filter(Boolean).join(" · ") })),
        el("div", { class: "jd-result" },
          el("span", { class: `jd-trade-pnl ${pnlClass(t.pnl)}`, text: inr(t.pnl) }),
          el("span", { class: "muted small", text: t.r !== null ? `${t.r > 0 ? "+" : ""}${t.r} R` : "R: —" }))),
      el("div", { class: "jd-sections" },
        el("section", { class: "jd-box" }, el("h4", { text: "Trade" }),
          el("dl", { class: "kv" }, kv("Direction", t.direction), kv("Strategy", t.strategy), kv("Daily bias", t.bias),
            kv("Market state", t.market_state), kv("Draw on liquidity", t.draw_on_liquidity), kv("News", t.news))),
        el("section", { class: "jd-box" }, el("h4", { text: "Execution" }),
          el("dl", { class: "kv kv-num" }, kv("Entry", num(t.entry)), kv("Stop-loss", num(t.stop)), kv("Take-profit 1", num(t.tp1)),
            kv("Take-profit 2", num(t.tp2)), kv("Quantity", num(t.qty)), kv("Exit", num(t.exit)), kv("Net P&L", inr(t.pnl), pnlClass(t.pnl))))),
      el("section", { class: "jd-box" }, el("h4", { text: "Setup checklist" }),
        el("ul", { class: "jd-checks" }, items.map((c) =>
          el("li", { class: done.has(c.key) ? "ok" : "no" }, el("span", { "aria-hidden": "true", text: done.has(c.key) ? "✓" : "✕" }), " ", c.label,
            el("span", { class: "sr-only", text: done.has(c.key) ? " (yes)" : " (no)" }))))),
      el("section", { class: "jd-box" }, el("h4", { text: "Review" }),
        el("dl", { class: "kv jd-review" }, kv("Followed the rules?", t.rule_adherence), kv("Execution quality", t.execution_quality),
          kv("Rules broken", (t.rules_broken || []).join("; ")), kv("Key lessons", t.lessons), kv("Notes", t.notes))),
      el("section", { class: "jd-box" }, el("h4", { text: `Screenshots (${t.images.length})` }), shots));
  }

  function showDetail(d) {
    pane.scrollTop = 0;
    const items = d.checklist_items || [];
    pane.replaceChildren(
      el("div", { class: "jd-detail" },
        el("header", { class: "jd-detail-head" },
          el("div", {},
            el("span", { class: "muted small", text: "Journal entry" }),
            el("h3", { text: longDate(d.date) }),
            el("span", { class: "muted small", text: `${plural(d.trade_count, "trade")} · ${d.wins} won · ${d.losses} lost` })),
          el("div", { class: "jd-result" },
            el("span", { class: `jd-pnl ${pnlClass(d.net)}`, text: inr(d.net) }),
            el("span", { class: "muted small", text: "net P&L for the day" }))),
        d.trades.map((t, i) => tradeBlock(t, i + 1, items)),
        el("div", { class: "actions" },
          el("button", { type: "button", class: "btn btn-primary btn-inline", text: "Edit entry", onclick: () => openForm(d) }),
          el("button", { type: "button", class: "btn btn-ghost", text: "Delete entry", onclick: () => remove(d) }))));
  }

  // ------------------------------------------------------------------ new entry: day + checklist
  function openStart() {
    if (!confirmLeave()) return;
    dirty = false;
    selected = null;
    renderList();
    const frag = startTpl.content.cloneNode(true);
    const form = frag.querySelector("form");
    const errBox = form.querySelector(".jf-error");
    const box = form.querySelector(".jf-cl");
    form.elements.date.value = todayIST();
    form.elements.date.max = todayIST();
    const showError = (msg) => { errBox.textContent = msg; errBox.hidden = false; };

    function viewChecklist() {
      box.replaceChildren(
        el("ol", { class: "jf-cl-list" }, checklist.map((c) => el("li", { text: c.label }))),
        el("button", { type: "button", class: "btn btn-ghost btn-inline", text: "Edit checklist", onclick: editChecklist }));
    }

    function editChecklist() {
      errBox.hidden = true;
      const rows = el("ol", { class: "jf-cl-edit" });
      const addRow = (item) => {
        const input = el("input", { class: "jf-cl-input", maxlength: "120", "aria-label": "Checklist item", value: item ? item.label : "" });
        if (item) input.dataset.key = item.key;
        const li = el("li", {}, input,
          el("button", { type: "button", class: "icon-btn icon-btn-sm", title: "Remove this item", "aria-label": "Remove this item", text: "✕", onclick: () => li.remove() }));
        rows.append(li);
        return input;
      };
      checklist.forEach(addRow);
      box.replaceChildren(rows,
        el("div", { class: "actions" },
          el("button", { type: "button", class: "btn btn-ghost btn-inline", text: "+ Add item", onclick: () => addRow(null).focus() }),
          el("button", { type: "button", class: "btn btn-primary btn-inline", text: "Save checklist", onclick: saveChecklist }),
          el("button", { type: "button", class: "btn btn-ghost", text: "Cancel", onclick: () => { errBox.hidden = true; viewChecklist(); } })));

      async function saveChecklist() {
        const items = [...rows.querySelectorAll(".jf-cl-input")]
          .map((i) => ({ key: i.dataset.key || "", label: i.value.trim() }))
          .filter((i) => i.label);
        if (!items.length) { showError("The checklist needs at least one item."); return; }
        try {
          const res = await api("/api/journal/checklist", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ items }),
          });
          checklist = res.checklist;
          errBox.hidden = true;
          viewChecklist();
        } catch (e) {
          showError(e.message);
        }
      }
    }

    form.querySelector(".jf-cancel").addEventListener("click", () => {
      if (entries.length) select(entries[0].id); else showEmpty();
    });
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const day = form.elements.date.value;
      if (!day) { showError("Choose the day you are journaling."); return; }
      const existing = entries.find((x) => x.date === day);
      if (existing) openForm(existing, { note: `${longDate(day)} already has an entry. Add your trades to it below.` });
      else openForm(null, { date: day });
    });
    const importBtn = form.querySelector(".jf-import");
    importBtn.addEventListener("click", async () => {
      const day = form.elements.date.value;
      if (!day) { showError("Choose the day to import."); return; }
      errBox.hidden = true;
      importBtn.disabled = true;
      importBtn.textContent = "Importing…";
      try {
        const res = await api("/api/journal/import", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ date: day }),
        });
        if (!res.id) showError(`Dhan has no closed trades for ${longDate(day)}.`);
        else {
          await load();
          document.dispatchEvent(new CustomEvent("journal:changed"));
          select(res.id);
        }
      } catch (e) {
        showError(e.message);
      }
      importBtn.disabled = false;
      importBtn.textContent = "Import from Dhan";
    });

    viewChecklist();
    pane.scrollTop = 0;
    pane.replaceChildren(el("h3", { class: "jf-title", text: "New journal entry" }), form);
    form.elements.date.focus();
  }

  // ------------------------------------------------------------------ day form with trades
  function openForm(day, opts = {}) {
    if (!confirmLeave()) return;
    selected = day ? day.id : null;
    renderList();
    const items = day ? day.checklist_items || [] : checklist;
    const frag = formTpl.content.cloneNode(true);
    const form = frag.querySelector("form");
    const errBox = form.querySelector(".jf-error");
    const noteBox = form.querySelector(".jf-note");
    const list = form.querySelector(".jf-trades");
    const addBtn = form.querySelector(".jf-add-trade");
    const dayInput = form.elements.date;
    dayInput.value = day ? day.date : opts.date;
    dayInput.max = todayIST();
    if (opts.note) { noteBox.textContent = opts.note; noteBox.hidden = false; }
    const sections = []; // { node, trade, pending: File[], removed: Set }

    function showError(msg) { errBox.textContent = msg; errBox.hidden = false; errBox.scrollIntoView({ block: "nearest" }); }

    function renumber() {
      sections.forEach((s, i) => { s.node.querySelector(".jf-trade-title").textContent = `Trade ${i + 1}${s.trade.trade_id ? " · " + s.trade.trade_id : ""}`; });
      addBtn.disabled = sections.length >= maxTrades;
    }

    function addTrade(trade, prefill = {}) {
      const node = tradeTpl.content.firstElementChild.cloneNode(true);
      const s = { node, trade: trade || {}, pending: [], removed: new Set() };
      const v = { ...prefill, ...(trade || {}) };
      for (const name of TEXT_NAMES) {
        const input = node.querySelector(`[name="${name}"]`);
        if (input && v[name] !== undefined && v[name] !== null) input.value = v[name];
      }
      const checked = new Set(v.checklist || []);
      node.querySelector(".jf-checks").append(...items.map((c) =>
        el("label", { class: "check" }, el("input", { type: "checkbox", "data-key": c.key, checked: checked.has(c.key) }), " ", c.label)));

      const fileInput = node.querySelector('input[type="file"]');
      const drop = node.querySelector(".jf-drop");
      const thumbs = node.querySelector(".jf-thumbs");
      s.renderThumbs = () => {
        thumbs.replaceChildren();
        for (const name of s.trade.images || []) {
          const gone = s.removed.has(name);
          thumbs.append(el("div", { class: "jf-thumb" + (gone ? " removed" : "") },
            el("img", { src: imgBase + name, alt: "Attached screenshot" }),
            el("button", { type: "button", class: "jf-thumb-x", title: gone ? "Keep this screenshot" : "Remove this screenshot",
              text: gone ? "↺" : "✕", onclick: () => { gone ? s.removed.delete(name) : s.removed.add(name); dirty = true; s.renderThumbs(); } })));
        }
        s.pending.forEach((file, i) => {
          const url = URL.createObjectURL(file);
          thumbs.append(el("div", { class: "jf-thumb new" },
            el("img", { src: url, alt: `New screenshot ${file.name}`, onload: () => URL.revokeObjectURL(url) }),
            el("button", { type: "button", class: "jf-thumb-x", title: "Remove", text: "✕", onclick: () => { s.pending.splice(i, 1); s.renderThumbs(); } })));
        });
      };
      s.addFiles = (files) => {
        errBox.hidden = true;
        const kept = (s.trade.images || []).filter((n) => !s.removed.has(n)).length;
        for (const f of files) {
          if (!/^image\/(png|jpeg|webp|gif)$/.test(f.type)) { showError(`${f.name || "That file"} is not a PNG, JPEG, WebP or GIF image.`); continue; }
          if (f.size > 10 * 1024 * 1024) { showError(`${f.name} is larger than 10 MB.`); continue; }
          if (kept + s.pending.length >= maxImages) { showError(`At most ${maxImages} screenshots per trade.`); break; }
          s.pending.push(f);
          dirty = true;
        }
        s.renderThumbs();
      };
      drop.addEventListener("click", () => fileInput.click());
      drop.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); fileInput.click(); } });
      fileInput.addEventListener("change", () => { s.addFiles([...fileInput.files]); fileInput.value = ""; });
      ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (ev) => { ev.preventDefault(); drop.classList.add("over"); }));
      ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
      drop.addEventListener("drop", (ev) => { ev.preventDefault(); s.addFiles([...ev.dataTransfer.files]); });

      node.querySelector(".jf-remove-trade").addEventListener("click", () => {
        if (sections.length === 1) { showError("An entry needs at least one trade. Delete the whole entry instead."); return; }
        const n = sections.indexOf(s) + 1;
        const shots = (s.trade.images || []).length;
        const what = node.querySelector('[name="instrument"]').value.trim() || `trade ${n}`;
        if (!window.confirm(`Remove ${what} from this entry${shots ? ` (and its ${plural(shots, "screenshot")})` : ""}? It is deleted when you save.`)) return;
        sections.splice(sections.indexOf(s), 1);
        node.remove();
        dirty = true;
        renumber();
      });

      s.renderThumbs();
      sections.push(s);
      list.append(node);
      renumber();
      return s;
    }

    function readTrade(s, i) {
      const t = { id: s.trade.id || "", upload: `t${i}`, remove_images: [...s.removed] };
      for (const name of TEXT_NAMES) {
        const input = s.node.querySelector(`[name="${name}"]`);
        if (input) t[name] = input.value;
      }
      t.checklist = [...s.node.querySelectorAll(".jf-checks input:checked")].map((c) => c.dataset.key);
      return t;
    }

    addBtn.addEventListener("click", () => {
      const last = sections.length ? readTrade(sections[sections.length - 1], 0) : {};
      const prefill = Object.fromEntries(CARRY.map((k) => [k, last[k] || ""]));
      if (dayInput.value === todayIST()) prefill.time = nowIST();
      const s = addTrade(null, prefill);
      dirty = true;
      s.node.scrollIntoView({ block: "start", behavior: "smooth" });
      s.node.querySelector('[name="instrument"]').focus({ preventScroll: true });
    });
    form.addEventListener("paste", (ev) => {
      const files = [...(ev.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
      if (!files.length) return;
      ev.preventDefault();
      const host = ev.target.closest && ev.target.closest(".jf-trade");
      const s = sections.find((x) => x.node === host) || sections[sections.length - 1];
      s.addFiles(files.map((f, i) => new File([f], f.name && f.name !== "image.png" ? f.name : `pasted-${Date.now()}-${i}.png`, { type: f.type })));
    });
    form.addEventListener("input", () => { dirty = true; });
    form.querySelector(".jf-cancel").addEventListener("click", () => {
      if (!confirmLeave()) return;
      dirty = false;
      if (day) showDetail(entries.find((x) => x.id === day.id) || day);
      else if (entries.length) select(entries[0].id);
      else showEmpty();
    });
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      errBox.hidden = true;
      if (!dayInput.value) { showError("Choose the day you are journaling."); return; }
      const trades = sections.map(readTrade);
      const missing = trades.findIndex((t) => !t.instrument.trim());
      if (missing >= 0) {
        showError(`Trade ${missing + 1}: enter the instrument (e.g. NIFTY 25200 CE).`);
        sections[missing].node.querySelector('[name="instrument"]').focus();
        return;
      }
      const fd = new FormData();
      const known = day ? day.trades.map((t) => t.id) : [];
      fd.append("payload", JSON.stringify({ date: dayInput.value, trades, known }));
      sections.forEach((s, i) => s.pending.forEach((f) => fd.append(`images-t${i}`, f, f.name)));
      const btn = form.querySelector('button[type="submit"]');
      btn.disabled = true;
      btn.textContent = "Saving…";
      try {
        const res = await api(day ? `/api/journal/${day.id}` : "/api/journal", { method: "POST", body: fd });
        dirty = false;
        await load();
        document.dispatchEvent(new CustomEvent("journal:changed"));
        select(res.entry.id);
      } catch (e) {
        showError(e.message);
        btn.disabled = false;
        btn.textContent = "Save entry";
      }
    });

    if (day) day.trades.forEach((t) => addTrade(t));
    else addTrade(null, opts.date === todayIST() ? { time: nowIST() } : {});
    pane.scrollTop = 0;
    pane.replaceChildren(el("h3", { class: "jf-title", text: day ? `Edit ${longDate(day.date)}` : `New entry · ${longDate(opts.date)}` }), form);
    dirty = false;
    if (!day) sections[0].node.querySelector('[name="instrument"]').focus();
  }

  async function remove(d) {
    const shots = d.image_count ? ` and ${plural(d.image_count, "screenshot")}` : "";
    if (!window.confirm(`Delete the entry for ${longDate(d.date)}: ${plural(d.trade_count, "trade")}${shots}? This cannot be undone.`)) return;
    try {
      await api(`/api/journal/${d.id}/delete`, { method: "POST" });
      selected = null;
      await load();
      document.dispatchEvent(new CustomEvent("journal:changed"));
      showEmpty();
    } catch (err) {
      window.alert(err.message);
    }
  }

  // ------------------------------------------------------------------ lightbox
  const lb = $("jd-lightbox");
  function openLightbox(src) { $("jd-lightbox-img").src = src; lb.hidden = false; $("jd-lightbox-close").focus(); }
  function closeLightbox() { lb.hidden = true; $("jd-lightbox-img").removeAttribute("src"); }
  $("jd-lightbox-close").addEventListener("click", closeLightbox);
  lb.addEventListener("click", (ev) => { if (ev.target === lb) closeLightbox(); });

  // ------------------------------------------------------------------ open / close
  async function open(mode) {
    if (!dlg.open) dlg.showModal();
    try {
      await load();
    } catch (e) {
      pane.replaceChildren(el("div", { class: "alert alert-error", text: e.message }));
      return;
    }
    if (mode === "new") openStart();
    else if (entries.length) select(selected && entries.some((x) => x.id === selected) ? selected : entries[0].id);
    else showEmpty();
  }
  function close() {
    if (!confirmLeave()) return;
    dirty = false;
    closeLightbox();
    dlg.close();
  }
  dlg.addEventListener("cancel", (ev) => { // Esc
    ev.preventDefault();
    if (!lb.hidden) closeLightbox(); else close();
  });
  dlg.addEventListener("click", (ev) => { if (ev.target === dlg) close(); }); // click on the backdrop
  $("jd-close").addEventListener("click", close);
  $("jd-new").addEventListener("click", () => openStart());
  $("journal-open").addEventListener("click", () => open("list"));
  $("journal-new").addEventListener("click", () => open("new"));
})();
