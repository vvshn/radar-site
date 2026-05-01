/*
 * toast.js — неблокирующие уведомления вместо alert().
 * Зависит от: utils.js (RADAR.$).
 */

(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;

  var toastContainer = null;

  function ensureToastContainer() {
    if (toastContainer) return toastContainer;
    toastContainer = $('toastContainer');
    if (!toastContainer) {
      toastContainer = document.createElement('div');
      toastContainer.id = 'toastContainer';
      toastContainer.className = 'toast-container';
      toastContainer.setAttribute('role', 'region');
      toastContainer.setAttribute('aria-live', 'polite');
      toastContainer.setAttribute('aria-label', '\u0423\u0432\u0435\u0434\u043e\u043c\u043b\u0435\u043d\u0438\u044f');
      document.body.appendChild(toastContainer);
    }
    return toastContainer;
  }

  // Показывает неблокирующее уведомление. alert() блокирует UI-поток
  // (особенно неприятно с открытым SSE-стримом) и плохо смотрится в PWA.
  function toast(message, kind, timeout) {
    var c = ensureToastContainer();
    var el = document.createElement('div');
    el.className = 'toast toast-' + (kind || 'info');
    el.textContent = message;
    c.appendChild(el);
    requestAnimationFrame(function () { el.classList.add('show'); });
    setTimeout(function () {
      el.classList.add('removing');
      el.addEventListener('transitionend', function () { el.remove(); }, { once: true });
      setTimeout(function () { el.remove(); }, 400);
    }, timeout || 3500);
  }

  // Persistent toast с кнопкой «Обновить» — для нотификации о новом SW.
  // Без автоскрытия: пользователь сам выбирает момент перезагрузки,
  // чтобы не потерять состояние длинной сессии.
  function showUpdateToast(worker) {
    var c = ensureToastContainer();
    var el = document.createElement('div');
    el.className = 'toast toast-info toast-update';
    el.appendChild(document.createTextNode('Доступно обновление РАДАР'));
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'toast-action';
    btn.textContent = 'Обновить';
    btn.addEventListener('click', function () {
      btn.disabled = true;
      worker.postMessage({ type: 'SKIP_WAITING' });
    });
    el.appendChild(btn);
    c.appendChild(el);
  }

  // Экспорт — showApiError в utils.js вызывает R.toast.
  R.toast = toast;
  R.showUpdateToast = showUpdateToast;
})();
