/* Запрос к серверу. Ошибка — всегда Error с понятным текстом; status 0 — нет связи. */
window.__api = function (method, path, body, type) {
  var raw = body instanceof Blob;
  var headers = { 'X-App': 'my-tasks' }; // без него сервер решит, что запрос с чужого сайта
  if (body !== undefined) headers['Content-Type'] = raw ? type || body.type : 'application/json';
  return fetch('/api/' + path, {
    method: method,
    headers: headers,
    body: body === undefined ? undefined : raw ? body : JSON.stringify(body),
    cache: 'no-store',
  }).then(
    function (r) {
      return r
        .json()
        .catch(function () {
          return {};
        })
        .then(function (data) {
          if (r.ok) return data;
          var e = new Error(data.error || 'Сервер не отвечает. Попробуйте ещё раз.');
          e.status = r.status;
          e.data = data;
          throw e;
        });
    },
    function () {
      var e = new Error('Нет связи с сервером. Проверьте интернет.');
      e.status = 0;
      throw e;
    }
  );
};
