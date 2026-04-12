/*
 * theme-init.js — применяет тему до рендера страницы, чтобы избежать вспышки.
 * Загружается раньше app.js.
 */
(function () {
  'use strict';
  function getPreferredTheme() {
    try {
      var saved = localStorage.getItem('radar_theme');
      if (saved) return saved;
    } catch (e) {}
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  var theme = getPreferredTheme();
  document.documentElement.setAttribute('data-theme', theme);
  var meta = document.getElementById('themeColorMeta');
  if (meta) meta.content = theme === 'light' ? '#f5f5f7' : '#09090b';
})();
