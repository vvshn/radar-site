/*
 * observability.js — мониторинг: Prometheus-графики + Grafana iframe-панели.
 *
 * Зависит от: utils.js (R.$, R.apiFetch, R.log), charts.js (Chart.js loaded).
 * Используется из: app.js (R.initObservability).
 *
 * Логика:
 *   1. GET /api/observability/config → получаем {prometheus, grafana} URLs.
 *   2. Если prometheus — рисуем мини-графики через Chart.js, опрашивая
 *      /api/prometheus/range каждые 30 сек.
 *   3. Если grafana — показываем iframe с Grafana-дашбордом (panel solo mode).
 */
(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;
  var apiFetch = R.apiFetch;
  var log = R.log;

  var REFRESH_MS = 30000;
  var RANGE_HOURS = 1;
  var _timer = null;
  var _charts = {};
  var _config = null;

  var QUERIES = [
    {
      key: 'obs_health',
      expr: 'radar_pump_health',
      label: 'Health',
      color: '#4ade80',
    },
    {
      key: 'obs_requests',
      expr: 'sum(rate(radar_http_requests_total[5m]))',
      label: 'Запросы/с',
      color: '#60a5fa',
    },
    {
      key: 'obs_latency',
      expr: 'histogram_quantile(0.95,sum by(le)(rate(radar_http_request_duration_seconds_bucket[5m])))',
      label: 'Latency p95 (s)',
      color: '#fbbf24',
    },
    {
      key: 'obs_alerts',
      expr: 'increase(radar_alerts_total[5m])',
      label: 'Алерты / 5мин',
      color: '#f87171',
    },
    {
      key: 'obs_sse',
      expr: 'radar_sse_connections',
      label: 'SSE-клиенты',
      color: '#a78bfa',
    },
    {
      key: 'obs_degradation',
      expr: 'radar_pump_degradation',
      label: 'Деградация',
      color: '#fb923c',
    },
  ];

  function isoNow() { return new Date().toISOString(); }
  function isoAgo(hours) { return new Date(Date.now() - hours * 3600000).toISOString(); }

  function makeChart(key, canvasId, label, color) {
    var el = $(canvasId);
    if (!el || typeof Chart === 'undefined') return null;
    var ctx = el.getContext('2d');
    return new Chart(ctx, {
      type: 'line',
      data: {
        labels: [],
        datasets: [{
          label: label,
          data: [],
          borderColor: color,
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
          tension: 0.3,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { intersect: false, mode: 'index' },
        scales: {
          x: {
            display: true,
            ticks: { maxTicksLimit: 4, font: { size: 8 } },
            grid: { color: 'rgba(255,255,255,.03)' },
            border: { display: false },
          },
          y: {
            ticks: { font: { size: 9 }, maxTicksLimit: 4 },
            grid: { color: 'rgba(255,255,255,.03)' },
            border: { display: false },
          },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: 'rgba(24,24,27,.95)',
            borderColor: 'rgba(63,63,70,.5)',
            borderWidth: 1,
            cornerRadius: 8,
            padding: 8,
            bodyFont: { size: 10 },
          },
        },
      },
    });
  }

  function fetchRange(query, start, end, step) {
    var url = '/api/prometheus/range?query=' + encodeURIComponent(query)
      + '&start=' + encodeURIComponent(start)
      + '&end=' + encodeURIComponent(end)
      + '&step=' + encodeURIComponent(step || '60');
    return apiFetch(url).then(function (r) {
      if (!r.ok) throw new Error('Prometheus ' + r.status);
      return r.json();
    });
  }

  function updateChart(chart, data) {
    if (!chart || !data || !data.result || !data.result.length) return;
    var values = data.result[0].values;
    if (!values || !values.length) return;
    var labels = [];
    var pts = [];
    for (var i = 0; i < values.length; i++) {
      var d = new Date(values[i][0] * 1000);
      labels.push(d.getHours().toString().padStart(2, '0') + ':' + d.getMinutes().toString().padStart(2, '0'));
      pts.push(parseFloat(values[i][1]));
    }
    chart.data.labels = labels;
    chart.data.datasets[0].data = pts;
    chart.update('none');
  }

  function refreshCharts() {
    if (!_config || !_config.prometheus) return;
    var end = isoNow();
    var start = isoAgo(RANGE_HOURS);

    QUERIES.forEach(function (q) {
      if (!_charts[q.key]) {
        _charts[q.key] = makeChart(q.key, q.key, q.label, q.color);
      }
      fetchRange(q.expr, start, end)
        .then(function (json) {
          if (json && json.data) updateChart(_charts[q.key], json.data);
        })
        .catch(function (err) { log.warn('obs refresh:', q.key, err); });
    });
  }

  function buildGrafanaIframe(grafanaUrl) {
    var container = $('obsGrafanaPanels');
    if (!container) return;
    container.innerHTML = '';

    var panels = [
      { id: 2, title: 'Health' },
      { id: 6, title: 'Алерты' },
      { id: 9, title: 'Запросы' },
      { id: 10, title: 'Latency' },
      { id: 21, title: 'Prometheus Alerts' },
      { id: 22, title: 'Alerts severity' },
    ];

    panels.forEach(function (p) {
      var wrapper = document.createElement('div');
      wrapper.className = 'obs-iframe-wrap card';
      var title = document.createElement('div');
      title.className = 'obs-iframe-title';
      title.textContent = p.title;
      var iframe = document.createElement('iframe');
      iframe.src = grafanaUrl + '/d-solo/radar-overview/radar-obzor?'
        + 'panelId=' + p.id
        + '&theme=' + (document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark')
        + '&refresh=30s';
      iframe.setAttribute('loading', 'lazy');
      iframe.setAttribute('title', p.title);
      wrapper.appendChild(title);
      wrapper.appendChild(iframe);
      container.appendChild(wrapper);
    });
  }

  function initObservability() {
    var section = $('pageObs');
    if (!section) return;

    apiFetch('/api/observability/config')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (cfg) {
        if (!cfg) return;
        _config = cfg;

        var noData = $('obsNoData');
        if (!cfg.prometheus && !cfg.grafana) {
          if (noData) noData.classList.remove('hidden');
          return;
        }
        if (noData) noData.classList.add('hidden');

        if (cfg.prometheus) {
          var promSection = $('obsPrometheus');
          if (promSection) promSection.classList.remove('hidden');
          refreshCharts();
          _timer = setInterval(refreshCharts, REFRESH_MS);
        }

        if (cfg.grafana) {
          var grafSection = $('obsGrafana');
          if (grafSection) grafSection.classList.remove('hidden');
          buildGrafanaIframe(cfg.grafana);
        }
      })
      .catch(function (err) { log.warn('obs config:', err); });
  }

  function stopObservability() {
    if (_timer) { clearInterval(_timer); _timer = null; }
  }

  R.initObservability = initObservability;
  R.stopObservability = stopObservability;
})();
