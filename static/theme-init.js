/*
 * theme-init.js — применяет тему до рендера страницы, чтобы избежать вспышки.
 * Загружается раньше app.js. Один файл подключён на всех страницах
 * (/, /login, /403), поэтому кросс-табная синхронизация темы живёт здесь,
 * а не в app.js, который грузится только на дашборде.
 */
(function () {
  'use strict';
  function systemTheme() {
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  function getPreferredTheme() {
    try {
      const saved = localStorage.getItem('radar_theme');
      if (saved) return saved;
    } catch (e) {}
    return systemTheme();
  }
  // applyTheme: чистый DOM-апдейт без записи в localStorage. Используется и
  // на старте, и в storage-листенере. localStorage.setItem делает только
  // app.js::setTheme в ответ на клик пользователя — иначе листенер на
  // одном табе вызвал бы повторную запись и ECHO в исходный таб.
  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    var meta = document.getElementById('themeColorMeta');
    if (meta) meta.content = theme === 'light' ? '#f5f5f7' : '#09090b';
    // Кнопка тогглера живёт только на /; на login/403 её нет — querySelector
    // вернёт null и мы тихо пропустим.
    var btn = document.getElementById('themeToggle');
    if (btn) btn.setAttribute('aria-pressed', theme === 'dark' ? 'true' : 'false');
  }
  applyTheme(getPreferredTheme());

  // Кросс-табная синхронизация. storage-event firet только в "других" табах
  // (тот, кто writes, сам его не получает), так что цикла обновлений нет.
  // e.newValue === null случается, когда другой таб сделал removeItem или
  // clear() — откатываемся к системной теме, как при первом заходе.
  window.addEventListener('storage', function (e) {
    if (e.key !== 'radar_theme') return;
    applyTheme(e.newValue || systemTheme());
  });
})();
