function startApp() {
/*
 * Две сущности.
 *
 * ЗАДАЧИ (state.tasks). У задачи есть день, на который она назначена
 * (date), и день, когда её сделали (doneDay). Несделанная задача
 * переходит на следующий день, пока её не отметят.
 *
 * ПРИВЫЧКИ (state.habits + отметки в state.log[день][id]).
 *   kind 'daily'  — каждый день (Duolingo). Учитываются в кольце
 *                   дня. Пропуск не копится: завтра — новый день.
 *   kind 'weekly' — N раз в неделю (Спорт: тренировка или ходьба).
 *                   В кольце дня не учитываются, у них своя цель недели.
 *                   Отметка — список вариантов: ['train'], ['walk'] или
 *                   оба. Для цели недели день считается один раз.
 *
 * Кольцо дня = сделано / (задачи дня + ежедневные привычки). Прошедшие
 * дни фиксируются (state.history), чтобы перенос задач не переписывал
 * историю.
 */
var COLORS = ['#e5264f', '#2f8f5b', '#2f7bd8', '#f08c00', '#8e44ad', '#0f9d9a', '#c2185b', '#6d4c41'];
var WD = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];

var state = load();
var tab = 'day';
var selectedDay = null;
var habMonth = null;
var habDay = null;
var undoSnapshot = null;
var undoAction = null;
var toastTimer = null;

// ---------- Даты ----------
function iso(d) {
  return (
    d.getFullYear() +
    '-' +
    String(d.getMonth() + 1).padStart(2, '0') +
    '-' +
    String(d.getDate()).padStart(2, '0')
  );
}
function parse(s) {
  return new Date(s + 'T00:00:00');
}
function addDays(s, n) {
  var d = parse(s);
  d.setDate(d.getDate() + n);
  return iso(d);
}
// День — по часовому поясу из настроек, как и у напоминаний на сервере.
var dayFormat = null;
var dayZone = null;
function today() {
  var zone = window.__TZ;
  if (!zone) return iso(new Date());
  try {
    if (dayZone !== zone) {
      dayFormat = new Intl.DateTimeFormat('en-CA', {
        timeZone: zone,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      });
      dayZone = zone;
    }
    return dayFormat.format(new Date());
  } catch (e) {
    return iso(new Date()); // браузер не знает такой пояс
  }
}
function weekStart(s) {
  var d = parse(s);
  return addDays(s, -((d.getDay() + 6) % 7));
}
function monthStart(s) {
  return s.slice(0, 8) + '01';
}
function monthEnd(s) {
  var d = parse(monthStart(s));
  return iso(new Date(d.getFullYear(), d.getMonth() + 1, 0));
}
function addMonths(s, n) {
  var d = parse(monthStart(s));
  return iso(new Date(d.getFullYear(), d.getMonth() + n, 1));
}
function cap(s) {
  return s.charAt(0).toUpperCase() + s.slice(1);
}
function human(s) {
  return parse(s).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}
function monthName(s) {
  return cap(parse(s).toLocaleDateString('ru-RU', { month: 'long' }));
}
function relative(s) {
  var t = today();
  if (s === t) return 'Сегодня';
  if (s === addDays(t, -1)) return 'Вчера';
  if (s === addDays(t, 1)) return 'Завтра';
  return cap(
    parse(s).toLocaleDateString('ru-RU', {
      weekday: 'short',
      day: 'numeric',
      month: 'long',
    }),
  );
}

// ---------- Ежемесячные задачи ----------
// Задача с repeat: 'monthly' после выполнения появляется снова в то же
// число следующего месяца (31-е в коротком месяце — последний день).
function nextMonthly(d, day) {
  var p = parse(d);
  var y = p.getFullYear();
  var m = p.getMonth() + 1;
  var last = new Date(y, m + 1, 0).getDate();
  return iso(new Date(y, m, Math.min(day, last)));
}
function setTaskDone(t, done) {
  t.done = done;
  t.doneDay = done ? today() : null;
  if (t.repeat !== 'monthly') return;
  var day = t.repeatDay || parse(t.date).getDate();
  if (done && !t.nextId) {
    var next = {
      id: uid(),
      text: t.text,
      date: nextMonthly(t.date, day),
      done: false,
      doneDay: null,
      created: Date.now(),
      repeat: 'monthly',
      repeatDay: day,
    };
    state.tasks.push(next);
    t.nextId = next.id;
  } else if (!done && t.nextId) {
    // Отметку сняли — убираем созданное повторение, если его не трогали.
    var n = state.tasks.find((x) => x.id === t.nextId);
    if (n && !n.done) state.tasks = state.tasks.filter((x) => x !== n);
    delete t.nextId;
  }
}
function repeatLabel(t) {
  return t.repeat === 'monthly'
    ? '🔁 каждый месяц, ' + (t.repeatDay || parse(t.date).getDate()) + '-го'
    : '';
}

function uid() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
}
function load() {
  var s = {};
  try {
    var data = JSON.parse(window.__SERVER_DATA__ || 'null');
    if (data && Array.isArray(data.tasks)) s = data;
  } catch (e) {}
  s.tasks = s.tasks || [];
  s.habits = s.habits || [];
  s.log = s.log || {};
  s.history = s.history || {};
  s.food = s.food || {};
  s.frozenUntil = s.frozenUntil || null;
  // Цвета: у каждой привычки свой, стабильный.
  var used = s.habits.map((h) => h.color).filter(Boolean);
  s.habits.forEach(function (h) {
    if (h.color) return;
    var free = COLORS.find((c) => used.indexOf(c) === -1) || COLORS[0];
    h.color = free;
    used.push(free);
  });
  return s;
}
function save() {
  window.__sync(JSON.stringify(state));
}
/** Набирает текст или тащит задачу — экран перерисовывать нельзя. */
function isBusy() {
  if (document.querySelector('.drag-ghost')) return true;
  var el = document.activeElement;
  var typing =
    el &&
    (el.isContentEditable ||
      ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') &&
        el.type !== 'checkbox' &&
        !el.closest('#add, #todo-add, #habit-add, #settings')));
  if (!typing) return false;
  if (Date.now() - lastTouch < 60000) return true;
  el.blur(); // поле забыли открытым: правка сохранится, а чужие изменения придут
  return false;
}
var lastTouch = Date.now();
['keydown', 'input', 'pointerdown', 'focusin'].forEach(function (name) {
  document.addEventListener(
    name,
    function () {
      lastTouch = Date.now();
    },
    true
  );
});

// ---------- Привычки: отметки и подсчёт ----------
function freeColor() {
  var used = state.habits.map((h) => h.color);
  return (
    COLORS.find((c) => used.indexOf(c) === -1) || COLORS[state.habits.length % COLORS.length]
  );
}
function activeOn(h, d) {
  return d >= h.start && (!h.stopped || d < h.stopped);
}
function habitsOn(d) {
  return state.habits.filter((h) => activeOn(h, d));
}
function mark(h, d) {
  var v = state.log[d] && state.log[d][h.id];
  if (h.kind === 'weekly') return Array.isArray(v) ? v : [];
  return !!v;
}
function isDone(h, d) {
  var v = mark(h, d);
  return h.kind === 'weekly' ? v.length > 0 : v;
}
function setMark(h, d, value) {
  state.log[d] = state.log[d] || {};
  var empty = h.kind === 'weekly' ? !value.length : !value;
  if (empty) delete state.log[d][h.id];
  else state.log[d][h.id] = value;
  // Прошлый день уже зафиксирован — пересчитываем его кольцо.
  if (d < today()) {
    var s = statsPast(d);
    if (s.total) state.history[d] = s;
    else delete state.history[d];
  }
  save();
}
function toggleDaily(h, d) {
  setMark(h, d, !isDone(h, d));
}
function toggleOption(h, d, key) {
  var v = mark(h, d).slice();
  var i = v.indexOf(key);
  if (i === -1) v.push(key);
  else v.splice(i, 1);
  setMark(h, d, v);
}
function streak(h) {
  var t = today();
  var d = isDone(h, t) ? t : addDays(t, -1);
  var n = 0;
  while (activeOn(h, d) && isDone(h, d)) {
    n++;
    d = addDays(d, -1);
  }
  return n;
}
function weekInfo(h) {
  var t = today();
  var ws = weekStart(t);
  var done = 0;
  var missed = 0;
  for (var i = 0; i < 7; i++) {
    var d = addDays(ws, i);
    if (!activeOn(h, d)) continue;
    if (isDone(h, d)) done++;
    else if (d < t) missed++;
  }
  return { done: done, missed: missed };
}
function monthInfo(h, m) {
  var t = today();
  var end = monthEnd(m);
  var days = 0;
  var done = 0;
  var opts = {};
  for (var d = monthStart(m); d <= end && d <= t; d = addDays(d, 1)) {
    if (!activeOn(h, d)) continue;
    days++;
    if (isDone(h, d)) done++;
    if (h.kind === 'weekly') {
      mark(h, d).forEach(function (k) {
        opts[k] = (opts[k] || 0) + 1;
      });
    }
  }
  return { days: days, done: done, opts: opts };
}
function optionLine(h, opts) {
  return (h.options || []).map((o) => o.icon + ' ' + (opts[o.key] || 0)).join(', ');
}

// ---------- Подсчёт дня (задачи + ежедневные привычки) ----------
function tasksOfDay(d) {
  var t = today();
  return state.tasks.filter(function (x) {
    if (x.doneDay === d) return true;
    if (d > t) return !x.done && x.date === d;
    return x.date <= d && (!x.doneDay || x.doneDay > d);
  });
}
function dailyHabitsOn(d) {
  return habitsOn(d).filter((h) => h.kind === 'daily');
}
function liveStats(d) {
  var list = tasksOfDay(d);
  var done = list.filter((x) => x.doneDay === d).length;
  var total = list.length;
  if (d <= today()) {
    dailyHabitsOn(d).forEach(function (h) {
      total++;
      if (isDone(h, d)) done++;
    });
  }
  return { done: done, total: total };
}
function statsPast(d) {
  var list = state.tasks.filter(function (x) {
    return x.doneDay === d || (x.date <= d && (!x.doneDay || x.doneDay > d));
  });
  var done = list.filter((x) => x.doneDay === d).length;
  var total = list.length;
  dailyHabitsOn(d).forEach(function (h) {
    total++;
    if (isDone(h, d)) done++;
  });
  return { done: done, total: total };
}
function stats(d) {
  if (d < today()) return state.history[d] || { done: 0, total: 0 };
  return liveStats(d);
}
// Закрываем прошедшие дни: их цифры больше не меняются от переносов.
function freeze() {
  var y = addDays(today(), -1);
  var start = state.frozenUntil ? addDays(state.frozenUntil, 1) : null;
  if (!start) {
    start = y;
    state.tasks.forEach(function (x) {
      if (x.date < start) start = x.date;
      if (x.doneDay && x.doneDay < start) start = x.doneDay;
    });
    state.habits.forEach(function (h) {
      if (h.start < start) start = h.start;
    });
  }
  if (start > y) return;
  for (var d = start; d <= y; d = addDays(d, 1)) {
    var s = statsPast(d);
    if (s.total) state.history[d] = s;
  }
  state.frozenUntil = y;
  save();
}

// ---------- Кольца ----------
var svgNS = 'http://www.w3.org/2000/svg';
function circle(size, r, stroke, color, opacity) {
  var c = document.createElementNS(svgNS, 'circle');
  c.setAttribute('cx', size / 2);
  c.setAttribute('cy', size / 2);
  c.setAttribute('r', r);
  c.setAttribute('fill', 'none');
  c.setAttribute('stroke', color);
  c.setAttribute('stroke-width', stroke);
  if (opacity !== undefined) c.setAttribute('opacity', opacity);
  return c;
}
function newSvg(size) {
  var svg = document.createElementNS(svgNS, 'svg');
  svg.setAttribute('viewBox', '0 0 ' + size + ' ' + size);
  svg.setAttribute('width', size);
  svg.setAttribute('height', size);
  return svg;
}
function ring(done, total, size, stroke) {
  var r = (size - stroke) / 2;
  var c = 2 * Math.PI * r;
  var p = total ? done / total : 0;
  var svg = newSvg(size);
  svg.appendChild(circle(size, r, stroke, 'var(--ring-track)', total ? 1 : 0.45));
  if (p > 0) {
    var arc = circle(size, r, stroke, 'var(--ring)');
    arc.setAttribute('stroke-linecap', 'round');
    arc.setAttribute('stroke-dasharray', p * c + ' ' + c);
    arc.setAttribute('transform', 'rotate(-90 ' + size / 2 + ' ' + size / 2 + ')');
    svg.appendChild(arc);
  }
  return svg;
}
// Кольца привычек: внешнее — первая привычка, внутрь — следующие.
function habitRings(d, size) {
  var list = habitsOn(d);
  var svg = newSvg(size);
  if (!list.length) {
    svg.appendChild(circle(size, size / 2 - 3, 4, 'var(--line)', 0.6));
    return svg;
  }
  var stroke = Math.min(4.5, (size / 2 - 4) / list.length - 1);
  var r = size / 2 - stroke / 2 - 1;
  var future = d > today();
  list.forEach(function (h) {
    var on = isDone(h, d);
    svg.appendChild(circle(size, r, stroke, h.color, on ? 1 : future ? 0.1 : 0.2));
    r -= stroke + 1;
  });
  return svg;
}

// ---------- Строка привычки ----------
function weekDots(h) {
  var t = today();
  var ws = weekStart(t);
  var wrap = document.createElement('div');
  wrap.className = 'week';
  for (var i = 0; i < 7; i++) {
    var d = addDays(ws, i);
    var dot = document.createElement('span');
    dot.className = 'dot';
    dot.textContent = WD[i];
    if (!activeOn(h, d)) dot.className += ' pre';
    else if (isDone(h, d)) {
      dot.className += ' d';
      if (h.kind === 'weekly') {
        var m = mark(h, d);
        dot.textContent =
          m.length > 1
            ? '×' + m.length
            : (h.options.find((o) => o.key === m[0]) || {}).icon || '✓';
      }
    } else if (d < t) dot.className += ' miss';
    if (d === t) dot.className += ' today';
    wrap.appendChild(dot);
  }
  return wrap;
}
function habitRow(h, d, opts) {
  opts = opts || {};
  var full = !opts.compact;
  var el = document.createElement('div');
  el.style.setProperty('--hc', h.color);
  var editable = d <= today();

  if (h.kind === 'weekly') {
    el.className = 'sport';
    var top = document.createElement('div');
    top.className = 'sport-top';
    var left = document.createElement('div');
    left.innerHTML = '<div class="habit-name"></div><div class="habit-goal"></div>';
    left.firstChild.textContent = h.name;
    left.lastChild.textContent =
      h.options.map((o) => o.label.toLowerCase()).join(' или ') +
      ' · цель ' +
      h.goal +
      ' ' + plural(h.goal, 'раз', 'раза', 'раз') + ' в неделю';
    left.lastChild.textContent = cap(left.lastChild.textContent);
    top.appendChild(left);
    if (full) top.appendChild(weeklyCount(h));
    el.appendChild(top);

    var choice = document.createElement('div');
    choice.className = 'choice';
    var m = mark(h, d);
    h.options.forEach(function (o) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'chip';
      b.textContent = o.icon + ' ' + o.label;
      b.setAttribute('aria-pressed', String(m.indexOf(o.key) !== -1));
      b.disabled = !editable;
      b.addEventListener('click', function () {
        toggleOption(h, d, o.key);
        renderAll();
      });
      choice.appendChild(b);
    });
    el.appendChild(choice);
    if (full) {
      el.appendChild(weekDots(h));
      var mi = monthInfo(h, today());
      var ml = document.createElement('div');
      ml.className = 'month-line';
      ml.innerHTML = monthName(today()) + ': <b></b>';
      ml.querySelector('b').textContent = mi.done;
      ml.appendChild(
        document.createTextNode(
          ' ' +
            plural(mi.done, 'день', 'дня', 'дней') +
            ' — ' +
            optionLine(h, mi.opts),
        ),
      );
      el.appendChild(ml);
    }
    return el;
  }

  el.className = 'habit';
  var cb = document.createElement('input');
  cb.type = 'checkbox';
  cb.className = 'check';
  cb.checked = isDone(h, d);
  cb.disabled = !editable;
  cb.setAttribute('aria-label', h.name);
  cb.addEventListener('change', function () {
    toggleDaily(h, d);
    setTimeout(renderAll, 150);
  });
  el.appendChild(cb);

  var body = document.createElement('div');
  var name = document.createElement('div');
  name.className = 'habit-name' + (cb.checked ? ' done' : '');
  name.textContent = h.name;
  body.appendChild(name);
  if (h.note) {
    var note = document.createElement('div');
    note.className = 'habit-goal';
    note.textContent = h.note;
    body.appendChild(note);
  }
  if (full) {
    body.appendChild(weekDots(h));
    var mi2 = monthInfo(h, today());
    var ml2 = document.createElement('div');
    ml2.className = 'month-line';
    ml2.innerHTML =
      monthName(today()) +
      ': <b></b> из ' +
      mi2.days +
      ' ' +
      plural(mi2.days, 'дня', 'дней', 'дней');
    ml2.querySelector('b').textContent = mi2.done;
    body.appendChild(ml2);
  }
  el.appendChild(body);

  if (full) {
    var wi = weekInfo(h);
    var cnt = document.createElement('div');
    cnt.className = 'count' + (wi.done === 7 ? ' ok' : '');
    var st = streak(h);
    cnt.innerHTML = '<b></b><span></span>';
    cnt.firstChild.textContent = wi.done + '/7';
    cnt.lastChild.textContent = st ? 'серия ' + st + ' дн.' : 'за неделю';
    el.appendChild(cnt);
  }
  return el;
}
function weeklyCount(h) {
  var wi = weekInfo(h);
  var allowed = 7 - h.goal;
  var cnt = document.createElement('div');
  cnt.innerHTML = '<b></b><span></span>';
  cnt.firstChild.textContent = wi.done + '/' + h.goal;
  if (wi.done >= h.goal) {
    cnt.className = 'count ok';
    cnt.lastChild.textContent = 'цель выполнена';
  } else if (wi.missed > allowed) {
    cnt.className = 'count bad';
    cnt.lastChild.textContent = 'пропусков ' + wi.missed + ' из ' + allowed;
  } else {
    cnt.className = 'count';
    cnt.lastChild.textContent = 'пропусков ' + wi.missed + ' из ' + allowed;
  }
  return cnt;
}

// ---------- Строка задачи ----------
var CAL_ICON =
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="5" width="17" height="15.5" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/></svg>';

function row(t, opts) {
  opts = opts || {};
  var li = document.createElement('li');
  li.className = 'task' + (t.done ? ' done' : '');

  var cb = document.createElement('input');
  cb.type = 'checkbox';
  cb.className = 'check';
  cb.checked = t.done;
  cb.setAttribute('aria-label', 'Сделано: ' + t.text);
  cb.addEventListener('change', function () {
    setTaskDone(t, cb.checked);
    save();
    setTimeout(renderAll, 220);
  });

  var body = document.createElement('div');
  body.className = 'body';
  var text = document.createElement('div');
  text.className = 'text';
  text.textContent = t.text;
  text.addEventListener('click', function () {
    startEdit(text, t);
  });
  body.appendChild(text);
  var metaText = [opts.meta, repeatLabel(t)].filter(Boolean).join(' · ');
  if (metaText) {
    var meta = document.createElement('div');
    meta.className = 'meta' + (opts.late ? ' late' : '');
    meta.textContent = metaText;
    body.appendChild(meta);
  }
  li.appendChild(cb);
  li.appendChild(body);

  var move = document.createElement('label');
  move.className = 'icon-btn';
  move.title = 'Перенести на другой день';
  if (!t.done) {
    move.innerHTML = CAL_ICON;
    var picker = document.createElement('input');
    picker.type = 'date';
    picker.value = t.date;
    picker.min = today();
    picker.setAttribute('aria-label', 'Перенести: ' + t.text);
    picker.addEventListener('change', function () {
      if (!picker.value) return;
      t.date = picker.value < today() ? today() : picker.value;
      save();
      renderAll();
      showToast('Перенесено на ' + relative(t.date).toLowerCase());
    });
    move.appendChild(picker);
  }
  li.appendChild(move);

  var del = document.createElement('button');
  del.type = 'button';
  del.className = 'icon-btn del';
  del.textContent = '×';
  del.setAttribute('aria-label', 'Удалить: ' + t.text);
  del.addEventListener('click', function () {
    snapshot();
    state.tasks = state.tasks.filter((x) => x !== t);
    save();
    renderAll();
    showToast('Задача удалена', true);
  });
  li.appendChild(del);
  return li;
}
function fill(ul, items, emptyText) {
  ul.textContent = '';
  items.forEach(function (it) {
    ul.appendChild(row(it.task, it));
  });
  if (!items.length && emptyText) {
    var li = document.createElement('li');
    li.className = 'empty';
    li.textContent = emptyText;
    ul.appendChild(li);
  }
}

// ---------- Вкладка «Сегодня» ----------
function renderDay() {
  var t = today();
  var tm = addDays(t, 1);

  var hl = document.getElementById('habit-list');
  hl.textContent = '';
  var hs = habitsOn(t);
  hs.forEach(function (h) {
    hl.appendChild(habitRow(h, t));
  });
  document.getElementById('sec-habits').hidden = !hs.length;
  var ft = document.getElementById('food-today');
  ft.textContent = '';
  ft.appendChild(foodBlock(t));
  var ws = weekStart(t);
  document.getElementById('week-label').textContent =
    'Неделя ' + parse(ws).getDate() + '–' + human(addDays(ws, 6));

  var open = state.tasks
    .filter((x) => !x.done && x.date <= t)
    .sort((a, b) =>
      a.date < b.date ? -1 : a.date > b.date ? 1 : a.created - b.created,
    )
    .map(function (x) {
      return x.date < t
        ? { task: x, meta: 'Перенесено с ' + human(x.date), late: true }
        : { task: x };
    });
  var doneToday = state.tasks
    .filter((x) => x.done && x.doneDay === t)
    .map((x) => ({ task: x }));
  fill(
    document.getElementById('list-today'),
    open.concat(doneToday),
    'На сегодня задач нет. Добавьте первую выше.',
  );
  var tasksAll = open.length + doneToday.length;
  document.getElementById('today-count').textContent = tasksAll
    ? doneToday.length + ' из ' + tasksAll
    : '';

  var tomorrow = state.tasks
    .filter((x) => !x.done && x.date === tm)
    .map((x) => ({ task: x }));
  fill(document.getElementById('list-tomorrow'), tomorrow);
  document.getElementById('sec-tomorrow').hidden = !tomorrow.length;

  var later = state.tasks
    .filter((x) => !x.done && x.date > tm)
    .sort((a, b) =>
      a.date < b.date ? -1 : a.date > b.date ? 1 : a.created - b.created,
    )
    .map((x) => ({ task: x, meta: relative(x.date) }));
  fill(document.getElementById('list-later'), later);
  document.getElementById('sec-later').hidden = !later.length;
}

// ---------- Вкладка «Календарь» (задачи) ----------
function monthGrid(m, cell) {
  var start = parse(monthStart(m));
  var grid = document.createElement('div');
  grid.className = 'grid7';
  WD.forEach(function (w) {
    var el = document.createElement('div');
    el.className = 'wd';
    el.textContent = w;
    grid.appendChild(el);
  });
  var offset = (start.getDay() + 6) % 7;
  for (var i = 0; i < offset; i++) grid.appendChild(document.createElement('div'));
  var days = parse(monthEnd(m)).getDate();
  for (var dn = 1; dn <= days; dn++) {
    grid.appendChild(
      cell(iso(new Date(start.getFullYear(), start.getMonth(), dn)), dn),
    );
  }
  return grid;
}
function dayButton(d, n, selected, svg, label, onClick) {
  var b = document.createElement('button');
  b.type = 'button';
  b.className =
    'day' + (d === today() ? ' today' : '') + (d === selected ? ' sel' : '');
  b.setAttribute('aria-label', label);
  var num = document.createElement('span');
  num.className = 'num';
  num.textContent = n;
  b.appendChild(num);
  b.appendChild(svg);
  b.addEventListener('click', onClick);
  return b;
}
function renderCal() {
  var t = today();
  if (!selectedDay) selectedDay = t;
  var first = t;
  state.tasks.forEach(function (x) {
    if (x.date < first) first = x.date;
  });
  Object.keys(state.history).forEach(function (d) {
    if (d < first) first = d;
  });
  var wrap = document.getElementById('months');
  wrap.textContent = '';
  for (var m = monthStart(first); m <= addMonths(t, 1); m = addMonths(m, 1)) {
    var box = document.createElement('div');
    box.className = 'month';
    var h = document.createElement('h3');
    h.textContent = monthName(m) + ' ' + m.slice(0, 4);
    box.appendChild(h);
    box.appendChild(
      monthGrid(m, function (d, n) {
        var s = stats(d);
        var pct = s.total ? Math.round((s.done / s.total) * 100) : null;
        return dayButton(
          d,
          n,
          selectedDay,
          ring(s.done, s.total, 44, 8),
          human(d) + (pct === null ? ', задач нет' : ', сделано ' + pct + '%'),
          function () {
            selectedDay = d;
            renderCal();
            document
              .getElementById('detail')
              .scrollIntoView({ behavior: 'smooth' });
          },
        );
      }),
    );
    wrap.appendChild(box);
  }
  renderDetail();
}
function renderDetail() {
  var d = selectedDay;
  var s = stats(d);
  var head = document.getElementById('detail-head');
  head.textContent = '';
  head.appendChild(ring(s.done, s.total, 40, 6));
  var info = document.createElement('div');
  var b = document.createElement('b');
  var near =
    d === today() || d === addDays(today(), -1) || d === addDays(today(), 1);
  b.textContent = relative(d) + (near ? ', ' + human(d) : '');
  var sp = document.createElement('span');
  sp.textContent = s.total
    ? 'Сделано ' +
      s.done +
      ' из ' +
      s.total +
      ' · ' +
      Math.round((s.done / s.total) * 100) +
      '%'
    : 'Задач нет';
  info.appendChild(b);
  info.appendChild(sp);
  head.appendChild(info);

  var list = tasksOfDay(d)
    .sort((a, b) => (a.doneDay === d ? 1 : 0) - (b.doneDay === d ? 1 : 0))
    .map(function (x) {
      var meta = null;
      var late = false;
      if (x.doneDay !== d && d < today()) {
        meta = x.done
          ? 'Сделано ' + human(x.doneDay)
          : 'Не сделано — перенесено дальше';
        late = !x.done;
      } else if (x.doneDay === d && x.date < d) {
        meta = 'Было назначено на ' + human(x.date);
      }
      return { task: x, meta: meta, late: late };
    });
  var ul = document.getElementById('detail-list');
  var habits = d <= today() ? dailyHabitsOn(d) : [];
  fill(ul, list, habits.length ? null : 'В этот день задач не было.');
  habits.forEach(function (h) {
    var li = document.createElement('li');
    li.appendChild(habitRow(h, d, { compact: true }));
    ul.appendChild(li);
  });
}

// ---------- Вкладка «Привычки» ----------
function renderHabits() {
  var t = today();
  if (!habMonth) habMonth = monthStart(t);
  if (!habDay) habDay = t;
  var m = habMonth;

  document.getElementById('hab-month-label').textContent =
    monthName(m) + ' ' + m.slice(0, 4);
  var statsEl = document.getElementById('hab-stats');
  statsEl.textContent = '';
  var shown = state.habits.filter(function (h) {
    return h.start <= monthEnd(m) && (!h.stopped || h.stopped > monthStart(m));
  });
  if (!shown.length) {
    statsEl.innerHTML =
      '<div class="empty-note">В этом месяце привычек не было.</div>';
  }
  shown.forEach(function (h) {
    var mi = monthInfo(h, m);
    var st = document.createElement('div');
    st.className = 'stat';
    st.style.setProperty('--hc', h.color);
    var sub;
    var val;
    var pct;
    if (h.kind === 'weekly') {
      sub =
        optionLine(h, mi.opts) +
        (m === monthStart(t) ? ' · неделя ' + weekInfo(h).done + '/' + h.goal : '');
      val =
        '<b>' +
        mi.done +
        '</b><span> ' +
        plural(mi.done, 'день', 'дня', 'дней') +
        '</span>';
      pct = mi.days ? Math.min(1, mi.done / ((mi.days * h.goal) / 7)) : 0;
    } else {
      var sk = m === monthStart(t) ? streak(h) : 0;
      sub =
        (h.note ? h.note + ' · ' : '') +
        (sk ? 'серия ' + sk + ' дн.' : 'каждый день');
      val = '<b>' + mi.done + '</b><span> из ' + mi.days + '</span>';
      pct = mi.days ? mi.done / mi.days : 0;
    }
    st.innerHTML =
      '<i class="sw"></i><div><div class="n"></div><div class="s"></div></div>' +
      '<div class="v">' +
      val +
      '</div>';
    st.querySelector('.n').textContent = h.name + (h.stopped ? ' (убрана)' : '');
    st.querySelector('.s').textContent = sub;
    if (!h.stopped) {
      var del = document.createElement('button');
      del.type = 'button';
      del.className = 'icon-btn del';
      del.textContent = '×';
      del.title = 'Больше не отслеживать';
      del.setAttribute('aria-label', 'Убрать привычку ' + h.name);
      del.addEventListener('click', function () {
        snapshot();
        h.stopped = today() > h.start ? today() : h.start;
        if (h.stopped === h.start) {
          state.habits = state.habits.filter((x) => x !== h);
        }
        save();
        renderAll();
        showToast('Привычка «' + h.name + '» убрана', true);
      });
      st.appendChild(del);
    } else {
      st.appendChild(document.createElement('span'));
    }
    var bar = document.createElement('div');
    bar.className = 'bar';
    bar.innerHTML = '<i></i>';
    bar.firstChild.style.width = Math.round(pct * 100) + '%';
    st.appendChild(bar);
    statsEl.appendChild(st);
  });

  document.getElementById('hab-title').textContent =
    monthName(m) + ' ' + m.slice(0, 4);
  var firstStart = state.habits.reduce((a, h) => (h.start < a ? h.start : a), t);
  document.getElementById('hab-prev').disabled = m <= monthStart(firstStart);
  document.getElementById('hab-next').disabled = m >= monthStart(t);

  var gridWrap = document.getElementById('hab-grid');
  var grid = monthGrid(m, function (d, n) {
    var done = habitsOn(d).filter((h) => isDone(h, d)).length;
    return dayButton(
      d,
      n,
      habDay,
      habitRings(d, 42),
      human(d) + ', привычек сделано ' + done + ' из ' + habitsOn(d).length,
      function () {
        habDay = d;
        renderHabits();
        document
          .getElementById('hab-detail')
          .scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      },
    );
  });
  gridWrap.replaceWith(grid);
  grid.id = 'hab-grid';

  var lg = document.getElementById('hab-legend');
  lg.textContent = '';
  shown.forEach(function (h) {
    var s = document.createElement('span');
    s.style.setProperty('--hc', h.color);
    s.innerHTML = '<i class="sw"></i>';
    s.appendChild(document.createTextNode(h.name));
    lg.appendChild(s);
  });

  var det = document.getElementById('hab-detail');
  det.textContent = '';
  var h4 = document.createElement('h4');
  h4.textContent = relative(habDay) + (habDay > t ? '' : ', ' + human(habDay));
  det.appendChild(h4);
  var list = habitsOn(habDay);
  if (habDay > t) {
    det.insertAdjacentHTML(
      'beforeend',
      '<div class="empty-note">Этот день ещё не наступил.</div>',
    );
  } else if (!list.length) {
    det.insertAdjacentHTML(
      'beforeend',
      '<div class="empty-note">В этот день привычек не было.</div>',
    );
  } else {
    list.forEach(function (h) {
      det.appendChild(habitRow(h, habDay, { compact: true }));
    });
  }
}

// ---------- Вкладка «Сделано» ----------
// ---------- Питание ----------
/*
 * Отметки по дням в state.food[день]:
 *   sweet, flour — 'none' (не ел) | 'some' (немного, норма) | 'over' (переборщил)
 *   breakfast, lunch, dinner — 'good' | 'bad'; notes[приём] — что съел.
 *   with[приём] = {sweet, flour: 'none' | 'some' | 'over'} — сладкое и
 *   мучное в конкретный приём (breakfast, lunch, dinner, snack — перекус).
 *   Итог дня по сладкому/мучному — худшая отметка за приёмы; sweet/flour
 *   за весь день остались только у старых дней, отмеченных до этого.
 * В кольцо дня не входит: у питания свой итог дня.
 */
var FOOD_LEVELS = [
  { key: 'none', label: 'Не ел', cls: 'g' },
  { key: 'some', label: 'Немного', cls: 'm' },
  { key: 'over', label: 'Переборщил', cls: 'b' },
];
var FOOD_ITEMS = [
  {
    key: 'sweet',
    icon: '🍫',
    name: 'Сладкое',
    hint: 'норма: немного',
    over: 'со сладким',
  },
  {
    key: 'flour',
    icon: '🥐',
    name: 'Мучное',
    hint: 'хлеб, выпечка, лапша',
    over: 'с мучным',
  },
];
var MEALS = [
  { key: 'breakfast', icon: '🍳', name: 'Завтрак', bad: 'завтрак' },
  { key: 'lunch', icon: '🍲', name: 'Обед', bad: 'обед' },
  { key: 'dinner', icon: '🍽', name: 'Ужин', bad: 'ужин' },
];
var SNACK = { key: 'snack', icon: '🍪', name: 'Перекус', bad: 'перекус' };
var EAT_TIMES = MEALS.concat([SNACK]);
var EAT_LETTER = { breakfast: 'З', lunch: 'О', dinner: 'У', snack: 'П' };
var foodWeek = null;
var foodDay = null;
var foodMonth = null;

function foodOf(d) {
  return state.food[d] || {};
}
var LEVEL_RANK = { none: 0, some: 1, over: 2 };
// Отметка сладкого/мучного в приём пищи: 'none' | 'some' | 'over' | undefined.
function mealLevel(d, meal, item) {
  var w = foodOf(d).with;
  var v = w && w[meal];
  if (Array.isArray(v)) return v.indexOf(item) !== -1 ? 'some' : undefined; // старый формат
  return v ? v[item] : undefined;
}
function setMealLevel(d, meal, item, level) {
  var f = state.food[d] || {};
  f.with = f.with || {};
  var cur = f.with[meal];
  if (Array.isArray(cur)) {
    var conv = {};
    cur.forEach((k) => (conv[k] = 'some'));
    cur = conv;
  }
  cur = Object.assign({}, cur || {});
  if (cur[item] === level) delete cur[item];
  else cur[item] = level;
  if (Object.keys(cur).length) f.with[meal] = cur;
  else delete f.with[meal];
  if (!Object.keys(f.with).length) delete f.with;
  delete f.auto;
  state.food[d] = f;
  if (!Object.keys(f).some((k) => k !== 'notes')) delete state.food[d];
  save();
}
// Итог дня: худшая отметка за приёмы пищи (у старых дней — отметка за день).
function dayLevel(d, item) {
  var worst;
  EAT_TIMES.forEach(function (m) {
    var v = mealLevel(d, m.key, item);
    if (v && (worst === undefined || LEVEL_RANK[v] > LEVEL_RANK[worst])) worst = v;
  });
  return worst || foodOf(d)[item];
}
// Когда было сладкое / мучное за день: приёмы с «Немного» или «Переборщил».
function whenEaten(d, item) {
  return EAT_TIMES.filter(function (m) {
    var v = mealLevel(d, m.key, item);
    return v === 'some' || v === 'over';
  });
}
function setFood(d, key, value) {
  var f = state.food[d] || {};
  if (f[key] === value) delete f[key];
  else f[key] = value;
  if (f[key] !== 'bad' && f.notes) delete f.notes[key];
  state.food[d] = f;
  if (!Object.keys(f).some((k) => k !== 'notes')) delete state.food[d];
  save();
}
function setNote(d, meal, text) {
  var f = state.food[d];
  if (!f) return;
  f.notes = f.notes || {};
  if (text.trim()) f.notes[meal] = text.slice(0, 120);
  else delete f.notes[meal];
  save();
}
function dayScore(d) {
  var f = foodOf(d);
  var marked = 0;
  var pts = 0;
  var why = [];
  FOOD_ITEMS.forEach(function (it) {
    var lv = dayLevel(d, it.key);
    if (!lv) return;
    marked++;
    if (lv === 'over') {
      pts += 2;
      why.push('переборщил ' + it.over);
    }
  });
  var bad = [];
  MEALS.forEach(function (m) {
    if (!f[m.key]) return;
    marked++;
    if (f[m.key] === 'bad') {
      pts += 1;
      bad.push(m.bad);
    }
  });
  if (bad.length)
    why.push(bad.join(', ') + (bad.length > 1 ? ' неполезные' : ' неполезный'));
  if (!marked) return null;
  var level = pts === 0 ? 'g' : pts <= 3 ? 'm' : 'b';
  return {
    level: level,
    title: { g: 'Хороший день', m: 'Средне', b: 'Плохой день' }[level],
    why: why.length ? cap(why.join(', ')) : 'Без перебора и неполезной еды',
    marked: marked,
  };
}
function cellClass(d, key) {
  var v = FOOD_ITEMS.some((it) => it.key === key) ? dayLevel(d, key) : foodOf(d)[key];
  if (!v) return d > today() ? 'f' : '';
  if (v === 'good' || v === 'none') return 'g';
  if (v === 'some') return 'm';
  return 'b';
}

function foodBlock(d) {
  var t = today();
  var editable = d <= t;
  var f = foodOf(d);
  var card = document.createElement('div');
  card.className = 'food';

  EAT_TIMES.forEach(function (m) {
    var row = document.createElement('div');
    row.className = 'food-row';
    var top = document.createElement('div');
    top.className = 'meal';
    top.innerHTML = '<span class="food-name"></span><div class="pair"></div>';
    top.firstChild.textContent = m.icon + ' ' + m.name;
    (m === SNACK ? [] : [
      { key: 'good', label: '👍 Полезно', cls: 'g' },
      { key: 'bad', label: '👎 Нет', cls: 'b' },
    ]).forEach(function (o) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = o.cls;
      b.textContent = o.label;
      b.disabled = !editable;
      b.setAttribute('aria-pressed', String(f[m.key] === o.key));
      b.setAttribute(
        'aria-label',
        m.name + ': ' + (o.key === 'good' ? 'полезно' : 'неполезно'),
      );
      b.addEventListener('click', function () {
        setFood(d, m.key, o.key);
        renderAll();
        if (o.key === 'bad' && foodOf(d)[m.key] === 'bad') {
          var inp = document.querySelector('[data-note="' + d + m.key + '"]');
          if (inp && inp.offsetParent) inp.focus();
        }
      });
      top.lastChild.appendChild(b);
    });
    if (m === SNACK) {
      var sh = document.createElement('span');
      sh.className = 'food-hint';
      sh.textContent = 'между приёмами';
      top.lastChild.appendChild(sh);
    }
    row.appendChild(top);
    FOOD_ITEMS.forEach(function (it) {
      var line = document.createElement('div');
      line.className = 'with';
      var lbl = document.createElement('span');
      lbl.className = 'with-label';
      lbl.textContent = it.icon + ' ' + it.name;
      line.appendChild(lbl);
      var seg = document.createElement('div');
      seg.className = 'seg mini';
      var cur = mealLevel(d, m.key, it.key);
      FOOD_LEVELS.forEach(function (lv) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = lv.cls;
        b.textContent = lv.label;
        b.disabled = !editable;
        b.setAttribute('aria-pressed', String(cur === lv.key));
        b.setAttribute('aria-label', m.name + ', ' + it.name.toLowerCase() + ': ' + lv.label);
        b.addEventListener('click', function () {
          setMealLevel(d, m.key, it.key, lv.key);
          renderAll();
        });
        seg.appendChild(b);
      });
      line.appendChild(seg);
      row.appendChild(line);
    });
    if (f[m.key] === 'bad') {
      var note = document.createElement('input');
      note.type = 'text';
      note.className = 'food-note';
      note.placeholder = 'Что съел? Можно не писать';
      note.maxLength = 120;
      note.value = (f.notes && f.notes[m.key]) || '';
      note.disabled = !editable;
      note.dataset.note = d + m.key;
      note.setAttribute('aria-label', 'Что съел на ' + m.name.toLowerCase());
      note.addEventListener('input', function () {
        setNote(d, m.key, note.value);
      });
      note.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') note.blur();
      });
      row.appendChild(note);
    }
    card.appendChild(row);
  });

  var sc = dayScore(d);
  var score = document.createElement('div');
  score.className = 'score' + (sc ? ' ' + sc.level : '');
  score.innerHTML = '<div class="big"></div><div><b></b><span></span></div>';
  if (sc) {
    score.querySelector('.big').textContent = { g: '✓', m: '!', b: '✕' }[sc.level];
    score.querySelector('b').textContent = sc.title;
    score.querySelector('span').textContent =
      sc.why;
  } else {
    score.querySelector('.big').textContent = '·';
    score.querySelector('b').textContent = editable
      ? 'Ещё ничего не отмечено'
      : 'День не отмечен';
    score.querySelector('span').textContent =
      'Нажмите кнопки выше — займёт пару секунд';
  }
  card.appendChild(score);
  return card;
}

function renderFood() {
  var t = today();
  if (!foodWeek) foodWeek = weekStart(t);
  if (!foodDay) foodDay = t;
  if (!foodMonth) foodMonth = monthStart(t);

  // Неделя
  var we = addDays(foodWeek, 6);
  document.getElementById('food-week-title').textContent =
    parse(foodWeek).getDate() +
    (foodWeek.slice(5, 7) === we.slice(5, 7)
      ? ''
      : ' ' + human(foodWeek).split(' ')[1]) +
    '–' +
    human(we);
  document.getElementById('food-week-next').disabled = foodWeek >= weekStart(t);
  var g = document.getElementById('food-week');
  g.textContent = '';
  g.appendChild(document.createElement('span'));
  for (var i = 0; i < 7; i++) {
    (function (d) {
      var h = document.createElement('button');
      h.type = 'button';
      h.className = 'h' + (d === t ? ' today' : '') + (d === foodDay ? ' sel' : '');
      h.textContent = WD[i];
      h.setAttribute('aria-label', human(d));
      h.disabled = d > t;
      h.addEventListener('click', function () {
        foodDay = d;
        renderFood();
      });
      g.appendChild(h);
    })(addDays(foodWeek, i));
  }
  FOOD_ITEMS.concat(MEALS).forEach(function (it) {
    var l = document.createElement('span');
    l.className = 'l';
    l.textContent = it.name;
    g.appendChild(l);
    for (var i = 0; i < 7; i++) {
      (function (d) {
        var c = document.createElement('button');
        c.type = 'button';
        c.className =
          'c ' + cellClass(d, it.key) + (d === foodDay ? ' selcol' : '');
        c.disabled = d > t;
        var when = FOOD_ITEMS.indexOf(it) !== -1 ? whenEaten(d, it.key) : [];
        c.textContent = when.map((m) => EAT_LETTER[m.key]).join('');
        c.setAttribute(
          'aria-label',
          it.name + ', ' + human(d) + (when.length ? ': ' + when.map((m) => m.bad).join(', ') : ''),
        );
        c.addEventListener('click', function () {
          foodDay = d;
          renderFood();
        });
        g.appendChild(c);
      })(addDays(foodWeek, i));
    }
  });

  // Выбранный день
  var det = document.getElementById('food-detail');
  det.textContent = '';
  var h4 = document.createElement('h4');
  var nearDay =
    foodDay === t || foodDay === addDays(t, -1) || foodDay === addDays(t, 1);
  h4.textContent = relative(foodDay) + (nearDay ? ', ' + human(foodDay) : '');
  det.appendChild(h4);
  det.appendChild(foodBlock(foodDay));

  // Итоги месяца
  var m = foodMonth;
  document.getElementById('food-month-title').textContent =
    monthName(m) + ' ' + m.slice(0, 4);
  var first = Object.keys(state.food).sort()[0] || t;
  document.getElementById('food-month-prev').disabled = m <= monthStart(first);
  document.getElementById('food-month-next').disabled = m >= monthStart(t);
  var st = document.getElementById('food-stats');
  st.textContent = '';
  var days = Object.keys(state.food).filter((d) => d >= m && d <= monthEnd(m));
  var ins = document.getElementById('food-insight');
  if (!days.length) {
    st.innerHTML =
      '<div class="empty-note">В этом месяце питание ещё не отмечено.</div>';
    ins.hidden = true;
    return;
  }
  FOOD_ITEMS.forEach(function (it) {
    var c = { none: 0, some: 0, over: 0 };
    days.forEach(function (d) {
      var v = dayLevel(d, it.key);
      if (v) c[v]++;
    });
    var n = c.none + c.some + c.over;
    var row = document.createElement('div');
    row.className = 'fst';
    row.innerHTML =
      '<span class="food-name"></span><span><b></b> <span class="food-hint"></span></span>' +
      '<div class="fbar"></div><span class="food-hint"></span>';
    row.querySelector('.food-name').textContent = it.icon + ' ' + it.name;
    row.querySelector('b').textContent = c.over;
    row.querySelector('span > .food-hint').textContent =
      plural(c.over, 'день', 'дня', 'дней') + ' перебор';
    var bar = row.querySelector('.fbar');
    [
      ['none', 'var(--good)'],
      ['some', 'var(--mid)'],
      ['over', 'var(--bad)'],
    ].forEach(function (p) {
      if (!n || !c[p[0]]) return;
      var i = document.createElement('i');
      i.style.width = (c[p[0]] / n) * 100 + '%';
      i.style.background = p[1];
      bar.appendChild(i);
    });
    var byMeal = {};
    var withAny = 0;
    days.forEach(function (d) {
      whenEaten(d, it.key).forEach(function (m) {
        byMeal[m.key] = (byMeal[m.key] || 0) + 1;
        withAny++;
      });
    });
    row.lastChild.textContent = n
      ? 'без ' +
        (it.key === 'sweet' ? 'сладкого' : 'мучного') +
        ' ' +
        c.none +
        ' · немного ' +
        c.some +
        ' · перебор ' +
        c.over +
        ' (из ' +
        n +
        ' ' +
        plural(n, 'дня', 'дней', 'дней') +
        ')'
      : 'не отмечено';
    if (withAny) {
      var top = EAT_TIMES.slice().sort((a, b) => (byMeal[b.key] || 0) - (byMeal[a.key] || 0))[0];
      var wl = document.createElement('span');
      wl.className = 'food-hint';
      wl.textContent =
        'Когда: ' +
        EAT_TIMES.filter((m) => byMeal[m.key])
          .map((m) => m.bad + ' ' + byMeal[m.key])
          .join(' · ') +
        '. Чаще всего — ' +
        (top === SNACK ? 'на перекус' : 'в ' + top.bad) +
        '.';
      row.appendChild(wl);
    }
    st.appendChild(row);
  });

  var bad = {};
  var good = 0;
  var total = 0;
  days.forEach(function (d) {
    MEALS.forEach(function (ml) {
      var v = state.food[d][ml.key];
      if (v === 'bad') {
        bad[ml.key] = (bad[ml.key] || 0) + 1;
        total++;
      } else if (v === 'good') good++;
    });
  });
  var row = document.createElement('div');
  row.className = 'fst';
  row.innerHTML =
    '<span class="food-name">Неполезная еда</span><span><b></b> <span class="food-hint"></span></span>' +
    '<div class="fbar"></div><span class="food-hint"></span>';
  row.querySelector('b').textContent = total;
  row.querySelector('span > .food-hint').textContent = plural(
    total,
    'раз',
    'раза',
    'раз',
  );
  var shades = { breakfast: '#f2a19a', lunch: 'var(--bad)', dinner: '#e46a62' };
  var bar = row.querySelector('.fbar');
  MEALS.forEach(function (ml) {
    if (!bad[ml.key]) return;
    var i = document.createElement('i');
    i.style.width = (bad[ml.key] / (total + good)) * 100 + '%';
    i.style.background = shades[ml.key];
    bar.appendChild(i);
  });
  if (good) {
    var gi = document.createElement('i');
    gi.style.width = (good / (total + good)) * 100 + '%';
    gi.style.background = 'var(--good)';
    bar.appendChild(gi);
  }
  row.lastChild.textContent =
    MEALS.map((ml) => ml.bad + ' ' + (bad[ml.key] || 0)).join(' · ') +
    ' · полезно ' +
    good;
  st.appendChild(row);

  ins.hidden = false;
  if (!total) {
    ins.className = 'insight ok';
    ins.textContent = 'В этом месяце неполезной еды не отмечено. Так держать!';
  } else {
    var max = Math.max.apply(
      null,
      MEALS.map((ml) => bad[ml.key] || 0),
    );
    var worst = MEALS.filter((ml) => (bad[ml.key] || 0) === max).map(
      (ml) => ml.bad,
    );
    var notes = [];
    days.forEach(function (d) {
      var f = state.food[d];
      MEALS.forEach(function (ml) {
        if (worst.indexOf(ml.bad) !== -1 && f.notes && f.notes[ml.key])
          notes.push(f.notes[ml.key]);
      });
    });
    ins.className = 'insight';
    ins.innerHTML =
      'Чаще всего неполезно ешь в <b></b> — ' +
      max +
      ' ' +
      plural(max, 'раз', 'раза', 'раз') +
      ' за месяц.';
    ins.querySelector('b').textContent = worst.join(' и ');
    if (notes.length) {
      ins.appendChild(
        document.createTextNode(
          ' Что было: ' + notes.slice(-3).reverse().join('; ') + '.',
        ),
      );
    }
  }
}

function plural(n, one, few, many) {
  var m10 = n % 10;
  var m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
  return many;
}
function renderDone() {
  var done = state.tasks
    .filter((x) => x.done)
    .sort((a, b) => (a.doneDay < b.doneDay ? 1 : a.doneDay > b.doneDay ? -1 : 0));
  document.getElementById('done-total').textContent = done.length;
  document.getElementById('done-total-label').textContent = plural(
    done.length,
    'дело завершено',
    'дела завершено',
    'дел завершено',
  );
  var wrap = document.getElementById('done-groups');
  wrap.textContent = '';
  if (!done.length) {
    var e = document.createElement('div');
    e.className = 'card empty';
    e.textContent = 'Здесь появятся сделанные задачи.';
    wrap.appendChild(e);
    return;
  }
  var groups = {};
  var order = [];
  done.forEach(function (x) {
    if (!groups[x.doneDay]) {
      groups[x.doneDay] = [];
      order.push(x.doneDay);
    }
    groups[x.doneDay].push({ task: x });
  });
  order.forEach(function (d) {
    var sec = document.createElement('div');
    sec.className = 'section';
    var h = document.createElement('h2');
    h.innerHTML = '<span></span><span></span>';
    h.firstChild.textContent = relative(d);
    h.lastChild.textContent = groups[d].length;
    var card = document.createElement('div');
    card.className = 'card';
    var ul = document.createElement('ul');
    ul.className = 'tasks';
    fill(ul, groups[d]);
    card.appendChild(ul);
    sec.appendChild(h);
    sec.appendChild(card);
    wrap.appendChild(sec);
  });
}

// ---------- Общее ----------
function renderHeader() {
  var t = today();
  document.getElementById('today-label').textContent = cap(
    parse(today()).toLocaleDateString('ru-RU', {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
    }),
  );
  var s = liveStats(t);
  var r = document.getElementById('today-ring');
  r.textContent = '';
  r.appendChild(ring(s.done, s.total, 76, 11));
  var pct = document.createElement('b');
  pct.textContent = s.total ? Math.round((s.done / s.total) * 100) + '%' : '—';
  r.appendChild(pct);
  var open = s.total - s.done;
  document.getElementById('today-sub').textContent = s.total
    ? 'Сделано ' +
      s.done +
      ' из ' +
      s.total +
      (open ? ', осталось\u00a0' + open : ' — всё готово')
    : 'На сегодня пусто';
  var doneCount = state.tasks.filter((x) => x.done).length;
  document.querySelector('[data-tab="done"]').textContent =
    'Сделано' + (doneCount ? ' · ' + doneCount : '');
  var todoCount = state.tasks.filter((x) => !x.done && !x.date).length;
  document.querySelector('[data-tab="todo"]').textContent =
    'Надо сделать' + (todoCount ? ' · ' + todoCount : '');
}
// ---------- Вкладка «Надо сделать» ----------
// Задачи без даты (date: null). Их можно перетащить на день недели
// или выбрать дату значком 📅; задачи дня можно вернуть в «без даты».
var todoWeek = null;
var todoDay = null;
function backlog() {
  return state.tasks
    .filter((x) => !x.done && !x.date)
    .sort((a, b) => a.created - b.created);
}
function openOn(d) {
  var t = today();
  return state.tasks
    .filter((x) => !x.done && x.date && (d === t ? x.date <= t : x.date === d))
    .sort((a, b) =>
      a.date < b.date ? -1 : a.date > b.date ? 1 : a.created - b.created,
    );
}
function moveTask(task, target) {
  if (target === 'none') {
    if (!task.date) return;
    task.date = null;
    save();
    renderAll();
    showToast('Убрано в «Надо сделать»');
    return;
  }
  if (task.date === target) return;
  task.date = target < today() ? today() : target;
  save();
  renderAll();
  showToast('Запланировано на ' + relative(task.date).toLowerCase());
}
// Перетаскивание пальцем или мышью за значок ⠿ (работает и на телефоне).
function makeDraggable(li, task) {
  li.classList.add('draggable');
  var grip = document.createElement('span');
  grip.className = 'grip';
  grip.textContent = '⠿';
  grip.setAttribute('aria-hidden', 'true');
  li.insertBefore(grip, li.firstChild);
  grip.addEventListener('pointerdown', function (e) {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    e.preventDefault();
    // Небольшая плашка с текстом над пальцем — чтобы было видно дни под ней.
    var ghost = document.createElement('div');
    ghost.className = 'drag-ghost';
    ghost.textContent = task.text;
    document.body.appendChild(ghost);
    function place(x, y) {
      var w = ghost.offsetWidth;
      var left = Math.max(8, Math.min(window.innerWidth - w - 8, x - w / 2));
      ghost.style.left = left + 'px';
      ghost.style.top = Math.max(8, y - 64) + 'px';
    }
    place(e.clientX, e.clientY);
    li.classList.add('dragging');
    var over = null;
    var lastY = e.clientY;
    var scroller = null;
    try {
      grip.setPointerCapture(e.pointerId);
    } catch (err) {}
    function target(x, y) {
      var el = document.elementFromPoint(x, y);
      return el && el.closest('[data-drop]');
    }
    function autoscroll() {
      if (lastY < 70) window.scrollBy(0, -10);
      else if (lastY > window.innerHeight - 70) window.scrollBy(0, 10);
    }
    function move(ev) {
      lastY = ev.clientY;
      place(ev.clientX, ev.clientY);
      var tgt = target(ev.clientX, ev.clientY);
      if (tgt && tgt.dataset.drop === 'none' && !task.date) tgt = null;
      if (tgt !== over) {
        if (over) over.classList.remove('over');
        over = tgt;
        if (over) {
          over.classList.add('over');
        }
      }
    }
    function end(ev) {
      grip.removeEventListener('pointermove', move);
      grip.removeEventListener('pointerup', end);
      grip.removeEventListener('pointercancel', end);
      clearInterval(scroller);
      ghost.remove();
      li.classList.remove('dragging');
      if (over) over.classList.remove('over');
      if (over && ev.type === 'pointerup') moveTask(task, over.dataset.drop);
    }
    scroller = setInterval(autoscroll, 16);
    grip.addEventListener('pointermove', move);
    grip.addEventListener('pointerup', end);
    grip.addEventListener('pointercancel', end);
  });
}
function renderTodo() {
  var t = today();
  if (!todoWeek || todoWeek < t) todoWeek = t;
  if (!todoDay || todoDay < t) todoDay = t;
  var we = addDays(todoWeek, 6);
  document.getElementById('todo-week-title').textContent =
    parse(todoWeek).getDate() +
    (todoWeek.slice(5, 7) === we.slice(5, 7) ? '' : ' ' + human(todoWeek).split(' ')[1]) +
    '–' +
    human(we);
  document.getElementById('todo-prev').disabled = todoWeek <= t;
  var strip = document.getElementById('todo-days');
  strip.textContent = '';
  for (var i = 0; i < 7; i++) {
    (function (d) {
      var n = openOn(d).length;
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'daychip' + (d === t ? ' today' : '') + (d === todoDay ? ' sel' : '');
      b.dataset.drop = d;
      var wd = WD[(parse(d).getDay() + 6) % 7];
      b.innerHTML = '<span class="wd"></span><span class="dn"></span><span class="cnt"></span>';
      b.querySelector('.wd').textContent = d === t ? 'Сег' : wd;
      b.querySelector('.dn').textContent = parse(d).getDate();
      b.querySelector('.cnt').textContent = n ? n + ' ' + plural(n, 'дело', 'дела', 'дел') : '';
      b.setAttribute('aria-label', human(d) + (n ? ', ' + n : ''));
      b.addEventListener('click', function () {
        todoDay = d;
        renderTodo();
      });
      strip.appendChild(b);
    })(addDays(todoWeek, i));
  }

  var dayItems = openOn(todoDay);
  document.getElementById('todo-day-title').textContent =
    relative(todoDay) + (todoDay === t || todoDay === addDays(t, 1) ? ', ' + human(todoDay) : '');
  document.getElementById('todo-day-count').textContent = dayItems.length
    ? dayItems.length + ' ' + plural(dayItems.length, 'дело', 'дела', 'дел')
    : '';
  var dl = document.getElementById('todo-day-list');
  fill(
    dl,
    dayItems.map(function (x) {
      return x.date < t
        ? { task: x, meta: 'Перенесено с ' + human(x.date), late: true }
        : { task: x };
    }),
    'На этот день ничего нет — перетащите сюда задачу',
  );
  Array.prototype.forEach.call(dl.querySelectorAll('li.task'), function (li, i) {
    makeDraggable(li, dayItems[i]);
  });

  var items = backlog();
  document.getElementById('todo-count').textContent = items.length || '';
  var ul = document.getElementById('todo-list');
  fill(
    ul,
    items.map((x) => ({ task: x })),
    'Пусто. Запишите сюда дела, для которых ещё нет дня.',
  );
  Array.prototype.forEach.call(ul.querySelectorAll('li.task'), function (li, i) {
    makeDraggable(li, items[i]);
  });
}

function renderAll() {
  freeze();
  renderHeader();
  ['day', 'todo', 'cal', 'hab', 'food', 'done'].forEach(function (k) {
    document.getElementById('view-' + k).hidden = tab !== k;
  });
  document.querySelectorAll('[data-tab]').forEach(function (b) {
    b.setAttribute('aria-selected', String(b.dataset.tab === tab));
  });
  if (tab === 'day') renderDay();
  if (tab === 'todo') renderTodo();
  if (tab === 'cal') renderCal();
  if (tab === 'hab') renderHabits();
  if (tab === 'food') renderFood();
  if (tab === 'done') renderDone();
}

// ---------- Правка текста задачи ----------
function startEdit(el, t) {
  if (el.isContentEditable) return;
  el.contentEditable = 'true';
  el.focus();
  var range = document.createRange();
  range.selectNodeContents(el);
  range.collapse(false);
  var sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
  function finish(keep) {
    el.removeEventListener('blur', onBlur);
    el.removeEventListener('keydown', onKey);
    el.contentEditable = 'false';
    var v = el.textContent.trim();
    if (keep && v) {
      t.text = v.slice(0, 300);
      save();
    }
    renderAll();
  }
  function onBlur() {
    finish(true);
  }
  function onKey(e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      el.blur();
    } else if (e.key === 'Escape') {
      el.removeEventListener('blur', onBlur);
      finish(false);
    }
  }
  el.addEventListener('blur', onBlur);
  el.addEventListener('keydown', onKey);
}

// ---------- Отмена ----------
function snapshot() {
  undoSnapshot = JSON.stringify(state);
}
// undoable: true — вернуть снимок; функция — своя отмена (голос).
function showToast(message, undoable, label) {
  document.getElementById('toast-text').textContent = message;
  document.getElementById('undo').hidden = !undoable;
  document.getElementById('undo').textContent = label || 'Вернуть';
  undoAction = typeof undoable === 'function' ? undoable : null;
  if (undoable !== true) undoSnapshot = null;
  document.getElementById('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hideToast, undoAction ? 8000 : 5000);
}
function hideToast() {
  document.getElementById('toast').hidden = true;
  undoSnapshot = null;
  undoAction = null;
}
document.getElementById('undo').addEventListener('click', function () {
  if (undoAction) {
    undoAction();
  } else if (undoSnapshot) {
    state = JSON.parse(undoSnapshot);
    save();
    renderAll();
  }
  hideToast();
});

// ---------- События ----------
var dateInput = document.getElementById('new-date');
dateInput.min = today();
dateInput.value = today();

document.getElementById('add').addEventListener('submit', function (e) {
  e.preventDefault();
  var input = document.getElementById('new-text');
  var text = input.value.trim();
  if (!text) {
    input.focus();
    return;
  }
  var dailyBox = document.getElementById('new-daily');
  if (dailyBox.checked) {
    state.habits.push({
      id: uid(),
      name: text.slice(0, 60),
      kind: 'daily',
      start: today(),
      stopped: null,
      color: freeColor(),
    });
    save();
    dailyBox.checked = false;
    input.value = '';
    renderAll();
    showToast('Привычка добавлена — будет каждый день');
    input.focus();
    return;
  }
  var d = dateInput.value && dateInput.value > today() ? dateInput.value : today();
  var monthlyBox = document.getElementById('new-monthly');
  var task = {
    id: uid(),
    text: text.slice(0, 300),
    date: d,
    done: false,
    doneDay: null,
    created: Date.now(),
  };
  if (monthlyBox.checked) {
    task.repeat = 'monthly';
    task.repeatDay = parse(d).getDate();
  }
  state.tasks.push(task);
  save();
  input.value = '';
  dateInput.value = today();
  renderAll();
  if (monthlyBox.checked) {
    monthlyBox.checked = false;
    showToast('Каждый месяц, ' + task.repeatDay + '-го. Ближайшая — ' + relative(d).toLowerCase());
  } else if (d !== today()) showToast('Добавлено на ' + relative(d).toLowerCase());
  input.focus();
});

document.getElementById('todo-add').addEventListener('submit', function (e) {
  e.preventDefault();
  var input = document.getElementById('todo-text');
  var text = input.value.trim();
  if (!text) {
    input.focus();
    return;
  }
  state.tasks.push({
    id: uid(),
    text: text.slice(0, 300),
    date: null,
    done: false,
    doneDay: null,
    created: Date.now(),
  });
  save();
  input.value = '';
  renderAll();
  input.focus();
});
document.getElementById('todo-prev').addEventListener('click', function () {
  todoWeek = addDays(todoWeek, -7);
  if (todoWeek < today()) todoWeek = today();
  renderTodo();
});
document.getElementById('todo-next').addEventListener('click', function () {
  todoWeek = addDays(todoWeek, 7);
  todoDay = todoWeek;
  renderTodo();
});

['new-daily', 'new-monthly'].forEach(function (id, i, ids) {
  document.getElementById(id).addEventListener('change', function (e) {
    if (e.target.checked) document.getElementById(ids[1 - i]).checked = false;
  });
});

document.querySelectorAll('[data-tab]').forEach(function (b) {
  b.addEventListener('click', function () {
    tab = b.dataset.tab;
    if (tab === 'todo') {
      todoWeek = today();
      todoDay = today();
    }
    if (tab === 'cal') selectedDay = today();
    if (tab === 'hab') {
      habMonth = monthStart(today());
      habDay = today();
    }
    if (tab === 'food') {
      foodWeek = weekStart(today());
      foodDay = today();
      foodMonth = monthStart(today());
    }
    renderAll();
    window.scrollTo(0, 0);
  });
});
document.getElementById('hab-prev').addEventListener('click', function () {
  habMonth = addMonths(habMonth, -1);
  habDay = monthEnd(habMonth);
  renderHabits();
});
document.getElementById('hab-next').addEventListener('click', function () {
  habMonth = addMonths(habMonth, 1);
  habDay = habMonth === monthStart(today()) ? today() : monthEnd(habMonth);
  renderHabits();
});

document.getElementById('food-week-prev').addEventListener('click', function () {
  foodWeek = addDays(foodWeek, -7);
  foodDay = addDays(foodWeek, 6);
  renderFood();
});
document.getElementById('food-week-next').addEventListener('click', function () {
  foodWeek = addDays(foodWeek, 7);
  foodDay = foodWeek === weekStart(today()) ? today() : addDays(foodWeek, 6);
  renderFood();
});
document.getElementById('food-month-prev').addEventListener('click', function () {
  foodMonth = addMonths(foodMonth, -1);
  renderFood();
});
document.getElementById('food-month-next').addEventListener('click', function () {
  foodMonth = addMonths(foodMonth, 1);
  renderFood();
});

// Данные изменились на другом устройстве.
window.__applyRemote = function (raw) {
  // Снимок для «Вернуть» сделан до чужих правок: вернув его, мы бы их стёрли.
  if (undoSnapshot) hideToast();
  window.__SERVER_DATA__ = raw;
  state = load();
  renderAll();
};
window.__isBusy = isBusy;
window.__toast = showToast;
/** «Отменить» после голоса: убрать только что надиктованное, остальное не трогать. */
window.__removeTasks = function (ids) {
  state.tasks = state.tasks.filter((x) => ids.indexOf(x.id) === -1);
  save();
  renderAll();
};
/** Сменили часовой пояс — день мог стать другим. */
window.__dayChanged = newDay;
var shownDay = today();
function newDay() {
  if (document.hidden || today() === shownDay || isBusy()) return;
  shownDay = today();
  dateInput.min = today();
  dateInput.value = today();
  renderAll();
}
document.addEventListener('visibilitychange', newDay);
setInterval(newDay, 30000); // страница открыта всю ночь — в полночь день сменится сам

// ---------- Новая привычка ----------
var newKind = 'daily';
var newGoal = 5;
var ICONS = { тренировка: '🏋️', зал: '🏋️', ходьба: '🚶', прогулка: '🚶', бег: '🏃', йога: '🧘', плавание: '🏊', велосипед: '🚴', чтение: '📖' };
function showHabitForm() {
  document.getElementById('habit-daily').setAttribute('aria-pressed', String(newKind === 'daily'));
  document.getElementById('habit-weekly').setAttribute('aria-pressed', String(newKind === 'weekly'));
  document.getElementById('habit-weekly-fields').hidden = newKind !== 'weekly';
  document.getElementById('habit-goal').textContent = newGoal;
  document.getElementById('habit-goal-label').textContent =
    plural(newGoal, 'раз', 'раза', 'раз') + ' в неделю';
}
['daily', 'weekly'].forEach(function (kind) {
  document.getElementById('habit-' + kind).addEventListener('click', function () {
    newKind = kind;
    showHabitForm();
  });
});
document.getElementById('habit-less').addEventListener('click', function () {
  newGoal = Math.max(1, newGoal - 1);
  showHabitForm();
});
document.getElementById('habit-more').addEventListener('click', function () {
  newGoal = Math.min(7, newGoal + 1);
  showHabitForm();
});
document.getElementById('habit-add').addEventListener('submit', function (e) {
  e.preventDefault();
  var input = document.getElementById('habit-name');
  var name = input.value.trim().slice(0, 60);
  if (!name) {
    input.focus();
    return;
  }
  var habit = { id: uid(), name: name, kind: newKind, start: today(), stopped: null, color: freeColor() };
  if (newKind === 'weekly') {
    habit.goal = newGoal;
    var names = document
      .getElementById('habit-options')
      .value.split(',')
      .map((x) => x.trim().slice(0, 40))
      .filter(Boolean)
      .slice(0, 6);
    habit.options = (names.length ? names : ['Сделано']).map(function (label, i) {
      return { key: 'o' + (i + 1), label: label, icon: ICONS[label.toLowerCase()] || '✓' };
    });
  }
  state.habits.push(habit);
  save();
  e.target.reset();
  newKind = 'daily';
  newGoal = 5;
  showHabitForm();
  renderAll();
  showToast('Привычка «' + name + '» добавлена');
});
showHabitForm();

// Нажали на уведомление, а сайт уже открыт.
if (navigator.serviceWorker)
  navigator.serviceWorker.addEventListener('message', function (e) {
    if (e.data === 'today') document.querySelector('[data-tab="day"]').click();
  });

save();
renderAll();
}
