/*
 * nav.js — навигация: sidebar, header, chart tabs, tooltips, desktop mode.
 * Зависит от: utils.js (R.$).
 * Зависит от: charts.js (R.charts).
 * Используется из: app.js, events.js.
 */
(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;

  var DESKTOP_QUERY = '(min-width: 960px)';
  var desktopMql = window.matchMedia(DESKTOP_QUERY);
  R.desktopMql = desktopMql;

  function activatePage(pageId) {
    document.querySelectorAll('.nav-item').forEach(function (n) {
      var isActive = n.dataset.page === pageId;
      n.classList.toggle('active', isActive);
      n.setAttribute('aria-current', isActive ? 'page' : 'false');
    });
    document.querySelectorAll('.header-nav-item').forEach(function (btn) {
      btn.classList.toggle('active', btn.dataset.scroll === pageId);
    });
    document.querySelectorAll('.page').forEach(function (p) {
      p.classList.toggle('active', p.id === pageId);
    });
    if (pageId === 'pageEvents') R.fetchEvents();
  }

  R.activatePage = activatePage;

  function bindNav() {
    document.querySelectorAll('.nav-item').forEach(function (item) {
      item.addEventListener('click', function () {
        if (desktopMql.matches) return;
        activatePage(item.dataset.page);
      });
      item.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          item.click();
        }
      });
    });
  }

  function bindHeaderNav() {
    document.querySelectorAll('.header-nav-item').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var targetId = btn.dataset.scroll;
        var target = document.getElementById(targetId);
        if (target) {
          document
            .querySelectorAll('.header-nav-item')
            .forEach(function (b) { b.classList.remove('active'); });
          btn.classList.add('active');

          if (desktopMql.matches) {
            target.scrollIntoView({ behavior: 'smooth', block: 'start' });
          } else {
            activatePage(targetId);
          }
        }
      });
      btn.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          btn.click();
        }
      });
    });
  }

  function applyDesktopMode(isDesktop) {
    if (isDesktop) {
      document.querySelectorAll('.page').forEach(function (p) { p.classList.add('active'); });
      document.querySelectorAll('.chart-box').forEach(function (b) {
        b.classList.remove('hidden');
      });
    } else {
      document.querySelectorAll('.page').forEach(function (p) { p.classList.remove('active'); });
      var current = document.querySelector('.nav-item.active');
      activatePage(current ? current.dataset.page : 'pageDash');
    }
    Object.values(R.charts).forEach(function (ch) { if (ch) ch.resize(); });
  }

  R.applyDesktopMode = applyDesktopMode;

  function bindChartTabs() {
    var tabs = document.querySelectorAll('.chart-tab');
    tabs.forEach(function (tab, idx) {
      tab.addEventListener('click', function () {
        if (desktopMql.matches) return;
        tabs.forEach(function (t) {
          t.classList.remove('active');
          t.setAttribute('aria-selected', 'false');
          t.setAttribute('tabindex', '-1');
        });
        tab.classList.add('active');
        tab.setAttribute('aria-selected', 'true');
        tab.setAttribute('tabindex', '0');
        document.querySelectorAll('.chart-box').forEach(function (b) {
          b.classList.add('hidden');
        });
        var target = $('box_' + tab.dataset.chart);
        if (target) target.classList.remove('hidden');
        var chart = R.charts[tab.dataset.chart];
        if (chart) chart.resize();
      });
      tab.addEventListener('keydown', function (e) {
        if (desktopMql.matches) return;
        var nextIdx = null;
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

  function bindTooltips() {
    document.querySelectorAll('.tooltip-icon').forEach(function (icon) {
      icon.addEventListener('click', function (e) {
        e.stopPropagation();
        var wrap = icon.closest('.tooltip-wrap');
        if (!wrap) return;
        var open = wrap.classList.toggle('tip-open');
        icon.setAttribute('aria-expanded', open ? 'true' : 'false');
        document.querySelectorAll('.tooltip-wrap.tip-open').forEach(function (w) {
          if (w !== wrap) {
            w.classList.remove('tip-open');
            var btn = w.querySelector('.tooltip-icon');
            if (btn) btn.setAttribute('aria-expanded', 'false');
          }
        });
      });
    });
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      document.querySelectorAll('.tooltip-wrap.tip-open').forEach(function (w) {
        w.classList.remove('tip-open');
        var btn = w.querySelector('.tooltip-icon');
        if (btn) btn.setAttribute('aria-expanded', 'false');
      });
    });
    document.addEventListener('click', function (e) {
      if (e.target.closest('.tooltip-wrap')) return;
      document.querySelectorAll('.tooltip-wrap.tip-open').forEach(function (w) {
        w.classList.remove('tip-open');
        var btn = w.querySelector('.tooltip-icon');
        if (btn) btn.setAttribute('aria-expanded', 'false');
      });
    });
  }

  R.bindNav = bindNav;
  R.bindHeaderNav = bindHeaderNav;
  R.bindChartTabs = bindChartTabs;
  R.bindTooltips = bindTooltips;
})();
