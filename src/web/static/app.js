'use strict';
(() => {
  const tg = window.Telegram && window.Telegram.WebApp;
  const root = document.getElementById('app');
  const can = (version) => Boolean(tg && tg.isVersionAtLeast && tg.isVersionAtLeast(version));

  // --- Мелочи ---

  /* Весь текст ставится через textContent: имена и города пишут люди. */
  const el = (tag, props = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null || value === false) continue;
      if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (key === 'class') node.className = value;
      else node.setAttribute(key, value === true ? '' : value);
    }
    node.append(...children.flat(3).filter((c) => c != null && c !== false));
    return node;
  };
  const icon = (d, size = 22) => {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const attrs = {viewBox: '0 0 24 24', width: size, height: size, fill: 'none', stroke: 'currentColor',
      'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true'};
    for (const key in attrs) svg.setAttribute(key, attrs[key]);
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', d);
    svg.append(path);
    return svg;
  };
  const GEAR = 'M4 7h9M19 7h1M4 17h1M11 17h9M13 7a3 3 0 1 0 6 0a3 3 0 1 0-6 0M5 17a3 3 0 1 0 6 0a3 3 0 1 0-6 0';
  const BACK = 'M15 5l-7 7 7 7';
  const NEXT = 'M9 5l7 7-7 7';
  const TALK = 'M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-8l-5 4v-4H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z';

  const plural = (n, one, few, many) => {
    const a = n % 10, b = n % 100;
    return a === 1 && b !== 11 ? one : a >= 2 && a <= 4 && (b < 12 || b > 14) ? few : many;
  };
  const count = (n, ...forms) => `${n} ${plural(n, ...forms)}`;
  const initial = (name) => ([...name][0] || '?').toUpperCase();
  const shortDate = (iso) => `${iso.slice(8)}.${iso.slice(5, 7)}`;
  const addDays = (iso, days) => {
    const d = new Date(iso + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  };

  let toastTimer;
  const toast = (text) => {
    const box = document.getElementById('toast');
    box.textContent = text;
    box.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => box.classList.remove('show'), 3500);
  };
  const buzz = (kind) => {
    if (!can('6.1')) return;
    if (kind) tg.HapticFeedback.notificationOccurred(kind);
    else tg.HapticFeedback.selectionChanged();
  };

  // --- Данные ---

  class Failure extends Error {
    constructor(code, text) { super(text); this.code = code; }
  }
  const api = async (method, path, body) => {
    let response, data;
    try {
      response = await fetch('/api/' + path, {
        method,
        headers: {Authorization: 'tma ' + (tg ? tg.initData : ''), 'Content-Type': 'application/json'},
        body: body ? JSON.stringify(body) : undefined,
      });
      data = await response.json();
    } catch (error) {
      throw new Failure('network', 'Нет связи. Проверь интернет и попробуй ещё раз.');
    }
    if (!response.ok) throw new Failure(data.error, data.text);
    return data;
  };
  /* Нажатие с запросом: кнопка ждёт ответа, ошибка видна человеку. */
  const act = (work) => async (event) => {
    const button = event && event.currentTarget;
    if (button) {
      if (button.disabled) return;
      button.disabled = true;
    }
    try {
      await work();
    } catch (error) {
      if (!(error instanceof Failure)) throw error;
      buzz('error');
      toast(error.message);
    } finally {
      if (button) button.disabled = false;
    }
  };

  // --- Переходы ---

  let home = null;      // ответ /api/home
  let map = null;
  const stack = [];
  const nativeBack = can('6.1');

  const paint = (page, foot) => {
    document.documentElement.style.setProperty('--page', page);
    if (!can('6.1')) return;
    tg.setHeaderColor(page);
    tg.setBackgroundColor(page);
    if (can('7.10')) tg.setBottomBarColor(foot);
  };
  const show = (nodes, extra = '', page = '#E4261C', foot = '#FFFFFF') => {
    if (map) { map.destroy(); map = null; }
    paint(page, foot);
    root.className = `screen ${nativeBack ? 'no-back' : ''} ${extra}`;
    root.replaceChildren(...nodes);
    if (nativeBack) tg.BackButton[stack.length > 1 ? 'show' : 'hide']();
  };
  const draw = () => { const [screen, ...args] = stack[stack.length - 1]; screen(...args); };
  const go = (screen, ...args) => { stack.push([screen, ...args]); draw(); };
  const back = () => { if (stack.length > 1) stack.pop(); draw(); };
  const goHome = () => { stack.length = 0; go(homeScreen); };
  const backButton = () => el('button', {class: 'icon back', 'aria-label': 'Назад', onclick: back}, icon(BACK));
  const bar = (text) => el('header', {class: 'bar'}, backButton(), el('span', {}, text));
  const btn = (text, kind, onclick, props = {}) => el('button', {class: `btn ${kind}`, onclick, ...props}, text);

  // --- Друзья и ссылки ---

  const write = (person) => {
    if (!person.username) {
      toast(`У друга нет @username, открой ваш чат в Telegram: ${person.name}`);
      return;
    }
    const url = `https://t.me/${encodeURIComponent(person.username)}`;
    if (tg) tg.openTelegramLink(url); else window.open(url);
  };
  const shareLink = async () => {
    const {share} = await api('POST', 'invite');
    tg.openTelegramLink(share);
  };
  const invite = act(shareLink);

  /* Фото друзей. Сначала везде цветная буква; пришло фото — встаёт на её место.
     Нет фото или его нельзя показывать — буква остаётся. */
  const photos = new Map(); // id -> картинка, null — фото нет
  const asked = new Set();
  let queue = [];
  const TINTS = 3; // .ava.c0 … .c2
  const fill = (box) => {
    const id = box.dataset.ids.split(' ').find((i) => photos.get(i));
    if (!id || box.firstElementChild) return;
    const img = new Image();
    img.alt = '';
    img.src = photos.get(id);
    box.replaceChildren(img);
  };
  const loadPhotos = async () => {
    while (queue.length) {
      const ids = queue.splice(0, 12);
      try {
        for (const [id, src] of Object.entries(await api('POST', 'photos', {ids}))) photos.set(id, src);
      } catch (error) {
        if (!(error instanceof Failure)) throw error;
        ids.forEach((id) => asked.delete(id)); // спросим на следующем экране
      }
      document.querySelectorAll('.ava').forEach(fill);
    }
  };
  const ava = (people, extra = '') => {
    const box = el('span', {class: `ava c${people[0].id % TINTS} ${extra}`, 'aria-hidden': 'true',
      'data-ids': people.map((p) => p.id).join(' ')}, initial(people[0].name));
    const fresh = people.map((p) => p.id).filter((id) => !asked.has(id));
    fresh.forEach((id) => asked.add(id));
    if (fresh.length) {
      if (!queue.length) setTimeout(loadPhotos);
      queue.push(...fresh);
    }
    fill(box);
    return box;
  };

  const personCard = (p) => el('button', {class: 'person', 'aria-label': `Написать: ${p.name}`, onclick: () => write(p)},
    ava([p]),
    el('b', {}, p.name),
    el('span', {}, el('span', {}, p.ago ? `обновлено ${p.ago}` : 'город скрыт'), p.username && icon(TALK, 20)));

  // --- Новинка: карточка над списком (ADR-50) ---

  const CLOSE = 'M6 6l12 12M18 6L6 18';
  let news = null; // {key, text}; приходит только при открытии карты
  let reported = false;
  /* Ответ не ждём: не дошло — карточка покажется ещё раз. */
  const report = (done) => api('POST', 'news', {key: news.key, done}).catch(() => {});
  const closeNews = () => { report(true); news = null; };
  /* Что делает кнопка. Без записи здесь карточка только рассказывает.
     ready: можно ли показывать на этом телефоне. */
  const NEWS = {
    people: {button: 'Открыть', ready: () => true, open: () => go(privacyScreen)},
    hiding: {button: 'Открыть', ready: () => true, open: () => go(privacyScreen)},
    shortcut: {button: 'Поставить', ready: () => canShortcut(), open: () => go(shortcutScreen)},
  };
  const newsCard = () => {
    const action = news && NEWS[news.key];
    if (!news || (action && !action.ready())) return null;
    if (!reported) { reported = true; report(false); }
    return el('div', {class: 'news'},
      el('p', {}, news.text),
      action && el('button', {class: 'btn small', onclick: () => { closeNews(); action.open(); }}, action.button),
      el('button', {class: 'icon', 'aria-label': 'Закрыть', onclick: () => { closeNews(); draw(); }}, icon(CLOSE, 18)));
  };

  // --- Главная ---

  let picked = null; // ключ выбранной булавки, живёт между перерисовками
  const keyOf = (pin) => pin.id ? `c${pin.id}` : `x${pin.country}`;

  const places = () => {
    const pins = home.pins.map((p) => ({...p, me: false}));
    if (home.city) {
      const same = pins.find((p) => p.id === home.city.id);
      if (same) same.me = true;
      else pins.unshift({...home.city, people: [], me: true});
    }
    return pins;
  };
  const pinView = (p) => {
    const n = p.people.length;
    const others = n ? `, ещё ${count(n, 'свой', 'своих', 'своих')}` : '';
    return {
      lat: p.lat, lon: p.lon, me: p.me, loose: !p.id,
      who: !p.me && [ava(p.people), n > 1 && el('em', {}, String(n))].filter(Boolean),
      text: p.me ? (n ? `+${n}` : 'ты') : n > 1 ? String(n) : initial(p.people[0].name),
      label: p.me ? (n ? `ты и ещё ${n}` : p.name) : p.id ? p.name : `где-то: ${p.country}`,
      aria: p.me ? `${p.name}: ты${others}` : `${p.name || p.country}: ${p.people.map((x) => x.name).join(', ')}`,
    };
  };

  const headline = (pins) => {
    if (!home.friends) return ['На карте', el('br'), home.city ? 'пока только ты' : 'пока никого'];
    const cities = pins.filter((p) => p.id).length;
    return [`${home.friends} ${plural(home.friends, 'свой', 'своих', 'своих')}`, cities > 0 && [',', el('br')],
      cities > 0 && count(cities, 'город', 'города', 'городов')];
  };

  const requestSheet = (request) => {
    const answer = (action) => act(async () => {
      home = await api('POST', `requests/${request.id}`, {action});
      if (action === 'accept') {
        buzz('success');
        const pin = home.pins.find((p) => p.people.some((x) => x.id === request.id));
        picked = pin ? keyOf(pin) : null;
        toast(`Теперь вы друзья: ${request.name}`);
        if (firstFriend()) return;
      }
      draw();
    });
    const rest = home.requests.length - 1;
    return [
      el('div', {class: 'title start'}, ava([request]), el('h2', {}, `${request.name} уже стучится`)),
      el('p', {class: 'note'}, 'Примешь, и вы увидите города друг друга. До этого город не видит никто из вас.',
        request.username && ` Это @${request.username}.`, rest > 0 && ` И ещё ${count(rest, 'заявка', 'заявки', 'заявок')}.`),
      el('div', {class: 'push'},
        btn('Принять', 'red', answer('accept')),
        el('div', {class: 'row'},
          btn('Отклонить', 'plain small', answer('decline')),
          btn('Больше не показывать', 'plain small', answer('block')))),
    ];
  };

  const emptySheet = () => [
    el('h2', {}, 'Воткни первую булавку'),
    el('p', {class: 'note'}, 'Скинь ссылку в чат, где сидят свои. Кто откроет её и нажмёт Start, попросится к тебе на карту.'),
    el('div', {class: 'push'},
      btn('Позвать своих', 'red', invite),
      btn('Добавить по @username', 'plain', () => go(friendScreen))),
  ];

  const citySheet = () => [
    el('h2', {}, 'Где ты сейчас?'),
    el('p', {class: 'note'}, 'Город нужен, чтобы воткнуть твою булавку. Точный адрес не спросим.'),
    el('div', {class: 'push'}, btn('Указать город', 'red', () => go(cityScreen))),
  ];

  /* Своё имя для друга: видит только тот, кто его дал. */
  const namesScreen = (pin) => {
    const inputs = pin.people.map((p) => [p, el('input', {type: 'text', maxlength: 64, autocomplete: 'off',
      value: p.tg ? p.name : '', placeholder: p.tg || p.name})]);
    const save = act(async () => {
      for (const [p, input] of inputs) {
        const alias = input.value.trim();
        if (alias !== (p.tg ? p.name : '')) home = await api('POST', `friends/${p.id}/alias`, {alias});
      }
      buzz('success');
      goHome();
    });
    show([bar('Свои имена'), el('section', {class: 'sheet fill'},
      el('h2', {}, 'Как ты их зовёшь?'),
      el('p', {class: 'note'}, 'Эти имена видишь только ты. Сотри, и вернётся имя из Telegram.'),
      inputs.map(([p, input]) => el('label', {class: 'named'}, ava([p]),
        el('span', {class: 'field'}, el('span', {}, `в Telegram: ${p.tg || p.name}`), input))),
      el('div', {class: 'push'}, btn('Сохранить', 'red', save)))]);
  };

  const placeSheet = (pin) => {
    const people = pin.people.length > 0;
    return [
      el('div', {class: 'title'},
        el('h2', {}, pin.name || pin.country),
        pin.me ? el('button', {class: 'link', onclick: () => go(cityScreen)}, 'ты здесь, сменить')
          : el('span', {class: 'muted'}, pin.id ? pin.country : 'город скрыт')),
      pin.me && home.stale && el('div', {class: 'row'}, btn(`Отмечено ${home.ago}. Я всё ещё здесь`, 'paper small', act(async () => {
        home = await api('POST', 'city/confirm', {city_id: home.city.id});
        buzz('success');
        toast('Отметил, город свежий');
        draw();
      }))),
      people ? el('div', {class: 'people'}, pin.people.map(personCard))
        : el('p', {class: 'note'}, 'Своих здесь пока не видно.',
          home.hidden > 0 && ` ${count(home.hidden, 'друг не показывает', 'друга не показывают', 'друзей не показывают')}, где ${home.hidden === 1 ? 'он' : 'они'}.`),
      people && el('button', {class: 'link own', onclick: () => go(namesScreen, pin)}, 'назвать по-своему'),
      el('div', {class: 'row'},
        btn(home.trips.length ? 'Мои поездки' : 'Еду в город', 'red', () => go(home.trips.length ? tripsScreen : newTripScreen)),
        btn('Позвать друга', '', () => go(friendScreen))),
    ];
  };

  const homeScreen = () => {
    const pins = places();
    let index = pins.findIndex((p) => keyOf(p) === picked);
    if (index < 0) index = pins.findIndex((p) => p.me);
    if (index < 0) index = 0;
    const box = el('div', {role: 'group', 'aria-label': 'Карта: где сейчас друзья'});
    const sheet = el('section', {class: 'sheet'});
    const fill = () => sheet.replaceChildren(...(
      home.requests.length ? requestSheet(home.requests[0]) // заявка важнее новинки
        : !home.city ? citySheet()
          : home.friends ? [newsCard(), ...placeSheet(pins[index])] // без друзей важнее их позвать
            : emptySheet()).filter(Boolean));
    fill();
    show([
      el('header', {class: 'top'}, el('h1', {}, headline(pins)),
        el('button', {class: 'icon', 'aria-label': 'Настройки', onclick: () => go(privacyScreen)}, icon(GEAR))),
      box, sheet]);
    // Без единой булавки показываем карту целиком.
    const view = pins.map(pinView);
    map = new PinMap(box, view.length ? view : [], {
      picked: view.length ? index : -1,
      onPick: (i) => {
        index = i;
        picked = keyOf(pins[i]);
        buzz();
        map.pick(i);
        if (!home.requests.length && home.friends && home.city) fill();
      },
    });
  };

  // --- Выбор города: свой и для поездки ---

  const cityPicker = (label, onChoose) => {
    const list = el('div', {class: 'list'});
    let timer, last = '';
    const search = async (text) => {
      last = text;
      if (text.length < 2) { list.replaceChildren(); return; }
      try {
        const {cities} = await api('POST', 'cities', {q: text});
        if (last !== text) return; // пришёл ответ на старый запрос
        list.replaceChildren(...cities.map((c) => el('button', {type: 'button', onclick: (e) => onChoose(c, e)},
          el('span', {}, c.name), el('span', {class: 'muted'}, c.country))));
        if (!cities.length) list.replaceChildren(el('p', {class: 'note'}, 'Не нашёл такого города. Попробуй по-английски.'));
      } catch (error) {
        toast(error.message);
      }
    };
    const input = el('input', {type: 'text', autocomplete: 'off', autocapitalize: 'words', enterkeyhint: 'search',
      maxlength: 60, placeholder: 'Например, Хайфа',
      oninput: () => { clearTimeout(timer); timer = setTimeout(() => search(input.value.trim()), 250); }});
    return {input, list, field: el('label', {class: 'field'}, el('span', {}, label), input)};
  };

  const cityScreen = () => {
    const {input, list, field} = cityPicker('твой город', (city, event) => act(async () => {
      home = await api('POST', 'city', {city_id: city.id});
      picked = null;
      buzz('success');
      toast(`Булавка в городе ${city.name}`);
      goHome();
    })(event));
    show([bar('Моя булавка'), el('section', {class: 'sheet fill'},
      el('h2', {}, 'Где ты сейчас?'), field, list)]);
    input.focus();
  };

  // --- Позвать друга ---

  const friendScreen = () => {
    const input = el('input', {type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false',
      maxlength: 40, placeholder: '@username', enterkeyhint: 'send'});
    const send = act(async () => {
      const username = input.value.trim();
      if (username.replace('@', '').length < 3) { toast('Напиши @username друга'); return; }
      const {result, text} = await api('POST', 'friends', {username});
      buzz(result === 'sent' || result === 'auto_mutual' ? 'success' : 'warning');
      toast(text);
      input.value = '';
      if (result === 'auto_mutual') { home = await api('GET', 'home'); goHome(); }
    });
    const form = el('form', {onsubmit: (e) => { e.preventDefault(); send(); }, class: 'push'},
      el('label', {class: 'field'}, el('span', {}, 'если друг уже в боте, добавь по @username'), input),
      el('button', {class: 'btn', type: 'submit'}, 'Отправить заявку'));
    show([bar('Позвать друга'), el('section', {class: 'sheet fill'},
      el('h2', {}, 'Кого ещё раскидало?'),
      el('p', {class: 'note'}, 'Скинь ссылку в чат, где сидят свои. Кто откроет её и нажмёт Start, попросится к тебе на карту.'),
      btn('Отправить ссылку', 'red', invite), form)]);
  };

  // --- Ярлык на домашнем экране ---

  /* Ярлык ставит сам Telegram: на Android своим окном, на айфоне через страницу
     в браузере. Открывает он «главное приложение» бота, поэтому без настройки
     в @BotFather сервер отвечает shortcut: false, и ярлык мы не предлагаем. */
  let shortcut = null; // unknown | missed | added | unsupported; null — нельзя или ещё не знаем
  const iphone = Boolean(tg) && tg.platform === 'ios';
  const canShortcut = () => shortcut === 'unknown' || shortcut === 'missed';
  const checkShortcut = () => {
    if (!home.shortcut || !can('8.0') || !(iphone || /^android/.test(tg.platform))) return;
    tg.checkHomeScreenStatus((status) => {
      shortcut = status;
      if (news && news.key === 'shortcut' && status === 'added') closeNews(); // уже стоит
      offerShortcut();
    });
  };
  /* Ответ телефона приходит, когда карта уже открыта: дорисовываем карточку,
     а по кнопке из чата (?go=shortcut) сразу открываем экран ярлыка. */
  let wanted = new URLSearchParams(location.search).get('go') === 'shortcut';
  const offerShortcut = () => {
    if (!canShortcut() || stack.length !== 1 || stack[0][0] !== homeScreen) return;
    if (wanted) { wanted = false; go(shortcutScreen); } else if (news) draw();
  };

  // --- Первый вход (Этап 16) ---

  const {pin, ghost, head, scene, homescreen, confetti, COLORS} = window.Faces;

  /* Метка «ждёт первого друга» лежит в самом телефоне: серверу она не нужна. */
  const flag = (name) => {
    const key = `${name}:${(tg && tg.initDataUnsafe && tg.initDataUnsafe.user || {}).id || 0}`;
    return (value) => {
      try {
        if (value === undefined) return localStorage.getItem(key) === '1';
        if (value) localStorage.setItem(key, '1'); else localStorage.removeItem(key);
      } catch (error) { /* хранилище закрыто: обойдёмся без праздника */ }
      return false;
    };
  };
  const waiting = flag('waiting');
  const offered = flag('shortcut'); // ярлык в онбординге предлагаем один раз

  /* Последний шаг, про ярлык, есть не у всех: см. canShortcut. */
  const dots = (step) => {
    const total = canShortcut() || step > 3 ? 4 : 3;
    return el('div', {class: 'dots', role: 'img', 'aria-label': `Шаг ${step} из ${total}`},
      Array.from({length: total}, (_, i) => el('i', {class: i + 1 === step ? 'now' : i + 1 < step ? 'done' : ''})));
  };
  const hero = (step, title, ...rest) => el('header', {class: 'hero'},
    stack.length > 1 && backButton(),
    step > 0 && dots(step),
    el('h1', {}, title), rest);
  const stage = (...parts) => el('div', {class: 'stage'}, scene(390, 380, ...parts));

  const helloScreen = () => {
    const look = home.friends > 0 || home.requests.length > 0;
    const foot = el('div', {class: 'foot'},
      btn('Воткнуть свою булавку', '', () => go(firstCityScreen)),
      look && btn('Сначала посмотреть карту', 'plain small', goHome));
    if (home.asked) {
      show([hero(0, ['Тебя уже', el('br'), 'ждут на карте'],
        el('p', {}, 'Заявка в друзья ушла. Её подтвердят, и вы увидите города друг друга.')),
      stage(pin(130, 370, 70, 'pink', {lean: -14, look: [1, -.1], mood: 'big'}),
        pin(268, 370, 70, 'yellow', {lean: 14, look: [-1, -.1], mood: 'big', delay: 1.6})), foot], 'onb', COLORS.sky, COLORS.sky);
      return;
    }
    show([el('div', {class: 'on-red'}, hero(0, ['Всех раскидало.', el('br'), 'Кто теперь где?'],
      el('p', {}, 'Покажу, в каких городах сейчас твои друзья.'))),
    stage(pin(62, 225, 34, 'sky', {lean: -14, look: [1, .2], needle: 'dark'}),
      pin(330, 185, 40, 'pink', {lean: 16, look: [-1, .2], needle: 'dark', delay: 1}),
      pin(312, 365, 30, 'sky', {lean: -10, look: [-1, -.6], needle: 'dark', delay: 2}),
      pin(76, 375, 26, 'pink', {lean: 8, look: [1, -.8], needle: 'dark', delay: .5}),
      pin(188, 372, 78, 'yellow', {lean: 16, look: [1, -.8], delay: 1.6})), foot], 'onb', COLORS.red, COLORS.red);
  };

  const firstCityScreen = () => {
    const {input, list, field} = cityPicker('Только город. Улицу не спрашиваю.', (city, event) => act(async () => {
      home = await api('POST', 'city', {city_id: city.id});
      picked = null;
      buzz('success');
      stack.length = 0;
      go(landedScreen);
    })(event));
    show([hero(1, ['Где ты', el('br'), 'сейчас?'], field), el('div', {class: 'found'}, list),
      stage(pin(196, 376, 104, 'red', {lean: 24, look: [-.5, -1], length: 2.3}))], 'onb', COLORS.yellow, COLORS.yellow);
    input.addEventListener('focus', () => window.scrollTo(0, 0));
  };

  const party = (pins, options, ...sheet) => {
    const box = el('div', {role: 'img', 'aria-label': 'Карта с булавками'});
    show([el('div', {class: 'party'}, box), el('section', {class: 'sheet'}, sheet)], 'onb');
    map = new PinMap(box, pins, {still: true, ...options});
    box.querySelector('.needles').before(confetti()); // за булавками, чтобы не закрывать лица
    box.querySelectorAll('.pin').forEach((n) => { n.tabIndex = -1; });
  };

  const landedScreen = () => {
    const tabs = el('div', {class: 'tabs'});
    const fill = () => tabs.replaceChildren(...[['city', 'Город'], ['country', 'Страну'], ['none', 'Ничего']].map(([value, text]) =>
      el('button', {'aria-pressed': String(home.settings.see === value), onclick: act(async () => {
        Object.assign(home.settings, await api('POST', 'settings', {see: value}));
        buzz();
        fill();
      })}, text)));
    fill();
    const next = () => {
      if (home.requests.length) finish();
      else if (home.friends) go(friendsScreen);
      else go(inviteScreen);
    };
    party([{...home.city, me: true, label: home.city.name, face: head('yellow', [.3, 1])}], {size: 104, near: 10, top: 70},
      home.friends || home.requests.length ? null : dots(2),
      el('h1', {}, `${home.city.name}, есть!`),
      el('p', {class: 'note'}, 'Что показывать друзьям?'), tabs,
      el('p', {class: 'muted'}, 'Видят только взаимные друзья. Поменять можно в любой момент.'),
      btn('Дальше', 'red', next));
  };

  const inviteScreen = (sent = false) => {
    const done = () => { waiting(true); finish(); };
    const send = act(async () => {
      await shareLink();
      stack[stack.length - 1] = [inviteScreen, true];
      waiting(true);
      draw();
    });
    const [title, text] = sent
      ? [['Теперь ждём', el('br'), 'своих'], 'Друг нажмёт Start, и бот пришлёт тебе заявку. Подтвердишь, и друг появится на карте.']
      : home.asked
        ? [['Пока ждём', el('br'), 'ответа'], 'Заявка в друзья уже ушла. А пока скинь ссылку ещё двум-трём своим.']
        : [['В одиночку', el('br'), 'тут пусто'], 'Скинь ссылку двум-трём своим. Они нажмут Start, ты подтвердишь.'];
    show([hero(3, title, el('p', {}, text)),
      stage(pin(192, 370, 66, 'yellow', {lean: 8, look: [-1, .1], mood: sent || home.asked ? 'smile' : 'sad'}),
        ghost(66, 335, 34, -8), ghost(330, 325, 34, 8), ghost(288, 175, 26, 6)),
      el('div', {class: 'foot'},
        sent ? btn('Открыть карту', '', done) : btn('Отправить ссылку', '', send),
        sent ? btn('Отправить ещё', 'plain small', send) : btn('Другие способы', 'plain small', () => go(friendScreen)),
        !sent && btn('Потом', 'plain small', done))], 'onb', COLORS.pink, COLORS.pink);
  };

  const friendsScreen = () => {
    waiting(false);
    const colors = ['pink', 'sky', 'yellow'];
    const spots = places();
    const cities = spots.filter((p) => p.id).length;
    // Больше шести лиц на экран не помещается: остальные ждут на самой карте.
    const pins = [...spots].sort((a, b) => b.me - a.me).slice(0, 6).map((p, i) => {
      const [one] = p.people;
      const who = p.me ? (one ? `ты и ещё ${p.people.length}` : 'ты') : p.people.length > 1 ? count(p.people.length, 'свой', 'своих', 'своих') : one.name;
      return {...p, loose: false, label: `${who}, ${p.name || p.country}`, face: head(p.me ? 'yellow' : colors[i % 2], [i % 2 ? -.8 : .8, .3])};
    });
    party(pins, {size: 62, near: 9, top: 40},
      el('h1', {}, 'Вот теперь', el('br'), 'не пусто'),
      el('p', {class: 'note'}, `${count(home.friends, 'свой', 'своих', 'своих')}, ${count(cities, 'город', 'города', 'городов')}. Соберёшься в поездку, подскажу, с кем пересечься.`),
      btn('Открыть карту', 'red', finish));
  };

  /* Конец онбординга: один раз предложить ярлык, потом карта. */
  const finish = () => {
    if (!canShortcut() || offered()) { goHome(); return; }
    offered(true);
    go(shortcutScreen, 4);
  };
  const shortcutScreen = (step = 0, asked = false) => {
    const leave = step ? goHome : back;
    const add = () => {
      tg.addToHomeScreen(); // сразу по нажатию: Android ждёт касания не дольше 10 секунд
      stack[stack.length - 1] = [shortcutScreen, step, true];
      draw(); // отказ телефона Telegram не сообщает, поэтому выход и повтор всегда под рукой
    };
    const text = iphone
      ? 'Откроется браузер. Нажми там «Поделиться» и выбери «На экран „Домой“».'
      : 'Телефон спросит, добавить ли ярлык. Соглашайся.';
    show([hero(step, ['Карта в одно', el('br'), 'касание'],
      el('p', {}, 'Поставь Раскидало на экран телефона, и искать чат не придётся.'),
      el('p', {}, text)),
    stage(...homescreen()),
    el('div', {class: 'foot'},
      asked ? btn(step ? 'Открыть карту' : 'Готово', '', leave) : btn('Добавить ярлык', '', add),
      asked ? btn('Добавить ещё раз', 'plain small', add) : btn(step ? 'Потом' : 'Не сейчас', 'plain small', leave))],
    'onb', COLORS.sky, COLORS.sky);
  };
  const shortcutAdded = () => {
    shortcut = 'added';
    buzz('success');
    toast('Ярлык на экране');
    const [screen, step] = stack[stack.length - 1] || [];
    if (screen === shortcutScreen) (step ? goHome : back)();
  };

  const firstFriend = () => {
    if (!home.friends || !home.city || !waiting()) return false;
    stack.length = 0;
    go(friendsScreen);
    return true;
  };
  const begin = () => {
    if (!home.city) { stack.length = 0; go(helloScreen); } else if (!firstFriend()) goHome();
  };
  // Вернулись в открытую карту: город могли указать и в чате.
  const resume = () => {
    const [screen] = stack[0];
    if (screen === helloScreen ? home.city : screen === homeScreen) begin();
  };

  // --- Поездки ---

  const tripsScreen = () => show([bar('Мои поездки'), el('section', {class: 'sheet fill'},
    el('h2', {}, 'Куда едешь'),
    el('div', {class: 'list'}, home.trips.map((t) => el('button', {
      onclick: act(async () => go(tripScreen, await api('GET', `trips/${t.id}`)))},
    el('span', {}, t.city), el('span', {class: 'muted more'}, t.dates, icon(NEXT, 18))))),
    el('div', {class: 'push'}, btn('Ещё одна поездка', 'red', () => go(newTripScreen))))]);

  const newTripScreen = () => {
    let city = null;
    const picker = cityPicker('город', (chosen) => {
      city = chosen;
      picker.input.value = chosen.name;
      picker.list.replaceChildren();
      picker.input.blur();
      buzz();
    });
    picker.input.addEventListener('input', () => { city = null; });
    const end = addDays(home.today, home.ahead_days);
    const first = el('input', {type: 'date', min: home.today, max: end, value: addDays(home.today, 7)});
    const last = el('input', {type: 'date', min: home.today, max: addDays(end, 180), value: addDays(home.today, 9)});
    first.addEventListener('change', () => { if (first.value && last.value < first.value) last.value = first.value; });
    const create = act(async () => {
      if (!city) { toast('Выбери город из списка'); picker.input.focus(); return; }
      const ticket = await api('POST', 'trips', {city_id: city.id, first: first.value, last: last.value});
      buzz('success');
      home = await api('GET', 'home');
      stack.length = 0;
      stack.push([homeScreen]);
      go(tripScreen, ticket);
    });
    show([bar('Еду в город'), el('section', {class: 'sheet fill'},
      el('h2', {}, 'Куда и когда?'),
      picker.field, picker.list,
      el('div', {class: 'dates'},
        el('label', {class: 'field'}, el('span', {}, 'туда'), first),
        el('label', {class: 'field'}, el('span', {}, 'обратно'), last)),
      el('p', {class: 'muted'}, 'Поездку увидят только взаимные друзья, и ровно столько, сколько ты показываешь в настройках.'),
      el('div', {class: 'push'}, btn('Кто там из своих?', 'red', create)))]);
  };

  const folk = (p) => el('button', {class: `folk ${p.badge === 'едет тоже' ? 'hot' : ''}`,
    'aria-label': `Написать: ${p.name}`, onclick: () => write(p)},
  ava([p]), el('span', {}, el('b', {}, p.name), ' ', el('small', {}, p.detail)), el('i', {}, p.badge));

  const tripScreen = (t) => {
    const fact = (name, value) => el('div', {}, el('small', {}, name), el('span', {class: 'big'}, value));
    const title = el('h1', {}, t.to);
    // Длинное слово не переносим: «Санкт-Петербург» должен влезть целиком.
    const longest = Math.max(...t.to.split(/[\s-]/).map((w) => w.length));
    title.style.fontSize = `${Math.min(50, Math.floor((root.clientWidth - 72) * 1.12 / longest))}px`;
    let people;
    if (t.people.length) {
      people = [el('h2', {}, 'Там будут свои'), t.people.map(folk)];
    } else if (t.nearest) {
      people = [el('h2', {}, 'В этом городе своих не видно'), folk(t.nearest)];
    } else {
      people = [el('h2', {}, t.friends ? 'Своих там пока не видно' : 'Своих пока нет'),
        el('p', {class: 'note'}, t.friends ? 'Появится кто-то рядом, бот напишет.' : 'Перешли билет в чат, и свои подтянутся.')];
    }
    const tell = act(async () => {
      const {sent, total} = await api('POST', `trips/${t.id}/tell`);
      buzz('success');
      toast(sent === total ? `Сказал своим: ${sent}` : `Сказал своим: ${sent} из ${total}`);
      Object.assign(t, {told: true, can_tell: false});
      draw();
    });
    const share = act(async () => {
      const {prepared_id: id} = await api('POST', `trips/${t.id}/share`);
      if (id && can('8.0')) tg.shareMessage(id);
      else toast('Билет лежит в чате с ботом, перешли его своим');
    });
    let sure = false;
    const drop = el('button', {class: 'drop', onclick: (event) => {
      if (!sure) { sure = true; drop.textContent = 'Точно отменить?'; return; }
      act(async () => {
        home = await api('DELETE', `trips/${t.id}`);
        toast(t.told ? 'Поездка отменена. Друзьям я об этом не пишу, лучше скажи им лично' : 'Поездка отменена');
        goHome();
      })(event);
    }}, 'Отменить поездку');
    show([bar('Твоя поездка'), el('div', {class: 'trip'},
      el('article', {class: 'ticket'},
        el('div', {class: 'stub'},
          el('div', {class: 'brand'}, el('b', {}, 'RASKIDALO'), el('small', {}, 'билет к своим')),
          t.from && [el('small', {}, 'откуда'), el('div', {class: 'big from'}, t.from)],
          el('small', {}, 'куда'), title,
          el('div', {class: 'facts'},
            fact('когда', t.first === t.last ? shortDate(t.first)
              : t.first.slice(5, 7) === t.last.slice(5, 7) ? `${t.first.slice(8)}–${shortDate(t.last)}`
                : `${shortDate(t.first)}–${shortDate(t.last)}`),
            fact('дней', String(t.days)),
            t.km != null && fact('ради своих', `${t.km.toLocaleString('ru-RU')} км`))),
        el('div', {class: 'tear', 'aria-hidden': 'true'}),
        el('div', {class: 'folks'}, people)),
      t.hidden && el('p', {class: 'on-red small'}, 'Поездку сейчас никто не видит: так стоит в настройках.'),
      el('div', {class: 'two'},
        (t.can_tell || t.told) && btn(t.told ? 'Уже сказал' : 'Сказать им', '', tell, {disabled: t.told}),
        btn('Переслать билет', 'white', share)),
      drop)]);
  };

  // --- Приватность ---

  const privacyScreen = () => {
    const s = home.settings;
    const set = (field, value, shown = {[field]: value}) => act(async () => {
      Object.assign(s, shown); // сразу, чтобы переключатель не залипал
      draw();
      buzz();
      try {
        Object.assign(s, await api('POST', 'settings', {[field]: value}));
        if (stack[stack.length - 1][0] === privacyScreen) draw(); // срок невидимки знает только сервер
      } catch (error) {
        home = await api('GET', 'home').catch(() => home);
        draw();
        throw error;
      }
    });
    const hidden = s.invisible_mode || s.see === 'none';
    const seen = !home.city ? 'Город ещё не указан'
      : hidden ? 'Друзья не видят, где ты'
        : s.see === 'country' ? `Друзья видят: ${home.city.country}, город скрыт`
          : `Друзья видят: ${home.city.name}, ${home.city.country}`;
    const hide = (term) => set('hide', term, {invisible_mode: true, invisible_until: term === 'forever' ? null : '…'});
    const toggle = (field, title, hint, onclick = set(field, !s[field])) => el('button', {class: 'switch', role: 'switch', 'aria-checked': String(s[field]),
      onclick},
    el('span', {}, el('b', {}, title), el('small', {}, hint)), el('i'));
    const box = el('div', {role: 'img', 'aria-label': seen});
    const scroll = root.querySelector('.sheet.tall');
    const offset = scroll ? scroll.scrollTop : 0;
    const sheet = el('section', {class: 'sheet tall'},
      el('h1', {style: 'font-size:22px'}, 'Что видят друзья'),
      el('div', {class: `tabs ${s.invisible_mode ? 'off' : ''}`}, [['city', 'Город'], ['country', 'Страну'], ['none', 'Ничего']].map(([value, text]) =>
        el('button', {'aria-pressed': String(s.see === value), onclick: set('see', value)}, text))),
      el('p', {class: 'muted'}, s.invisible_mode ? 'Пока включена невидимка, друзья не видят ничего.' : 'Точный адрес не видит никто. Мы его и сами не знаем.'),
      el('div', {},
        // Одно нажатие прячет на день, насовсем — второе: город чаще забывают открыть, чем скрыть.
        toggle('invisible_mode', 'Невидимка', !s.invisible_mode ? 'вытащить булавку на день или дольше'
          : s.invisible_until === '…' ? 'включаю…' : s.invisible_until ? `до ${s.invisible_until}, потом выключится сама` : 'пока не выключишь',
        s.invisible_mode ? set('invisible_mode', false, {invisible_mode: false, invisible_until: null}) : hide('day')),
        s.invisible_mode && el('div', {class: 'tabs terms', role: 'group', 'aria-label': 'На сколько спрятаться'},
          el('button', {onclick: hide('day')}, 'На день'),
          el('button', {onclick: hide('week')}, 'На неделю'),
          el('button', {onclick: hide('forever'), 'aria-pressed': String(!s.invisible_until)}, 'Насовсем')),
        toggle('notify_nearby', 'Друг в моём городе', 'сообщать нам обоим'),
        toggle('ask_city', 'Спрашивать, где я', 'раз в месяц, без фанатизма'),
        toggle('findable', 'Меня можно найти', 'по @username и в контактах Telegram'),
        toggle('show_photo', 'Показывать моё фото', 'своим и тем, кому шлёшь заявку'),
        toggle('send_news', 'Новости бота', 'изредка и без звука'),
        canShortcut() && el('button', {class: 'switch', onclick: () => go(shortcutScreen)},
          el('span', {}, el('b', {}, 'Ярлык на экран телефона'), el('small', {}, 'открывать карту, не заходя в чат')), icon(NEXT))));
    show([el('div', {class: 'preview'}, backButton(), el('div', {class: 'seen'}, seen), box), sheet]);
    sheet.scrollTop = offset;
    if (home.city) {
      map = new PinMap(box, [{...home.city, me: true, loose: s.see === 'country', text: 'ты', label: ''}], {still: true, near: 14, top: 70});
      if (hidden) box.querySelectorAll('.pin,.needles').forEach((n) => { n.style.display = 'none'; });
      box.querySelectorAll('.pin').forEach((n) => { n.tabIndex = -1; });
      box.querySelectorAll('.label').forEach((n) => n.remove());
    }
  };

  // --- Запуск ---

  const stop = (title, text, button, onclick) => show([el('header', {class: 'top'}, el('h1', {}, 'Раскидало')),
    el('section', {class: 'sheet fill'}, el('h2', {}, title), el('p', {class: 'note'}, text),
      button && el('div', {class: 'push'}, btn(button, 'red', onclick)))]);

  const load = async () => {
    try {
      home = await api('GET', 'home?open=1');
      news = home.news || null;
      checkShortcut();
      begin();
      offerShortcut();
    } catch (error) {
      if (!(error instanceof Failure)) throw error;
      if (error.code === 'start') stop('Сначала нажми Start', 'Закрой карту и нажми Start в чате с ботом. Потом возвращайся.', 'Закрыть', () => tg.close());
      else if (error.code === 'auth') stop('Карта живёт в Telegram', 'Открой её кнопкой «Карта» в чате с ботом.');
      else stop('Не получилось', error.message, 'Попробовать ещё раз', load);
    }
  };

  if (tg) {
    tg.ready();
    tg.expand();
    if (can('6.1')) {
      tg.BackButton.onClick(back);
    }
    if (can('8.0')) tg.onEvent('homeScreenAdded', shortcutAdded);
    if (can('7.7')) tg.disableVerticalSwipes(); // иначе карта закрывается, когда её тянут вниз
  }
  // Вернулся в карту спустя время: на главной освежаем данные.
  let left = Date.now();
  document.addEventListener('visibilitychange', async () => {
    if (document.hidden) { left = Date.now(); return; }
    if (!home || stack.length !== 1 || Date.now() - left < 60000) return;
    try { home = await api('GET', 'home'); if (stack.length === 1) resume(); } catch (error) { /* останется прежняя карта */ }
  });
  load();
})();
