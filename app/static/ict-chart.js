/* ICT chart workspace: TradingView Lightweight Charts v5 + zones from the ict-smc-algo skill.
 *
 * - ZonesPrimitive draws the ICT overlays (boxes, segments, dots, labels).
 * - DrawingsPrimitive draws user drawings (trend line, horizontal line, rectangle, measure),
 *   selection handles, and blue price/time axis labels for the selected drawing.
 * - Drawings are stored per symbol in localStorage, anchored to time + price so they survive
 *   timeframe changes.
 * Every ICT mark carries a text label, so colour is never the only cue.
 */
(function () {
  "use strict";
  const LWC = window.LightweightCharts;
  const app = document.getElementById("tv-app");
  const el = document.getElementById("ict-chart");
  if (!LWC || !app || !el) return;

  const $ = (id) => document.getElementById(id);
  const qsa = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  // ------------------------------------------------------------------ state
  const LAYERS = qsa("#lg-layers .tv-legend-layer").map((n) => n.dataset.layer);
  const DEFAULT_OFF = ["pd", "breaker", "rejection", "bpr", "vi", "htf", "mmm", "po3", "cpr", "zones"];
  const LAYERS_VERSION = 2; // bump to reset saved layer choices when the layer set changes
  const store = {
    get(k, d) {
      try {
        const v = localStorage.getItem("ict." + k);
        return v == null ? d : JSON.parse(v);
      } catch (e) {
        return d;
      }
    },
    set(k, v) {
      try { localStorage.setItem("ict." + k, JSON.stringify(v)); } catch (e) { /* storage full or blocked */ }
    },
  };
  const isoToday = () => new Date(Date.now() + 19800000).toISOString().slice(0, 10);
  const state = Object.assign(
    {
      symbol: "NIFTY", tf: "5m", mode: "live", end: isoToday(), sessions: null,
      layers: {}, spent: false, magnet: true, hidden: false, theme: "dark", panel: true, legendOpen: true,
    },
    store.get("state", {})
  );
  state.theme = window.AppTheme ? window.AppTheme.get() : "dark"; // the chart follows the app theme (theme.js)
  const defaultLayers = () => Object.fromEntries(LAYERS.map((l) => [l, !DEFAULT_OFF.includes(l)]));
  if (state.layersVersion !== LAYERS_VERSION) {
    state.layers = defaultLayers();
    state.layersVersion = LAYERS_VERSION;
    state.legendOpen = false; // 20+ layers: start with the legend folded
  }
  LAYERS.forEach((l) => { if (!(l in state.layers)) state.layers[l] = !DEFAULT_OFF.includes(l); });
  // ?symbol=X opens that chart; ?embed=1 is the pop-up (chart-popup.js), which never
  // overwrites the chart settings saved in this browser
  const EMBED = app.dataset.embed === "1";
  const INDICES = (app.dataset.indices || "").split(",").filter(Boolean);
  if (app.dataset.symbol) { state.symbol = app.dataset.symbol; state.mode = "live"; }
  const save = () => { if (!EMBED) store.set("state", state); };

  // ------------------------------------------------------------------ theme
  // Light: classic TradingView candles (#26a69a / #ef5350); dark: the app's green / pink. Zone colours avoid the candle
  // hues so a zone never reads as a candle; bull / bear also differ by label (▲ ▼) and style.
  const THEMES = {
    light: { bg: "#ffffff", text: "#131722", muted: "#787b86", grid: "#f0f3fa", border: "#e0e3eb",
             up: "#26a69a", down: "#ef5350", accent: "#2962ff", labelBg: "rgba(255,255,255,0.88)" },
    // dark canvas = the app's navy palette (style.css); candles use its --pos / --neg
    dark: { bg: "#13202d", text: "#e6eff8", muted: "#8e9fb1", grid: "#1a2938", border: "#213243",
            up: "#88d6af", down: "#ffb4ab", accent: "#d0bcff", labelBg: "rgba(19,32,45,0.88)" },
  };
  const ZONES = {
    light: {
      fvg: { bull: "#2962ff", bear: "#ff6d00" }, ifvg: { bull: "#7b1fa2", bear: "#c2185b" },
      ob: { bull: "#00838f", bear: "#6d4c41" }, breaker: { bull: "#283593", bear: "#bf360c" },
      rejection: { bull: "#546e7a", bear: "#546e7a" }, bpr: { bull: "#f9a825", bear: "#f9a825" },
      vi: { bull: "#8d6e63", bear: "#8d6e63" }, org: { bull: "#37474f", bear: "#37474f" },
      cpr: { bull: "#8e24aa", bear: "#8e24aa", PWH: "#5e35b1", PWL: "#5e35b1" },
      zones: { bull: "#00897b", bear: "#e65100" },
      pd: { bull: "#2962ff", bear: "#ff6d00", neutral: "#616161" }, htf: "#ffab00",
      levels: { PDH: "#212121", PDL: "#212121", ORH: "#1a237e", ORL: "#1a237e" },
      liquidity: { swing: "#78909c", EQH: "#0277bd", EQL: "#0277bd" }, sweeps: "#e65100",
      bos: "#455a64", mss: "#1565c0", fpfvg: "#2962ff", mmm: "#6200ea", po3: "#9e9e9e",
      obsidian: { entry: "#000000", stop: "#d50000", tp1: "#00a152", tp2: "#00a152" },
      killzones: { morning: "#2962ff", midday: "#9e9e9e", afternoon: "#ff6d00" },
      sessions: "#000000", disp: "#000000",
    },
  };
  ZONES.dark = {
    ...ZONES.light,
    levels: { PDH: "#e0e0e0", PDL: "#e0e0e0", ORH: "#9fa8da", ORL: "#9fa8da" },
    bos: "#b0bec5", mss: "#64b5f6", sessions: "#d1d4dc", disp: "#ffffff",
    obsidian: { entry: "#ffffff", stop: "#ff5252", tp1: "#69f0ae", tp2: "#69f0ae" },
    org: { bull: "#b0bec5", bear: "#b0bec5" }, ob: { bull: "#4dd0e1", bear: "#bcaaa4" },
    breaker: { bull: "#7986cb", bear: "#ff8a65" },
    cpr: { bull: "#ce93d8", bear: "#ce93d8", PWH: "#b39ddb", PWL: "#b39ddb" },
    zones: { bull: "#4db6ac", bear: "#ffab91" },
  };
  let P = THEMES[state.theme] || THEMES.light;
  let Z = ZONES[state.theme] || ZONES.light;
  const DRAW_COLORS = ["#2962ff", "#f23645", "#089981", "#ff9800", "#9c27b0", "#787b86"];
  function rgba(hex, a) {
    const h = hex.replace("#", "");
    const n = parseInt(h.length === 3 ? h.split("").map((x) => x + x).join("") : h, 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  }
  // swatch colour per layer (legend + layer menu), taken from the same palette as the chart
  function swatchStyle(layer) {
    const pair = (o) => `linear-gradient(90deg, ${o.bull} 50%, ${o.bear} 50%)`;
    const map = {
      sessions: `repeating-linear-gradient(90deg, ${Z.sessions} 0 2px, transparent 2px 4px)`,
      killzones: pair({ bull: rgba(Z.killzones.morning, 0.35), bear: rgba(Z.killzones.afternoon, 0.35) }),
      levels: Z.levels.PDH, org: Z.org.bull, pd: pair(Z.pd), liquidity: Z.liquidity.swing,
      sweeps: Z.sweeps, bos: Z.bos, mss: Z.mss, disp: "transparent", fvg: pair(Z.fvg),
      fpfvg: Z.fpfvg, ifvg: pair(Z.ifvg), ob: pair(Z.ob), breaker: pair(Z.breaker),
      rejection: Z.rejection.bull, bpr: Z.bpr.bull, vi: Z.vi.bull, htf: Z.htf,
      obsidian: Z.obsidian.entry, mmm: Z.mmm, po3: Z.po3, cpr: Z.cpr.bull, zones: pair(Z.zones),
    };
    return map[layer] || P.muted;
  }
  function paintSwatches() {
    qsa("[data-swatch]").forEach((sw) => {
      const l = sw.dataset.swatch;
      sw.style.background = swatchStyle(l);
      sw.style.border = l === "disp" ? `1.5px solid ${Z.disp}` : l === "ifvg" ? `1.5px dashed ${Z.ifvg.bull}` : "";
    });
  }

  // ------------------------------------------------------------------ chart
  const chart = LWC.createChart(el, { autoSize: true, ...chartOptions() });
  const series = chart.addSeries(LWC.CandlestickSeries, seriesOptions());
  const markersApi = LWC.createSeriesMarkers(series, []);
  const ts = () => chart.timeScale();

  function chartOptions() {
    return {
      layout: { background: { type: "solid", color: P.bg }, textColor: P.text, fontSize: 11,
                fontFamily: '-apple-system, "Segoe UI", Roboto, Ubuntu, sans-serif' },
      grid: { vertLines: { color: P.grid }, horzLines: { color: P.grid } },
      rightPriceScale: { borderColor: P.border, scaleMargins: { top: 0.12, bottom: 0.08 } },
      timeScale: { borderColor: P.border, timeVisible: true, secondsVisible: false, rightOffset: 8 },
      crosshair: {
        mode: LWC.CrosshairMode.Normal,
        vertLine: { color: rgba(P.muted, 0.7), labelBackgroundColor: P.text },
        horzLine: { color: rgba(P.muted, 0.7), labelBackgroundColor: P.text },
      },
    };
  }
  function seriesOptions() {
    return { upColor: P.up, downColor: P.down, borderVisible: true, borderUpColor: P.up, borderDownColor: P.down,
             wickUpColor: P.up, wickDownColor: P.down, priceLineVisible: true, lastValueVisible: true };
  }

  // time <-> logical index (works for any time, also between bars and beyond the data)
  let data = null;
  let times = [];
  let barSec = 300;
  function logicalOf(t) {
    const n = times.length;
    if (!n) return null;
    if (t <= times[0]) return (t - times[0]) / barSec;
    if (t >= times[n - 1]) return n - 1 + (t - times[n - 1]) / barSec;
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (times[mid] <= t) lo = mid; else hi = mid;
    }
    return lo + (t - times[lo]) / (times[hi] - times[lo]);
  }
  function timeOf(l) {
    const n = times.length;
    if (!n || l == null) return null;
    if (l <= 0) return Math.round(times[0] + l * barSec);
    if (l >= n - 1) return Math.round(times[n - 1] + (l - (n - 1)) * barSec);
    const i = Math.floor(l);
    return Math.round(times[i] + (l - i) * (times[i + 1] - times[i]));
  }
  // logicalToCoordinate returns 0 for some fractional logicals (e.g. 374.5) in this build of
  // Lightweight Charts, so fractional positions are interpolated between whole bars.
  function xOfLogical(l) {
    if (l == null) return null;
    const i = Math.floor(l);
    const x0 = ts().logicalToCoordinate(i);
    if (x0 == null || l === i) return x0;
    const x1 = ts().logicalToCoordinate(i + 1);
    return x1 == null ? x0 : x0 + (l - i) * (x1 - x0);
  }
  const xOf = (t) => xOfLogical(logicalOf(t));
  const yOf = (p) => series.priceToCoordinate(p);
  const fmtPrice = (p) => Number(p).toFixed(2);
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function fmtTime(t, short) {
    const d = new Date(t * 1000);
    const hm = `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
    if (short) return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${hm}`;
    return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()} ${hm}`;
  }

  // ------------------------------------------------------------------ canvas drawing helpers
  function withBitmap(target, fn) {
    target.useBitmapCoordinateSpace(({ context, horizontalPixelRatio: hr, verticalPixelRatio: vr, bitmapSize }) =>
      fn(context, hr, vr, bitmapSize));
  }
  function drawLabel(ctx, hr, vr, x, y, text, color, bg, alignRight) {
    ctx.font = `${Math.round(11 * vr)}px -apple-system, "Segoe UI", Roboto, sans-serif`;
    ctx.textBaseline = "bottom";
    const w = ctx.measureText(text).width;
    let px = x * hr + 3 * hr;
    if (alignRight) px = x * hr - w - 4 * hr;
    const py = y * vr - 2 * vr;
    ctx.fillStyle = bg || P.labelBg;
    ctx.fillRect(px - 2 * hr, py - 13 * vr, w + 4 * hr, 14 * vr);
    ctx.fillStyle = color;
    ctx.fillText(text, px, py);
  }
  const DASH = { solid: [], dashed: [6, 4], dotted: [2, 3], dashdot: [7, 3, 2, 3] };
  const setDash = (ctx, style, hr) => ctx.setLineDash((DASH[style] || []).map((v) => v * hr));
  const makeView = (z, drawFn) => {
    const renderer = { draw: (target) => drawFn(target) };
    return { update() {}, renderer: () => renderer, zOrder: () => z };
  };

  // ------------------------------------------------------------------ ICT zones primitive
  class ZonesPrimitive {
    constructor() {
      this.data = { boxes: [], lines: [], points: [], bands: [], breaks: [] };
      this.items = { boxes: [], lines: [], points: [], labels: [], bands: [], breaks: [] };
      this.views = [makeView("bottom", (t) => this.drawShapes(t)), makeView("top", (t) => this.drawLabels(t))];
    }
    attached({ requestUpdate }) { this.requestUpdate = requestUpdate; }
    detached() { this.requestUpdate = null; }
    setData(d) { this.data = d; if (this.requestUpdate) this.requestUpdate(); }
    paneViews() { return this.views; }
    updateAllViews() {
      const right = ts().width();
      const out = { boxes: [], lines: [], points: [], labels: [], bands: [], breaks: [] };
      for (const b of this.data.bands || []) {
        const x1 = xOf(b.t1), x2 = xOf(b.t2);
        if (x1 == null || x2 == null || x2 < 0 || x1 > right) continue;
        out.bands.push({ x1, x2, fill: b.fill });
        if (b.label && x2 - x1 > 60) {
          out.labels.push({ x: Math.max(x1, 0), y: 14, text: b.label, color: b.labelColor, bg: "transparent" });
        }
      }
      for (const t of this.data.breaks || []) {
        const l = logicalOf(t);
        if (l == null) continue;
        const x = xOfLogical(l - 0.5);
        if (x != null && x >= 0 && x <= right) out.breaks.push({ x, color: this.data.breakColor });
      }
      for (const b of this.data.boxes) {
        const x1 = xOf(b.t1), x2b = xOf(b.t2), y1 = yOf(b.top), y2 = yOf(b.bottom);
        if (x1 == null || x2b == null || y1 == null || y2 == null) continue;
        const x2 = b.extend ? right : x2b + 4;
        if (x2 < 0 || x1 > right) continue;
        out.boxes.push({ x1, x2, y1: Math.min(y1, y2), y2: Math.max(y1, y2), fill: b.fill, stroke: b.stroke,
                         style: b.style || "solid", width: b.width || 1, ceY: b.ce != null ? yOf(b.ce) : null });
        if (b.label && x2 - x1 > 34) {
          out.labels.push({ x: Math.max(x1, 0), y: Math.min(y1, y2) + 14, text: b.label, color: b.labelColor || P.text });
        }
      }
      for (const l of this.data.lines) {
        const x1 = xOf(l.t1), x2b = xOf(l.t2), y = yOf(l.price);
        if (x1 == null || x2b == null || y == null) continue;
        const x2 = l.extend ? right : x2b;
        if (x2 < 0 || x1 > right) continue;
        out.lines.push({ x1, x2, y, color: l.color, width: l.width, style: l.style || "solid" });
        if (l.label && x2 - Math.max(x1, 0) > 40) {
          out.labels.push({ x: Math.min(x2, right), y, text: l.label, color: l.labelColor || l.color, right: true });
        }
      }
      for (const p of this.data.points) {
        const x = xOf(p.t), y = yOf(p.price);
        if (x != null && y != null) out.points.push({ x, y, color: p.color });
      }
      this.items = out;
    }
    drawShapes(target) {
      const it = this.items;
      withBitmap(target, (ctx, hr, vr, size) => {
        for (const b of it.bands) {
          ctx.fillStyle = b.fill;
          ctx.fillRect(Math.round(b.x1 * hr), 0, Math.max(Math.round((b.x2 - b.x1) * hr), 1), size.height);
        }
        for (const b of it.boxes) {
          const x = Math.round(b.x1 * hr), y = Math.round(b.y1 * vr);
          const w = Math.max(Math.round((b.x2 - b.x1) * hr), 1), h = Math.max(Math.round((b.y2 - b.y1) * vr), 1);
          if (b.fill) { ctx.fillStyle = b.fill; ctx.fillRect(x, y, w, h); }
          if (b.stroke) {
            ctx.lineWidth = Math.max(1, b.width * hr);
            setDash(ctx, b.style, hr);
            ctx.strokeStyle = b.stroke;
            ctx.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
          }
          if (b.ceY != null) {
            setDash(ctx, "dotted", hr);
            ctx.lineWidth = Math.max(1, hr);
            ctx.strokeStyle = b.stroke || b.fill;
            ctx.beginPath();
            ctx.moveTo(x, Math.round(b.ceY * vr) + 0.5);
            ctx.lineTo(x + w, Math.round(b.ceY * vr) + 0.5);
            ctx.stroke();
          }
        }
        for (const l of it.lines) {
          ctx.lineWidth = Math.max(1, l.width * hr);
          setDash(ctx, l.style, hr);
          ctx.strokeStyle = l.color;
          ctx.beginPath();
          const y = Math.round(l.y * vr) + 0.5;
          ctx.moveTo(Math.round(l.x1 * hr), y);
          ctx.lineTo(Math.round(l.x2 * hr), y);
          ctx.stroke();
        }
        for (const br of it.breaks) {
          setDash(ctx, "dotted", hr);
          ctx.lineWidth = Math.max(1, hr);
          ctx.strokeStyle = br.color;
          ctx.beginPath();
          const x = Math.round(br.x * hr) + 0.5;
          ctx.moveTo(x, 0);
          ctx.lineTo(x, size.height);
          ctx.stroke();
        }
        ctx.setLineDash([]);
        for (const p of it.points) {
          ctx.fillStyle = p.color;
          ctx.beginPath();
          ctx.arc(p.x * hr, p.y * vr, 2.2 * hr, 0, Math.PI * 2);
          ctx.fill();
        }
      });
    }
    drawLabels(target) {
      withBitmap(target, (ctx, hr, vr) => {
        for (const t of this.items.labels) drawLabel(ctx, hr, vr, t.x, t.y, t.text, t.color, t.bg, t.right);
      });
    }
  }

  // ------------------------------------------------------------------ drawings
  let drawings = store.get(`drawings.${state.symbol}`, []);
  let selectedId = null;
  let placing = null; // {type, a, b, downAt, moved}
  let measure = null; // {a, b}
  let drag = null; // {id, part, start, orig}
  let tool = "cursor";
  const saveDrawings = () => store.set(`drawings.${state.symbol}`, drawings);
  const selected = () => drawings.find((d) => d.id === selectedId) || null;

  function corners(d) {
    if (d.type !== "rect") return d.type === "hline" ? { a: d.a } : { a: d.a, b: d.b };
    return { a: d.a, b: d.b, c: { t: d.a.t, p: d.b.p }, d: { t: d.b.t, p: d.a.p } };
  }

  class DrawingsPrimitive {
    constructor() {
      this.items = [];
      this.views = [makeView("top", (t) => this.draw(t))];
      this.pv = [];
      this.tv = [];
    }
    attached({ requestUpdate }) { this.requestUpdate = requestUpdate; }
    detached() { this.requestUpdate = null; }
    refresh() { if (this.requestUpdate) this.requestUpdate(); }
    paneViews() { return this.views; }
    priceAxisViews() { return this.pv; }
    timeAxisViews() { return this.tv; }
    updateAllViews() {
      const items = [];
      const right = ts().width();
      const xy = (pt) => ({ x: xOf(pt.t), y: yOf(pt.p) });
      const shown = state.hidden ? [] : drawings.slice();
      if (placing && placing.a && placing.type !== "measure") shown.push({ ...placing, color: DRAW_COLORS[0], preview: true });
      for (const d of shown) {
        const a = xy(d.a);
        if (a.y == null) continue;
        if (d.type === "hline") {
          items.push({ kind: "hline", y: a.y, right, color: d.color, sel: d.id === selectedId, hx: right / 2 });
          continue;
        }
        const b = xy(d.b);
        if (a.x == null || b.x == null || b.y == null) continue;
        items.push({ kind: d.type, a, b, color: d.color, sel: d.id === selectedId, preview: d.preview });
      }
      const m = placing && placing.type === "measure" ? placing : measure;
      if (m && m.a && m.b) {
        const a = xy(m.a), b = xy(m.b);
        if (a.x != null && b.x != null && a.y != null && b.y != null) {
          const dp = m.b.p - m.a.p;
          const bars = Math.round(logicalOf(m.b.t) - logicalOf(m.a.t));
          const mins = Math.round(Math.abs(m.b.t - m.a.t) / 60);
          const dur = mins >= 60 ? `${Math.floor(mins / 60)}h ${mins % 60}m` : `${mins}m`;
          items.push({ kind: "measure", a, b, up: dp >= 0,
                       text: `${dp >= 0 ? "+" : ""}${dp.toFixed(2)} (${((dp / m.a.p) * 100).toFixed(2)}%)  ·  ${bars} bars, ${dur}` });
        }
      }
      this.items = items;

      // axis labels: selected drawing, horizontal lines, measure
      const pv = [], tv = [];
      const priceLabel = (p, bg) => {
        const y = yOf(p);
        if (y != null) pv.push({ coordinate: () => y, text: () => fmtPrice(p), textColor: () => "#ffffff",
                                 backColor: () => bg, visible: () => true, tickVisible: () => true });
      };
      const timeLabel = (t, bg) => {
        const x = xOf(t);
        if (x != null) tv.push({ coordinate: () => x, text: () => fmtTime(t), textColor: () => "#ffffff",
                                 backColor: () => bg, visible: () => true, tickVisible: () => true });
      };
      if (!state.hidden) for (const d of drawings) if (d.type === "hline") priceLabel(d.a.p, d.color);
      const s = selected();
      if (s && !state.hidden && s.type !== "hline") {
        priceLabel(s.a.p, s.color); priceLabel(s.b.p, s.color);
        timeLabel(s.a.t, s.color); timeLabel(s.b.t, s.color);
      }
      if (m && m.a && m.b) {
        priceLabel(m.a.p, P.accent); priceLabel(m.b.p, P.accent);
        timeLabel(m.a.t, P.accent); timeLabel(m.b.t, P.accent);
      }
      this.pv = pv;
      this.tv = tv;
    }
    draw(target) {
      withBitmap(target, (ctx, hr, vr) => {
        const handle = (x, y, color) => {
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.arc(x * hr, y * vr, 5 * hr, 0, Math.PI * 2);
          ctx.fillStyle = P.bg;
          ctx.fill();
          ctx.lineWidth = 1.5 * hr;
          ctx.strokeStyle = color;
          ctx.stroke();
        };
        for (const it of this.items) {
          ctx.setLineDash(it.preview ? [5 * hr, 4 * hr] : []);
          if (it.kind === "hline") {
            ctx.lineWidth = (it.sel ? 2 : 1.5) * hr;
            ctx.strokeStyle = it.color;
            ctx.beginPath();
            ctx.moveTo(0, Math.round(it.y * vr) + 0.5);
            ctx.lineTo(it.right * hr, Math.round(it.y * vr) + 0.5);
            ctx.stroke();
            if (it.sel) handle(it.hx, it.y, it.color);
          } else if (it.kind === "trend") {
            ctx.lineWidth = 2 * hr;
            ctx.strokeStyle = it.color;
            ctx.beginPath();
            ctx.moveTo(it.a.x * hr, it.a.y * vr);
            ctx.lineTo(it.b.x * hr, it.b.y * vr);
            ctx.stroke();
            if (it.sel) { handle(it.a.x, it.a.y, it.color); handle(it.b.x, it.b.y, it.color); }
          } else if (it.kind === "rect") {
            const x = Math.min(it.a.x, it.b.x), y = Math.min(it.a.y, it.b.y);
            const w = Math.abs(it.b.x - it.a.x), h = Math.abs(it.b.y - it.a.y);
            ctx.fillStyle = rgba(it.color, 0.18);
            ctx.fillRect(x * hr, y * vr, w * hr, h * vr);
            ctx.lineWidth = 1.5 * hr;
            ctx.strokeStyle = it.color;
            ctx.strokeRect(x * hr, y * vr, w * hr, h * vr);
            if (it.sel) {
              handle(it.a.x, it.a.y, it.color); handle(it.b.x, it.b.y, it.color);
              handle(it.a.x, it.b.y, it.color); handle(it.b.x, it.a.y, it.color);
              handle(it.a.x, (it.a.y + it.b.y) / 2, it.color); handle(it.b.x, (it.a.y + it.b.y) / 2, it.color);
            }
          } else if (it.kind === "measure") {
            const col = it.up ? P.accent : P.down;
            const x = Math.min(it.a.x, it.b.x), y = Math.min(it.a.y, it.b.y);
            const w = Math.abs(it.b.x - it.a.x), h = Math.abs(it.b.y - it.a.y);
            ctx.setLineDash([]);
            ctx.fillStyle = rgba(col, 0.15);
            ctx.fillRect(x * hr, y * vr, w * hr, h * vr);
            ctx.strokeStyle = col;
            ctx.lineWidth = 1.5 * hr;
            ctx.beginPath();
            ctx.moveTo(it.a.x * hr, it.a.y * vr);
            ctx.lineTo(it.b.x * hr, it.b.y * vr);
            ctx.stroke();
            ctx.font = `${Math.round(12 * vr)}px -apple-system, "Segoe UI", Roboto, sans-serif`;
            const tw = ctx.measureText(it.text).width / hr;
            const bx = (it.a.x + it.b.x) / 2 - tw / 2 - 8, by = (it.up ? y - 30 : y + h + 6);
            ctx.fillStyle = col;
            ctx.fillRect(bx * hr, by * vr, (tw + 16) * hr, 22 * vr);
            ctx.fillStyle = "#ffffff";
            ctx.textBaseline = "middle";
            ctx.fillText(it.text, (bx + 8) * hr, (by + 11) * vr);
          }
        }
        ctx.setLineDash([]);
      });
    }
  }

  const zones = new ZonesPrimitive();
  const drawLayer = new DrawingsPrimitive();
  series.attachPrimitive(zones);
  series.attachPrimitive(drawLayer);

  // ------------------------------------------------------------------ drawing interaction
  const point = (e) => {
    const r = el.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  };
  const inPlot = (pt) => pt.x >= 0 && pt.x <= ts().width() && pt.y >= 0 && pt.y <= el.clientHeight - ts().height();
  function toData(pt, snap) {
    let l = ts().coordinateToLogical(pt.x);
    let p = series.coordinateToPrice(pt.y);
    if (l == null || p == null) return null;
    if (snap && state.magnet && data) {
      const i = Math.round(l);
      const c = data.candles[i];
      if (c) {
        l = i;
        const ys = [c.open, c.high, c.low, c.close];
        p = ys.reduce((best, v) => (Math.abs(yOf(v) - pt.y) < Math.abs(yOf(best) - pt.y) ? v : best), ys[0]);
      }
    }
    return { t: timeOf(l), p };
  }
  function distSeg(p, a, b) {
    const dx = b.x - a.x, dy = b.y - a.y;
    const len = dx * dx + dy * dy;
    const u = len ? Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len)) : 0;
    return Math.hypot(p.x - (a.x + u * dx), p.y - (a.y + u * dy));
  }
  function hitTest(pt) {
    if (state.hidden) return null;
    const s = selected();
    if (s) {
      if (s.type === "hline") {
        const y = yOf(s.a.p);
        if (y != null && Math.abs(pt.x - ts().width() / 2) < 8 && Math.abs(pt.y - y) < 8) return { id: s.id, part: "body" };
      } else {
        for (const [part, c] of Object.entries(corners(s))) {
          const x = xOf(c.t), y = yOf(c.p);
          if (x != null && y != null && Math.hypot(pt.x - x, pt.y - y) <= 8) return { id: s.id, part };
        }
      }
    }
    for (let i = drawings.length - 1; i >= 0; i--) {
      const d = drawings[i];
      const a = { x: xOf(d.a.t), y: yOf(d.a.p) };
      if (a.y == null) continue;
      if (d.type === "hline") {
        if (Math.abs(pt.y - a.y) <= 6) return { id: d.id, part: "body" };
        continue;
      }
      const b = { x: xOf(d.b.t), y: yOf(d.b.p) };
      if (a.x == null || b.x == null || b.y == null) continue;
      if (d.type === "trend" && distSeg(pt, a, b) <= 6) return { id: d.id, part: "body" };
      if (d.type === "rect") {
        const x1 = Math.min(a.x, b.x) - 4, x2 = Math.max(a.x, b.x) + 4;
        const y1 = Math.min(a.y, b.y) - 4, y2 = Math.max(a.y, b.y) + 4;
        if (pt.x >= x1 && pt.x <= x2 && pt.y >= y1 && pt.y <= y2) return { id: d.id, part: "body" };
      }
    }
    return null;
  }
  function lockChart(lock) {
    chart.applyOptions({ handleScroll: !lock, handleScale: !lock });
  }

  el.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || !data) return;
    const pt = point(e);
    if (!inPlot(pt)) return;
    if (measure && !placing) { measure = null; drawLayer.refresh(); }
    if (tool === "hline") {
      e.stopPropagation(); e.preventDefault();
      const a = toData(pt, true);
      if (!a) return;
      const d = { id: Date.now().toString(36), type: "hline", a, color: DRAW_COLORS[0] };
      drawings.push(d);
      selectedId = d.id;
      saveDrawings();
      setTool("cursor");
      return refreshDrawings();
    }
    if (tool === "trend" || tool === "rect" || tool === "measure") {
      e.stopPropagation(); e.preventDefault();
      const d = toData(pt, tool !== "measure");
      if (!d) return;
      if (!placing) placing = { type: tool, a: d, b: d, downAt: pt, moved: false };
      else {
        placing.b = d; // second click sets the end point (also without a preceding mouse move)
        finishPlacing();
      }
      return refreshDrawings();
    }
    const hit = hitTest(pt);
    if (hit) {
      e.stopPropagation(); e.preventDefault();
      selectedId = hit.id;
      drag = { id: hit.id, part: hit.part, start: pt, orig: JSON.parse(JSON.stringify(selected())) };
      lockChart(true);
    } else if (selectedId) {
      selectedId = null;
    }
    refreshDrawings();
  }, true);

  window.addEventListener("mousemove", (e) => {
    if (!data) return;
    const pt = point(e);
    if (placing) {
      const d = toData(pt, placing.type !== "measure");
      if (d) placing.b = d;
      if (Math.hypot(pt.x - placing.downAt.x, pt.y - placing.downAt.y) > 5) placing.moved = true;
      return drawLayer.refresh();
    }
    if (drag) {
      const d = drawings.find((x) => x.id === drag.id);
      if (!d) return;
      const o = drag.orig;
      if (drag.part === "body") {
        const l0 = ts().coordinateToLogical(drag.start.x), l1 = ts().coordinateToLogical(pt.x);
        const p0 = series.coordinateToPrice(drag.start.y), p1 = series.coordinateToPrice(pt.y);
        if (l0 == null || l1 == null || p0 == null || p1 == null) return;
        const dl = d.type === "hline" ? 0 : Math.round(l1 - l0), dp = p1 - p0;
        const shift = (c) => ({ t: timeOf(logicalOf(c.t) + dl), p: c.p + dp });
        d.a = shift(o.a);
        if (o.b) d.b = shift(o.b);
      } else {
        const c = toData(pt, true);
        if (!c) return;
        if (drag.part === "a") d.a = c;
        if (drag.part === "b") d.b = c;
        if (drag.part === "c") { d.a = { t: c.t, p: o.a.p }; d.b = { t: o.b.t, p: c.p }; }
        if (drag.part === "d") { d.b = { t: c.t, p: o.b.p }; d.a = { t: o.a.t, p: c.p }; }
      }
      return drawLayer.refresh();
    }
    if (e.target && el.contains(e.target) && tool === "cursor") {
      const hit = inPlot(pt) ? hitTest(pt) : null;
      el.style.cursor = hit ? (hit.part === "body" ? "move" : "pointer") : "";
    }
  }, true);

  window.addEventListener("mouseup", () => {
    if (placing && placing.moved) { finishPlacing(); refreshDrawings(); }
    if (drag) {
      drag = null;
      lockChart(false);
      saveDrawings();
    }
  }, true);

  function finishPlacing() {
    const p = placing;
    placing = null;
    if (!p || !p.b) return;
    if (p.type === "measure") {
      measure = { a: p.a, b: p.b };
    } else if (p.a.t !== p.b.t || p.a.p !== p.b.p) {
      const d = { id: Date.now().toString(36), type: p.type, a: p.a, b: p.b, color: DRAW_COLORS[0] };
      drawings.push(d);
      selectedId = d.id;
      saveDrawings();
    }
    setTool("cursor");
  }

  function refreshDrawings() {
    drawLayer.refresh();
    const s = selected();
    $("draw-bar").hidden = !s || state.hidden;
    qsa(".tv-color", $("draw-colors")).forEach((b) => b.classList.toggle("active", !!s && b.dataset.color === s.color));
  }

  DRAW_COLORS.forEach((c) => {
    const b = document.createElement("button");
    b.className = "tv-color";
    b.style.background = c;
    b.dataset.color = c;
    b.title = "Colour";
    b.addEventListener("click", () => {
      const s = selected();
      if (s) { s.color = c; saveDrawings(); refreshDrawings(); }
    });
    $("draw-colors").appendChild(b);
  });
  function deleteSelected() {
    if (!selectedId) return;
    drawings = drawings.filter((d) => d.id !== selectedId);
    selectedId = null;
    saveDrawings();
    refreshDrawings();
  }
  $("draw-delete").addEventListener("click", deleteSelected);

  const HINTS = {
    trend: "Click two points (or drag) to draw a trend line · Esc to cancel",
    hline: "Click a price to place a horizontal line",
    rect: "Click two corners (or drag) to draw a rectangle · Esc to cancel",
    measure: "Click two points (or drag) to measure price, % and bars",
  };
  function setTool(t) {
    tool = t;
    if (t !== "trend" && t !== "rect" && t !== "measure") placing = null;
    qsa(".tv-tool[data-tool]").forEach((b) => b.classList.toggle("active", b.dataset.tool === t));
    el.classList.toggle("drawing", t !== "cursor");
    $("tool-hint").hidden = !HINTS[t];
    $("tool-hint").textContent = HINTS[t] || "";
    drawLayer.refresh();
  }
  qsa(".tv-tool[data-tool]").forEach((b) => b.addEventListener("click", () => setTool(b.dataset.tool)));
  $("magnet-btn").addEventListener("click", () => { state.magnet = !state.magnet; save(); syncToggles(); });
  $("hide-btn").addEventListener("click", () => {
    state.hidden = !state.hidden;
    if (state.hidden) selectedId = null;
    save(); syncToggles(); refreshDrawings();
  });
  $("clear-btn").addEventListener("click", () => {
    if (!drawings.length) return;
    if (!window.confirm(`Remove all ${drawings.length} drawing(s) on ${state.symbol}?`)) return;
    drawings = [];
    selectedId = null;
    saveDrawings();
    refreshDrawings();
  });
  function syncToggles() {
    $("magnet-btn").classList.toggle("active", state.magnet);
    $("magnet-btn").setAttribute("aria-pressed", String(state.magnet));
    $("hide-btn").classList.toggle("active", state.hidden);
    $("hide-btn").setAttribute("aria-pressed", String(state.hidden));
  }

  // ------------------------------------------------------------------ ICT overlays render
  const SPENT = new Set(["violated", "inverted", "spent", "compromised", "failed", "taken", "swept",
                         "tapped", "invalidated", "mitigated"]);
  const LIQ_EACH_SIDE = 3;
  // layer -> [fill alpha, border alpha, border style, border width]
  const BOX_STYLE = {
    fvg: [0.13, 0.6, "solid", 1], ifvg: [0.1, 0.8, "dashed", 1.2], ob: [0.14, 0.8, "solid", 1.2],
    breaker: [0.1, 0.85, "dashdot", 1.2], rejection: [0.1, 0.75, "dotted", 1], bpr: [0.2, 0.85, "solid", 1],
    vi: [0.1, 0.6, "solid", 1], org: [0.05, 0.8, "dashed", 1], htf: [0.1, 0.7, "solid", 1],
    pd: [0.045, 0, "solid", 1], po3: [0.06, 0.6, "dashed", 1],
    cpr: [0.08, 0.7, "solid", 1], zones: [0.08, 0.55, "dotted", 1],
  };
  const CE_LAYERS = new Set(["fvg", "ifvg", "ob", "breaker", "bpr", "org", "htf", "cpr"]);
  function boxColor(b) {
    if (b.layer === "htf") return Z.htf;
    if (b.layer === "po3") return Z.po3;
    const pal = Z[b.layer];
    return pal ? pal[b.side] || pal.bull : P.muted;
  }
  function lineStyle(l) {
    switch (l.layer) {
      case "levels":
        return { color: Z.levels[l.kind] || P.text, width: 1.5, style: l.kind.startsWith("OR") ? "dotted" : "solid" };
      case "liquidity":
        return l.kind === "swing"
          ? { color: Z.liquidity.swing, width: 1, style: "dashed" }
          : { color: Z.liquidity[l.kind] || Z.liquidity.swing, width: 1.5, style: "dashed" };
      case "bos": return { color: Z.bos, width: 1, style: "solid" };
      case "mss": return { color: Z.mss, width: 2, style: "solid" };
      case "htf": return { color: Z.htf, width: 2, style: "dashed" };
      case "fpfvg": return { color: Z.fpfvg, width: 1, style: "dotted" };
      case "pd": return { color: Z.pd.neutral, width: 1, style: "dashed" };
      case "cpr": return { color: Z.cpr[l.kind] || Z.cpr.bull, width: 1.5, style: "dashed" };
      case "obsidian":
        return { color: Z.obsidian[l.kind] || P.text, width: 1.5, style: l.kind === "entry" ? "solid" : "dashed" };
      default: return { color: P.muted, width: 1, style: "dashed" };
    }
  }

  function render(keepRange) {
    if (!data) return;
    const on = state.layers;
    const ov = Object.assign({ markers: [], boxes: [], lines: [], points: [], bands: [], breaks: [],
                               models: [], setups: [], disp: {}, counts: {} }, data.overlays || {});
    const disp = on.disp ? ov.disp || {} : {};
    const candles = data.candles.map((c) =>
      disp[String(c.time)] ? { ...c, borderColor: Z.disp, wickColor: Z.disp } : c);
    const range = keepRange ? ts().getVisibleLogicalRange() : null;
    ts().applyOptions({ timeVisible: !["1D", "1W"].includes(data.tf) }); // day / week bars: dates only
    series.setData(candles);

    const boxes = [], lines = [], points = [], markers = [], bands = [];
    const lastClose = data.candles.length ? data.candles[data.candles.length - 1].close : 0;
    // nearest resting swing liquidity on each side of price (all of them with "spent" on)
    const nearest = new Set();
    const resting = ov.lines.filter((l) => l.layer === "liquidity" && l.kind === "swing" && l.extend);
    resting.filter((l) => l.price >= lastClose).sort((a, b) => a.price - b.price).slice(0, LIQ_EACH_SIDE)
      .forEach((l) => nearest.add(l));
    resting.filter((l) => l.price < lastClose).sort((a, b) => b.price - a.price).slice(0, LIQ_EACH_SIDE)
      .forEach((l) => nearest.add(l));

    if (on.killzones) {
      for (const b of ov.bands) {
        const col = Z.killzones[b.kind] || P.muted;
        bands.push({ t1: b.t1, t2: b.t2, fill: rgba(col, b.kind === "midday" ? 0.06 : 0.05),
                     label: b.label, labelColor: rgba(col, 0.9) });
      }
    }
    for (const b of ov.boxes) {
      if (!on[b.layer]) continue;
      const spent = SPENT.has(b.state);
      if (spent && !state.spent) continue;
      const st = BOX_STYLE[b.layer] || [0.1, 0.6, "solid", 1];
      const base = boxColor(b);
      const fa = spent ? st[0] * 0.4 : st[0], ba = spent ? st[1] * 0.5 : st[1];
      boxes.push({ t1: b.t1, t2: b.t2, top: b.top, bottom: b.bottom, extend: b.extend,
                   ce: CE_LAYERS.has(b.layer) ? b.ce : null, fill: rgba(base, fa),
                   stroke: ba ? rgba(base, ba) : null, style: st[2], width: b.first ? 2 : st[3],
                   label: b.layer === "ifvg" && b.strong ? `${b.label} disp` : b.label,
                   labelColor: b.layer === "pd" ? rgba(base, 0.9) : P.text });
    }
    for (const l of ov.lines) {
      if (!on[l.layer]) continue;
      const spent = SPENT.has(l.state);
      if (l.layer === "liquidity") {
        if (l.kind === "swing" && !state.spent && !nearest.has(l)) continue;
        if (l.kind !== "swing" && spent && !state.spent) continue;
      } else if (l.layer === "htf" && spent && !state.spent) {
        continue;
      }
      const ls = lineStyle(l);
      lines.push({ t1: l.t1, t2: l.t2, price: l.price, extend: l.extend,
                   color: spent ? rgba(ls.color, 0.55) : ls.color, width: ls.width, style: ls.style,
                   label: l.label, labelColor: ls.color });
    }
    if (on.liquidity) {
      for (const p of ov.points) points.push({ t: p.t, price: p.price, color: rgba(Z.liquidity.swing, 0.8) });
    }
    for (const m of ov.markers) {
      if (!on[m.layer]) continue;
      const color = m.layer === "sweeps" ? Z.sweeps : m.layer === "obsidian" ? Z.obsidian.entry : Z.po3;
      // unlabelled (minor swing) sweeps get a small arrow so key-level sweeps stand out
      markers.push({ time: m.time, position: m.position, shape: m.shape, text: m.text, color,
                     size: m.layer === "sweeps" && !m.text ? 0.6 : 1 });
    }
    if (on.mmm) {
      for (const m of ov.models) {
        const up = m.side === "bull";
        markers.push({ time: m.tap_time, position: up ? "belowBar" : "aboveBar", shape: up ? "arrowUp" : "arrowDown",
                       color: Z.mmm, text: `${m.model} tap` });
        lines.push({ t1: m.target_time, t2: m.end_time, price: m.target, extend: false, color: Z.mmm, width: 1,
                     style: "dashed", label: `${m.model} target (failed swing)`, labelColor: Z.mmm });
        if (m.entry_time != null) {
          const t2 = m.exit_time != null ? m.exit_time : m.end_time;
          const open = m.exit_time == null;
          boxes.push({ t1: m.entry_time, t2, top: Math.max(m.entry, m.target), bottom: Math.min(m.entry, m.target),
                       extend: open, fill: rgba(Z.obsidian.tp1, 0.12), stroke: rgba(Z.obsidian.tp1, 0.55), label: "" });
          boxes.push({ t1: m.entry_time, t2, top: Math.max(m.entry, m.stop), bottom: Math.min(m.entry, m.stop),
                       extend: open, fill: rgba(Z.obsidian.stop, 0.12), stroke: rgba(Z.obsidian.stop, 0.55), label: "" });
          markers.push({ time: m.entry_time, position: up ? "belowBar" : "aboveBar", shape: "circle", color: Z.mmm,
                         text: `${m.entry_model} entry ${m.entry.toFixed(1)}` });
          if (m.exit_time != null) {
            markers.push({ time: m.exit_time, position: up ? "aboveBar" : "belowBar", shape: "square", color: Z.mmm,
                           text: `exit ${m.exit_reason} (${m.r >= 0 ? "+" : ""}${m.r}R)` });
          }
        }
      }
    }
    markers.sort((a, b) => a.time - b.time);
    markersApi.setMarkers(markers);
    zones.setData({ boxes, lines, points, bands, breaks: on.sessions ? ov.breaks : [], breakColor: Z.sessions });
    drawLayer.refresh();
    if (range) ts().setVisibleLogicalRange(range);

    qsa("[data-count]").forEach((c) => { c.textContent = ""; });
    for (const [layer, n] of Object.entries(ov.counts || {})) {
      qsa(`[data-count="${layer}"]`).forEach((c) => { c.textContent = String(n); });
    }
    renderModels(ov.models || [], ov.setups || []);
    setLegend(null);
  }

  // ------------------------------------------------------------------ legend
  function setLegend(i) {
    const box = $("lg-ohlc");
    box.replaceChildren();
    if (!data || !data.candles.length) return;
    const n = data.candles.length;
    const k = i == null ? n - 1 : i;
    const c = data.candles[k];
    if (!c) return;
    const prev = k > 0 ? data.candles[k - 1].close : c.open;
    const cls = c.close >= c.open ? "up" : "down";
    const add = (label, value, klass) => {
      const b = document.createElement("b");
      b.textContent = label;
      const s = document.createElement("span");
      s.className = klass;
      s.textContent = value;
      box.append(b, s);
    };
    add("O", fmtPrice(c.open), cls);
    add("H", fmtPrice(c.high), cls);
    add("L", fmtPrice(c.low), cls);
    add("C", fmtPrice(c.close), cls);
    const ch = c.close - prev;
    const chg = document.createElement("span");
    chg.className = ch >= 0 ? "up" : "down";
    chg.textContent = `  ${ch >= 0 ? "+" : ""}${ch.toFixed(2)} (${ch >= 0 ? "+" : ""}${((ch / prev) * 100).toFixed(2)}%)`;
    box.append(chg);
  }
  let legendHover = false;
  chart.subscribeCrosshairMove((p) => {
    if (!data) return;
    legendHover = Boolean(p && p.logical != null && p.point);
    if (legendHover) setLegend(Math.max(0, Math.min(data.candles.length - 1, Math.round(p.logical))));
    else setLegend(null);
  });

  function syncLayerUI() {
    qsa("#lg-layers .tv-legend-layer").forEach((row) => {
      const on = !!state.layers[row.dataset.layer];
      row.hidden = !on; // the legend lists the layers in view; the layer menu has them all
      row.classList.toggle("off", !on);
      row.querySelector(".tv-eye").setAttribute("aria-pressed", String(on));
    });
    qsa("#layers-pop input[data-layer]").forEach((c) => { c.checked = !!state.layers[c.dataset.layer]; });
    $("show-spent").checked = state.spent;
    $("lg-layers").hidden = !state.legendOpen;
    $("lg-collapse").setAttribute("aria-expanded", String(state.legendOpen));
  }
  function layerChanged(layer) {
    save(); syncLayerUI();
    if (layer === "mmm" && state.layers.mmm && data && !(data.overlays.models || []).length) load(true);
    else render(true);
  }
  qsa(".tv-eye").forEach((b) => b.addEventListener("click", () => {
    state.layers[b.dataset.layer] = !state.layers[b.dataset.layer];
    layerChanged(b.dataset.layer);
  }));
  qsa("#layers-pop input[data-layer]").forEach((c) => c.addEventListener("change", () => {
    state.layers[c.dataset.layer] = c.checked;
    layerChanged(c.dataset.layer);
  }));
  $("layers-default").addEventListener("click", () => {
    state.layers = defaultLayers();
    layerChanged("mmm");
  });
  $("show-spent").addEventListener("change", (e) => { state.spent = e.target.checked; save(); render(true); });
  $("lg-collapse").addEventListener("click", () => { state.legendOpen = !state.legendOpen; save(); syncLayerUI(); });

  // ------------------------------------------------------------------ models panel
  function renderModels(models, setups) {
    const list = $("mm-list");
    const items = [
      ...setups.map((x) => ({ kind: "obsidian", time: x.time, x })),
      ...models.map((x) => ({ kind: "mm", time: x.tap_time, x })),
    ].sort((a, b) => b.time - a.time);
    $("mm-count").textContent = String(items.length);
    list.replaceChildren();
    if (!items.length) {
      const li = document.createElement("li");
      li.className = "tv-empty";
      li.textContent = state.layers.mmm
        ? "No Obsidian setups or Market Maker models in this window."
        : "No Obsidian setups in this window. Turn on Market maker models to list MMBM / MMSM too.";
      list.appendChild(li);
      return;
    }
    const span = (cls, text) => {
      const e = document.createElement("span");
      e.className = cls;
      e.textContent = text;
      return e;
    };
    for (const it of items) {
      const m = it.x;
      const li = document.createElement("li");
      const top = document.createElement("div");
      top.className = "tv-model-top";
      const up = m.side === "bull" ? "▲" : "▼";
      if (it.kind === "obsidian") {
        top.append(span(`tv-model-name ${m.side}`, `Obsidian ${up} · ${fmtTime(m.time, true)}`), span("tv-model-r", m.status));
        li.append(top,
          span("tv-model-sub", `swept ${m.swept} · entry ${m.entry.toFixed(2)} (FVG CE) · stop ${m.stop.toFixed(2)}`),
          span("tv-model-sub", `TP1 ${m.tp1.toFixed(2)} (2R)${m.tp2 != null ? ` · TP2 ${m.tp2.toFixed(2)}` : ""}`));
      } else {
        const r = m.r == null ? "" : `${m.r >= 0 ? "+" : ""}${m.r}R`;
        top.append(span(`tv-model-name ${m.side}`, `${m.model} ${up} · ${fmtTime(m.tap_time, true)}`),
                   span("tv-model-r " + (m.r == null ? "" : m.r > 0 ? "pos" : m.r < 0 ? "neg" : ""), r));
        li.append(top, span("tv-model-sub", `${m.poi_kind} ${m.poi_level.toFixed(2)} → target ${m.target.toFixed(2)}`),
          span("tv-model-sub", m.entry_time != null
            ? `${m.entry_model} ${m.entry.toFixed(2)} · stop ${m.stop.toFixed(2)} · ${m.exit != null ? `${m.exit_reason} ${Number(m.exit).toFixed(2)}` : m.status}`
            : m.status));
      }
      li.addEventListener("click", () => {
        const i = Math.round(logicalOf(it.time));
        ts().setVisibleLogicalRange({ from: i - 60, to: i + 90 });
      });
      list.appendChild(li);
    }
  }
  qsa(".tv-tab").forEach((t) => t.addEventListener("click", () => {
    qsa(".tv-tab").forEach((x) => { x.classList.toggle("active", x === t); x.setAttribute("aria-selected", String(x === t)); });
    $("tab-models").hidden = t.dataset.tab !== "models";
    $("tab-guide").hidden = t.dataset.tab !== "guide";
  }));

  // ------------------------------------------------------------------ popovers
  const pops = [["symbol-btn", "symbol-pop"], ["layers-btn", "layers-pop"], ["hist-btn", "hist-pop"]];
  function closePops(except) {
    pops.forEach(([b, p]) => {
      if (p === except) return;
      $(p).hidden = true;
      $(b).setAttribute("aria-expanded", "false");
    });
  }
  pops.forEach(([b, p]) => {
    $(b).addEventListener("click", (e) => {
      e.stopPropagation();
      const pop = $(p);
      const open = pop.hidden;
      closePops(p);
      if (open) {
        const r = $(b).getBoundingClientRect();
        pop.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - 290))}px`;
        pop.style.top = `${r.bottom + 4}px`;
      }
      pop.hidden = !open;
      $(b).setAttribute("aria-expanded", String(open));
      if (open && p === "symbol-pop") $("symbol-search").focus();
    });
    $(p).addEventListener("click", (e) => e.stopPropagation());
  });
  document.addEventListener("click", () => closePops(null));

  function pickSymbol(sym) {
    state.symbol = sym;
    drawings = store.get(`drawings.${state.symbol}`, []);
    selectedId = null;
    measure = null;
    save(); closePops(null); syncHeader(); load(false);
  }
  const symPick = (e) => {
    const li = e.target.closest("li[data-symbol]");
    if (li && (e.type === "click" || e.key === "Enter")) pickSymbol(li.dataset.symbol);
  };
  $("symbol-pop").addEventListener("click", symPick);
  $("symbol-pop").addEventListener("keydown", symPick);
  // indices filter as you type; NSE stocks come from Dhan's instrument list (/api/ict/symbols)
  const SYM_HINT = "Type a stock symbol or company name.";
  let symTimer = null, symSeq = 0;
  $("symbol-search").addEventListener("input", (e) => {
    const q = e.target.value.trim().toUpperCase();
    qsa("#symbol-list li").forEach((li) => { li.hidden = q && !li.dataset.symbol.includes(q); });
    clearTimeout(symTimer);
    const mine = ++symSeq;
    if (!q) { $("symbol-stocks").replaceChildren(); $("symbol-note").textContent = SYM_HINT; return; }
    symTimer = setTimeout(async () => {
      $("symbol-note").textContent = "Searching NSE stocks…";
      let d = {};
      try { d = await (await fetch(`/api/ict/symbols?q=${encodeURIComponent(q)}`)).json(); } catch (err) { d = { error: String(err) }; }
      if (mine !== symSeq) return;
      const rows = (d.stocks || []).filter((r) => !INDICES.includes(r.sym));
      $("symbol-stocks").innerHTML = rows.map((r) => `<li role="option" data-symbol="${esc(r.sym)}" tabindex="0">`
        + `<strong>${esc(r.sym)}</strong><span title="${esc(r.name)}">${esc(r.name)}</span></li>`).join("");
      $("symbol-note").textContent = d.error || (rows.length ? "NSE stocks · 1-minute candles from Dhan" : "No NSE stock matches.");
    }, 200);
  });
  $("symbol-search").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const first = [...qsa("#symbol-list li"), ...qsa("#symbol-stocks li")].find((li) => !li.hidden);
    if (first) pickSymbol(first.dataset.symbol);
  });

  // ------------------------------------------------------------------ header controls
  function syncHeader() {
    $("symbol-name").textContent = state.symbol;
    $("symbol-kind").textContent = INDICES.includes(state.symbol) ? "Index · click to change" : "NSE stock · click to change";
    qsa("#symbol-list li").forEach((li) => li.classList.toggle("active", li.dataset.symbol === state.symbol));
    qsa(".tv-tf").forEach((b) => b.classList.toggle("active", b.dataset.tf === state.tf));
    $("live-btn").classList.toggle("active", state.mode === "live");
    $("hist-btn").classList.toggle("active", state.mode === "hist");
    const tfBtn = qsa(".tv-tf").find((b) => b.dataset.tf === state.tf);
    $("sessions").value = state.sessions || (tfBtn ? tfBtn.dataset.sessions : 6);
    $("sessions").max = tfBtn ? tfBtn.dataset.max : 260;
    $("end").value = state.end;
    $("lg-sym").textContent = `${state.symbol} · ${state.tf} · ${state.symbol === "SENSEX" ? "BSE" : "NSE"}`;
  }
  qsa(".tv-tf").forEach((b) => b.addEventListener("click", () => {
    state.tf = b.dataset.tf;
    state.sessions = null;
    save(); syncHeader(); load(false);
  }));
  $("live-btn").addEventListener("click", () => { state.mode = "live"; save(); syncHeader(); load(false); });
  $("hist-load").addEventListener("click", () => {
    state.mode = "hist";
    state.end = $("end").value || isoToday();
    state.sessions = parseInt($("sessions").value, 10) || null;
    save(); closePops(null); syncHeader(); load(false);
  });
  $("fit-btn").addEventListener("click", () => ts().fitContent());
  $("panel-btn").addEventListener("click", () => {
    state.panel = !state.panel;
    app.classList.toggle("panel-hidden", !state.panel);
    save();
  });
  $("full-btn").addEventListener("click", () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else if (app.requestFullscreen) app.requestFullscreen();
  });
  // the toolbar's theme button (data-theme-toggle) switches the whole app; theme.js announces it
  document.addEventListener("themechange", (e) => {
    state.theme = e.detail.theme;
    save(); applyTheme(); render(true);
  });
  function applyTheme() {
    P = THEMES[state.theme] || THEMES.light;
    Z = ZONES[state.theme] || ZONES.light;
    paintSwatches();
    chart.applyOptions(chartOptions());
    series.applyOptions(seriesOptions());
  }
  $("shot-btn").addEventListener("click", () => {
    const shot = chart.takeScreenshot();
    const out = document.createElement("canvas");
    const head = 34;
    out.width = shot.width;
    out.height = shot.height + head;
    const ctx = out.getContext("2d");
    ctx.fillStyle = P.bg;
    ctx.fillRect(0, 0, out.width, out.height);
    ctx.drawImage(shot, 0, head);
    ctx.fillStyle = P.text;
    ctx.font = '600 15px -apple-system, "Segoe UI", Roboto, sans-serif';
    ctx.textBaseline = "middle";
    ctx.fillText(`${state.symbol} · ${state.tf} · ICT zones · ${data ? data.as_of : ""} IST`, 12, head / 2);
    const a = document.createElement("a");
    a.download = `${state.symbol}_${state.tf}_${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "")}.png`;
    a.href = out.toDataURL("image/png");
    a.click();
  });

  // keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
    if (e.key === "Escape") {
      if (placing) placing = null;
      else if (measure) measure = null;
      else selectedId = null;
      closePops(null);
      setTool("cursor");
      refreshDrawings();
    } else if ((e.key === "Delete" || e.key === "Backspace") && selectedId) {
      e.preventDefault();
      deleteSelected();
    } else if (e.altKey) {
      const map = { t: "trend", h: "hline", b: "rect", m: "measure" };
      const k = e.key.toLowerCase();
      if (map[k]) { e.preventDefault(); setTool(map[k]); }
      if (k === "r") { e.preventDefault(); ts().fitContent(); }
    }
  });

  // ------------------------------------------------------------------ data loading
  let lastKey = "";
  let timer = null;
  function query() {
    const q = new URLSearchParams({ symbol: state.symbol, tf: state.tf });
    if (state.sessions) q.set("sessions", String(state.sessions));
    q.set("end", state.mode === "live" ? "live" : state.end || "live");
    q.set("models", state.layers.mmm ? "1" : "0");
    return q;
  }
  async function load(keepRange) {
    const q = query();
    const key = q.toString();
    const sameView = keepRange && key === lastKey;
    $("status").textContent = "Loading…";
    let res, body;
    try {
      res = await fetch(`/api/ict/chart?${q}`);
      body = await res.json();
    } catch (err) {
      $("status").textContent = `Network error: ${err}`;
      return schedule(null);
    }
    if (!res.ok) {
      $("status").textContent = body.error || `Error ${res.status}`;
      return schedule(null);
    }
    data = body;
    times = data.candles.map((c) => c.time);
    if (times.length > 1) {
      const diffs = [];
      for (let i = 1; i < times.length; i++) diffs.push(times[i] - times[i - 1]);
      diffs.sort((a, b) => a - b);
      barSec = diffs[Math.floor(diffs.length / 2)] || 60;
    }
    render(sameView);
    if (!sameView) {
      const n = data.candles.length;
      ts().setVisibleLogicalRange({ from: Math.max(0, n - 160), to: n + 8 });
    }
    lastKey = key;
    const badge = $("lg-badge");
    const live = data.live && data.today_bars > 0;
    badge.textContent = data.live ? (live ? "LIVE" : "No data today") : "History";
    badge.classList.toggle("live", live);
    let status = `${data.symbol} ${data.tf} · key levels ${data.htf} · last bar ${data.as_of || "—"}`;
    if (data.live) {
      status += data.today_bars
        ? ` · live via ${data.source}${data.forming ? " (last candle forming)" : ""}${feedLive ? " · last candle moves with each tick" : ""} · updated ${new Date().toLocaleTimeString()}`
        : ` · no candles today (${data.market_open ? "waiting for data" : "market closed / holiday"})`;
    } else {
      status += ` · historical, ${data.sessions} sessions`;
    }
    $("status").textContent = status;
    schedule(data);
    openStream();
  }

  // ------------------------------------------------------------- live feed
  // In live mode the app streams Dhan's live-feed ticks (Server-Sent Events). Each tick moves
  // the last candle at once; the 15 s reload still brings Dhan's official candles and the
  // overlays, which are drawn on closed candles only.
  const TF_SEC = { "1m": 60, "3m": 180, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400, "1W": 604800 };
  let stream = null, streamSym = null, feedLive = false;
  function bucket(t, sec) {
    const day = Math.floor(t / 86400); // week bars start Monday 09:15 (1 Jan 1970 was a Thursday)
    if (sec === 604800) return (day - ((day + 3) % 7)) * 86400 + 9 * 3600 + 15 * 60;
    const open = t - (t % 86400) + 9 * 3600 + 15 * 60; // 09:15 that day (IST wall clock as UTC)
    return open + Math.floor((t - open) / sec) * sec;
  }
  function openStream() {
    const want = state.mode === "live" && window.EventSource ? state.symbol : null;
    if (want === streamSym) return;
    if (stream) stream.close();
    stream = null; streamSym = want; feedLive = false;
    if (!want) return;
    stream = new EventSource(`/api/feed/stream?symbols=${encodeURIComponent(want)}`);
    stream.onmessage = (e) => {
      let s;
      try { s = JSON.parse(e.data); } catch (err) { return; }
      document.dispatchEvent(new CustomEvent("feedstate", { detail: s })); // the status badge
      feedLive = s.state === "live";
      if (feedLive) applyTick((s.quotes || {})[want]);
    };
  }
  function applyTick(q) {
    const sec = data && TF_SEC[data.tf];
    if (!q || !q.bar || !sec || !data.live || data.symbol !== q.symbol || !data.candles.length) return;
    const b = q.bar, t = bucket(b.time, sec);
    const last = data.candles[data.candles.length - 1];
    if (t < last.time) return; // an older minute: the next reload has it
    let c = last;
    if (t === last.time) {
      last.high = Math.max(last.high, b.high);
      last.low = Math.min(last.low, b.low);
      last.close = b.close;
    } else {
      c = { time: t, open: b.open, high: b.high, low: b.low, close: b.close };
      data.candles.push(c);
      times.push(t);
    }
    series.update(c);
    if (!legendHover) setLegend(null);
  }
  function schedule(d) {
    clearTimeout(timer);
    if (state.mode !== "live") return;
    timer = setTimeout(() => load(true), d && d.market_open ? 15000 : 60000);
  }

  // IST clock in the status bar
  function tick() {
    const d = new Date(Date.now() + 19800000);
    $("clock").textContent = d.toISOString().slice(11, 19);
  }
  setInterval(tick, 1000);
  tick();

  // ------------------------------------------------------------------ boot
  app.classList.toggle("panel-hidden", !state.panel);
  applyTheme();
  syncHeader();
  syncLayerUI();
  syncToggles();
  setTool("cursor");
  load(false);
})();
