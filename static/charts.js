(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;
  var apiFetch = R.apiFetch;
  var log = R.log;

  var MAX_PTS = 120;

  var charts = {};

  var chartCfg = {
    vibration: { label: 'Вибрация (мм/с)', color: '#f87171' },
    temperature: { label: 'Температура (°C)', color: '#fb923c' },
    pressure: { label: 'Давл.нагн. (бар)', color: '#60a5fa' },
    suction_pressure: { label: 'Давл.всас. (бар)', color: '#4ade80' },
    current: { label: 'Ток (А)', color: '#a78bfa' },
    health: { label: 'Здоровье', color: '#67e8f9' },
  };

  var gradientFillPlugin = {
    id: 'radarGradientFill',
    beforeDatasetsDraw(chart) {
      var ctx = chart.ctx;
      var chartArea = chart.chartArea;
      if (!chartArea) return;
      var ds = chart.data.datasets[0];
      if (!ds || !ds._radarColor) return;
      var grad = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
      grad.addColorStop(0, ds._radarColor + '28');
      grad.addColorStop(1, ds._radarColor + '00');
      ds.backgroundColor = grad;
    },
  };

  function initCharts() {
    if (typeof Chart === 'undefined') {
      log.error('Chart.js не загружен');
      return;
    }
    Chart.register(gradientFillPlugin);
    Chart.defaults.color = '#a1a1aa';
    Chart.defaults.font.family = "'Inter',sans-serif";
    Chart.defaults.font.size = 10;

    var baseOpts = {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { intersect: false, mode: 'index' },
      scales: {
        x: {
          display: true,
          ticks: { maxTicksLimit: 5, font: { family: "'JetBrains Mono',monospace", size: 9 } },
          grid: { color: 'rgba(255,255,255,.03)' },
          border: { display: false },
        },
        y: {
          ticks: { font: { family: "'JetBrains Mono',monospace", size: 9 } },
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
          padding: 10,
          titleFont: { weight: '600', family: "'Inter',sans-serif" },
          bodyFont: { size: 11, family: "'JetBrains Mono',monospace" },
        },
      },
    };

    for (var key in chartCfg) {
      if (!chartCfg.hasOwnProperty(key)) continue;
      var conf = chartCfg[key];
      var canvasEl = $('c_' + key);
      if (!canvasEl) continue;
      var ctx = canvasEl.getContext('2d');
      charts[key] = new Chart(ctx, {
        type: 'line',
        data: {
          labels: [],
          datasets: [
            {
              label: conf.label,
              data: [],
              borderColor: conf.color,
              borderWidth: 1.5,
              pointRadius: 0,
              fill: true,
              tension: 0.4,
              _radarColor: conf.color,
            },
          ],
        },
        options: baseOpts,
      });
    }
  }

  function seedChart(chart, labels, data) {
    if (!chart || !Array.isArray(labels) || !labels.length) return;
    var start = Math.max(0, labels.length - MAX_PTS);
    chart.data.labels = labels.slice(start);
    chart.data.datasets[0].data = data.slice(start);
    chart.update('none');
  }

  function seedCharts() {
    return apiFetch('/api/data')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || d.status === 'no_data' || !Array.isArray(d.time)) return;
        seedChart(charts.vibration, d.time, d.vibration);
        seedChart(charts.temperature, d.time, d.temperature);
        seedChart(charts.pressure, d.time, d.pressure);
        seedChart(charts.suction_pressure, d.time, d.suction_pressure);
        seedChart(charts.current, d.time, d.current);
        seedChart(charts.health, d.time, d.health);
      })
      .catch(function (err) {
        log.warn('seed:', err);
      });
  }

  function addPt(chart, label, value) {
    if (!chart) return;
    chart.data.labels.push(label);
    chart.data.datasets[0].data.push(value);
    if (chart.data.labels.length > MAX_PTS) {
      chart.data.labels.shift();
      chart.data.datasets[0].data.shift();
    }
    chart.update('none');
  }

  R.charts = charts;
  R.initCharts = initCharts;
  R.seedCharts = seedCharts;
  R.addPt = addPt;
})();
