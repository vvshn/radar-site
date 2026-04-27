/*
 * login.js — клиентский код страниц /login и /change_password.
 * Вынесен из inline <script> в templates/login.html, чтобы CSP мог
 * держать script-src 'self' без 'unsafe-inline'.
 *
 * Бутстрап темы (до первого пейнта, ради избежания FOUC) делает
 * отдельный /static/theme-init.js в <head> — поэтому здесь только
 * обработчик кнопки, реакция на prefers-color-scheme и pwd-toggle.
 */
(function () {
  'use strict';

  function setTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      localStorage.setItem('radar_theme', theme);
    } catch (e) {}
    var meta = document.getElementById('themeColorMeta');
    if (meta) meta.content = theme === 'light' ? '#f5f5f7' : '#09090b';
  }

  var toggleBtn = document.getElementById('themeToggle');
  if (toggleBtn) {
    toggleBtn.addEventListener('click', function () {
      var current = document.documentElement.getAttribute('data-theme');
      setTheme(current === 'light' ? 'dark' : 'light');
      if (navigator.vibrate) navigator.vibrate(10);
    });
  }

  window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', function (e) {
    try {
      if (!localStorage.getItem('radar_theme')) setTheme(e.matches ? 'light' : 'dark');
    } catch (err) {}
  });

  // Password visibility toggle: переключаем класс .is-shown на кнопке,
  // CSS сам скрывает/показывает нужную svg-иконку. Без манипуляций
  // .style.display — чтобы не зависеть от style-src-attr.
  document.querySelectorAll('.pwd-toggle').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var targetId = btn.dataset.target;
      var input = document.getElementById(targetId);
      if (!input) return;

      var willShow = input.type === 'password';
      input.type = willShow ? 'text' : 'password';
      btn.classList.toggle('is-shown', willShow);
      btn.setAttribute('aria-label', willShow ? 'Скрыть пароль' : 'Показать пароль');
    });
  });
})();
