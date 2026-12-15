// Light / dark theme for the whole app. Loaded in <head> without defer so the saved theme is
// set before the page paints (no dark flash on a light page). Dark is the default.
// Any [data-theme-toggle] button switches it; pages with charts listen for "themechange"
// on document and redraw with the new colours.
(() => {
  "use strict";
  const KEY = "theme";
  const root = document.documentElement;
  const valid = (t) => (t === "light" ? "light" : "dark");
  const read = () => {
    try { return valid(localStorage.getItem(KEY)); } catch (e) { return "dark"; }
  };
  const label = (t) => (t === "light" ? "Switch to the dark theme" : "Switch to the light theme");

  function syncButtons(t) {
    document.querySelectorAll("[data-theme-toggle]").forEach((b) => {
      b.title = label(t);
      b.setAttribute("aria-label", label(t));
      b.setAttribute("aria-pressed", t === "light" ? "true" : "false");
    });
  }
  function apply(t, announce) {
    t = valid(t);
    if (root.dataset.theme === t && !announce) return;
    root.dataset.theme = t;
    syncButtons(t);
    if (announce) document.dispatchEvent(new CustomEvent("themechange", { detail: { theme: t } }));
  }
  function set(t) {
    try { localStorage.setItem(KEY, valid(t)); } catch (e) { /* storage blocked: this page only */ }
    apply(t, true);
  }

  root.dataset.theme = read();
  window.AppTheme = {
    get: () => valid(root.dataset.theme),
    set,
    toggle: () => set(valid(root.dataset.theme) === "light" ? "dark" : "light"),
  };

  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-theme-toggle]")) window.AppTheme.toggle();
  });
  document.addEventListener("DOMContentLoaded", () => syncButtons(window.AppTheme.get()));
  // another tab switched the theme
  window.addEventListener("storage", (e) => {
    if (e.key === KEY && valid(e.newValue) !== window.AppTheme.get()) apply(e.newValue, true);
  });
})();
