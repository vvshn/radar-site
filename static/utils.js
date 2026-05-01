/*
 * utils.js — общие утилиты RADAR: логгер, DOM-хелперы, API-обёртка,
 * классификация ошибок. Не зависит от других модулей.
 *
 * Экспортирует всё через window.RADAR — используется остальными модулями.
 */

(function () {
  'use strict';

  var R = (window.RADAR = window.RADAR || {});

  // ── Логгер ─────────────────────────────────────────────────────────────────
  // Тумблер из <meta name="radar-debug">. В prod (content="0") — no-op,
  // чтобы не утекали детали ошибок в DevTools. В dev сервер ставит "1".
  // window.RADAR_DEBUG — публичный флаг для ручного включения из консоли.
  var RADAR_DEBUG = (function () {
    var m = document.querySelector('meta[name="radar-debug"]');
    return !!(m && m.getAttribute('content') === '1');
  })();
  window.RADAR_DEBUG = RADAR_DEBUG;
  R.log = {
    warn: function () {
      if (window.RADAR_DEBUG) console.warn.apply(console, arguments);
    },
    error: function () {
      if (window.RADAR_DEBUG) console.error.apply(console, arguments);
    },
  };

  // ── HTML-escape ────────────────────────────────────────────────────────────
  // Пользовательские поля (username, audit reason) через innerHTML дают XSS.
  R.escapeHtml = function (value) {
    if (value === null || value === undefined) return '';
    var str = String(value);
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  // ── CSRF ───────────────────────────────────────────────────────────────────
  R.getCSRF = function () {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) return meta.getAttribute('content') || '';
    var m = document.cookie.match(/csrf_token=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  };

  // ── DOM-хелперы ────────────────────────────────────────────────────────────
  R.$ = function (id) { return document.getElementById(id); };

  R.setText = function (id, text) {
    var el = R.$(id);
    if (el) el.textContent = text;
  };

  R.setAttr = function (id, attr, val) {
    var el = R.$(id);
    if (el) el.setAttribute(attr, val);
  };

  R.setStyle = function (id, prop, val) {
    var el = R.$(id);
    if (el) el.style[prop] = val;
  };

  // Создаёт элемент без риска HTML-инъекции: className и textContent —
  // оба рассматриваются как литералы, никакие символы не интерпретируются
  // как разметка. Заменяет паттерн innerHTML со строковой сборкой.
  R.el = function (tag, className, text) {
    var e = document.createElement(tag);
    if (className) e.className = className;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  };

  // ── API-обёртка ────────────────────────────────────────────────────────────
  // При 401 перенаправляет на /login?reason=expired. X-Requested-With
  // сообщает бэкенду, что нужен JSON 401, а не 302-редирект.
  R.apiFetch = function (url, opts) {
    var o = Object.assign({}, opts || {});
    o.headers = Object.assign({}, opts && opts.headers || {});
    o.headers['X-Requested-With'] = 'XMLHttpRequest';
    return fetch(url, o).then(function (r) {
      if (r.status === 401) {
        window.location.href = '/login?reason=expired';
        return new Promise(function () {});
      }
      return r;
    });
  };

  // Error со статусом ответа — для ветвления в .catch.
  R.httpError = function (status, retryAfter) {
    var e = new Error('HTTP ' + status);
    e.status = status;
    if (retryAfter) e.retryAfter = retryAfter;
    return e;
  };

  // ── Классификация ошибок ───────────────────────────────────────────────────
  R.classifyError = function (err) {
    if (!err) return 'unknown';
    if (err.name === 'AbortError') return 'abort';
    if (typeof err.status === 'number') {
      if (err.status === 403) return 'forbidden';
      if (err.status === 429) return 'ratelimit';
      if (err.status >= 500 && err.status < 600) return 'server';
      if (err.status >= 400) return 'client';
      return 'other';
    }
    if (err.name === 'TypeError') return 'network';
    return 'parse';
  };

  // Тексты и типы toast для каждой категории.
  R.ERROR_TEXT = {
    forbidden: 'нет доступа',
    ratelimit: 'слишком частые запросы',
    server: 'ошибка сервера',
    client: 'отвергнуто сервером',
    network: 'нет соединения',
    parse: 'некорректный ответ',
    unknown: 'неизвестная ошибка',
  };
  R.ERROR_KIND = {
    forbidden: 'err',
    ratelimit: 'warn',
    server: 'err',
    client: 'err',
    network: 'err',
    parse: 'err',
    unknown: 'err',
  };
  // Inline-плейсхолдер для области списка: подсказывает пользователю
  // следующий шаг — чуть длиннее toast, не пропадает по таймауту.
  R.INLINE_ERROR = {
    forbidden: 'Нет доступа к этому разделу',
    ratelimit: 'Слишком частые запросы — повторим через 15 секунд',
    server: 'Ошибка сервера — повторим автоматически',
    client: 'Сервер отверг запрос',
    network: 'Нет соединения — проверьте сеть',
    parse: 'Сервер вернул некорректные данные',
    unknown: 'Ошибка загрузки',
  };

  // Универсальный обработчик ошибки API. action — короткая фраза
  // («События», «Журнал»), которая встанет первой в toast'е.
  // Возвращает категорию для inline-плейсхолдера. AbortError — тихо.
  // RADAR.toast доступен: showApiError вызывается в рантайме, когда
  // все модули уже загружены.
  R.showApiError = function (err, action) {
    var cat = R.classifyError(err);
    if (cat === 'abort') return cat;
    var tail = R.ERROR_TEXT[cat] || R.ERROR_TEXT.unknown;
    if (cat === 'ratelimit' && err.retryAfter) {
      tail = 'попробуйте через ' + err.retryAfter + ' с';
    }
    R.toast(action + ': ' + tail, R.ERROR_KIND[cat] || 'err');
    R.log.warn(action, err);
    return cat;
  };

  // ── Content-Disposition ────────────────────────────────────────────────────
  R.parseAttachmentFilename = function (disp) {
    if (!disp) return null;
    var star = /filename\*=(?:UTF-8'')?["']?([^"';]+)/i.exec(disp);
    if (star) {
      try {
        return decodeURIComponent(star[1]);
      } catch (e) {
        // Битый percent-encoding — идём в fallback.
      }
    }
    var plain = /filename=["']?([^"';]+)/i.exec(disp);
    return plain ? plain[1] : null;
  };
})();
