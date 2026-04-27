document.getElementById('offlineReloadBtn').addEventListener('click', () => location.reload());

// SW отдаёт offline.html в ответ на любой навигационный запрос при сетевой
// ошибке, но URL запроса (например, /report) сохраняется в адресной строке
// и в location. Берём его, чтобы показать пользователю, что именно он
// пытался открыть. Прямой заход на /static/offline.html (или из кэша) —
// сообщение не показываем.
(() => {
  const path = location.pathname;
  if (path === '/static/offline.html' || path === '/offline.html') return;
  const el = document.getElementById('offlineFromUrl');
  if (!el) return;
  // textContent — путь приходит из адресной строки, теоретически контролируемой
  // пользователем; innerHTML здесь дал бы XSS на самой offline-странице.
  const code = document.createElement('code');
  code.textContent = path;
  el.append('Запрашивалась страница ', code);
  el.hidden = false;
})();
