/* Только уведомления. Страницы и данные не запоминаем: всегда свежие с сервера. */
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

self.addEventListener('push', function (e) {
  var x = {};
  try {
    x = e.data.json();
  } catch (err) {}
  e.waitUntil(
    self.registration.showNotification(x.title || 'Мои задачи', {
      body: x.body || '',
      tag: x.tag || 'tasks',
      renotify: true,
      icon: '/static/icons/icon-192.png',
      badge: '/static/icons/badge.png',
      lang: 'ru',
    })
  );
});

self.addEventListener('notificationclick', function (e) {
  e.notification.close();
  e.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
      var open = list.find((c) => new URL(c.url).pathname === '/');
      if (!open) return self.clients.openWindow('/');
      open.postMessage('today');
      return open.focus();
    })
  );
});

// Браузер сменил адрес подписки — сообщаем серверу новый.
self.addEventListener('pushsubscriptionchange', function (e) {
  var options = e.oldSubscription && e.oldSubscription.options;
  if (!e.newSubscription && !options) return;
  e.waitUntil(
    Promise.resolve(e.newSubscription || self.registration.pushManager.subscribe(options)).then(function (sub) {
      var j = sub.toJSON();
      return fetch('/api/push/subscribe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-App': 'my-tasks' },
        body: JSON.stringify({ endpoint: j.endpoint, keys: j.keys }),
      });
    })
  );
});
