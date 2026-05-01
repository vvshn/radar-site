/*
 * push.js — Web Push-уведомления.
 * Зависит от: utils.js (R.$, R.apiFetch, R.httpError, R.showApiError, R.getCSRF).
 * Зависит от: toast.js (R.toast).
 */
(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;
  var apiFetch = R.apiFetch;
  var httpError = R.httpError;
  var showApiError = R.showApiError;
  var getCSRF = R.getCSRF;

  function urlB64(b) {
    var padding = '='.repeat((4 - (b.length % 4)) % 4);
    var r = atob((b + padding).replace(/-/g, '+').replace(/_/g, '/'));
    var arr = new Uint8Array(r.length);
    for (var i = 0; i < r.length; i++) arr[i] = r.charCodeAt(i);
    return arr;
  }

  function bindPush() {
    var btnNotify = $('btnNotify');
    if (!btnNotify) return;

    btnNotify.addEventListener('click', async function () {
      if (!('Notification' in window)) {
        R.toast('\u0411\u0440\u0430\u0443\u0437\u0435\u0440 \u043D\u0435 \u043F\u043E\u0434\u0434\u0435\u0440\u0436\u0438\u0432\u0430\u0435\u0442 \u0443\u0432\u0435\u0434\u043E\u043C\u043B\u0435\u043D\u0438\u044F', 'err');
        return;
      }
      if (!('serviceWorker' in navigator)) {
        R.toast('Service Worker \u043D\u0435\u0434\u043E\u0441\u0442\u0443\u043F\u0435\u043D', 'err');
        return;
      }
      if (btnNotify.disabled) return;
      btnNotify.disabled = true;
      btnNotify.setAttribute('aria-busy', 'true');
      try {
        var perm = await Notification.requestPermission();
        if (perm !== 'granted') {
          R.toast('\u0423\u0432\u0435\u0434\u043E\u043C\u043B\u0435\u043D\u0438\u044F \u0437\u0430\u0431\u043B\u043E\u043A\u0438\u0440\u043E\u0432\u0430\u043D\u044B \u0432 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0435', 'warn');
          return;
        }
        var resp = await apiFetch('/api/push/key');
        if (!resp.ok) throw httpError(resp.status, resp.headers.get('Retry-After'));
        var data = await resp.json();
        if (!data.public_key) {
          R.toast('Push \u043D\u0435 \u043D\u0430\u0441\u0442\u0440\u043E\u0435\u043D \u043D\u0430 \u0441\u0435\u0440\u0432\u0435\u0440\u0435', 'err');
          return;
        }
        var reg = await navigator.serviceWorker.ready;
        var sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlB64(data.public_key),
        });
        var subResp = await apiFetch('/api/push/subscribe', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRF(),
          },
          body: JSON.stringify(sub.toJSON()),
        });
        if (!subResp.ok) throw httpError(subResp.status, subResp.headers.get('Retry-After'));
        R.toast('Push-\u0443\u0432\u0435\u0434\u043E\u043C\u043B\u0435\u043D\u0438\u044F \u0432\u043A\u043B\u044E\u0447\u0435\u043D\u044B', 'ok');
        var text = btnNotify.querySelector('.ab-text');
        if (text) text.textContent = '\u0423\u0432\u0435\u0434\u043E\u043C\u043B\u0435\u043D\u0438\u044F \u0432\u043A\u043B\u044E\u0447\u0435\u043D\u044B';
      } catch (err) {
        showApiError(err, 'Push-\u0443\u0432\u0435\u0434\u043E\u043C\u043B\u0435\u043D\u0438\u044F');
      } finally {
        btnNotify.removeAttribute('aria-busy');
        btnNotify.disabled = false;
      }
    });
  }

  R.bindPush = bindPush;
})();
