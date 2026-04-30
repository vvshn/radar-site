/*
 * sw.js — Service Worker системы РАДАР
 *
 * Стратегии кэширования:
 *   Статика:  Stale-While-Revalidate → отдаём кэш сразу, в фоне обновляем
 *   API:      Network Only            → всегда свежие данные
 *   Страницы: Network First           → офлайн-фолбэк
 *
 * Push-уведомления: показывает нативные уведомления при алертах
 */

// Бампается при изменении *стратегии* кеша или формата precache-shell.
// При обычном деплое app.js/app.css бампать НЕ нужно — SWR подхватит
// свежие версии в фоне на следующей загрузке.
const CACHE_NAME = 'radar-v16';

// PRECACHE — только то, что критично для офлайн-старта и редко меняется.
// app.js/app.css/dashboard.css/icons.svg/manifest.json намеренно НЕ здесь:
// они кэшируются на первом запросе и обновляются через SWR при деплое.
// Страницы с формами (/, /login) НЕ кэшируются — они содержат CSRF-токены,
// которые протухнут в кэше. Для них используется Network First ниже.
const PRECACHE = [
  '/static/offline.html',
  '/static/offline.css',
  '/static/offline.js',
  '/static/fonts/fonts.css',
  '/static/vendor/chart.umd.min.js',
];

// ── Install ─────────────────────────────────────────────────────
// skipWaiting() здесь намеренно НЕ вызывается. Новый SW остаётся в
// состоянии 'installed/waiting', пока пользователь не нажмёт «Обновить»
// в toast'е (см. app.js:bindPWA), который шлёт SKIP_WAITING ниже. Это
// позволяет не терять состояние длинной сессии при автодеплое.
self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE)));
});

// Триггерится из app.js, когда пользователь принял обновление.
self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }
});

// ── Activate ────────────────────────────────────────────────────
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))),
      )
      .then(() => self.clients.claim()),
  );
});

// ── Fetch ───────────────────────────────────────────────────────
self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);

  // SSE и API — только сеть
  if (
    url.pathname === '/stream' ||
    url.pathname.startsWith('/api/') ||
    url.pathname === '/report'
  ) {
    return;
  }

  // Навигация — Network First с офлайн-фолбэком
  if (event.request.mode === 'navigate') {
    event.respondWith(fetch(event.request).catch(() => caches.match('/static/offline.html')));
    return;
  }

  // Статика — Stale-While-Revalidate.
  // Если есть кэш — отдаём мгновенно и обновляем в фоне. Это значит, что после
  // деплоя свежий app.js/app.css доедет на СЛЕДУЮЩЕЙ загрузке, без бампа
  // CACHE_NAME. Если кэша нет — ждём сеть; при провале — offline-shell.
  event.respondWith(
    caches.open(CACHE_NAME).then((cache) =>
      cache.match(event.request).then((cached) => {
        const networkPromise = fetch(event.request).then((response) => {
          if (response.ok && event.request.method === 'GET') {
            cache.put(event.request, response.clone());
          }
          return response;
        });
        if (cached) {
          // Фоновый refresh: гасим возможную ошибку сети, у нас уже есть кэш.
          networkPromise.catch(() => {});
          return cached;
        }
        return networkPromise.catch(() => {
          if (event.request.destination === 'document') {
            return caches.match('/static/offline.html');
          }
          return new Response('Offline', { status: 503, statusText: 'Service Unavailable' });
        });
      }),
    ),
  );
});

// ── Push ────────────────────────────────────────────────────────
self.addEventListener('push', (event) => {
  let data = { title: 'РАДАР', body: 'Новое уведомление', tag: 'radar', url: '/' };

  if (event.data) {
    try {
      data = { ...data, ...event.data.json() };
    } catch (e) {
      data.body = event.data.text();
    }
  }

  const options = {
    body: data.body,
    tag: data.tag,
    icon: '/pwa/icon/192',
    badge: '/pwa/icon/96',
    vibrate: [300, 100, 300, 100, 300],
    data: { url: data.url || '/' },
    actions: [
      { action: 'open', title: '📊 Открыть' },
      { action: 'dismiss', title: 'Закрыть' },
    ],
    requireInteraction: data.tag === 'failure',
  };

  event.waitUntil(self.registration.showNotification(data.title, options));
});

// ── Notification Click ──────────────────────────────────────────
self.addEventListener('notificationclick', (event) => {
  event.notification.close();

  if (event.action === 'dismiss') return;

  const url = event.notification.data?.url || '/';
  try {
    const parsed = new URL(url, self.location.origin);
    var safeUrl = parsed.origin === self.location.origin
      ? parsed.pathname + parsed.search
      : '/';
  } catch (_) {
    var safeUrl = '/';
  }

  event.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true }).then((windowClients) => {
      // Если окно уже открыто — фокус на него
      for (const client of windowClients) {
        if (client.url.includes(self.location.origin) && 'focus' in client) {
          return client.focus();
        }
      }
      // Иначе — открыть новое
      return clients.openWindow(safeUrl);
    }),
  );
});
