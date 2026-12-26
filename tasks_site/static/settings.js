/* Настройки: профиль, напоминания, данные, пароль, выход. */
window.__startSettings = function () {
  var api = window.__api;
  var me = window.__me;
  var dialog = document.getElementById('settings');
  var $ = (id) => document.getElementById(id);
  var iphone =
    /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;

  function say(box, text, bad) {
    var el = $(box).querySelector('.msg');
    el.textContent = text || '';
    el.classList.toggle('err', !!bad);
  }
  /** Выполнить и сказать, чем кончилось; кнопка на это время не нажимается. */
  function run(box, button, job, done) {
    if (button) button.disabled = true;
    say(box, '');
    return job()
      .then(
        () => done && say(box, done),
        (e) => {
          if (e.status === 401) return location.reload();
          say(box, e.message, true);
        }
      )
      .then(() => {
        if (button) button.disabled = false;
      });
  }
  function onSubmit(id, job, done) {
    $(id).addEventListener('submit', function (e) {
      e.preventDefault();
      run($(id).closest('.set').id, e.submitter, job, done);
    });
  }

  $('open-settings').addEventListener('click', function () {
    fill();
    dialog.showModal();
  });
  $('close-settings').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', function (e) {
    if (e.target === dialog) dialog.close(); // нажали мимо окна
  });

  // ---------- Профиль ----------
  var here = Intl.DateTimeFormat().resolvedOptions().timeZone;
  function clock(zone) {
    try {
      return new Date().toLocaleString('ru-RU', { timeZone: zone, hour: '2-digit', minute: '2-digit', day: 'numeric' });
    } catch (e) {
      return '';
    }
  }
  var zones = Intl.supportedValuesOf ? Intl.supportedValuesOf('timeZone') : [];
  Array.from(new Set(zones.concat(me.timezone, here || [])))
    .sort()
    .forEach((z) => $('set-tz').add(new Option(z.replace(/_/g, ' '), z)));

  function fill() {
    $('set-name').value = me.name;
    $('set-email').textContent = me.email + (me.verified || !me.can.mail ? '' : ' (не подтверждён)');
    $('set-tz').value = me.timezone;
    $('set-morning').value = me.morning;
    $('set-evening').value = me.evening;
    $('set-mail').checked = me.mail && me.can.mail;
    $('set-mail').disabled = !me.can.mail || !me.verified;
    $('mail-note').hidden = !$('set-mail').disabled;
    $('mail-note').textContent = me.can.mail
      ? 'Письма можно включить после подтверждения email.'
      : 'Письма пока не подключены на сервере.';
    var other = here && clock(here) !== clock(me.timezone);
    $('tz-note').hidden = !other;
    if (other) $('tz-note').textContent = 'На этом устройстве другой пояс: ' + here.replace(/_/g, ' ') + '.';
    $('password-user').value = me.email;
    $('password-title').textContent = me.hasPassword ? 'Сменить пароль' : 'Задать пароль';
    ['current', 'delete'].forEach(function (id) {
      var input = $(id === 'current' ? 'set-current' : 'delete-confirm');
      input.type = me.hasPassword ? 'password' : 'email';
      if (!me.hasPassword) $(id + '-label').textContent = 'Ваш email для подтверждения';
    });
    if (me.hasPassword) {
      $('current-label').textContent = 'Текущий пароль';
      $('delete-label').textContent = 'Пароль для подтверждения';
    }
    document.querySelectorAll('#settings .msg').forEach((x) => (x.textContent = ''));
    showPush();
  }

  onSubmit(
    'set-profile',
    function () {
      var next = { name: $('set-name').value.trim(), timezone: $('set-tz').value };
      return api('PUT', 'settings', next).then(function () {
        Object.assign(me, next);
        window.__TZ = me.timezone;
        window.__dayChanged();
        $('tz-note').hidden = !here || clock(here) === clock(me.timezone);
      });
    },
    'Сохранено'
  );
  onSubmit(
    'set-remind',
    function () {
      var next = { morning: $('set-morning').value, evening: $('set-evening').value };
      return api('PUT', 'settings', next).then(() => Object.assign(me, next));
    },
    'Время сохранено'
  );
  $('set-mail').addEventListener('change', function () {
    var on = this.checked;
    run(
      'set-remind',
      null,
      () =>
        api('PUT', 'settings', { mail: on }).then(
          () => (me.mail = on),
          (e) => {
            $('set-mail').checked = !on;
            throw e;
          }
        ),
      on ? 'Письма включены' : 'Письма выключены'
    );
  });

  // ---------- Уведомления на этом устройстве ----------
  var canPush = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  function subscription() {
    if (!canPush) return Promise.resolve(null);
    return navigator.serviceWorker.getRegistration('/').then((reg) => (reg ? reg.pushManager.getSubscription() : null));
  }
  function showPush() {
    var note = '';
    if (iphone && !standalone)
      note =
        'На iPhone уведомления работают только с иконки на экране «Домой»: нажмите «Поделиться», ' +
        'затем «На экран „Домой“», откройте сайт с иконки и включите их здесь. Нужна iOS 16.4 или новее.';
    else if (!canPush) note = 'Этот браузер не поддерживает уведомления.';
    else if (Notification.permission === 'denied')
      note =
        'Уведомления для сайта запрещены. Разрешите их в настройках ' +
        (iphone ? 'iPhone: Настройки → Уведомления → Мои задачи.' : 'браузера: значок слева от адреса сайта.');
    $('push-note').hidden = !note;
    $('push-note').textContent = note;
    $('set-push').disabled = !!note;
    return subscription().then(function (sub) {
      var on = !!sub && !note && Notification.permission === 'granted';
      $('set-push').checked = on;
      $('push-test').hidden = !on;
    });
  }
  function keyBytes(text) {
    var raw = atob(text.replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }
  function send(sub) {
    var j = sub.toJSON();
    return api('POST', 'push/subscribe', { endpoint: j.endpoint, keys: j.keys });
  }
  function turnOn() {
    // Разрешение спрашиваем только здесь, по нажатию.
    return Notification.requestPermission().then(function (answer) {
      if (answer !== 'granted') throw new Error('Без разрешения уведомления не придут.');
      return navigator.serviceWorker
        .register('/sw.js')
        .then(() => navigator.serviceWorker.ready)
        .then(function (reg) {
          var options = { userVisibleOnly: true, applicationServerKey: keyBytes(me.vapid) };
          return reg.pushManager.subscribe(options).catch(function (e) {
            if (e.name !== 'InvalidStateError') throw new Error('Браузер не включил уведомления: ' + e.message);
            // Осталась подписка со старым ключом сервера.
            return reg.pushManager
              .getSubscription()
              .then((old) => old && old.unsubscribe())
              .then(() => reg.pushManager.subscribe(options));
          });
        })
        .then(send);
    });
  }
  function turnOff() {
    return subscription().then(function (sub) {
      if (!sub) return;
      return api('POST', 'push/unsubscribe', { endpoint: sub.endpoint }).then(() => sub.unsubscribe());
    });
  }
  $('set-push').addEventListener('change', function () {
    var on = this.checked;
    this.disabled = true;
    run('set-remind', null, on ? turnOn : turnOff, on ? 'Уведомления включены' : 'Уведомления выключены').then(showPush);
  });
  $('push-test').addEventListener('click', function () {
    run('set-remind', this, () => api('POST', 'push/test'), 'Отправлено. Должно прийти через несколько секунд.');
  });
  if (canPush) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
    // Подписка есть, а сервер мог её забыть (вышли и вошли снова) — напоминаем ему.
    subscription()
      .then((sub) => sub && Notification.permission === 'granted' && send(sub))
      .catch(() => {});
  }

  // ---------- Данные ----------
  /** Сначала дослать правки, иначе в файл или на сервер попадёт не всё. */
  function saved() {
    if (!window.__unsent()) return Promise.resolve();
    return new Promise((done) => setTimeout(done, 1500)).then(function () {
      if (window.__unsent()) throw new Error('Последние изменения ещё не отправлены. Проверьте интернет и повторите.');
    });
  }
  $('export').addEventListener('click', function (e) {
    e.preventDefault();
    run('set-data', null, () =>
      saved()
        .then(() => api('GET', 'export'))
        .then(function (doc) {
          var name = 'my-tasks-' + doc.exported.slice(0, 10) + '.json';
          var file = new File([JSON.stringify(doc, null, 1)], name, { type: 'application/json' });
          // У приложения с экрана «Домой» нет загрузок — отдаём через «Поделиться».
          if (iphone && navigator.canShare && navigator.canShare({ files: [file] }))
            return navigator.share({ files: [file] }).catch(function (err) {
              if (err.name !== 'AbortError') throw new Error('Не получилось отдать файл. Попробуйте ещё раз.');
            });
          var a = document.createElement('a');
          a.href = URL.createObjectURL(file);
          a.download = name;
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        })
    );
  });

  var file = null;
  $('import-file').addEventListener('change', function () {
    var picked = this.files[0];
    file = null;
    $('import-choice').hidden = true;
    say('set-data', '');
    if (!picked) return;
    if (picked.size > 4 * 1024 * 1024) return say('set-data', 'Файл слишком большой.', true);
    picked.text().then(function (text) {
      try {
        file = JSON.parse(text);
        var doc = file.data || file;
        $('import-info').textContent =
          'В файле задач: ' + doc.tasks.length + ', привычек: ' + (doc.habits || []).length + '. Что сделать?';
        $('import-choice').hidden = false;
      } catch (e) {
        file = null;
        say('set-data', 'Это не файл «Моих задач».', true);
      }
    });
  });
  function load(mode) {
    return saved()
      .then(() => api('POST', 'import', { file: file, mode: mode }))
      .then(function (res) {
        file = null;
        $('import-file').value = '';
        $('import-choice').hidden = true;
        return window.__reach(res.version);
      });
  }
  $('import-merge').addEventListener('click', function () {
    run('set-data', this, () => load('merge'), 'Готово, данные добавлены');
  });
  $('import-replace').addEventListener('click', function () {
    if (!confirm('Все нынешние задачи, привычки и питание заменятся данными из файла. Продолжить?')) return;
    run('set-data', this, () => load('replace'), 'Готово, данные заменены');
  });

  // ---------- Пароль, выход, удаление ----------
  onSubmit(
    'set-password',
    () =>
      api('POST', 'auth/password', { current: $('set-current').value, password: $('set-new').value }).then(function () {
        me.hasPassword = true;
        $('set-password').reset();
        fill();
      }),
    'Пароль сохранён. На других устройствах нужно войти заново.'
  );
  function leave() {
    window.__forget();
    location.replace('/');
  }
  $('logout').addEventListener('click', function () {
    if (window.__unsent() && !confirm('Последние изменения ещё не отправлены и пропадут. Всё равно выйти?')) return;
    run('set-exit', this, () =>
      subscription()
        .catch(() => null)
        .then((sub) =>
          api('POST', 'auth/logout', sub ? { endpoint: sub.endpoint } : {}).then(() => sub && sub.unsubscribe())
        )
        .then(leave)
    );
  });
  $('delete-open').addEventListener('click', function () {
    $('delete-form').hidden = !$('delete-form').hidden;
    if (!$('delete-form').hidden) $('delete-confirm').focus();
  });
  onSubmit('delete-form', () => api('DELETE', 'me', { current: $('delete-confirm').value }).then(leave));
};
window.__start();
