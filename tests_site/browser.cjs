/*
 * Проверка в настоящем браузере: телефон 360 px и ноутбук, один аккаунт.
 *   DATABASE_PATH=$(mktemp -d)/app.db PORT=8091 python -m tasks_site &
 *   node tests_site/browser.cjs http://localhost:8091 [папка для снимков]
 */
const { chromium } = require('playwright');
const assert = require('assert');
const fs = require('fs');
const url = process.argv[2] || 'http://localhost:8091';
const shots = process.argv[3];
const EMAIL = 'test@example.com';
const PASS = 'synthetic-pass-1';

(async () => {
  const browser = await chromium.launch({
    args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'],
  });
  const errors = [];
  async function open(options) {
    const ctx = await browser.newContext({
      timezoneId: 'Asia/Almaty', locale: 'ru-RU', acceptDownloads: true, deviceScaleFactor: 2, ...options,
    });
    const page = await ctx.newPage();
    page.setDefaultTimeout(8000);
    page.on('pageerror', (e) => errors.push('ошибка: ' + e.message));
    page.on('console', (m) => {
      if (m.type() === 'error' && !/status of (4|5)\d\d|ERR_INTERNET|ERR_FAILED/.test(m.text())) errors.push('консоль: ' + m.text());
    });
    return page;
  }
  const shot = async (page, name) => shots && page.screenshot({ path: `${shots}/${name}.png` });
  const step = async (name, fn) => {
    await fn();
    console.log('✓ ' + name);
  };
  const state = (page) => page.evaluate(() => fetch('/api/state').then((r) => r.json()).then((r) => JSON.parse(r.data)));
  const until = async (page, check, what) => {
    for (let i = 0; i < 60; i++) {
      if (check(await state(page))) return;
      await page.waitForTimeout(100);
    }
    throw new Error('Не дождался: ' + what);
  };
  const noScroll = async (page, where) => {
    const extra = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    assert(extra <= 0, `горизонтальная прокрутка: ${where} ${extra}px`);
  };
  const tab = (page, key) => page.click(`[data-tab="${key}"]`);
  const day = (n) => {
    const d = new Date(Date.now() + 5 * 3600e3 + n * 864e5);
    return d.toISOString().slice(0, 10);
  };
  const add = async (page, text, date) => {
    await page.fill('#new-text', text);
    if (date) await page.fill('#new-date', date);
    await page.click('#add .btn');
  };

  const phone = await open({ viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true });
  const laptop = await open({ viewport: { width: 1280, height: 860 } });

  await step('регистрация', async () => {
    await phone.goto(url);
    await phone.waitForSelector('#form:not([hidden])');
    if (await phone.isVisible('#to-register')) await phone.click('#to-register');
    await noScroll(phone, 'вход');
    await phone.fill('#name', 'Тест');
    await phone.fill('#email', EMAIL);
    await phone.fill('#password', PASS);
    await phone.click('#submit');
    await phone.waitForSelector('#add');
    await phone.waitForFunction(() => !document.body.classList.contains('loading'));
    const s = await state(phone);
    assert.deepStrictEqual([s.tasks, s.habits], [[], []]);
    await shot(phone, '01-empty');
  });

  await step('вход с ноутбука, неверный пароль отклонён', async () => {
    await laptop.goto(url);
    await laptop.waitForSelector('#form:not([hidden])');
    await shot(laptop, '02-login');
    await laptop.fill('#email', EMAIL);
    await laptop.fill('#password', 'wrong-password');
    await laptop.click('#submit');
    await laptop.waitForSelector('.msg.err:has-text("Неверный")');
    await laptop.fill('#password', PASS);
    await laptop.click('#submit');
    await laptop.waitForSelector('#add');
    await laptop.waitForFunction(() => !document.body.classList.contains('loading'));
  });

  await step('задача с телефона появляется на ноутбуке', async () => {
    await add(phone, 'Позвонить в отель');
    await add(phone, 'Купить билеты');
    const t = Date.now();
    await laptop.waitForSelector('text=Позвонить в отель', { timeout: 16000 });
    console.log('  через ' + Math.round((Date.now() - t) / 1000) + ' с');
  });

  await step('правки с двух устройств одновременно не теряются', async () => {
    await add(phone, 'С телефона');
    await add(laptop, 'С ноутбука');
    await until(phone, (s) => ['С телефона', 'С ноутбука'].every((x) => s.tasks.some((t) => t.text === x)), 'обе задачи');
  });

  await step('серия быстрых правок поверх чужого изменения', async () => {
    // Ноутбук ещё не знает про «Чужую»: первый ответ — 409, а правки идут подряд.
    await add(phone, 'Чужая');
    await until(phone, (s) => s.tasks.some((t) => t.text === 'Чужая'), 'чужая');
    for (let i = 0; i < 8; i++) await add(laptop, 'Быстрая ' + i);
    await until(laptop, (s) => s.tasks.filter((t) => /^Быстрая/.test(t.text)).length === 8 && s.tasks.some((t) => t.text === 'Чужая'), 'все правки');
    await laptop.waitForSelector('text=Чужая');
  });

  await step('без связи: предупреждение, перезагрузка, правка доходит', async () => {
    await laptop.context().setOffline(true);
    await add(laptop, 'Без связи');
    await laptop.waitForSelector('#offline:not([hidden])');
    await laptop.context().setOffline(false);
    await until(laptop, (s) => s.tasks.some((t) => t.text === 'Без связи'), 'без связи');
    await laptop.waitForSelector('#offline', { state: 'hidden' });
    // Сервер отвечает ошибкой, вкладку закрыли — правка всё равно не пропала.
    await laptop.route('**/api/state', (r) => (r.request().method() === 'PUT' ? r.abort() : r.continue()));
    await add(laptop, 'Закрыли вкладку');
    await laptop.waitForTimeout(300);
    await laptop.unroute('**/api/state');
    await laptop.reload();
    await until(laptop, (s) => s.tasks.some((t) => t.text === 'Закрыли вкладку'), 'после перезагрузки');
  });

  await step('чужое изменение не сбивает набор текста', async () => {
    const text = laptop.locator('.task .text', { hasText: 'Купить билеты' });
    await text.click();
    await laptop.keyboard.type(' в Ташкент');
    await add(phone, 'Пока печатают');
    await laptop.evaluate(() => window.__pull());
    await laptop.keyboard.type(' и обратно');
    await laptop.keyboard.press('Enter');
    await until(laptop, (s) => s.tasks.some((t) => t.text === 'Купить билеты в Ташкент и обратно') && s.tasks.some((t) => t.text === 'Пока печатают'), 'текст цел');
  });

  await step('удалить и вернуть', async () => {
    const row = laptop.locator('.task', { hasText: 'Быстрая 0' });
    await row.locator('.del').click();
    await until(laptop, (s) => !s.tasks.some((t) => t.text === 'Быстрая 0'), 'удалена');
    await laptop.click('#undo');
    await until(laptop, (s) => s.tasks.some((t) => t.text === 'Быстрая 0'), 'вернулась');
  });

  await step('перенос со вчера, «каждый месяц» и отмена галочки', async () => {
    await phone.evaluate(async () => {
      const cur = await (await fetch('/api/state')).json();
      const s = JSON.parse(cur.data);
      s.tasks = s.tasks.filter((t) => !/^Быстрая|^Чужая|^Пока|^Без|^Закрыли|^С /.test(t.text));
      await window.__api('PUT', 'state', { data: JSON.stringify(s), version: cur.version });
      await window.__pull();
    });
    await phone.waitForFunction(() => !document.body.innerText.includes('Быстрая'));
    await phone.evaluate(async ([y]) => {
      const cur = await (await fetch('/api/state')).json();
      const s = JSON.parse(cur.data);
      s.tasks.push({ id: 'late', text: 'Отправить отчёт', date: y, done: false, doneDay: null, created: 1 });
      await window.__api('PUT', 'state', { data: JSON.stringify(s), version: cur.version });
      await window.__pull();
    }, [day(-1)]);
    await phone.waitForSelector('.meta.late:has-text("Перенесено с")');
    await phone.check('#new-monthly');
    await add(phone, 'Оплатить аренду');
    const row = phone.locator('.task', { hasText: 'Оплатить аренду' });
    await phone.waitForSelector('text=/каждый месяц, \\d+-го/');
    await row.locator('.check').check();
    await until(phone, (s) => s.tasks.filter((t) => t.text === 'Оплатить аренду').length === 2, 'следующая создана');
    await phone.locator('.task.done', { hasText: 'Оплатить аренду' }).locator('.check').uncheck();
    await until(phone, (s) => s.tasks.filter((t) => t.text === 'Оплатить аренду').length === 1, 'следующая убрана');
  });

  await step('«Надо сделать»: перетащить мышью и пальцем', async () => {
    for (const [page, how] of [[laptop, 'мышь'], [phone, 'палец']]) {
      await tab(page, 'todo');
      await page.fill('#todo-text', 'Тащу: ' + how);
      await page.click('#todo-add .btn');
      const grip = page.locator('.task', { hasText: 'Тащу: ' + how }).locator('.grip');
      await page.waitForFunction(() => !window.__unsent());
      await page.evaluate(() => window.__pull()); // чтобы список не перерисовался посреди жеста
      await grip.evaluate((el) => el.scrollIntoView({ block: 'nearest' }));
      const from = await grip.boundingBox();
      const to = await page.locator('.daychip').nth(5).boundingBox();
      const a = [from.x + from.width / 2, from.y + from.height / 2];
      const b = [to.x + to.width / 2, to.y + to.height / 2];
      if (how === 'мышь') {
        await page.mouse.move(...a);
        await page.mouse.down();
        await page.mouse.move(...b, { steps: 10 });
        await page.mouse.up();
      } else {
        const cdp = await page.context().newCDPSession(page);
        const touch = (type, p) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: p ? [{ x: p[0], y: p[1] }] : [] });
        await touch('touchStart', a);
        for (let i = 1; i <= 10; i++) await touch('touchMove', [a[0] + ((b[0] - a[0]) * i) / 10, a[1] + ((b[1] - a[1]) * i) / 10]);
        await touch('touchEnd');
      }
      await until(page, (s) => (s.tasks.find((t) => t.text === 'Тащу: ' + how) || {}).date, 'дата после: ' + how);
    }
  });

  await step('привычки: каждый день и 3 раза в неделю', async () => {
    await tab(phone, 'hab');
    await phone.fill('#habit-name', 'Чтение');
    await phone.click('#habit-add .btn');
    await phone.fill('#habit-name', 'Спорт');
    await phone.click('#habit-weekly');
    await phone.click('#habit-less');
    await phone.click('#habit-less');
    await phone.fill('#habit-options', 'Тренировка, Ходьба');
    await phone.click('#habit-add .btn');
    await until(phone, (s) => s.habits.length === 2 && s.habits[1].goal === 3 && s.habits[1].options.length === 2, 'привычки');
    await noScroll(phone, 'привычки');
    await tab(phone, 'day');
    await phone.locator('#view-day .habit', { hasText: 'Чтение' }).locator('.check').check();
    await phone.click('#view-day .chip:has-text("Ходьба")');
    await until(phone, (s) => Object.keys(Object.values(s.log)[0] || {}).length === 2, 'отметки');
  });

  await step('питание', async () => {
    await tab(phone, 'food');
    const row = phone.locator('#view-food .food-row').first();
    await row.locator('button:has-text("Нет")').click();
    await phone.locator('#view-food .seg.mini button:has-text("Немного")').first().click();
    await phone.locator('#view-food .food-note').first().fill('Блины');
    await until(phone, (s) => {
      const f = Object.values(s.food)[0];
      return f && f.breakfast === 'bad' && f.notes && f.notes.breakfast === 'Блины' && f.with;
    }, 'питание');
    await phone.locator('#view-food .food-note').first().press('Enter');
  });

  await step('ни одна вкладка не шире 360 px', async () => {
    for (const key of ['day', 'todo', 'cal', 'hab', 'food', 'done']) {
      await tab(phone, key);
      await noScroll(phone, key);
      await shot(phone, 'phone-' + key);
    }
    await laptop.evaluate(() => window.__pull());
    await tab(laptop, 'day');
    await shot(laptop, 'laptop-day');
  });

  await step('настройки: имя, пояс, время, выгрузка и загрузка', async () => {
    await phone.click('#open-settings');
    await noScroll(phone, 'настройки');
    await shot(phone, 'phone-settings');
    await phone.fill('#set-name', 'Новое имя');
    await phone.selectOption('#set-tz', 'Asia/Tashkent');
    await phone.click('#set-profile .btn');
    await phone.waitForSelector('#set-profile .msg:has-text("Сохранено")');
    await phone.fill('#set-morning', '08:30');
    await phone.click('#set-remind .btn[type=submit]');
    await phone.waitForSelector('#set-remind .msg:has-text("Время сохранено")');
    const before = await state(phone);
    const [download] = await Promise.all([phone.waitForEvent('download'), phone.click('#export')]);
    const path = await download.path();
    assert.deepStrictEqual(JSON.parse(fs.readFileSync(path, 'utf8')).data, before);
    await phone.setInputFiles('#import-file', { name: 'x.json', mimeType: 'application/json', buffer: fs.readFileSync(path) });
    await phone.click('#import-merge');
    await phone.waitForSelector('#set-data .msg:has-text("Готово")');
    assert.deepStrictEqual((await state(phone)).tasks.length, before.tasks.length);
    await phone.click('#close-settings');
  });

  await step('голос без ключа — понятное сообщение', async () => {
    await tab(phone, 'day');
    await phone.click('#mic');
    await phone.waitForSelector('#toast:has-text("Голос пока не подключён")');
  });

  await step('голос с ключом: запись, «добавлено», «Отменить»', async () => {
    await laptop.evaluate(() => (window.__me.can.voice = true));
    await laptop.route('**/api/voice', async (r) => {
      assert(r.request().postDataBuffer().length > 100);
      const res = await laptop.evaluate(async () => {
        const cur = await (await fetch('/api/state')).json();
        const s = JSON.parse(cur.data);
        s.tasks.push({ id: 'v1', text: 'Из голоса', date: null, done: false, doneDay: null, created: 1 });
        const data = JSON.stringify(s);
        const { version } = await window.__api('PUT', 'state', { data, version: cur.version });
        return { text: 'Из голоса', added: 1, ids: ['v1'], data, version };
      });
      await r.fulfill({ json: res });
    });
    await laptop.click('#mic');
    await laptop.waitForSelector('#mic.rec');
    await laptop.waitForTimeout(1200);
    await laptop.click('#mic');
    await laptop.waitForSelector('#toast:has-text("«Из голоса» — добавлено: 1")');
    await laptop.click('#undo');
    await until(laptop, (s) => !s.tasks.some((t) => t.id === 'v1'), 'отмена голоса');
  });

  await step('выход и удаление аккаунта', async () => {
    await laptop.click('#open-settings');
    await laptop.click('#logout');
    await laptop.waitForSelector('#form:not([hidden])');
    assert.strictEqual(await laptop.evaluate(() => fetch('/api/state').then((r) => r.status)), 401);
    await phone.click('#open-settings');
    await phone.click('#delete-open');
    await phone.fill('#delete-confirm', PASS);
    await phone.click('#delete-form .btn');
    await phone.waitForSelector('#form:not([hidden])');
    assert.strictEqual(await phone.evaluate(() => Object.keys(localStorage).length), 0);
  });

  await step('ежемесячная задача: 31 января → 28 февраля → 31 марта', async () => {
    const page = await open({ viewport: { width: 360, height: 740 } });
    await page.clock.setFixedTime(new Date('2027-01-31T10:00:00+05:00'));
    await page.goto(url);
    await page.waitForSelector('#form:not([hidden])');
    if (await page.isVisible('#to-register')) await page.click('#to-register');
    await page.fill('#email', 'month@example.com');
    await page.fill('#password', PASS);
    await page.click('#submit');
    await page.waitForFunction(() => window.__me && !document.body.classList.contains('loading'));
    await page.check('#new-monthly');
    await add(page, 'Аренда');
    for (const [now, next] of [['2027-02-28', '2027-02-28'], ['2027-03-31', '2027-03-31']]) {
      await page.locator('.task:not(.done)', { hasText: 'Аренда' }).locator('.check').check();
      await until(page, (s) => s.tasks.some((t) => !t.done && t.date === next), next);
      await page.clock.setFixedTime(new Date(now + 'T10:00:00+05:00'));
      await page.reload();
      await page.waitForSelector('.task:not(.done):has-text("Аренда")');
    }
  });

  await browser.close();
  assert.deepStrictEqual(errors, []);
  console.log('Всё прошло, ошибок в консоли нет');
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
