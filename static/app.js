/*
 * RADAR — клиентский код дашборда.
 * Вынесен из шаблона index.html, чтобы убрать unsafe-inline из CSP и
 * чтобы статические ассеты могли кешироваться браузером.
 */

(function () {
  'use strict';

  const MAX_PTS = 120;
  const RING_CIRC = 477.5;
  const DESKTOP_QUERY = '(min-width: 960px)';
  const desktopMql = window.matchMedia(DESKTOP_QUERY);

  // ── Утилиты ────────────────────────────────────────────────────────────────

  /**
   * HTML-escape строки. Без неё пользовательские поля (username, audit reason)
   * через innerHTML дают XSS — атакующий может зарегистрировать пользователя
   * вида `<script>` и при просмотре аудит-лога получить выполнение JS.
   */
  function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    const str = String(value);
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function getCSRF() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) return meta.getAttribute('content') || '';
    const m = document.cookie.match(/csrf_token=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function $(id) { return document.getElementById(id); }

  // ── Theme toggle ──────────────────────────────────────────────────────────

  function getPreferredTheme() {
    try { var s = localStorage.getItem('radar_theme'); if (s) return s; } catch (e) {}
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }

  function setTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    try { localStorage.setItem('radar_theme', theme); } catch (e) {}
    var meta = $('themeColorMeta');
    if (meta) meta.content = theme === 'light' ? '#f5f5f7' : '#09090b';
    // aria-pressed="true" → тёмная тема активна (кнопка «нажата»).
    // Без этого SR не сообщал, в каком состоянии тумблер.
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
      try { if (!localStorage.getItem('radar_theme')) setTheme(e.matches ? 'light' : 'dark'); } catch (err) {}
    });
  }

  // ── Skeleton management ───────────────────────────────────────────────────

  var firstDataReceived = false;
  var skeletonTimeoutId = null;

  // Если SSE молчит дольше этого окна, оператор видит «нет данных» вместо
  // бесконечного shimmer (который на слабых GPU ещё и впустую палит батарею).
  var SKELETON_TIMEOUT_MS = 10000;

  function hideSkeletons() {
    if (firstDataReceived) return;
    firstDataReceived = true;
    if (skeletonTimeoutId) { clearTimeout(skeletonTimeoutId); skeletonTimeoutId = null; }
    document.querySelectorAll('.skeleton').forEach(function (el) { el.classList.add('hidden'); });
    var svg = $('healthSvg');
    if (svg) svg.classList.remove('hidden');
    // .hv-num изначально .hidden — иначе «—» виден параллельно со skeleton-ring
    // и получается двойной пустой индикатор.
    var hv = $('healthVal');
    if (hv) hv.classList.remove('hidden');
    var fresh = $('freshness');
    if (fresh) { fresh.classList.remove('hidden'); fresh.removeAttribute('hidden'); }
  }

  function markSkeletonsStale() {
    if (firstDataReceived) return;
    document.querySelectorAll('.skeleton').forEach(function (el) {
      el.classList.add('skeleton-stale');
    });
    if (typeof toast === 'function') toast('Нет данных — проверьте подключение', 'warning', 5000);
  }

  skeletonTimeoutId = setTimeout(markSkeletonsStale, SKELETON_TIMEOUT_MS);

  // ── Toast вместо alert() ───────────────────────────────────────────────────

  let toastContainer = null;

  function ensureToastContainer() {
    if (toastContainer) return toastContainer;
    toastContainer = document.createElement('div');
    toastContainer.className = 'toast-container';
    toastContainer.setAttribute('role', 'status');
    toastContainer.setAttribute('aria-live', 'polite');
    document.body.appendChild(toastContainer);
    return toastContainer;
  }

  /**
   * Показывает неблокирующее уведомление вместо alert().
   * alert() блокирует UI-поток (особенно неприятно с открытым SSE-стримом)
   * и плохо смотрится в PWA на iOS.
   */
  function toast(message, kind, timeout) {
    const c = ensureToastContainer();
    const el = document.createElement('div');
    el.className = 'toast toast-' + (kind || 'info');
    el.textContent = message;
    c.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity .2s';
      setTimeout(() => el.remove(), 220);
    }, timeout || 3500);
  }

  // ── NAV ────────────────────────────────────────────────────────────────────

  function activatePage(pageId) {
    document.querySelectorAll('.nav-item').forEach(n => {
      const isActive = n.dataset.page === pageId;
      n.classList.toggle('active', isActive);
      n.setAttribute('aria-current', isActive ? 'page' : 'false');
    });
    // Синхронизируем активную кнопку в хедере
    document.querySelectorAll('.header-nav-item').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.scroll === pageId);
    });
    document.querySelectorAll('.page').forEach(p => {
      p.classList.toggle('active', p.id === pageId);
    });
    if (pageId === 'pageEvents') fetchEvents();
  }

  function bindNav() {
    document.querySelectorAll('.nav-item').forEach(item => {
      item.addEventListener('click', () => {
        if (desktopMql.matches) return;
        activatePage(item.dataset.page);
      });
      item.addEventListener('keydown', e => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          item.click();
        }
      });
    });
  }

  // ── HEADER NAVIGATION ─────────────────────────────────────────────────────

  function bindHeaderNav() {
    document.querySelectorAll('.header-nav-item').forEach(btn => {
      btn.addEventListener('click', () => {
        const targetId = btn.dataset.scroll;
        const target = document.getElementById(targetId);
        if (target) {
          // Обновляем активную кнопку
          document.querySelectorAll('.header-nav-item').forEach(b => b.classList.remove('active'));
          btn.classList.add('active');
          
          // На десктопе прокручиваем к секции
          if (desktopMql.matches) {
            target.scrollIntoView({ behavior: 'smooth', block: 'start' });
          } else {
            // На мобильных активируем соответствующую страницу
            activatePage(targetId);
          }
        }
      });
      btn.addEventListener('keydown', e => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          btn.click();
        }
      });
    });
  }

  function applyDesktopMode(isDesktop) {
    if (isDesktop) {
      document.querySelectorAll('.page').forEach(p => p.classList.add('active'));
      document.querySelectorAll('.chart-box').forEach(b => { b.classList.remove('hidden'); });
    } else {
      // На мобильном остаётся активной только одна страница
      document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
      const current = document.querySelector('.nav-item.active');
      activatePage(current ? current.dataset.page : 'pageDash');
    }
    Object.values(charts).forEach(ch => ch && ch.resize());
  }

  // ── CHART TABS ─────────────────────────────────────────────────────────────

  function bindChartTabs() {
    const tabs = document.querySelectorAll('.chart-tab');
    tabs.forEach((tab, idx) => {
      tab.addEventListener('click', () => {
        if (desktopMql.matches) return;
        tabs.forEach(t => {
          t.classList.remove('active');
          t.setAttribute('aria-selected', 'false');
          t.setAttribute('tabindex', '-1');
        });
        tab.classList.add('active');
        tab.setAttribute('aria-selected', 'true');
        tab.setAttribute('tabindex', '0');
        document.querySelectorAll('.chart-box').forEach(b => { b.classList.add('hidden'); });
        const target = $('box_' + tab.dataset.chart);
        if (target) target.classList.remove('hidden');
        const chart = charts[tab.dataset.chart];
        if (chart) chart.resize();
      });
      // Roving-tabindex: стрелки ←/→ переключают таб согласно WAI-ARIA Tabs pattern.
      tab.addEventListener('keydown', e => {
        if (desktopMql.matches) return;
        let nextIdx = null;
        if (e.key === 'ArrowRight') nextIdx = (idx + 1) % tabs.length;
        else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === 'Home') nextIdx = 0;
        else if (e.key === 'End') nextIdx = tabs.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          tabs[nextIdx].click();
          tabs[nextIdx].focus();
        }
      });
    });
  }

  // ── TOOLTIPS (touch-accessible) ────────────────────────────────────────────
  // Hover недостаточен на тач-устройствах и для клавиатурной навигации.
  // Клик по .tooltip-icon переключает класс .tip-open, Escape закрывает
  // открытую подсказку, клик вне — тоже закрывает.
  function bindTooltips() {
    document.querySelectorAll('.tooltip-icon').forEach(icon => {
      icon.addEventListener('click', e => {
        e.stopPropagation();
        const wrap = icon.closest('.tooltip-wrap');
        if (!wrap) return;
        const open = wrap.classList.toggle('tip-open');
        icon.setAttribute('aria-expanded', open ? 'true' : 'false');
        // Закрываем остальные подсказки, чтобы не накладывались.
        document.querySelectorAll('.tooltip-wrap.tip-open').forEach(w => {
          if (w !== wrap) {
            w.classList.remove('tip-open');
            const btn = w.querySelector('.tooltip-icon');
            if (btn) btn.setAttribute('aria-expanded', 'false');
          }
        });
      });
    });
    document.addEventListener('keydown', e => {
      if (e.key !== 'Escape') return;
      document.querySelectorAll('.tooltip-wrap.tip-open').forEach(w => {
        w.classList.remove('tip-open');
        const btn = w.querySelector('.tooltip-icon');
        if (btn) btn.setAttribute('aria-expanded', 'false');
      });
    });
    document.addEventListener('click', e => {
      if (e.target.closest('.tooltip-wrap')) return;
      document.querySelectorAll('.tooltip-wrap.tip-open').forEach(w => {
        w.classList.remove('tip-open');
        const btn = w.querySelector('.tooltip-icon');
        if (btn) btn.setAttribute('aria-expanded', 'false');
      });
    });
  }

  // ── CHARTS ─────────────────────────────────────────────────────────────────

  const charts = {};
  const chartCfg = {
    vibration:        { label: 'Вибрация (мм/с)',   color: '#f87171' },
    temperature:      { label: 'Температура (°C)',  color: '#fb923c' },
    pressure:         { label: 'Давл.нагн. (бар)',  color: '#60a5fa' },
    suction_pressure: { label: 'Давл.всас. (бар)',  color: '#4ade80' },
    current:          { label: 'Ток (А)',           color: '#a78bfa' },
    health:           { label: 'Здоровье',          color: '#67e8f9' },
  };

  /**
   * Плагин Chart.js, который рисует вертикальный градиент-заливку
   * под линией графика. Раньше градиент создавался один раз при initCharts()
   * — после resize окно меняло высоту, а градиент оставался "сжатым".
   * beforeDatasetsDraw пересчитывает его на каждый рендер.
   */
  const gradientFillPlugin = {
    id: 'radarGradientFill',
    beforeDatasetsDraw(chart) {
      const { ctx, chartArea } = chart;
      if (!chartArea) return;
      const ds = chart.data.datasets[0];
      if (!ds || !ds._radarColor) return;
      const grad = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
      grad.addColorStop(0, ds._radarColor + '28');
      grad.addColorStop(1, ds._radarColor + '00');
      ds.backgroundColor = grad;
    },
  };

  function initCharts() {
    if (typeof Chart === 'undefined') {
      console.error('Chart.js не загружен');
      return;
    }
    Chart.register(gradientFillPlugin);
    Chart.defaults.color = '#a1a1aa';
    Chart.defaults.font.family = "'Inter',sans-serif";
    Chart.defaults.font.size = 10;

    const baseOpts = {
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

    for (const [key, conf] of Object.entries(chartCfg)) {
      const el = $('c_' + key);
      if (!el) continue;
      const ctx = el.getContext('2d');
      charts[key] = new Chart(ctx, {
        type: 'line',
        data: {
          labels: [],
          datasets: [{
            label: conf.label,
            data: [],
            borderColor: conf.color,
            borderWidth: 1.5,
            pointRadius: 0,
            fill: true,
            tension: 0.4,
            _radarColor: conf.color,  // используется gradientFillPlugin
          }],
        },
        options: baseOpts,
      });
    }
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

  // ── SSE ────────────────────────────────────────────────────────────────────

  let sse = null;
  let sseRetry = 0;

  // Freshness watchdog: SSE может молча оборваться (heartbeat на сервере есть,
  // но прокси-таймауты / wifi-разрыв иногда обходят его). Пользователю важно
  // видеть, что цифры «замерли» — «> 30 сек» красным подсвечивает проблему
  // задолго до того, как connStatus сам переключится в «Offline».
  const SSE_STALE_MS = 30000;
  let lastDataAt = 0;
  let freshnessTimerId = null;

  function formatFreshness(ageMs) {
    const sec = Math.max(0, Math.round(ageMs / 1000));
    if (sec < 60) return sec + ' сек назад';
    const min = Math.floor(sec / 60);
    if (min < 60) return min + ' мин назад';
    const hr = Math.floor(min / 60);
    return hr + ' ч назад';
  }

  function tickFreshness() {
    const el = $('freshness');
    if (!el || !lastDataAt) return;
    const age = Date.now() - lastDataAt;
    el.textContent = formatFreshness(age);
    el.classList.toggle('is-stale', age > SSE_STALE_MS);
  }

  function startFreshnessTimer() {
    if (freshnessTimerId) return;
    freshnessTimerId = setInterval(tickFreshness, 1000);
  }

  function setConn(state) {
    const st = $('connStatus');
    if (!st) return;
    const dot = '<span class="conn-dot" aria-hidden="true"></span>';
    if (state === 'ok') {
      st.innerHTML = dot + 'Online';
      st.className = 'conn conn-ok';
    } else if (state === 'overflow') {
      st.innerHTML = dot + 'Перегрузка';
      st.className = 'conn conn-warn';
    } else {
      st.innerHTML = dot + 'Offline';
      st.className = 'conn conn-err';
    }
  }

  function connectSSE() {
    if (sse) sse.close();
    setConn('err');
    sse = new EventSource('/stream');
    sse.onopen = () => {
      sseRetry = 0;
      setConn('ok');
    };
    sse.addEventListener('overflow', () => {
      setConn('overflow');
      toast('Соединение перегружено — некоторые точки могли быть пропущены', 'warn');
    });
    sse.onmessage = e => {
      try {
        const d = JSON.parse(e.data);
        if (d.type === 'connected') return;
        lastDataAt = Date.now();
        tickFreshness();
        startFreshnessTimer();
        updateUI(d);
      } catch (err) {
        console.warn('SSE parse:', err);
      }
    };
    sse.onerror = () => {
      setConn('err');
      sse.close();
      sseRetry = Math.min(sseRetry + 1, 6);
      // Экспоненциальная пауза вместо фиксированных 3с — снижает нагрузку
      // на сервер при длительном простое.
      const delay = Math.min(1500 * Math.pow(1.6, sseRetry), 30000);
      setTimeout(connectSSE, delay);
    };
  }

  // ── UPDATE UI ──────────────────────────────────────────────────────────────

  const stColors = {
    'Норма':         'var(--green)',
    'Предупреждение':'var(--yellow)',
    'Критично':      'var(--orange)',
    'Авария':        'var(--red)',
  };
  const stBg = {
    'Норма':         'var(--green-dim)',
    'Предупреждение':'var(--yellow-dim)',
    'Критично':      'var(--orange-dim)',
    'Авария':        'var(--red-dim)',
  };
  const gradColors = {
    75: ['#4ade80', '#67e8f9'],
    50: ['#fbbf24', '#fb923c'],
    25: ['#fb923c', '#f87171'],
    0:  ['#f87171', '#ef4444'],
  };

  function hColor(h) {
    if (h >= 75) return 'var(--green)';
    if (h >= 50) return 'var(--yellow)';
    if (h >= 25) return 'var(--orange)';
    return 'var(--red)';
  }

  function updateUI(d) {
    hideSkeletons();
    const h = d.health;
    const hv = $('healthVal');
    hv.textContent = h.toFixed(1);
    hv.style.color = hColor(h);

    // Динамический title — оператору проще найти нужную вкладку среди
    // десятка открытых: «RADAR — 72%» вместо одинаковых «RADAR».
    document.title = 'RADAR — ' + h.toFixed(0) + '%';

    const offset = RING_CIRC * (1 - h / 100);
    $('ringFill').setAttribute('stroke-dashoffset', offset);
    $('ringGlow').setAttribute('stroke-dashoffset', offset);

    const gc = h >= 75 ? gradColors[75]
      : h >= 50 ? gradColors[50]
      : h >= 25 ? gradColors[25]
      : gradColors[0];
    $('rgStop1').setAttribute('stop-color', gc[0]);
    $('rgStop2').setAttribute('stop-color', gc[1]);

    const badge = $('statusBadge');
    badge.textContent = d.status;
    badge.style.color = stColors[d.status] || 'var(--text)';
    badge.style.background = stBg[d.status] || 'var(--surface)';
    badge.style.borderColor = 'transparent';
    badge.setAttribute('aria-label', 'Статус: ' + d.status);

    // ВАЖНО: бэкенд возвращает prediction_hours, не prediction.
    // Старый код использовал d.prediction → undefined → "—".
    const ph = d.prediction_hours;
    $('predVal').textContent = (ph !== null && ph !== undefined) ? ph + ' ч' : '—';
    $('degVal').textContent = (d.degradation * 100).toFixed(2) + '%';
    $('ifVal').textContent = (d.if_score !== undefined) ? d.if_score.toFixed(3) : '—';

    $('vVib').textContent  = d.vibration.toFixed(3);
    $('vTemp').textContent = d.temperature.toFixed(1);
    $('vPres').textContent = d.pressure.toFixed(2);
    $('vSuct').textContent = d.suction_pressure.toFixed(2);
    $('vCurr').textContent = d.current.toFixed(2);

    addPt(charts.vibration,        d.time, d.vibration);
    addPt(charts.temperature,      d.time, d.temperature);
    addPt(charts.pressure,         d.time, d.pressure);
    addPt(charts.suction_pressure, d.time, d.suction_pressure);
    addPt(charts.current,          d.time, d.current);
    addPt(charts.health,           d.time, d.health);
  }

  // ── EVENTS ─────────────────────────────────────────────────────────────────

  let currentEventFilter = 'all';
  let currentEventSearch = '';
  let cachedEvents = [];

  function setEventsState(html) {
    const el = $('eventsList');
    if (el) el.innerHTML = html;
  }

  function eventClass(type) {
    return ({
      'Предупреждение': 'ev-warning',
      'Критично':       'ev-critical',
      'Авария':         'ev-failure',
    })[type] || '';
  }

  function updateEventCounts(events) {
    let all = events.length;
    let warning = 0, critical = 0, failure = 0;
    
    events.forEach(e => {
      if (e.type === 'Предупреждение') warning++;
      else if (e.type === 'Критично') critical++;
      else if (e.type === 'Авария') failure++;
    });
    
    const elAll = $('countAll');
    const elWarning = $('countWarning');
    const elCritical = $('countCritical');
    const elFailure = $('countFailure');
    
    if (elAll) elAll.textContent = all;
    if (elWarning) elWarning.textContent = warning;
    if (elCritical) elCritical.textContent = critical;
    if (elFailure) elFailure.textContent = failure;
  }

  function renderEvents(events) {
    // Фильтрация
    let filtered = events;
    if (currentEventFilter !== 'all') {
      filtered = events.filter(e => e.type === currentEventFilter);
    }
    
    // Поиск
    if (currentEventSearch) {
      const search = currentEventSearch.toLowerCase();
      filtered = filtered.filter(e => 
        e.message.toLowerCase().includes(search) || 
        e.type.toLowerCase().includes(search) ||
        e.time.toLowerCase().includes(search)
      );
    }
    
    if (!filtered.length) {
      // Различаем «нет событий вообще» и «фильтр/поиск ничего не нашли».
      // Первое полезно подсказать пользователю, чтобы он не ждал бесконечно.
      var hasFilter = currentEventFilter !== 'all' || currentEventSearch;
      var msg = hasFilter ? 'Ничего не найдено — сбросьте фильтр или поиск'
                          : 'Нет событий';
      setEventsState('<div class="events-empty">' + escapeHtml(msg) + '</div>');
      return;
    }
    
    const html = filtered.slice(0, 30).map(e => (
      '<div class="event-item card ' + eventClass(e.type) + '">' +
        '<div class="ev-head">' +
          '<span>' + escapeHtml(e.time) + '</span>' +
          '<span>' + escapeHtml(e.type) + '</span>' +
        '</div>' +
        '<div class="ev-body">' + escapeHtml(e.message) + '</div>' +
      '</div>'
    )).join('');
    setEventsState(html);
  }

  function fetchEvents() {
    setEventsState('<div class="events-loading">Загрузка…</div>');
    fetch('/api/events')
      .then(r => {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(events => {
        if (!Array.isArray(events)) throw new Error('Bad response');
        cachedEvents = events;
        updateEventCounts(events);
        renderEvents(events);
      })
      .catch(err => {
        console.warn('events:', err);
        setEventsState('<div class="events-error">Не удалось загрузить события</div>');
      });
  }

  function fetchAudit() {
    setEventsState('<div class="events-loading">Загрузка журнала…</div>');
    fetch('/api/audit')
      .then(r => {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(rows => {
        if (!Array.isArray(rows)) throw new Error('Bad response');
        if (!rows.length) {
          setEventsState('<div class="events-empty">Журнал пуст</div>');
        } else {
          const html = rows.slice(0, 30).map(r => {
            const ok = r.success ? 'OK' : 'Fail';
            return (
              '<div class="event-item card">' +
                '<div class="ev-head">' +
                  '<span>' + escapeHtml(r.ts) + '</span>' +
                  '<span>' + escapeHtml(r.username) + '</span>' +
                '</div>' +
                '<div class="ev-body">' + ok + ' ' + escapeHtml(r.ip) +
                  ' — ' + escapeHtml(r.reason) + '</div>' +
              '</div>'
            );
          }).join('');
          setEventsState(html);
        }
        if (!desktopMql.matches) activatePage('pageEvents');
      })
      .catch(err => {
        console.warn('audit:', err);
        setEventsState('<div class="events-error">Ошибка загрузки журнала</div>');
        toast('Не удалось загрузить журнал', 'err');
      });
  }

  function bindActions() {
    const test = $('btnTestAlert');
    if (test) {
      test.addEventListener('click', () => {
        // disabled + aria-busy: блокирует повторные клики до ответа сервера,
        // иначе пользователь прокликивает кнопку 10× подряд и упирается
        // в rate-limit без визуального фидбека.
        if (test.disabled) return;
        test.disabled = true;
        test.setAttribute('aria-busy', 'true');
        fetch('/test_alert', {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRF() },
        })
          .then(r => r.json())
          .then(d => {
            toast(d.message || 'Тестовое оповещение отправлено', 'ok');
            fetchEvents();
          })
          .catch(() => toast('Ошибка отправки тестового оповещения', 'err'))
          .finally(() => {
            test.removeAttribute('aria-busy');
            test.disabled = false;
          });
      });
    }

    const audit = $('btnAudit');
    if (audit) audit.addEventListener('click', fetchAudit);

    const reload = $('btnReload');
    if (reload) reload.addEventListener('click', () => location.reload());

    // btnLogout теперь <button type="submit"> внутри реальной <form method="POST">
    // с CSRF-токеном из контекста шаблона — отдельный JS-обработчик не нужен
    // и даже вреден (прежний e.preventDefault() блокировал бы форму).

    // ── EVENT FILTERS ──────────────────────────────────────────────────────

    document.querySelectorAll('.filter-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        currentEventFilter = btn.dataset.filter;
        document.querySelectorAll('.filter-btn').forEach(b => {
          b.classList.remove('active');
          b.setAttribute('aria-pressed', 'false');
        });
        btn.classList.add('active');
        btn.setAttribute('aria-pressed', 'true');
        renderEvents(cachedEvents);
      });
    });

    // ── EVENT SEARCH ───────────────────────────────────────────────────────

    const searchInput = $('eventsSearch');
    if (searchInput) {
      let searchTimeout;
      searchInput.addEventListener('input', e => {
        if (searchTimeout) clearTimeout(searchTimeout);
        searchTimeout = setTimeout(() => {
          currentEventSearch = e.target.value.trim();
          renderEvents(cachedEvents);
        }, 300);
      });
    }
  }

  // ── PWA / install ──────────────────────────────────────────────────────────

  function bindPWA() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(e => console.warn('SW:', e));
    }

    let deferredPrompt = null;
    const banner = $('installBanner');
    const installBtn = $('installBtn');
    const iosHint = $('iosHint');

    window.addEventListener('beforeinstallprompt', e => {
      e.preventDefault();
      deferredPrompt = e;
      if (banner) banner.classList.add('show');
    });

    if (installBtn) {
      installBtn.addEventListener('click', () => {
        if (!deferredPrompt) return;
        deferredPrompt.prompt();
        deferredPrompt.userChoice.then(r => {
          if (r.outcome === 'accepted' && banner) banner.classList.remove('show');
          deferredPrompt = null;
        });
      });
    }

    window.addEventListener('appinstalled', () => {
      if (banner) banner.classList.remove('show');
      if (iosHint) iosHint.classList.remove('show');
    });

    // iOS Safari не поддерживает beforeinstallprompt — показываем подсказку
    // про "Поделиться → На экран Домой"
    const isIos = /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;
    const isStandalone = window.matchMedia('(display-mode: standalone)').matches
      || window.navigator.standalone === true;
    if (isIos && !isStandalone && iosHint) {
      iosHint.classList.add('show');
    }
  }

  // ── Push ───────────────────────────────────────────────────────────────────

  function urlB64(b) {
    const padding = '='.repeat((4 - b.length % 4) % 4);
    const r = atob((b + padding).replace(/-/g, '+').replace(/_/g, '/'));
    const arr = new Uint8Array(r.length);
    for (let i = 0; i < r.length; i++) arr[i] = r.charCodeAt(i);
    return arr;
  }

  function bindPush() {
    const btnNotify = $('btnNotify');
    if (!btnNotify) return;

    btnNotify.addEventListener('click', async () => {
      if (!('Notification' in window)) {
        toast('Браузер не поддерживает уведомления', 'err');
        return;
      }
      if (!('serviceWorker' in navigator)) {
        toast('Service Worker недоступен', 'err');
        return;
      }
      if (btnNotify.disabled) return;
      btnNotify.disabled = true;
      btnNotify.setAttribute('aria-busy', 'true');
      try {
        const perm = await Notification.requestPermission();
        if (perm !== 'granted') {
          toast('Уведомления заблокированы в браузере', 'warn');
          return;
        }
        const resp = await fetch('/api/push/key');
        const data = await resp.json();
        if (!data.public_key) {
          toast('Push не настроен на сервере', 'err');
          return;
        }
        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlB64(data.public_key),
        });
        const subResp = await fetch('/api/push/subscribe', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRF(),
          },
          body: JSON.stringify(sub.toJSON()),
        });
        if (!subResp.ok) throw new Error('subscribe failed');
        toast('Push-уведомления включены', 'ok');
        const text = btnNotify.querySelector('.ab-text');
        if (text) text.textContent = 'Уведомления включены';
      } catch (err) {
        console.warn('push:', err);
        toast('Не удалось включить push: ' + err.message, 'err');
      } finally {
        btnNotify.removeAttribute('aria-busy');
        btnNotify.disabled = false;
      }
    });
  }

  // ── REFRESH BUTTON ─────────────────────────────────────────────────────────

  function bindRefresh() {
    const btnRefresh = $('btnRefresh');
    if (!btnRefresh) return;
    btnRefresh.addEventListener('click', () => location.reload());
  }

  // ── INIT ───────────────────────────────────────────────────────────────────

  function init() {
    bindThemeToggle();
    bindNav();
    bindHeaderNav();
    bindChartTabs();
    bindTooltips();
    initCharts();
    bindActions();
    bindPWA();
    bindPush();
    bindRefresh();

    // Применяем актуальный режим и реагируем на смену ширины окна.
    // Раньше isDesktop вычислялся один раз, поэтому переход с
    // мобильного на десктоп без перезагрузки показывал только одну страницу.
    applyDesktopMode(desktopMql.matches);
    if (desktopMql.addEventListener) {
      desktopMql.addEventListener('change', e => applyDesktopMode(e.matches));
    } else if (desktopMql.addListener) {
      desktopMql.addListener(e => applyDesktopMode(e.matches));
    }

    // Обработчик скролла для обновления активной кнопки в хедере
    let scrollTimeout;
    window.addEventListener('scroll', () => {
      if (!desktopMql.matches) return;
      if (scrollTimeout) cancelAnimationFrame(scrollTimeout);
      scrollTimeout = requestAnimationFrame(() => {
        const sections = ['pageDash', 'pageCharts', 'pageEvents', 'pageActions'];
        let currentSection = 'pageDash';
        
        sections.forEach(sectionId => {
          const section = document.getElementById(sectionId);
          if (section) {
            const rect = section.getBoundingClientRect();
            // Секция считается видимой, если её верхняя часть в верхней половине экрана
            if (rect.top <= 200) {
              currentSection = sectionId;
            }
          }
        });
        
        // Обновляем активную кнопку
        document.querySelectorAll('.header-nav-item').forEach(btn => {
          btn.classList.toggle('active', btn.dataset.scroll === currentSection);
        });
      });
    });

    connectSSE();
    fetchEvents();
    setInterval(fetchEvents, 15000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
