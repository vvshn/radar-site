/*
 * RADAR — точка сборки дашборда.
 *
 * Модули (порядок загрузки в index.html):
 *   utils.js → toast.js → theme.js → skeleton.js →
 *   charts.js → sse.js → events.js → push.js → nav.js → app.js.
 *
 * Общение через window.RADAR. Этот файл — init + updateUI.
 */

(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;
  var setText = R.setText;
  var setAttr = R.setAttr;
  var setStyle = R.setStyle;
  var apiFetch = R.apiFetch;
  var httpError = R.httpError;
  var showApiError = R.showApiError;
  var parseAttachmentFilename = R.parseAttachmentFilename;
  var getCSRF = R.getCSRF;

  var RING_CIRC = 477.5;

  // ── TELEMETRY VALIDATOR ────────────────────────────────────────────────────

  function isTelemetry(d) {
    return (
      d &&
      typeof d === 'object' &&
      typeof d.time === 'string' &&
      typeof d.status === 'string' &&
      Number.isFinite(d.health) &&
      Number.isFinite(d.vibration) &&
      Number.isFinite(d.temperature) &&
      Number.isFinite(d.pressure) &&
      Number.isFinite(d.suction_pressure) &&
      Number.isFinite(d.current)
    );
  }

  R.isTelemetry = isTelemetry;

  // ── UPDATE UI ──────────────────────────────────────────────────────────────

  var stColors = {
    '\u041D\u043E\u0440\u043C\u0430': 'var(--green)',
    '\u041F\u0440\u0435\u0434\u0443\u043F\u0440\u0435\u0436\u0434\u0435\u043D\u0438\u0435': 'var(--yellow)',
    '\u041A\u0440\u0438\u0442\u0438\u0447\u043D\u043E': 'var(--orange)',
    '\u0410\u0432\u0430\u0440\u0438\u044F': 'var(--red)',
  };
  var stBg = {
    '\u041D\u043E\u0440\u043C\u0430': 'var(--green-dim)',
    '\u041F\u0440\u0435\u0434\u0443\u043F\u0440\u0435\u0436\u0434\u0435\u043D\u0438\u0435': 'var(--yellow-dim)',
    '\u041A\u0440\u0438\u0442\u0438\u0447\u043D\u043E': 'var(--orange-dim)',
    '\u0410\u0432\u0430\u0440\u0438\u044F': 'var(--red-dim)',
  };
  var gradColors = {
    75: ['#4ade80', '#67e8f9'],
    50: ['#fbbf24', '#fb923c'],
    25: ['#fb923c', '#f87171'],
    0: ['#f87171', '#ef4444'],
  };

  function hColor(h) {
    if (h >= 75) return 'var(--green)';
    if (h >= 50) return 'var(--yellow)';
    if (h >= 25) return 'var(--orange)';
    return 'var(--red)';
  }

  function updateUI(d) {
    R.hideSkeletons();
    var h = d.health;
    setText('healthVal', h.toFixed(1));
    setStyle('healthVal', 'color', hColor(h));

    var newTitle = 'RADAR \u2014 ' + h.toFixed(0) + '%';
    if (document.title !== newTitle) document.title = newTitle;

    var offset = RING_CIRC * (1 - h / 100);
    setAttr('ringFill', 'stroke-dashoffset', offset);
    setAttr('ringGlow', 'stroke-dashoffset', offset);

    var gc =
      h >= 75
        ? gradColors[75]
        : h >= 50
          ? gradColors[50]
          : h >= 25
            ? gradColors[25]
            : gradColors[0];
    setAttr('rgStop1', 'stop-color', gc[0]);
    setAttr('rgStop2', 'stop-color', gc[1]);

    var badge = $('statusBadge');
    if (badge) {
      badge.textContent = d.status;
      badge.style.color = stColors[d.status] || 'var(--text)';
      badge.style.background = stBg[d.status] || 'var(--surface)';
      badge.style.borderColor = 'transparent';
      badge.setAttribute('aria-label', '\u0421\u0442\u0430\u0442\u0443\u0441: ' + d.status);
    }

    var ph = d.prediction_hours;
    setText('predVal', ph !== null && ph !== undefined ? ph + ' \u0447' : '\u2014');
    setText('degVal', (d.degradation * 100).toFixed(2) + '%');
    setText('ifVal', d.if_score !== undefined ? d.if_score.toFixed(3) : '\u2014');

    setText('vVib', d.vibration.toFixed(3));
    setText('vTemp', d.temperature.toFixed(1));
    setText('vPres', d.pressure.toFixed(2));
    setText('vSuct', d.suction_pressure.toFixed(2));
    setText('vCurr', d.current.toFixed(2));

    R.addPt(R.charts.vibration, d.time, d.vibration);
    R.addPt(R.charts.temperature, d.time, d.temperature);
    R.addPt(R.charts.pressure, d.time, d.pressure);
    R.addPt(R.charts.suction_pressure, d.time, d.suction_pressure);
    R.addPt(R.charts.current, d.time, d.current);
    R.addPt(R.charts.health, d.time, d.health);
  }

  R.updateUI = updateUI;

  // ── ACTIONS (test alert, report, audit, event filters) ────────────────────

  function bindActions() {
    var test = $('btnTestAlert');
    if (test) {
      test.addEventListener('click', function () {
        if (test.disabled) return;
        test.disabled = true;
        test.setAttribute('aria-busy', 'true');
        apiFetch('/test_alert', {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRF() },
        })
          .then(function (r) {
            if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
            return r.json();
          })
          .then(function (d) {
            R.toast(d.message || '\u0422\u0435\u0441\u0442\u043E\u0432\u043E\u0435 \u043E\u043F\u043E\u0432\u0435\u0449\u0435\u043D\u0438\u0435 \u043E\u0442\u043F\u0440\u0430\u0432\u043B\u0435\u043D\u043E', 'ok');
            R.fetchEvents();
          })
          .catch(function (err) { showApiError(err, '\u0422\u0435\u0441\u0442\u043E\u0432\u043E\u0435 \u043E\u043F\u043E\u0432\u0435\u0449\u0435\u043D\u0438\u0435'); })
          .finally(function () {
            test.removeAttribute('aria-busy');
            test.disabled = false;
          });
      });
    }

    var report = $('btnReport');
    if (report) {
      report.addEventListener('click', function (e) {
        if (report.getAttribute('aria-busy') === 'true') {
          e.preventDefault();
          return;
        }
        e.preventDefault();
        report.setAttribute('aria-busy', 'true');
        apiFetch('/report')
          .then(function (r) {
            if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
            var filename =
              parseAttachmentFilename(r.headers.get('Content-Disposition')) || 'radar-report.pdf';
            return r.blob().then(function (blob) { return { blob: blob, filename: filename }; });
          })
          .then(function (result) {
            var url = URL.createObjectURL(result.blob);
            var a = document.createElement('a');
            a.href = url;
            a.download = result.filename;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
          })
          .catch(function (err) { showApiError(err, '\u041E\u0442\u0447\u0451\u0442'); })
          .finally(function () {
            report.removeAttribute('aria-busy');
          });
      });
    }

    var audit = $('btnAudit');
    if (audit) audit.addEventListener('click', function () { R.fetchAudit(); });

    var reload = $('btnReload');
    if (reload) reload.addEventListener('click', function () { location.reload(); });

    R.bindEventFilters();
    R.bindEventSearch();
  }

  // ── PWA / install ─────────────────────────────────────────────────────────

  function bindPWA() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker
        .register('/sw.js')
        .then(function (reg) {
          var reloading = false;
          navigator.serviceWorker.addEventListener('controllerchange', function () {
            if (reloading) return;
            reloading = true;
            location.reload();
          });
          if (reg.waiting && navigator.serviceWorker.controller) {
            R.showUpdateToast(reg.waiting);
          }
          reg.addEventListener('updatefound', function () {
            var w = reg.installing;
            if (!w) return;
            w.addEventListener('statechange', function () {
              if (w.state === 'installed' && navigator.serviceWorker.controller) {
                R.showUpdateToast(w);
              }
            });
          });
        })
        .catch(function (e) { R.log.warn('SW:', e); });
    }

    var deferredPrompt = null;
    var banner = $('installBanner');
    var installBtn = $('installBtn');
    var iosHint = $('iosHint');

    window.addEventListener('beforeinstallprompt', function (e) {
      e.preventDefault();
      deferredPrompt = e;
      if (banner) banner.classList.add('show');
    });

    if (installBtn) {
      installBtn.addEventListener('click', function () {
        if (!deferredPrompt) return;
        deferredPrompt.prompt();
        deferredPrompt.userChoice.then(function (r) {
          if (r.outcome === 'accepted' && banner) banner.classList.remove('show');
          deferredPrompt = null;
        });
      });
    }

    window.addEventListener('appinstalled', function () {
      if (banner) banner.classList.remove('show');
      if (iosHint) iosHint.classList.remove('show');
    });

    var isIos = /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;
    var isStandalone =
      window.matchMedia('(display-mode: standalone)').matches ||
      window.navigator.standalone === true;
    if (isIos && !isStandalone && iosHint) {
      iosHint.classList.add('show');
    }
  }

  // ── REFRESH BUTTON ────────────────────────────────────────────────────────

  function bindRefresh() {
    var btnRefresh = $('btnRefresh');
    if (!btnRefresh) return;
    btnRefresh.addEventListener('click', function () { location.reload(); });
  }

  // ── INIT ──────────────────────────────────────────────────────────────────

  function init() {
    R.bindThemeToggle();
    R.bindNav();
    R.bindHeaderNav();
    R.bindChartTabs();
    R.bindTooltips();
    R.initCharts();
    bindActions();
    bindPWA();
    R.bindPush();
    bindRefresh();
    R.bindNetworkStatus();
    R.initObservability();

    R.applyDesktopMode(R.desktopMql.matches);
    R.desktopMql.addEventListener('change', function (e) { R.applyDesktopMode(e.matches); });

    var scrollTimeout;
    window.addEventListener('scroll', function () {
      if (!R.desktopMql.matches) return;
      if (scrollTimeout) cancelAnimationFrame(scrollTimeout);
      scrollTimeout = requestAnimationFrame(function () {
        var sections = ['pageDash', 'pageCharts', 'pageObs', 'pageEvents', 'pageActions'];
        var currentSection = 'pageDash';

        sections.forEach(function (sectionId) {
          var section = document.getElementById(sectionId);
          if (section) {
            var rect = section.getBoundingClientRect();
            if (rect.top <= 200) {
              currentSection = sectionId;
            }
          }
        });

        document.querySelectorAll('.header-nav-item').forEach(function (btn) {
          btn.classList.toggle('active', btn.dataset.scroll === currentSection);
        });
      });
    }, { passive: true });

    R.seedCharts().finally(function () { R.connectSSE(); });
    R.fetchEvents();
    if (!document.hidden) R.startEventsPolling();

    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        R.stopEventsPolling();
      } else {
        R.fetchEvents();
        R.startEventsPolling();
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
