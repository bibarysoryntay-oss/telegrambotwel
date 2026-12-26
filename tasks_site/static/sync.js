/*
 * Синхронизация. Данные живут на сервере; страница держит копию.
 * У документа есть номер версии: изменил кто-то другой — сервер отвечает 409,
 * и мы объединяем три варианта: что было, что у нас, что на сервере.
 */
(function () {
  var api = window.__api;
  var me = null;
  var version = 0;
  var base = null; // последний JSON, который точно есть на сервере
  var pending = null; // JSON, который ещё надо отправить
  var sending = null; // JSON, который отправляется прямо сейчас
  var started = false;
  var retry = null;

  // ---------- Трёхстороннее объединение ----------
  function same(a, b) {
    return JSON.stringify(a) === JSON.stringify(b);
  }
  function isObj(x) {
    return x !== null && typeof x === 'object' && !Array.isArray(x);
  }
  function byId(list) {
    return Array.isArray(list) && list.every((x) => isObj(x) && x.id !== undefined);
  }
  function merge3(b, l, r) {
    if (same(l, b)) return r;
    if (same(r, b) || same(l, r)) return l;
    if (isObj(l) && isObj(r)) {
      var out = {};
      var bb = isObj(b) ? b : {};
      Object.keys(Object.assign({}, bb, r, l)).forEach(function (k) {
        var v = merge3(bb[k], l[k], r[k]);
        if (v !== undefined) out[k] = v;
      });
      return out;
    }
    if (byId(l) && byId(r) && (b === undefined || byId(b))) {
      var index = function (list) {
        var m = {};
        (list || []).forEach(function (x) {
          m[x.id] = x;
        });
        return m;
      };
      var bi = index(b);
      var li = index(l);
      var ri = index(r);
      var ids = r.map((x) => x.id).concat(l.map((x) => x.id).filter((id) => !(id in ri)));
      var res = [];
      ids.forEach(function (id) {
        var v = merge3(bi[id], li[id], ri[id]);
        if (v !== undefined) res.push(v);
      });
      return res;
    }
    return l; // настоящее противоречие — побеждает последнее действие на этом устройстве
  }
  function mergeJson(baseRaw, localRaw, remoteRaw) {
    var remote = JSON.parse(remoteRaw);
    var merged = merge3(baseRaw ? JSON.parse(baseRaw) : undefined, JSON.parse(localRaw), remote);
    return same(merged, remote) ? remoteRaw : JSON.stringify(merged);
  }
  window.__mergeJson = mergeJson;
  function normal(raw) {
    return JSON.stringify(JSON.parse(raw));
  }

  // ---------- Неотправленное: переживает закрытие страницы ----------
  var tab = Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  function prefix() {
    return 'tasks.unsent.' + me.id + '.';
  }
  function unsentKeys() {
    try {
      return Object.keys(localStorage).filter((k) => k.indexOf(prefix()) === 0);
    } catch (e) {
      return [];
    }
  }
  function remember() {
    var json = pending !== null ? pending : sending;
    try {
      if (json === null) localStorage.removeItem(prefix() + tab);
      else localStorage.setItem(prefix() + tab, JSON.stringify({ base: base, json: json }));
    } catch (e) {} // память браузера закрыта — просто не переживёт закрытия страницы
  }
  function forget() {
    unsentKeys().forEach(function (k) {
      try {
        localStorage.removeItem(k);
      } catch (e) {}
    });
  }
  /** Дослать то, что не успело уйти в прошлый раз. */
  function recover(remote) {
    var json = remote;
    unsentKeys().forEach(function (k) {
      try {
        var x = JSON.parse(localStorage.getItem(k));
        json = mergeJson(x.base, x.json, json);
      } catch (e) {}
    });
    return json;
  }

  function banner(text) {
    var el = document.getElementById('offline');
    el.hidden = !text;
    if (text) el.textContent = text;
  }
  var OFFLINE = 'Нет связи с сервером. Изменения не потеряются: отправлю, когда связь появится.';

  function again(ms) {
    clearTimeout(retry);
    retry = setTimeout(flush, ms);
  }

  function flush() {
    if (!started || sending !== null || pending === null) return;
    if (pending === base) {
      pending = null;
      remember();
      return;
    }
    clearTimeout(retry);
    sending = pending;
    pending = null;
    api('PUT', 'state', { data: sending, version: version }).then(
      function (res) {
        version = res.version;
        base = sending;
        sending = null;
        banner('');
        remember();
        if (pending !== null) flush();
      },
      function (e) {
        // Правка могла появиться, пока шла отправка: объединяем самую свежую.
        var latest = pending !== null ? pending : sending;
        sending = null;
        pending = latest;
        if (e.status === 409) {
          banner('');
          // Печатает или тащит задачу — перерисовать нельзя, подождём.
          if (window.__isBusy()) return whenFree(flush);
          var remote = normal(e.data.data);
          var merged = mergeJson(base, latest, remote);
          version = e.data.version;
          base = remote;
          pending = merged === remote ? null : merged;
          remember();
          window.__applyRemote(merged);
          flush();
        } else if (e.status === 401) {
          remember();
          location.reload(); // сервер покажет вход; после него правки дошлём
        } else if (e.status === 0 || e.status >= 500) {
          banner(OFFLINE);
          again(5000);
        } else {
          banner(e.message);
          again(30000);
        }
      }
    );
  }
  function whenFree(fn) {
    clearTimeout(retry);
    retry = setTimeout(function () {
      if (window.__isBusy()) whenFree(fn);
      else fn();
    }, 1000);
  }

  window.__sync = function (json) {
    if (!started) return;
    pending = json;
    remember();
    setTimeout(flush, 0);
  };
  window.__unsent = function () {
    return pending !== null || sending !== null;
  };
  window.__forget = forget;

  // ---------- Изменения с других устройств ----------
  function pull() {
    if (!started || window.__unsent() || window.__isBusy()) return Promise.resolve();
    return api('GET', 'state').then(
      function (cur) {
        banner('');
        if (cur.version === version || window.__unsent() || window.__isBusy()) return;
        // Ответ мог задержаться и быть старее того, что мы уже сохранили.
        if (cur.version < version) return;
        version = cur.version;
        base = normal(cur.data);
        window.__applyRemote(base);
      },
      function (e) {
        if (e.status === 401) location.reload();
        else if (e.status === 0) banner('Нет связи с сервером.');
      }
    );
  }
  window.__pull = pull;
  /** Дождаться, пока на странице будет версия не старше нужной (голос, загрузка файла). */
  window.__reach = function (wanted, tries) {
    if (version >= wanted || tries === 0) return Promise.resolve();
    return pull().then(function () {
      if (version >= wanted) return;
      return new Promise((done) => setTimeout(done, 500)).then(() =>
        window.__reach(wanted, (tries || 20) - 1)
      );
    });
  };
  setInterval(function () {
    if (!document.hidden) pull();
  }, 15000);
  function back() {
    if (document.hidden) return;
    flush();
    pull();
  }
  document.addEventListener('visibilitychange', back);
  window.addEventListener('online', back);

  // ---------- Запуск ----------
  function start() {
    Promise.all([api('GET', 'me'), api('GET', 'state')]).then(
      function (got) {
        me = window.__me = got[0];
        window.__TZ = me.timezone;
        version = got[1].version;
        base = normal(got[1].data);
        var json = recover(base);
        forget();
        window.__SERVER_DATA__ = json;
        started = true;
        window.startApp();
        document.body.classList.remove('loading');
        window.__startSettings();
      },
      function (e) {
        if (e.status === 401) return location.reload();
        document.body.classList.remove('loading');
        banner(e.message + ' Пробую ещё раз…');
        setTimeout(start, 5000);
      }
    );
  }
  window.__start = start;
})();

/*
 * Голосом: кнопка микрофона рядом с полем «Новая задача». Нажали — запись,
 * ещё раз — отправка. Сервер распознаёт речь и добавляет задачи с датами.
 */
(function () {
  var btn = document.getElementById('mic');
  var input = document.getElementById('new-text');
  var recorder = null;
  var asking = false;
  var timer = null;
  var startedAt = 0;
  var placeholder = input.placeholder;
  var typed = '';

  function pickType() {
    var types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
    return types.find((t) => MediaRecorder.isTypeSupported(t)) || '';
  }
  function reset() {
    clearInterval(timer);
    btn.classList.remove('rec', 'busy');
    btn.setAttribute('aria-label', 'Надиктовать задачу');
    input.placeholder = placeholder;
    input.readOnly = false;
    if (!input.value) input.value = typed;
    typed = '';
  }

  function start() {
    if (!window.__me.can.voice) {
      window.__toast('Голос пока не подключён: на сервере нет ключа распознавания речи.');
      return;
    }
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      window.__toast('Этот браузер не умеет записывать звук. Откройте сайт в Safari или Chrome.');
      return;
    }
    asking = true;
    navigator.mediaDevices
      .getUserMedia({ audio: true })
      .then(function (stream) {
        var type = pickType();
        var chunks = [];
        recorder = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream);
        recorder.ondataavailable = function (e) {
          if (e.data && e.data.size) chunks.push(e.data);
        };
        recorder.onstop = function () {
          stream.getTracks().forEach((t) => t.stop());
          var blob = new Blob(chunks, { type: recorder.mimeType || type || 'audio/webm' });
          recorder = null;
          send(blob);
        };
        recorder.start();
        startedAt = Date.now();
        typed = input.value;
        input.value = '';
        input.readOnly = true;
        input.placeholder = 'Говорите… 0:00';
        btn.classList.add('rec');
        btn.setAttribute('aria-label', 'Закончить запись');
        timer = setInterval(function () {
          var s = Math.round((Date.now() - startedAt) / 1000);
          input.placeholder = 'Говорите… ' + Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
          if (s >= 120) stop();
        }, 500);
      })
      .catch(function (e) {
        window.__toast(
          e && e.name === 'NotFoundError'
            ? 'Микрофон не найден.'
            : 'Нет доступа к микрофону. Нажмите на значок слева от адреса сайта и разрешите микрофон. ' +
                'На iPhone: Настройки → Safari → Микрофон.'
        );
      })
      .then(function () {
        asking = false;
      });
  }
  function stop() {
    clearInterval(timer);
    if (recorder && recorder.state !== 'inactive') recorder.stop();
  }

  function send(blob) {
    if (Date.now() - startedAt < 600 || !blob.size) {
      reset();
      window.__toast('Слишком коротко. Нажмите микрофон и говорите.');
      return;
    }
    btn.classList.remove('rec');
    btn.classList.add('busy');
    input.placeholder = 'Распознаю…';
    window
      .__api('POST', 'voice', blob)
      .then(function (res) {
        return window.__reach(res.version).then(function () {
          if (!res.added) window.__toast('«' + res.text + '» — задач не нашёл.');
          else
            window.__toast(
              '«' + res.text + '» — добавлено: ' + res.added,
              function () {
                window.__removeTasks(res.ids);
              },
              'Отменить'
            );
        });
      })
      .catch(function (e) {
        window.__toast(e.message);
      })
      .then(reset);
  }

  btn.addEventListener('click', function () {
    if (asking || btn.classList.contains('busy')) return;
    if (recorder) stop();
    else start();
  });
})();
