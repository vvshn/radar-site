/*
 * theme.js — переключатель темы (тёмная/светлая).
 * Зависит от: utils.js (RADAR.$).
 */

(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;

  function getPreferredTheme() {
    try {
      var s = localStorage.getItem('radar_theme');
      if (s) return s;
    } catch (e) {}
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }

  function setTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      localStorage.setItem('radar_theme', theme);
    } catch (e) {}
    var meta = $('themeColorMeta');
    if (meta) meta.content = theme === 'light' ? '#f5f5f7' : '#09090b';
    // aria-pressed="true" → тёмная тема активна (кнопка «нажата»).
    var btn = $('themeToggle');
    if (btn) btn.setAttribute('aria-pressed', theme === 'dark' ? 'true' : 'false');
  }

  function bindThemeToggle() {
    var btn = $('themeToggle');
    if (btn) {
      // Инициализируем aria-pressed по фактической теме из <html data-theme>,
      // которую выставил theme-init.js в <head>.
      var cur0 = document.documentElement.getAttribute('data-theme');
      btn.setAttribute('aria-pressed', cur0 === 'dark' ? 'true' : 'false');
      btn.addEventListener('click', function () {
        var cur = document.documentElement.getAttribute('data-theme');
        setTheme(cur === 'light' ? 'dark' : 'light');
        if (navigator.vibrate) navigator.vibrate(10);
      });
    }
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', function (e) {
      try {
        if (!localStorage.getItem('radar_theme')) setTheme(e.matches ? 'light' : 'dark');
      } catch (err) {}
    });
  }

  R.getPreferredTheme = getPreferredTheme;
  R.setTheme = setTheme;
  R.bindThemeToggle = bindThemeToggle;
})();
