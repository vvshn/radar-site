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
   * Логгер с тумблером из <meta name="radar-debug">. В prod (content="0")
   * методы — no-op: ошибки fetch/SSE и прочая диагностика не попадают в
   * DevTools пользователя и не утекают через возможный соседний XSS-origin.
   * В dev (FLASK_ENV=development) сервер ставит "1" → поведение прежнее.
   * window.RADAR_DEBUG оставлен публичным флагом, чтобы при инциденте
   * можно было включить логи руками из консоли (RADAR_DEBUG=true).
   */
  var RADAR_DEBUG = (function () {
    var m = document.querySelector('meta[name="radar-debug"]');
    return !!(m && m.getAttribute('content') === '1');
  })();
  window.RADAR_DEBUG = RADAR_DEBUG;
  var log = {
    warn: function () {
      if (window.RADAR_DEBUG) console.warn.apply(console, arguments);
    },
    error: function () {
      if (window.RADAR_DEBUG) console.error.apply(console, arguments);
    },
  };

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

  function $(id) {
    return document.getElementById(id);
  }

  function setText(id, text) {
    var el = $(id);
    if (el) el.textContent = text;
  }

  function setAttr(id, attr, val) {
    var el = $(id);
    if (el) el.setAttribute(attr, val);
  }

  function setStyle(id, prop, val) {
    var el = $(id);
    if (el) el.style[prop] = val;
  }

  /**
   * Создаёт элемент без риска HTML-инъекции: className и textContent — оба
   * рассматриваются как литералы, никакие символы не интерпретируются как
   * разметка. Заменяет паттерн innerHTML со строковой сборкой, который
   * ломается при передаче данных API без escapeHtml.
   */
  function el(tag, className, text) {
    const e = document.createElement(tag);
    if (className) e.className = className;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }

  /**
   * Обёртка над fetch для API-вызовов. При 401 перенаправляет на /login
   * с пометкой expired — иначе истёкшая сессия проявляется как «Ошибка»
   * в UI без подсказки, почему. X-Requested-With: XMLHttpRequest сообщает
   * login_required на бэкенде, что нужен JSON 401, а не 302-редирект
   * (fetch follows redirects и мы получили бы HTML /login с status 200).
   */
  function apiFetch(url, opts) {
    const o = Object.assign({}, opts || {});
    o.headers = Object.assign({}, opts?.headers || {});
    o.headers['X-Requested-With'] = 'XMLHttpRequest';
    return fetch(url, o).then((r) => {
      if (r.status === 401) {
        window.location.href = '/login?reason=expired';
        // Never-resolving promise: останавливает цепочку .then,
        // чтобы обработчики не дёргались параллельно с навигацией.
        return new Promise(() => {});
      }
      return r;
    });
  }

  /**
   * Конструктор Error со статусом ответа. Без него код теряется в
   * err.message ("HTTP 429"), и нельзя ветвить по нему в .catch.
   */
  function httpError(status, retryAfter) {
    const e = new Error('HTTP ' + status);
    e.status = status;
    if (retryAfter) e.retryAfter = retryAfter;
    return e;
  }

  /**
   * Классификация для UX: одно сообщение «Не удалось загрузить» маскирует
   * совершенно разные ситуации. Инженер по эксплуатации без DevTools не
   * отличит rate-limit (надо подождать) от падения сервера (надо смотреть
   * логи) от пропавшей сети (надо проверить wifi). 401 здесь не появляется
   * — apiFetch обрабатывает его редиректом до возврата response.
   */
  function classifyError(err) {
    if (!err) return 'unknown';
    if (err.name === 'AbortError') return 'abort';
    if (typeof err.status === 'number') {
      if (err.status === 403) return 'forbidden';
      if (err.status === 429) return 'ratelimit';
      if (err.status >= 500 && err.status < 600) return 'server';
      if (err.status >= 400) return 'client';
      return 'other';
    }
    // .status отсутствует → fetch() упал до получения ответа: DNS, CORS,
    // обрыв TCP, offline. В Chrome это TypeError "Failed to fetch".
    if (err.name === 'TypeError') return 'network';
    return 'parse'; // !Array.isArray / isEvent fail и т.п.
  }

  // Сообщение для toast — короткое и универсальное; контекст добавляется
  // в showApiError. retry-after для 429 подставляется отдельно.
  const ERROR_TEXT = {
    forbidden: 'нет доступа',
    ratelimit: 'слишком частые запросы',
    server: 'ошибка сервера',
    client: 'отвергнуто сервером',
    network: 'нет соединения',
    parse: 'некорректный ответ',
    unknown: 'неизвестная ошибка',
  };
  const ERROR_KIND = {
    forbidden: 'err',
    ratelimit: 'warn',
    server: 'err',
    client: 'err',
    network: 'err',
    parse: 'err',
    unknown: 'err',
  };
  // Inline-плейсхолдер для области списка: чуть длиннее toast'а, потому что
  // не пропадает по таймауту и должен подсказать пользователю следующий шаг.
  const INLINE_ERROR = {
    forbidden: 'Нет доступа к этому разделу',
    ratelimit: 'Слишком частые запросы — повторим через 15 секунд',
    server: 'Ошибка сервера — повторим автоматически',
    client: 'Сервер отверг запрос',
    network: 'Нет соединения — проверьте сеть',
    parse: 'Сервер вернул некорректные данные',
    unknown: 'Ошибка загрузки',
  };

  /**
   * Универсальный обработчик ошибки API. action — короткая фраза в
   * именительном падеже («События», «Журнал»), которая встанет первой
   * в toast'е. Возвращает категорию, чтобы caller мог поставить
   * соответствующий inline-плейсхолдер. AbortError проглатывается тихо.
   */
  function showApiError(err, action) {
    const cat = classifyError(err);
    if (cat === 'abort') return cat;
    let tail = ERROR_TEXT[cat] || ERROR_TEXT.unknown;
    if (cat === 'ratelimit' && err.retryAfter) {
      tail = 'попробуйте через ' + err.retryAfter + ' с';
    }
    toast(action + ': ' + tail, ERROR_KIND[cat] || 'err');
    log.warn(action, err);
    return cat;
  }

  /**
   * Достаёт filename из заголовка Content-Disposition. Сначала пробует
   * RFC 5987 (filename*=UTF-8''...) — он приоритетнее по спеке, потом
   * legacy filename=. Возвращает null, если заголовка нет или не распарсили.
   */
  function parseAttachmentFilename(disp) {
    if (!disp) return null;
    const star = /filename\*=(?:UTF-8'')?["']?([^"';]+)/i.exec(disp);
    if (star) {
      try {
        return decodeURIComponent(star[1]);
      } catch (e) {
        // Битый percent-encoding — не падаем, идём в fallback.
      }
    }
    const plain = /filename=["']?([^"';]+)/i.exec(disp);
    return plain ? plain[1] : null;
  }

  // ── Theme toggle ──────────────────────────────────────────────────────────

  function getPreferredTheme() {
    try {
      const s = localStorage.getItem('radar_theme');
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
    // Без этого SR не сообщал, в каком состоянии тумблер.
    var btn = $('themeToggle');
    if (btn) btn.setAttribute('aria-pressed', theme === 'dark' ? 'true' : 'false');
  }

  function bindThemeToggle() {
    var btn = $('themeToggle');
    if (btn) {
      // Инициализируем aria-pressed по фактической теме из <html data-theme>,
      // которую выставил theme-init.js в <head>.
      const cur0 = document.documentElement.getAttribute('data-theme');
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

  // ── Skeleton management ───────────────────────────────────────────────────

  var firstDataReceived = false;
  var skeletonTimeoutId = null;

  // Если SSE молчит дольше этого окна, оператор видит «нет данных» вместо
  // бесконечного shimmer (который на слабых GPU ещё и впустую палит батарею).
  var SKELETON_TIMEOUT_MS = 10000;

  function hideSkeletons() {
    if (firstDataReceived) return;
    firstDataReceived = true;
    if (skeletonTimeoutId) {
      clearTimeout(skeletonTimeoutId);
      skeletonTimeoutId = null;
    }
    document.querySelectorAll('.skeleton').forEach(function (el) {
      el.classList.add('hidden');
    });
    var svg = $('healthSvg');
    if (svg) svg.classList.remove('hidden');
    // .hv-num изначально .hidden — иначе «—» виден параллельно со skeleton-ring
    // и получается двойной пустой индикатор.
    var hv = $('healthVal');
    if (hv) hv.classList.remove('hidden');
    // Снимаем только skeleton-класс. HTML-атрибут hidden остаётся:
    // им управляет tickFreshness, показывая чип только при возрасте
    // > FRESH_HIDE_MS, чтобы не мигать на нормальной 1Hz-каденсе SSE.
    var fresh = $('freshness');
    if (fresh) fresh.classList.remove('hidden');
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
    requestAnimationFrame(() => { el.classList.add('show'); });
    setTimeout(() => {
      el.classList.add('removing');
      el.addEventListener('transitionend', () => el.remove(), { once: true });
      setTimeout(() => el.remove(), 400);
    }, timeout || 3500);
  }

  /**
   * Persistent toast с кнопкой «Обновить» — для нотификации о новом SW.
   * Не имеет авто-таймаута: пользователь сам выбирает момент перезагрузки,
   * чтобы не потерять состояние длинной сессии (открытые фильтры, ввод).
   */
  function showUpdateToast(worker) {
    const c = ensureToastContainer();
    const el = document.createElement('div');
    el.className = 'toast toast-info toast-update';
    el.appendChild(document.createTextNode('Доступно обновление РАДАР'));
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'toast-action';
    btn.textContent = 'Обновить';
    btn.addEventListener('click', () => {
      btn.disabled = true;
      // controllerchange-listener в bindPWA сам сделает location.reload(),
      // когда новый SW активируется.
      worker.postMessage({ type: 'SKIP_WAITING' });
    });
    el.appendChild(btn);
    c.appendChild(el);
  }

  // ── NAV ────────────────────────────────────────────────────────────────────

  function activatePage(pageId) {
    document.querySelectorAll('.nav-item').forEach((n) => {
      const isActive = n.dataset.page === pageId;
      n.classList.toggle('active', isActive);
      n.setAttribute('aria-current', isActive ? 'page' : 'false');
    });
    // Синхронизируем активную кнопку в хедере
    document.querySelectorAll('.header-nav-item').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.scroll === pageId);
    });
    document.querySelectorAll('.page').forEach((p) => {
      p.classList.toggle('active', p.id === pageId);
    });
    if (pageId === 'pageEvents') fetchEvents();
  }

  function bindNav() {
    document.querySelectorAll('.nav-item').forEach((item) => {
      item.addEventListener('click', () => {
        if (desktopMql.matches) return;
        activatePage(item.dataset.page);
      });
      item.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          item.click();
        }
      });
    });
  }

  // ── HEADER NAVIGATION ─────────────────────────────────────────────────────

  function bindHeaderNav() {
    document.querySelectorAll('.header-nav-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        const targetId = btn.dataset.scroll;
        const target = document.getElementById(targetId);
        if (target) {
          // Обновляем активную кнопку
          document
            .querySelectorAll('.header-nav-item')
            .forEach((b) => b.classList.remove('active'));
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
      btn.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          btn.click();
        }
      });
    });
  }

  function applyDesktopMode(isDesktop) {
    if (isDesktop) {
      document.querySelectorAll('.page').forEach((p) => p.classList.add('active'));
      document.querySelectorAll('.chart-box').forEach((b) => {
        b.classList.remove('hidden');
      });
    } else {
      // На мобильном остаётся активной только одна страница
      document.querySelectorAll('.page').forEach((p) => p.classList.remove('active'));
      const current = document.querySelector('.nav-item.active');
      activatePage(current ? current.dataset.page : 'pageDash');
    }
    Object.values(charts).forEach((ch) => ch?.resize());
  }

  // ── CHART TABS ─────────────────────────────────────────────────────────────

  function bindChartTabs() {
    const tabs = document.querySelectorAll('.chart-tab');
    tabs.forEach((tab, idx) => {
      tab.addEventListener('click', () => {
        if (desktopMql.matches) return;
        tabs.forEach((t) => {
          t.classList.remove('active');
          t.setAttribute('aria-selected', 'false');
          t.setAttribute('tabindex', '-1');
        });
        tab.classList.add('active');
        tab.setAttribute('aria-selected', 'true');
        tab.setAttribute('tabindex', '0');
        document.querySelectorAll('.chart-box').forEach((b) => {
          b.classList.add('hidden');
        });
        const target = $('box_' + tab.dataset.chart);
        if (target) target.classList.remove('hidden');
        const chart = charts[tab.dataset.chart];
        if (chart) chart.resize();
      });
      // Roving-tabindex: стрелки ←/→ переключают таб согласно WAI-ARIA Tabs pattern.
      tab.addEventListener('keydown', (e) => {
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
    document.querySelectorAll('.tooltip-icon').forEach((icon) => {
      icon.addEventListener('click', (e) => {
        e.stopPropagation();
        const wrap = icon.closest('.tooltip-wrap');
        if (!wrap) return;
        const open = wrap.classList.toggle('tip-open');
        icon.setAttribute('aria-expanded', open ? 'true' : 'false');
        // Закрываем остальные подсказки, чтобы не накладывались.
        document.querySelectorAll('.tooltip-wrap.tip-open').forEach((w) => {
          if (w !== wrap) {
            w.classList.remove('tip-open');
            const btn = w.querySelector('.tooltip-icon');
            if (btn) btn.setAttribute('aria-expanded', 'false');
          }
        });
      });
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      document.querySelectorAll('.tooltip-wrap.tip-open').forEach((w) => {
        w.classList.remove('tip-open');
        const btn = w.querySelector('.tooltip-icon');
        if (btn) btn.setAttribute('aria-expanded', 'false');
      });
    });
    document.addEventListener('click', (e) => {
      if (e.target.closest('.tooltip-wrap')) return;
      document.querySelectorAll('.tooltip-wrap.tip-open').forEach((w) => {
        w.classList.remove('tip-open');
        const btn = w.querySelector('.tooltip-icon');
        if (btn) btn.setAttribute('aria-expanded', 'false');
      });
    });
  }

  // ── CHARTS ─────────────────────────────────────────────────────────────────

  const charts = {};
  const chartCfg = {
    vibration: { label: 'Вибрация (мм/с)', color: '#f87171' },
    temperature: { label: 'Температура (°C)', color: '#fb923c' },
    pressure: { label: 'Давл.нагн. (бар)', color: '#60a5fa' },
    suction_pressure: { label: 'Давл.всас. (бар)', color: '#4ade80' },
    current: { label: 'Ток (А)', color: '#a78bfa' },
    health: { label: 'Здоровье', color: '#67e8f9' },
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
      log.error('Chart.js не загружен');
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
          datasets: [
            {
              label: conf.label,
              data: [],
              borderColor: conf.color,
              borderWidth: 1.5,
              pointRadius: 0,
              fill: true,
              tension: 0.4,
              _radarColor: conf.color, // используется gradientFillPlugin
            },
          ],
        },
        options: baseOpts,
      });
    }
  }

  /**
   * Заливает в график сразу хвост массива (последние MAX_PTS точек) и
   * перерисовывает один раз. Используется на старте: после reload браузер
   * не помнит ничего, и без seed'а график 2 минуты заполняется по 1 точке
   * в секунду из SSE. /api/data отдаёт историю in-memory ring buffer'а.
   */
  function seedChart(chart, labels, data) {
    if (!chart || !Array.isArray(labels) || !labels.length) return;
    const start = Math.max(0, labels.length - MAX_PTS);
    chart.data.labels = labels.slice(start);
    chart.data.datasets[0].data = data.slice(start);
    chart.update('none');
  }

  function seedCharts() {
    return apiFetch('/api/data')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!d || d.status === 'no_data' || !Array.isArray(d.time)) return;
        seedChart(charts.vibration, d.time, d.vibration);
        seedChart(charts.temperature, d.time, d.temperature);
        seedChart(charts.pressure, d.time, d.pressure);
        seedChart(charts.suction_pressure, d.time, d.suction_pressure);
        seedChart(charts.current, d.time, d.current);
        seedChart(charts.health, d.time, d.health);
      })
      .catch((err) => {
        // Тихо: SSE наполнит графики как раньше, просто медленнее.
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

  // ── SSE ────────────────────────────────────────────────────────────────────

  let sse = null;
  let sseRetry = 0;
  let sseReconnectId = null;
  // sseState — последнее «мнение» SSE-цепочки (ok/overflow/err). Эффективный
  // статус считается комбинированно с navigator.onLine: ОС знает про link
  // down раньше, чем SSE успевает поймать onerror (heartbeat-таймаут до 30с).
  // navigator.onLine ненадёжен в обратную сторону (true ≠ интернет работает),
  // поэтому используется только как fast-path для офлайна, не как замена SSE.
  let sseState = 'err';
  let isOnline = typeof navigator.onLine === 'boolean' ? navigator.onLine : true;

  // Freshness watchdog: SSE может молча оборваться (heartbeat на сервере есть,
  // но прокси-таймауты / wifi-разрыв иногда обходят его). Пользователю важно
  // видеть, что цифры «замерли» — «> 30 сек» красным подсвечивает проблему
  // задолго до того, как connStatus сам переключится в «Offline».
  const SSE_STALE_MS = 30000;
  const FRESHNESS_TICK_MS = 1000;
  // Ниже этого порога счётчик скрыт. Иначе на нормальной 1Hz-каденсе
  // SSE он мигает между «0 сек назад» и «1 сек назад» в зависимости от
  // фазового сдвига тика и фрейма — визуальный шум без полезного сигнала.
  // Watchdog показывает себя только когда есть о чём сообщить.
  const FRESH_HIDE_MS = 5000;
  // Reconnect backoff: BASE * FACTOR^retry, ограниченный CAP'ом, retry
  // считается не выше MAX_RETRIES — иначе sseRetry бы рос безгранично и
  // занимал память (мелочь, но «корректно по контракту переменной»).
  // На последовательности 1, 2, 3, 4, 5, 6 даёт паузы 2.4с, 3.8с, 6.1с,
  // 9.8с, 15.7с, 25.2с (с верхним ограничением 30с) — мягкая ramp-up
  // вместо фиксированных 3с, чтобы при длительном простое сервера не
  // долбить его раз в 3с.
  const SSE_BACKOFF_BASE_MS = 1500;
  const SSE_BACKOFF_FACTOR = 1.6;
  const SSE_BACKOFF_CAP_MS = 30000;
  const SSE_BACKOFF_MAX_RETRIES = 6;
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
    const st = $('connStatus');
    if (!st) return;
    const MODES = {
      ok: { label: 'Online', cls: 'conn conn-ok' },
      overflow: { label: 'Перегрузка', cls: 'conn conn-warn' },
      err: { label: 'Offline', cls: 'conn conn-err' },
    };
    const m = MODES[state] || MODES.err;
    const dot = document.createElement('span');
    dot.className = 'conn-dot';
    dot.setAttribute('aria-hidden', 'true');
    st.replaceChildren(dot, document.createTextNode(m.label));
    st.className = m.cls;
    st.setAttribute('aria-label', 'Статус подключения: ' + m.label);
  }

  // Объединяет SSE-состояние с navigator.onLine: пока ОС считает себя
  // в офлайне, нет смысла показывать «ok» по живому EventSource — onerror
  // ещё не успел сработать, но пакеты уже не идут.
  function updateConn(state) {
    if (state) sseState = state;
    setConn(isOnline ? sseState : 'err');
  }

  function connectSSE() {
    // Если зашли в connectSSE из обхода («network back online», ручной
    // refresh) при ещё пендинговом backoff-таймере — таймер обнуляем,
    // иначе через delay сработает ещё один connectSSE и откроет дубль.
    if (sseReconnectId) {
      clearTimeout(sseReconnectId);
      sseReconnectId = null;
    }
    if (sse) sse.close();
    updateConn('err');
    sse = new EventSource('/stream');
    sse.onopen = () => {
      sseRetry = 0;
      updateConn('ok');
    };
    sse.addEventListener('overflow', () => {
      updateConn('overflow');
      toast('Соединение перегружено — некоторые точки могли быть пропущены', 'warn');
    });
    sse.onmessage = (e) => {
      try {
        const d = JSON.parse(e.data);
        if (d && d.type === 'connected') return;
        if (!isTelemetry(d)) {
          log.warn('SSE: unexpected frame shape', d);
          return;
        }
        lastDataAt = Date.now();
        tickFreshness();
        startFreshnessTimer();
        updateUI(d);
      } catch (err) {
        log.warn('SSE parse:', err);
      }
    };
    sse.onerror = () => {
      updateConn('err');
      sse.close();
      sseRetry++;
      if (sseRetry > SSE_BACKOFF_MAX_RETRIES) {
        sse = null;
        toast('\u0421\u043e\u0435\u0434\u0438\u043d\u0435\u043d\u0438\u0435 \u043f\u043e\u0442\u0435\u0440\u044f\u043d\u043e', 'error', 0);
        return;
      }
      const delay = Math.min(
        SSE_BACKOFF_BASE_MS * Math.pow(SSE_BACKOFF_FACTOR, sseRetry),
        SSE_BACKOFF_CAP_MS,
      );
      sseReconnectId = setTimeout(() => {
        sseReconnectId = null;
        connectSSE();
      }, delay);
    };
  }

  function bindNetworkStatus() {
    window.addEventListener('online', () => {
      isOnline = true;
      // Сбрасываем backoff: пользователь видит «вернулась сеть» — ждать
      // экспоненциальную паузу контр-интуитивно. Открываем SSE заново.
      sseRetry = 0;
      connectSSE();
      updateConn();
    });
    window.addEventListener('offline', () => {
      isOnline = false;
      // Закрываем EventSource и pending-reconnect: на мёртвой сети это
      // только жжёт батарею и засоряет devtools network panel.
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

  // ── UPDATE UI ──────────────────────────────────────────────────────────────

  // Telemetry-кадр обязан содержать числовые сенсоры — без валидации
  // d.vibration.toFixed() при неожиданном типе падает уже внутри updateUI,
  // оставляя UI в полу-обновлённом состоянии. Лучше отбраковать заранее.
  function isTelemetry(d) {
    return (
      d &&
      typeof d === 'object' &&
      typeof d.time === 'string' &&
      typeof d.status === 'string' &&
      typeof d.health === 'number' &&
      typeof d.vibration === 'number' &&
      typeof d.temperature === 'number' &&
      typeof d.pressure === 'number' &&
      typeof d.suction_pressure === 'number' &&
      typeof d.current === 'number'
    );
  }

  const stColors = {
    Норма: 'var(--green)',
    Предупреждение: 'var(--yellow)',
    Критично: 'var(--orange)',
    Авария: 'var(--red)',
  };
  const stBg = {
    Норма: 'var(--green-dim)',
    Предупреждение: 'var(--yellow-dim)',
    Критично: 'var(--orange-dim)',
    Авария: 'var(--red-dim)',
  };
  const gradColors = {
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
    hideSkeletons();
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
      badge.setAttribute('aria-label', 'Статус: ' + d.status);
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

    addPt(charts.vibration, d.time, d.vibration);
    addPt(charts.temperature, d.time, d.temperature);
    addPt(charts.pressure, d.time, d.pressure);
    addPt(charts.suction_pressure, d.time, d.suction_pressure);
    addPt(charts.current, d.time, d.current);
    addPt(charts.health, d.time, d.health);
  }

  // ── EVENTS ─────────────────────────────────────────────────────────────────

  let currentEventFilter = 'all';
  let currentEventSearch = '';
  let cachedEvents = [];

  // ── In-flight cancellation для /api/events и /api/audit ──────────────────
  // На медленной сети fetch может не уложиться в 15-секундный poll-интервал:
  // запросы стэкаются, к рендеру прилетают устаревшие ответы вне очереди,
  // а соединения копятся в браузерном connection pool. Перед каждым новым
  // запросом отменяем предыдущий — гарантия «один in-flight на эндпоинт».
  // Audit: тот же риск при быстрых кликах по «Журнал».
  let eventsAbort = null;
  let auditAbort = null;
  let eventsPollTimerId = null;
  const EVENTS_POLL_MS = 15000;

  // Валидаторы формы ответа — чтобы при регрессии бэкенда или подмене ответа
  // через XSS в соседнем роуте мы не таскали «чужой» объект через DOM-рендер.
  // Проверяем только используемые поля (duck typing): лишние ключи игнорируем.
  function isEvent(e) {
    return (
      e && typeof e.time === 'string' && typeof e.type === 'string' && typeof e.message === 'string'
    );
  }

  function isAuditRow(r) {
    return r && typeof r.ts === 'string' && typeof r.username === 'string';
  }

  // Инкрементальный рендер eventsList — нужен потому, что контейнер имеет
  // role="log" aria-live="polite". При полном replaceChildren JAWS перечитывает
  // весь список целиком, NVDA в части движков молчит. По спецификации live
  // регионов AT обязан озвучивать ТОЛЬКО добавления, поэтому:
  //   * Новые события вставляются insertBefore'ом в начало → SR называет
  //     ровно их.
  //   * Полная замена (фильтр/поиск/плейсхолдер/аудит) идёт под silenceLive:
  //     aria-live=off на время свапа + восстановление через rAF×2, чтобы
  //     наблюдатели AT не подхватили промежуточное состояние.
  //   * Стабильный ключ события — `time|type|message`. id у /api/events нет;
  //     коллизия требует двух одинаковых сообщений в одну секунду — приемлемо
  //     (хуже всего: одно из них не озвучится повторно).
  let renderedKeys = new Set();
  let lastFilterKey = null;
  let liveSilenceToken = 0;

  function eventKey(e) {
    return e.time + '\u0000' + e.type + '\u0000' + e.message;
  }

  /**
   * Запускает fn под "тишиной" aria-live: ставит off, выполняет мутации,
   * восстанавливает polite через два rAF (чтобы DOM-изменение успело
   * закоммититься до того, как AT снова начнёт следить). Токен защищает
   * от наложений: если silenceLive вызвался дважды подряд, восстанавливает
   * только последний вызов.
   */
  function silenceLive(box, fn) {
    liveSilenceToken += 1;
    const token = liveSilenceToken;
    box.setAttribute('aria-live', 'off');
    fn();
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        if (token === liveSilenceToken) box.setAttribute('aria-live', 'polite');
      }),
    );
  }

  function setEventsPlaceholder(cls, text) {
    const box = $('eventsList');
    if (!box) return;
    silenceLive(box, () => box.replaceChildren(el('div', cls, text)));
    // Плейсхолдер ломает инвариант "DOM ↔ renderedKeys"; сбрасываем оба
    // трекера, чтобы следующий renderEvents пошёл по полному пути.
    renderedKeys = new Set();
    lastFilterKey = null;
  }

  function setEventsChildren(nodes) {
    const box = $('eventsList');
    if (!box) return;
    silenceLive(box, () => box.replaceChildren(...nodes));
    // Контент тут могут положить и аудит-строки (fetchAudit), и event-карточки
    // (renderEvents full-redraw) — оба случая инвалидируют renderedKeys.
    // lastFilterKey НЕ сбрасываем: renderEvents сам управляет им и присвоил
    // его до вызова, иначе следующий же опрос увидит filterChanged=true
    // и снова уйдёт в full redraw мимо инкремента.
    renderedKeys = new Set();
  }

  function eventClass(type) {
    return (
      {
        Предупреждение: 'ev-warning',
        Критично: 'ev-critical',
        Авария: 'ev-failure',
      }[type] || ''
    );
  }

  function makeEventNode(e) {
    const item = el('div', ('event-item card ' + eventClass(e.type)).trim());
    item.dataset.eventKey = eventKey(e);
    const head = el('div', 'ev-head');
    head.append(el('span', null, e.time), el('span', null, e.type));
    item.append(head, el('div', 'ev-body', e.message));
    return item;
  }

  function eventPassesFilter(e) {
    if (currentEventFilter !== 'all' && e.type !== currentEventFilter) return false;
    if (currentEventSearch) {
      const s = currentEventSearch.toLowerCase();
      return (
        e.message.toLowerCase().includes(s) ||
        e.type.toLowerCase().includes(s) ||
        e.time.toLowerCase().includes(s)
      );
    }
    return true;
  }

  function updateEventCounts(events) {
    const all = events.length;
    let warning = 0,
      critical = 0,
      failure = 0;

    events.forEach((e) => {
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
    const filterKey = currentEventFilter + '\u0000' + currentEventSearch;
    const filterChanged = filterKey !== lastFilterKey;
    lastFilterKey = filterKey;

    const filtered = events.filter(eventPassesFilter);

    if (!filtered.length) {
      // Различаем «нет событий вообще» и «фильтр/поиск ничего не нашли».
      // Первое полезно подсказать пользователю, чтобы он не ждал бесконечно.
      const hasFilter = currentEventFilter !== 'all' || currentEventSearch;
      const msg = hasFilter ? 'Ничего не найдено — сбросьте фильтр или поиск' : 'Нет событий';
      setEventsPlaceholder('events-empty', msg);
      return;
    }

    const top30 = filtered.slice(0, 30);
    const box = $('eventsList');
    if (!box) return;
    const hasItems = !!box.querySelector('.event-item');

    // Полная отрисовка нужна, если:
    //   * сменился фильтр/поиск — пользователь сам инициировал смену контекста;
    //   * в DOM плейсхолдер (нет .event-item) — рендерим с нуля;
    //   * trackerKeys пуст при наличии .event-item — это след fetchAudit (аудит
    //     использует тот же контейнер и класс): без сброса DOM инкремент стал
    //     бы вставлять 30 «новых» нод поверх аудит-строк и SR озвучил бы все.
    if (filterChanged || !hasItems || renderedKeys.size === 0) {
      setEventsChildren(top30.map(makeEventNode));
      renderedKeys = new Set(top30.map(eventKey));
      return;
    }

    // Инкремент: добавляем только реально новые события в начало списка,
    // чтобы AT озвучил ровно их. Идём в обратном порядке, чтобы самый
    // свежий ушёл наверх последним и оказался первым визуально.
    const newOnes = top30.filter((e) => !renderedKeys.has(eventKey(e)));
    if (!newOnes.length) return;
    for (let i = newOnes.length - 1; i >= 0; i--) {
      box.insertBefore(makeEventNode(newOnes[i]), box.firstChild);
      renderedKeys.add(eventKey(newOnes[i]));
    }
    while (box.children.length > 30) {
      const last = box.lastElementChild;
      if (!last) break;
      const k = last.dataset?.eventKey;
      if (k) renderedKeys.delete(k);
      box.removeChild(last);
    }
  }

  function fetchEvents() {
    if (eventsAbort) eventsAbort.abort();
    eventsAbort = new AbortController();
    const signal = eventsAbort.signal;

    // Плейсхолдер «Загрузка…» только при холодном входе. На фоновых
    // опросах (setInterval каждые 15с) он создавал бы и мерцание, и
    // полный сброс DOM → AT перечитывал бы список целиком.
    const box = $('eventsList');
    if (!box || !box.querySelector('.event-item')) {
      setEventsPlaceholder('events-loading', 'Загрузка…');
    }
    apiFetch('/api/events', { signal })
      .then((r) => {
        if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
        return r.json();
      })
      .then((events) => {
        if (!Array.isArray(events) || !events.every(isEvent)) {
          throw new Error('Bad response');
        }
        cachedEvents = events;
        updateEventCounts(events);
        renderEvents(events);
      })
      .catch((err) => {
        const cat = showApiError(err, 'События');
        if (cat === 'abort') return;
        // Inline-плейсхолдер в самой области списка: пользователю видно,
        // что именно с этим виджетом, без ожидания toast.
        setEventsPlaceholder('events-error', INLINE_ERROR[cat] || INLINE_ERROR.unknown);
      });
  }

  function fetchAudit() {
    if (auditAbort) auditAbort.abort();
    auditAbort = new AbortController();
    const signal = auditAbort.signal;

    setEventsPlaceholder('events-loading', 'Загрузка журнала…');
    apiFetch('/api/audit', { signal })
      .then((r) => {
        if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
        return r.json();
      })
      .then((rows) => {
        if (!Array.isArray(rows) || !rows.every(isAuditRow)) {
          throw new Error('Bad response');
        }
        if (!rows.length) {
          setEventsPlaceholder('events-empty', 'Журнал пуст');
        } else {
          const nodes = rows.slice(0, 30).map((r) => {
            const item = el('div', 'event-item card');
            const head = el('div', 'ev-head');
            head.append(el('span', null, r.ts), el('span', null, r.username));
            const status = r.success ? 'OK' : 'Fail';
            item.append(
              head,
              el('div', 'ev-body', status + ' ' + (r.ip || '') + ' — ' + (r.reason || '')),
            );
            return item;
          });
          setEventsChildren(nodes);
        }
        if (!desktopMql.matches) activatePage('pageEvents');
      })
      .catch((err) => {
        const cat = showApiError(err, 'Журнал');
        if (cat === 'abort') return;
        setEventsPlaceholder('events-error', INLINE_ERROR[cat] || INLINE_ERROR.unknown);
      });
  }

  function startEventsPolling() {
    if (eventsPollTimerId !== null) return;
    eventsPollTimerId = setInterval(fetchEvents, EVENTS_POLL_MS);
  }

  function stopEventsPolling() {
    if (eventsPollTimerId !== null) {
      clearInterval(eventsPollTimerId);
      eventsPollTimerId = null;
    }
    // Отменяем in-flight: продолжать тянуть ответ для скрытой вкладки
    // бессмысленно, а коннект в pool'е освобождается сразу.
    if (eventsAbort) eventsAbort.abort();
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
        apiFetch('/test_alert', {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRF() },
        })
          .then((r) => {
            if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
            return r.json();
          })
          .then((d) => {
            toast(d.message || 'Тестовое оповещение отправлено', 'ok');
            fetchEvents();
          })
          .catch((err) => showApiError(err, 'Тестовое оповещение'))
          .finally(() => {
            test.removeAttribute('aria-busy');
            test.disabled = false;
          });
      });
    }

    // /report — это PDF-рендер на ~3-5 секунд (matplotlib + reportlab).
    // Без перехвата клика пользователь не видит, что что-то происходит, и
    // прокликивает кнопку → упирается в 429 от flask-limiter без понятного
    // фидбека. Перехватываем, фетчим как blob, скачиваем через <a download>.
    // Без JS (e.g. JS не загрузился) дефолтная навигация по href всё ещё
    // даст pdf через браузерный download — это намеренный progressive fallback.
    const report = $('btnReport');
    if (report) {
      report.addEventListener('click', (e) => {
        if (report.getAttribute('aria-busy') === 'true') {
          e.preventDefault();
          return;
        }
        e.preventDefault();
        report.setAttribute('aria-busy', 'true');
        apiFetch('/report')
          .then((r) => {
            if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
            const filename =
              parseAttachmentFilename(r.headers.get('Content-Disposition')) || 'radar-report.pdf';
            return r.blob().then((blob) => ({ blob, filename }));
          })
          .then(({ blob, filename }) => {
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            a.remove();
            // Откладываем revoke: некоторые браузеры (особенно iOS Safari)
            // могут начать download асинхронно после .click(), и слишком
            // ранний revoke оставит пользователя со сломанной ссылкой.
            setTimeout(() => URL.revokeObjectURL(url), 1000);
          })
          .catch((err) => showApiError(err, 'Отчёт'))
          .finally(() => {
            report.removeAttribute('aria-busy');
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

    document.querySelectorAll('.filter-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        currentEventFilter = btn.dataset.filter;
        document.querySelectorAll('.filter-btn').forEach((b) => {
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
      searchInput.addEventListener('input', (e) => {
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
      navigator.serviceWorker
        .register('/sw.js')
        .then((reg) => {
          // Когда новый SW взял управление — перезагружаемся, чтобы подхватить
          // свежий app.js. Гард на повторные срабатывания (resume табы и т.п.).
          let reloading = false;
          navigator.serviceWorker.addEventListener('controllerchange', () => {
            if (reloading) return;
            reloading = true;
            location.reload();
          });
          // SW уже ждёт активации — например, другая вкладка инициировала install.
          if (reg.waiting && navigator.serviceWorker.controller) {
            showUpdateToast(reg.waiting);
          }
          // Появился новый SW — следим до состояния 'installed'.
          // Условие на controller отсекает первичный install (нет старого SW —
          // нечего «обновлять», просто работает).
          reg.addEventListener('updatefound', () => {
            const w = reg.installing;
            if (!w) return;
            w.addEventListener('statechange', () => {
              if (w.state === 'installed' && navigator.serviceWorker.controller) {
                showUpdateToast(w);
              }
            });
          });
        })
        .catch((e) => log.warn('SW:', e));
    }

    let deferredPrompt = null;
    const banner = $('installBanner');
    const installBtn = $('installBtn');
    const iosHint = $('iosHint');

    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      deferredPrompt = e;
      if (banner) banner.classList.add('show');
    });

    if (installBtn) {
      installBtn.addEventListener('click', () => {
        if (!deferredPrompt) return;
        deferredPrompt.prompt();
        deferredPrompt.userChoice.then((r) => {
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
    const isStandalone =
      window.matchMedia('(display-mode: standalone)').matches ||
      window.navigator.standalone === true;
    if (isIos && !isStandalone && iosHint) {
      iosHint.classList.add('show');
    }
  }

  // ── Push ───────────────────────────────────────────────────────────────────

  function urlB64(b) {
    const padding = '='.repeat((4 - (b.length % 4)) % 4);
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
        const resp = await apiFetch('/api/push/key');
        if (!resp.ok) throw httpError(resp.status, resp.headers.get('Retry-After'));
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
        const subResp = await apiFetch('/api/push/subscribe', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRF(),
          },
          body: JSON.stringify(sub.toJSON()),
        });
        if (!subResp.ok) throw httpError(subResp.status, subResp.headers.get('Retry-After'));
        toast('Push-уведомления включены', 'ok');
        const text = btnNotify.querySelector('.ab-text');
        if (text) text.textContent = 'Уведомления включены';
      } catch (err) {
        showApiError(err, 'Push-уведомления');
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
    bindNetworkStatus();

    // Применяем актуальный режим и реагируем на смену ширины окна.
    // Раньше isDesktop вычислялся один раз, поэтому переход с
    // мобильного на десктоп без перезагрузки показывал только одну страницу.
    applyDesktopMode(desktopMql.matches);
    if (desktopMql.addEventListener) {
      desktopMql.addEventListener('change', (e) => applyDesktopMode(e.matches));
    } else if (desktopMql.addListener) {
      desktopMql.addListener((e) => applyDesktopMode(e.matches));
    }

    // Обработчик скролла для обновления активной кнопки в хедере
    let scrollTimeout;
    window.addEventListener('scroll', () => {
      if (!desktopMql.matches) return;
      if (scrollTimeout) cancelAnimationFrame(scrollTimeout);
      scrollTimeout = requestAnimationFrame(() => {
        const sections = ['pageDash', 'pageCharts', 'pageEvents', 'pageActions'];
        let currentSection = 'pageDash';

        sections.forEach((sectionId) => {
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
        document.querySelectorAll('.header-nav-item').forEach((btn) => {
          btn.classList.toggle('active', btn.dataset.scroll === currentSection);
        });
      });
    });

    // Сначала seed графиков из /api/data, потом открываем SSE.
    // Иначе live-фрейм может прилететь в середине seed'а и точки уйдут не
    // по порядку. .finally — чтобы SSE открылся даже если seed упал.
    seedCharts().finally(() => connectSSE());
    fetchEvents();
    if (!document.hidden) startEventsPolling();

    // Пауза polling'а на скрытой вкладке: SPA живёт часами, и без этого
    // фоновая вкладка продолжает дёргать /api/events каждые 15с впустую.
    // При возврате — один свежий fetch + возобновление интервала.
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        stopEventsPolling();
      } else {
        fetchEvents();
        startEventsPolling();
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
