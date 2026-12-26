/* Экран входа: вход, регистрация, «Забыли пароль?», ссылки из писем. */
(function () {
  var api = window.__api;
  var $ = (id) => document.getElementById(id);
  var options = { google: false, mail: false, signup: false };
  var zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  // Токен из письма стоит после «#»: на сервер вместе с адресом он не уходит.
  var token = location.hash.slice(1);
  var mode = 'login';

  // Поля экрана и надпись на кнопке.
  var MODES = {
    login: { fields: ['email', 'password'], button: 'Войти', label: 'Пароль' },
    register: { fields: ['name', 'email', 'password'], button: 'Зарегистрироваться', label: 'Пароль, от 8 символов' },
    forgot: { fields: ['email'], button: 'Прислать ссылку' },
    reset: { fields: ['password'], button: 'Сохранить новый пароль', label: 'Новый пароль, от 8 символов' },
  };

  function say(text, bad) {
    $('msg').textContent = text || '';
    $('msg').classList.toggle('err', !!bad);
  }
  function show(next) {
    mode = next;
    var m = MODES[mode];
    ['name', 'email', 'password'].forEach(function (f) {
      $('f-' + f).hidden = m.fields.indexOf(f) === -1;
      $(f).required = f !== 'name' && m.fields.indexOf(f) !== -1;
    });
    var fresh = mode === 'register' || mode === 'reset';
    $('password').autocomplete = fresh ? 'new-password' : 'current-password';
    $('password').minLength = fresh ? 8 : 0;
    $('password-label').textContent = m.label || '';
    $('submit').textContent = m.button;
    $('form').hidden = false;
    $('google-box').hidden = !options.google || mode === 'forgot' || mode === 'reset';
    $('to-login').hidden = mode === 'login';
    $('to-register').hidden = mode !== 'login' || !options.signup;
    $('to-forgot').hidden = mode !== 'login' || !options.mail;
    say('');
  }
  ['login', 'register', 'forgot'].forEach(function (m) {
    $('to-' + m).addEventListener('click', function () {
      if (location.pathname !== '/') history.replaceState(null, '', '/');
      show(m);
    });
  });
  function enter() {
    location.replace('/');
  }

  $('form').addEventListener('submit', function (e) {
    e.preventDefault();
    var email = $('email').value;
    var password = $('password').value;
    var job = {
      login: () => api('POST', 'auth/login', { email: email, password: password }).then(enter),
      register: () =>
        api('POST', 'auth/register', { email: email, password: password, name: $('name').value, timezone: zone }).then(
          function (res) {
            if (!res.verify) return enter();
            show('login');
            $('password').value = '';
            say('Мы отправили письмо на ' + email.trim() + '. Нажмите в нём «Подтвердить», потом войдите.');
          }
        ),
      forgot: () =>
        api('POST', 'auth/forgot', { email: email }).then(() =>
          say('Если такой email есть, письмо со ссылкой уже отправлено. Ссылка действует 1 час.')
        ),
      reset: () => api('POST', 'auth/reset', { token: token, password: password }).then(enter),
    }[mode];
    $('submit').disabled = true;
    say('');
    job()
      .catch((err) => say(err.message, true))
      .then(() => ($('submit').disabled = false));
  });

  $('google').href = '/api/auth/google?tz=' + encodeURIComponent(zone || '');

  api('GET', 'auth/options')
    .then((o) => (options = o))
    .catch(() => {})
    .then(function () {
      if (location.pathname === '/reset') {
        show('reset');
        if (!token) say('Ссылка неполная. Откройте её из письма целиком.', true);
        return;
      }
      show('login');
      if (location.pathname === '/verify') {
        history.replaceState(null, '', '/');
        api('POST', 'auth/verify', { token: token })
          .then(() => say('Email подтверждён. Теперь войдите.'))
          .catch((e) => say(e.message, true));
        return;
      }
      var problem = new URLSearchParams(location.search).get('problem');
      if (problem) {
        history.replaceState(null, '', '/');
        say(
          problem === 'closed'
            ? 'Регистрация закрыта: этого аккаунта Google здесь нет.'
            : 'Не получилось войти через Google. Попробуйте ещё раз.',
          true
        );
      } else if (options.first) {
        show('register'); // сайт только что запущен, аккаунтов ещё нет
      }
    });
})();
