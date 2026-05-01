/*
 * events.js — события, аудит, фильтры, поиск, polling.
 * Зависит от: utils.js (R.$, R.el, R.apiFetch, R.httpError, R.showApiError, R.INLINE_ERROR).
 * Зависит от: toast.js (R.toast).
 * Используется из: app.js.
 */
(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;
  var el = R.el;
  var apiFetch = R.apiFetch;
  var httpError = R.httpError;
  var showApiError = R.showApiError;

  var currentEventFilter = 'all';
  var currentEventSearch = '';
  var cachedEvents = [];

  var eventsAbort = null;
  var auditAbort = null;
  var eventsPollTimerId = null;
  var EVENTS_POLL_MS = 15000;

  function isEvent(e) {
    return (
      e && typeof e.time === 'string' && typeof e.type === 'string' && typeof e.message === 'string'
    );
  }

  function isAuditRow(r) {
    return r && typeof r.ts === 'string' && typeof r.username === 'string';
  }

  var renderedKeys = new Set();
  var lastFilterKey = null;
  var liveSilenceToken = 0;

  function eventKey(e) {
    return e.time + '\u0000' + e.type + '\u0000' + e.message;
  }

  function silenceLive(box, fn) {
    liveSilenceToken += 1;
    var token = liveSilenceToken;
    box.setAttribute('aria-live', 'off');
    fn();
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        if (token === liveSilenceToken) box.setAttribute('aria-live', 'polite');
      });
    });
  }

  function setEventsPlaceholder(cls, text) {
    var box = $('eventsList');
    if (!box) return;
    silenceLive(box, function () { box.replaceChildren(el('div', cls, text)); });
    renderedKeys = new Set();
    lastFilterKey = null;
  }

  function setEventsChildren(nodes) {
    var box = $('eventsList');
    if (!box) return;
    silenceLive(box, function () { box.replaceChildren.apply(box, nodes); });
    renderedKeys = new Set();
  }

  function eventClass(type) {
    return (
      {
        '\u041F\u0440\u0435\u0434\u0443\u043F\u0440\u0435\u0436\u0434\u0435\u043D\u0438\u0435': 'ev-warning',
        '\u041A\u0440\u0438\u0442\u0438\u0447\u043D\u043E': 'ev-critical',
        '\u0410\u0432\u0430\u0440\u0438\u044F': 'ev-failure',
      }[type] || ''
    );
  }

  function makeEventNode(e) {
    var item = el('div', ('event-item card ' + eventClass(e.type)).trim());
    item.dataset.eventKey = eventKey(e);
    var head = el('div', 'ev-head');
    head.append(el('span', null, e.time), el('span', null, e.type));
    item.append(head, el('div', 'ev-body', e.message));
    return item;
  }

  function eventPassesFilter(e) {
    if (currentEventFilter !== 'all' && e.type !== currentEventFilter) return false;
    if (currentEventSearch) {
      var s = currentEventSearch.toLowerCase();
      return (
        e.message.toLowerCase().includes(s) ||
        e.type.toLowerCase().includes(s) ||
        e.time.toLowerCase().includes(s)
      );
    }
    return true;
  }

  function updateEventCounts(events) {
    var all = events.length;
    var warning = 0, critical = 0, failure = 0;

    events.forEach(function (e) {
      if (e.type === '\u041F\u0440\u0435\u0434\u0443\u043F\u0440\u0435\u0436\u0434\u0435\u043D\u0438\u0435') warning++;
      else if (e.type === '\u041A\u0440\u0438\u0442\u0438\u0447\u043D\u043E') critical++;
      else if (e.type === '\u0410\u0432\u0430\u0440\u0438\u044F') failure++;
    });

    var elAll = $('countAll');
    var elWarning = $('countWarning');
    var elCritical = $('countCritical');
    var elFailure = $('countFailure');

    if (elAll) elAll.textContent = all;
    if (elWarning) elWarning.textContent = warning;
    if (elCritical) elCritical.textContent = critical;
    if (elFailure) elFailure.textContent = failure;
  }

  function renderEvents(events) {
    var filterKey = currentEventFilter + '\u0000' + currentEventSearch;
    var filterChanged = filterKey !== lastFilterKey;
    lastFilterKey = filterKey;

    var filtered = events.filter(eventPassesFilter);

    if (!filtered.length) {
      var hasFilter = currentEventFilter !== 'all' || currentEventSearch;
      var msg = hasFilter ? '\u041D\u0438\u0447\u0435\u0433\u043E \u043D\u0435 \u043D\u0430\u0439\u0434\u0435\u043D\u043E \u2014 \u0441\u0431\u0440\u043E\u0441\u044C\u0442\u0435 \u0444\u0438\u043B\u044C\u0442\u0440 \u0438\u043B\u0438 \u043F\u043E\u0438\u0441\u043A' : '\u041D\u0435\u0442 \u0441\u043E\u0431\u044B\u0442\u0438\u0439';
      setEventsPlaceholder('events-empty', msg);
      return;
    }

    var top30 = filtered.slice(0, 30);
    var box = $('eventsList');
    if (!box) return;
    var hasItems = !!box.querySelector('.event-item');

    if (filterChanged || !hasItems || renderedKeys.size === 0) {
      setEventsChildren(top30.map(makeEventNode));
      renderedKeys = new Set(top30.map(eventKey));
      return;
    }

    var newOnes = top30.filter(function (e) { return !renderedKeys.has(eventKey(e)); });
    if (!newOnes.length) return;
    for (var i = newOnes.length - 1; i >= 0; i--) {
      box.insertBefore(makeEventNode(newOnes[i]), box.firstChild);
      renderedKeys.add(eventKey(newOnes[i]));
    }
    while (box.children.length > 30) {
      var last = box.lastElementChild;
      if (!last) break;
      var k = last.dataset ? last.dataset.eventKey : null;
      if (k) renderedKeys.delete(k);
      box.removeChild(last);
    }
  }

  function fetchEvents() {
    if (eventsAbort) eventsAbort.abort();
    eventsAbort = new AbortController();
    var signal = eventsAbort.signal;

    var box = $('eventsList');
    if (!box || !box.querySelector('.event-item')) {
      setEventsPlaceholder('events-loading', '\u0417\u0430\u0433\u0440\u0443\u0437\u043A\u0430\u2026');
    }
    apiFetch('/api/events', { signal: signal })
      .then(function (r) {
        if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
        return r.json();
      })
      .then(function (events) {
        if (!Array.isArray(events) || !events.every(isEvent)) {
          throw new Error('Bad response');
        }
        cachedEvents = events;
        updateEventCounts(events);
        renderEvents(events);
      })
      .catch(function (err) {
        var cat = showApiError(err, '\u0421\u043E\u0431\u044B\u0442\u0438\u044F');
        if (cat === 'abort') return;
        setEventsPlaceholder('events-error', R.INLINE_ERROR[cat] || R.INLINE_ERROR.unknown);
      });
  }

  function fetchAudit() {
    if (auditAbort) auditAbort.abort();
    auditAbort = new AbortController();
    var signal = auditAbort.signal;

    setEventsPlaceholder('events-loading', '\u0417\u0430\u0433\u0440\u0443\u0437\u043A\u0430 \u0436\u0443\u0440\u043D\u0430\u043B\u0430\u2026');
    apiFetch('/api/audit', { signal: signal })
      .then(function (r) {
        if (!r.ok) throw httpError(r.status, r.headers.get('Retry-After'));
        return r.json();
      })
      .then(function (rows) {
        if (!Array.isArray(rows) || !rows.every(isAuditRow)) {
          throw new Error('Bad response');
        }
        if (!rows.length) {
          setEventsPlaceholder('events-empty', '\u0416\u0443\u0440\u043D\u0430\u043B \u043F\u0443\u0441\u0442');
        } else {
          var nodes = rows.slice(0, 30).map(function (r) {
            var item = el('div', 'event-item card');
            var head = el('div', 'ev-head');
            head.append(el('span', null, r.ts), el('span', null, r.username));
            var status = r.success ? 'OK' : 'Fail';
            item.append(
              head,
              el('div', 'ev-body', status + ' ' + (r.ip || '') + ' \u2014 ' + (r.reason || '')),
            );
            return item;
          });
          setEventsChildren(nodes);
        }
        if (!R.desktopMql.matches) R.activatePage('pageEvents');
      })
      .catch(function (err) {
        var cat = showApiError(err, '\u0416\u0443\u0440\u043D\u0430\u043B');
        if (cat === 'abort') return;
        setEventsPlaceholder('events-error', R.INLINE_ERROR[cat] || R.INLINE_ERROR.unknown);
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
    if (eventsAbort) eventsAbort.abort();
  }

  function bindEventFilters() {
    document.querySelectorAll('.filter-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        currentEventFilter = btn.dataset.filter;
        document.querySelectorAll('.filter-btn').forEach(function (b) {
          b.classList.remove('active');
          b.setAttribute('aria-pressed', 'false');
        });
        btn.classList.add('active');
        btn.setAttribute('aria-pressed', 'true');
        renderEvents(cachedEvents);
      });
    });
  }

  function bindEventSearch() {
    var searchInput = $('eventsSearch');
    if (!searchInput) return;
    var searchTimeout;
    searchInput.addEventListener('input', function (e) {
      if (searchTimeout) clearTimeout(searchTimeout);
      searchTimeout = setTimeout(function () {
        currentEventSearch = e.target.value.trim();
        renderEvents(cachedEvents);
      }, 300);
    });
  }

  R.fetchEvents = fetchEvents;
  R.fetchAudit = fetchAudit;
  R.startEventsPolling = startEventsPolling;
  R.stopEventsPolling = stopEventsPolling;
  R.bindEventFilters = bindEventFilters;
  R.bindEventSearch = bindEventSearch;
})();
