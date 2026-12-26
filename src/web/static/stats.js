'use strict';
(() => {
  const tg = window.Telegram && window.Telegram.WebApp;
  const root = document.getElementById('stats');
  const tip = document.getElementById('tip');

  /* Весь текст через textContent: метку в ссылке может написать кто угодно. */
  const el = (tag, props = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null) continue;
      if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (key === 'style') node.style.cssText = value;
      else if (key === 'tip') node.dataset.tip = value;
      else node.setAttribute(key, value);
    }
    node.append(...children.flat(3).filter((c) => c != null));
    return node;
  };
  const num = (n) => n.toLocaleString('ru-RU');
  const part = (n, of) => (of ? Math.round((n / of) * 100) + '%' : '–');
  const day = (iso) => `${iso.slice(8)}.${iso.slice(5, 7)}`;

  // Подсказка: наведение мышью, касание или фокус с клавиатуры.
  const showTip = (event) => {
    const mark = event.target.closest && event.target.closest('[data-tip]');
    tip.hidden = !mark;
    if (!mark) return;
    tip.textContent = mark.dataset.tip;
    const box = mark.getBoundingClientRect();
    tip.style.left = Math.max(8, Math.min(box.left + box.width / 2 - tip.offsetWidth / 2,
      innerWidth - tip.offsetWidth - 8)) + 'px';
    tip.style.top = Math.max(8, box.top - tip.offsetHeight - 6) + 'px';
  };
  for (const kind of ['pointerover', 'click', 'focusin']) document.addEventListener(kind, showTip);
  document.addEventListener('scroll', () => { tip.hidden = true; }, {passive: true});

  const card = (title, note, ...body) => el('section', {class: 'card'},
    el('h2', {}, title), note ? el('p', {class: 'note'}, note) : null, body);
  const table = (heads, rows) => el('div', {class: 'scroll'}, el('table', {},
    el('thead', {}, el('tr', {}, heads.map((h) => (h instanceof Node ? h : el('th', {scope: 'col'}, h))))),
    el('tbody', {}, rows.map((row) => el('tr', {}, row.map((cell) =>
      cell instanceof Node ? cell : el('td', {}, String(cell))))))));
  const asTable = (heads, rows) => el('details', {}, el('summary', {}, 'Показать таблицей'), table(heads, rows));

  /* Столбики. items: {name, tip, parts: [[число, цвет]]}; подписаны последний и самый высокий. */
  const columns = (items, step = 1) => {
    const every = step === 1;
    const totals = items.map((item) => item.parts.reduce((sum, [n]) => sum + n, 0));
    const top = Math.max(1, ...totals);
    const best = totals.indexOf(Math.max(...totals));
    return [
      el('div', {class: 'cols'}, items.map((item, i) => {
        const parts = item.parts.filter(([n]) => n);
        return el('div', {class: 'col', tip: item.tip, tabindex: 0, 'aria-label': item.tip},
          every || i === best || i === items.length - 1 ? el('em', {}, num(totals[i])) : null,
          parts.map(([n, color], k) => el('i', {class: k ? null : 'end',
            style: `height:${Math.max(2, (n / top) * 118)}px;background:${color}`})));
      })),
      el('div', {class: step > 1 ? 'names sparse' : 'names'}, items.map((item, i) =>
        el('span', {}, (items.length - 1 - i) % step === 0 ? item.name : ''))),
    ];
  };
  const bars = (items) => {
    const top = Math.max(1, ...items.map((item) => item.n));
    return el('div', {class: 'meters'}, items.map((item) =>
      el('div', {class: 'meter', tip: item.tip, tabindex: 0}, el('span', {}, item.name), el('b', {}, num(item.n)),
        el('span', {}, el('i', {style: `width:${(item.n / top) * 100}%`})))));
  };

  const GROUPS = [
    ['links', 'По ссылке с меткой', 'var(--links)'],
    ['other', 'Без метки', 'var(--other)'],
    ['friends', 'Позвали друзья', 'var(--friends)'],
  ];

  const tile = (label, value, note, main) => el('div', {class: main ? 'tile main' : 'tile'},
    el('span', {}, label), el('b', {}, num(value)), el('small', {}, note));
  const nowTiles = (live) => el('div', {class: 'tiles'},
    tile('Зарегистрировано сейчас', live.people, 'Вместе с тобой. Обновляется само', true),
    tile('Сейчас в боте', live.online, 'были за 15 минут'),
    tile('Новых за час', live.new_hour, `${num(live.new_day)} за сутки`),
    tile('Заходили за сутки', live.active_day, `${part(live.active_day, live.people - 1)} от всех`),
    tile('Ушли за сутки', live.left_day, 'удалились или заблокировали'));
  const tiles = ({now, friends}) => el('div', {class: 'tiles four'},
    tile('Живых кругов', now.circles, '2+ друга, заходили за 30 дней'),
    tile('Заходили за 7 дней', now.active_week, `${part(now.active_week, now.people)} от всех`),
    tile('Заходили за 30 дней', now.active_month, `${part(now.active_month, now.people)} от всех`),
    tile('Друзей в среднем', friends.average, `медиана ${num(friends.median)}, у кого есть город`));

  /* Новые и активные: rows — [{name, full, new, active}], step — через сколько подписывать. */
  const growth = (title, note, rows, step) => card(title, note,
    el('div', {class: 'legend'}, GROUPS.map(([, name, color]) =>
      el('span', {}, el('i', {style: `background:${color}`}), name))),
    columns(rows.map((r) => ({
      name: r.name,
      parts: GROUPS.map(([key, , color]) => [r.new[key], color]),
      tip: `${r.full}\n` + GROUPS.map(([key, name]) => `${name}: ${r.new[key]}`).join('\n'),
    })), step),
    asTable(['Когда', ...GROUPS.map(([, name]) => name)],
      rows.map((r) => [r.full, ...GROUPS.map(([key]) => r.new[key])])));
  const activity = (title, note, rows, step) => card(title, note,
    columns(rows.map((r) => ({name: r.name, parts: [[r.active, 'var(--links)']],
      tip: `${r.full}\nЗаходили: ${r.active}`})), step),
    asTable(['Когда', 'Заходили'], rows.map((r) => [r.full, r.active])));

  const byHours = (live) => {
    const rows = live.hours.map((h) => {
      const hour = new Date(h.at).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
      return {...h, name: hour, full: `С ${hour}`};
    });
    return [growth('Новые люди по часам', 'Последние сутки, крайний столбик — текущий час.', rows, 6),
      activity('Кто заходил, по часам', 'Сколько разных людей было в каждом часе.', rows, 6)];
  };
  const byDays = ({daily, full_since: since}) => {
    const rows = daily.map((d) => ({...d, name: day(d.day), full: day(d.day)}));
    return [growth('Новые люди по дням', 'Последние 30 дней, крайний столбик — сегодня.', rows, 7),
      activity('Кто заходил, по дням', since ? `Любое действие считаем с ${day(since)}, раньше — только важные.`
        : 'Пока считаем только важные действия.', rows, 7)];
  };

  const HEAT = ['#EAF2FC', '#CBDFF7', '#9CC3EF', '#5E9BE3', '#2A78D6'];
  const cohorts = ({cohorts: rows}) => {
    const width = Math.max(1, ...rows.map((r) => r.back.length));
    return card('Возвращаются ли', 'Какая доля пришедших за неделю снова зашла через 1, 2, 3… недели. Клетка появляется, когда неделя прошла у всех.',
      table(['С', 'Людей', ...Array.from({length: width}, (_, i) => el('th', {scope: 'col', class: 'heat'}, String(i + 1)))], rows.map((r) => [
        day(r.week), r.size,
        ...Array.from({length: width}, (_, i) => {
          if (i >= r.back.length) return el('td', {class: 'heat'}, '');
          const share = r.back[i] / r.size;
          const step = Math.min(4, Math.floor(share * 5));
          return el('td', {class: 'heat', tip: `${r.back[i]} из ${r.size}`, tabindex: 0,
            style: `background:${HEAT[step]};color:${step > 3 ? '#fff' : 'var(--ink)'}`}, part(r.back[i], r.size));
        }),
      ])));
  };

  const circle = ({friends, now}) => card('Сколько у людей друзей', `Среди ${num(friends.of)} с городом. Ты как друг не считаешься.`,
    columns(friends.spread.map((s) => ({name: s.name, parts: [[s.people, 'var(--links)']],
      tip: `Друзей ${s.name}: ${s.people} чел.`}))),
    table(['Приглашения', ''], [
      ['Позвали кого-то сами', `${num(now.inviters)} (${part(now.inviters, now.people)})`],
      ['Пришли от друзей', `${num(now.by_invite)} (${part(now.by_invite, now.people)})`],
      ['Удалили аккаунт', num(now.deleted)],
      ['Заблокировали бота', num(now.blocked)],
    ]));

  const funnel = ({funnel: f}) => {
    const steps = [['Нажали Start', f.came], ['Указали город', f.city],
      ['Есть взаимный друг', f.friend], ['Увидели, где друг', f.saw]];
    return card('Путь новичка', 'Что сделали те, кто пришёл за период.',
      bars(steps.map(([name, n], i) => ({n, name: i ? `${name}, ${part(n, f.came)}` : name,
        tip: i ? `${part(n, steps[i - 1][1])} от предыдущего шага` : 'Все, кто пришёл'}))),
      el('p', {class: 'note'}, f.back_of
        ? `Зашли снова через неделю или позже: ${f.back} из ${f.back_of} (${part(f.back, f.back_of)}).`
        : 'О возвращении пока рано судить: неделя ещё ни у кого не прошла.'));
  };

  const sources = ({sources: rows}) => card('Откуда пришли',
    'Главное здесь не «пришли», а сколько дошло до друга и вернулось через неделю.',
    rows.length ? table(['Источник', 'Пришли', 'Город', 'Друг', 'Вернулись'], rows.map((r) => [
      (r.link ? 'Метка ' : '') + r.name, num(r.came), part(r.city, r.came), part(r.friend, r.came),
      r.back_of ? `${r.back} из ${r.back_of}` : 'рано',
    ])) : el('p', {}, 'За этот период никто не пришёл.'));

  const maker = ({bot}) => {
    const url = el('p', {class: 'url'});
    const input = el('input', {placeholder: 'например, vk_post1', maxlength: 60, autocapitalize: 'off',
      autocomplete: 'off', spellcheck: 'false', 'aria-label': 'Метка'});
    const link = () => `https://t.me/${bot}?start=src_${input.value.toLowerCase()}`;
    const button = el('button', {class: 'btn', disabled: '', onclick: async () => {
      try {
        await navigator.clipboard.writeText(link());
        toast('Ссылка скопирована');
      } catch (error) {
        toast('Не скопировалось. Выдели ссылку сам.');
      }
    }}, 'Скопировать');
    input.addEventListener('input', () => {
      const good = /^[a-z0-9_-]+$/i.test(input.value);
      button.disabled = !good;
      url.textContent = good ? link() : input.value ? 'Только латиница, цифры, «_» и «-».' : '';
    });
    return card('Ссылка для поста', 'Своя метка на каждый пост или площадку. Потом она появится в таблице «Откуда пришли».',
      el('div', {class: 'maker'}, input, button), url);
  };
  let toastTimer;
  const toast = (text) => {
    const box = document.getElementById('toast');
    box.textContent = text;
    box.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => box.classList.remove('show'), 3000);
  };

  const features = ({features: rows}) => card('Чем пользуются', 'Сколько разных людей сделали это за период.',
    bars(rows.map((r) => ({name: r.name, n: r.people, tip: `${r.people} чел., ${r.times} раз`}))));

  const load = async (path) => {
    let response, data;
    try {
      response = await fetch('/api/stats' + path, {headers: {Authorization: 'tma ' + (tg ? tg.initData : '')}});
      data = await response.json();
    } catch (error) {
      throw new Error('Нет связи. Попробую ещё раз.');
    }
    if (!response.ok) throw new Error(data.text);
    return data;
  };
  const loadAll = (days) => load(`?days=${days}&tz=${-new Date().getTimezoneOffset()}`);

  let chosen = 0;
  const nowBox = el('div', {class: 'stack'});
  const hoursBox = el('div', {class: 'pair'});
  const allBox = el('div', {class: 'stack'});
  const byPeriod = el('div', {class: 'pair'});
  const fresh = el('p', {class: 'note'});
  let makerCard;

  /* Перерисовать, не закрыв раскрытые таблицы. */
  const redraw = (box, ...cards) => {
    const open = [...box.querySelectorAll('details')].map((d) => d.open);
    box.replaceChildren(...cards);
    box.querySelectorAll('details').forEach((d, i) => { d.open = Boolean(open[i]); });
  };
  const showLive = (data) => {
    redraw(nowBox, nowTiles(data));
    redraw(hoursBox, ...byHours(data));
    fresh.textContent = 'Обновлено в ' + new Date().toLocaleTimeString('ru-RU');
  };
  const showAll = (data) => {
    redraw(allBox, tiles(data), el('div', {class: 'pair'}, byDays(data), cohorts(data), circle(data)));
    makerCard = makerCard || maker(data); // своё поле ввода не трогаем
    redraw(byPeriod, funnel(data), sources(data), features(data));
    byPeriod.append(makerCard);
  };
  const period = el('div', {class: 'period', role: 'group', 'aria-label': 'Период'},
    [[1, 'Сегодня'], [7, '7 дней'], [30, '30 дней'], [0, 'Всё время']].map(([days, name]) =>
      el('button', {'aria-pressed': String(days === chosen), onclick: async (event) => {
        const button = event.currentTarget;
        chosen = days;
        try {
          const data = await loadAll(days);
          if (chosen !== days) return;
          for (const other of period.children) other.setAttribute('aria-pressed', String(other === button));
          showAll(data);
        } catch (error) {
          toast(error.message);
        }
      }}, name)));

  // Живые цифры — раз в 10 секунд, остальное — раз в минуту. Свёрнутая страница молчит.
  let turn = 0;
  const refresh = async () => {
    if (!document.hidden) {
      try {
        showLive(await load('/live'));
        turn += 1;
        if (turn % 6 === 0) {
          const days = chosen;
          const data = await loadAll(days);
          if (chosen === days) showAll(data);
        }
      } catch (error) {
        fresh.textContent = error.message;
      }
    }
    setTimeout(refresh, 10000);
  };

  const start = async () => {
    if (tg) { tg.ready(); tg.expand(); }
    try {
      const [live, all] = await Promise.all([load('/live'), loadAll(chosen)]);
      showLive(live);
      showAll(all);
      root.replaceChildren(el('h1', {}, 'Статистика'), fresh, nowBox, hoursBox,
        el('p', {class: 'note'}, 'Дальше всё без тебя: ты в друзьях почти у всех. Удалившие аккаунт видны только в строке «Удалили».'),
        allBox, period, byPeriod);
      setTimeout(refresh, 10000);
    } catch (error) {
      root.replaceChildren(el('p', {class: 'note'}, error.message));
    }
  };
  start();
})();
