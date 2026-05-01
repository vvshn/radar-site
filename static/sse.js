(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;
  var log = R.log;

  var sse = null;
  var sseRetry = 0;
  var sseReconnectId = null;
  var sseState = 'err';
  var isOnline = typeof navigator.onLine === 'boolean' ? navigator.onLine : true;

  var SSE_STALE_MS = 30000;
  var FRESHNESS_TICK_MS = 1000;
  var FRESH_HIDE_MS = 5000;
  var SSE_BACKOFF_BASE_MS = 1500;
  var SSE_BACKOFF_FACTOR = 1.6;
  var SSE_BACKOFF_CAP_MS = 30000;
  var SSE_BACKOFF_MAX_RETRIES = 6;
  var lastDataAt = 0;
  var freshnessTimerId = null;

  function formatFreshness(ageMs) {
    var sec = Math.max(0, Math.round(ageMs / 1000));
    if (sec < 60) return sec + ' сек назад';
    var min = Math.floor(sec / 60);
    if (min < 60) return min + ' мин назад';
    var hr = Math.floor(min / 60);
    return hr + ' ч назад';
  }

  function tickFreshness() {
    var el = $('freshness');
    if (!el || !lastDataAt) return;
    var age = Date.now() - lastDataAt;
    if (age < FRESH_HIDE_MS) {
      el.hidden = true;
      return;
    }
    el.hidden = false;
    el.textContent = formatFreshness(age);
    el.classList.toggle('is-stale', age > SSE_STALE_MS);
  }

  function startFreshnessTimer() {
    if (freshnessTimerId) return;
    freshnessTimerId = setInterval(tickFreshness, FRESHNESS_TICK_MS);
  }

  function setConn(state) {
    var st = $('connStatus');
    if (!st) return;
    var MODES = {
      ok: { label: 'Online', cls: 'conn conn-ok' },
      overflow: { label: 'Перегрузка', cls: 'conn conn-warn' },
      err: { label: 'Offline', cls: 'conn conn-err' },
    };
    var m = MODES[state] || MODES.err;
    var dot = document.createElement('span');
    dot.className = 'conn-dot';
    dot.setAttribute('aria-hidden', 'true');
    st.replaceChildren(dot, document.createTextNode(m.label));
    st.className = m.cls;
    st.setAttribute('aria-label', 'Статус подключения: ' + m.label);
  }

  function updateConn(state) {
    if (state) sseState = state;
    setConn(isOnline ? sseState : 'err');
  }

  function connectSSE() {
    if (sseReconnectId) {
      clearTimeout(sseReconnectId);
      sseReconnectId = null;
    }
    if (sse) sse.close();
    updateConn('err');
    sse = new EventSource('/stream');
    sse.onopen = function () {
      sseRetry = 0;
      updateConn('ok');
    };
    sse.addEventListener('overflow', function () {
      updateConn('overflow');
      R.toast('Соединение перегружено — некоторые точки могли быть пропущены', 'warn');
    });
    sse.onmessage = function (e) {
      try {
        var d = JSON.parse(e.data);
        if (d && d.type === 'connected') return;
        if (!R.isTelemetry(d)) {
          log.warn('SSE: unexpected frame shape', d);
          return;
        }
        lastDataAt = Date.now();
        tickFreshness();
        startFreshnessTimer();
        R.updateUI(d);
      } catch (err) {
        log.warn('SSE parse:', err);
      }
    };
    sse.onerror = function () {
      updateConn('err');
      sse.close();
      sseRetry++;
      if (sseRetry > SSE_BACKOFF_MAX_RETRIES) {
        sse = null;
        R.toast('Соединение потеряно', 'error', 0);
        return;
      }
      var delay = Math.min(
        SSE_BACKOFF_BASE_MS * Math.pow(SSE_BACKOFF_FACTOR, sseRetry),
        SSE_BACKOFF_CAP_MS,
      );
      sseReconnectId = setTimeout(function () {
        sseReconnectId = null;
        connectSSE();
      }, delay);
    };
  }

  function bindNetworkStatus() {
    window.addEventListener('online', function () {
      isOnline = true;
      sseRetry = 0;
      connectSSE();
      updateConn();
    });
    window.addEventListener('offline', function () {
      isOnline = false;
      if (sse) {
        sse.close();
        sse = null;
      }
      if (sseReconnectId) {
        clearTimeout(sseReconnectId);
        sseReconnectId = null;
      }
      updateConn();
    });
  }

  R.connectSSE = connectSSE;
  R.bindNetworkStatus = bindNetworkStatus;
  R.tickFreshness = tickFreshness;
  R.startFreshnessTimer = startFreshnessTimer;
  R.setConn = setConn;
  R.updateConn = updateConn;
})();
