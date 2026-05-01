(function () {
  'use strict';

  var R = window.RADAR;
  var $ = R.$;

  var SKELETON_TIMEOUT_MS = 10000;
  var firstDataReceived = false;
  var skeletonTimeoutId = null;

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
    var hv = $('healthVal');
    if (hv) hv.classList.remove('hidden');
    var fresh = $('freshness');
    if (fresh) fresh.classList.remove('hidden');
  }

  function markSkeletonsStale() {
    if (firstDataReceived) return;
    document.querySelectorAll('.skeleton').forEach(function (el) {
      el.classList.add('skeleton-stale');
    });
    if (typeof R.toast === 'function') R.toast('Нет данных — проверьте подключение', 'warning', 5000);
  }

  skeletonTimeoutId = setTimeout(markSkeletonsStale, SKELETON_TIMEOUT_MS);

  R.hideSkeletons = hideSkeletons;
  R.markSkeletonsStale = markSkeletonsStale;
})();
