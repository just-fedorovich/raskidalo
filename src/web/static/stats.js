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
  const columns = (items, every) => {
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
      el('div', {class: 'names'}, items.map((item, i) =>
        el('span', {}, every || (items.length - 1 - i) % 3 === 0 ? item.name : ''))),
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

  const tiles = ({now, friends}) => {
    const tile = (label, value, note, main) => el('div', {class: main ? 'tile main' : 'tile'},
      el('span', {}, label), el('b', {}, typeof value === 'number' ? num(value) : value), el('small', {}, note));
    return el('div', {class: 'tiles'},
      tile('Живых кругов', now.circles, '2+ друга, город указан, заходили за 30 дней', true),
      tile('Людей', now.people, `+${num(now.new_week)} за 7 дней`),
      tile('Заходили за 7 дней', now.active_week, `${part(now.active_week, now.active_month)} от месяца`),
      tile('Заходили за 30 дней', now.active_month, `${part(now.active_month, now.people)} от всех`),
      tile('Друзей в среднем', friends.average, `медиана ${num(friends.median)}, у кого есть город`));
  };

  const growth = ({weeks}) => card('Новые люди по неделям', 'Подписан понедельник. Последняя неделя ещё идёт.',
    el('div', {class: 'legend'}, GROUPS.map(([, name, color]) =>
      el('span', {}, el('i', {style: `background:${color}`}), name))),
    columns(weeks.map((w) => ({
      name: day(w.week),
      parts: GROUPS.map(([key, , color]) => [w.new[key], color]),
      tip: `Неделя с ${day(w.week)}\n` + GROUPS.map(([key, name]) => `${name}: ${w.new[key]}`).join('\n'),
    }))),
    asTable(['Неделя с', ...GROUPS.map(([, name]) => name)],
      weeks.map((w) => [day(w.week), ...GROUPS.map(([key]) => w.new[key])])));

  const activity = ({weeks, full_since: since}) => card('Кто заходил, по неделям',
    since ? `Любое действие считаем с ${day(since)}, раньше — только важные.` : 'Пока считаем только важные действия.',
    columns(weeks.map((w) => ({name: day(w.week), parts: [[w.active, 'var(--links)']],
      tip: `Неделя с ${day(w.week)}\nЗаходили: ${w.active}`}))),
    asTable(['Неделя с', 'Заходили'], weeks.map((w) => [day(w.week), w.active])));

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
      tip: `Друзей ${s.name}: ${s.people} чел.`})), true),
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

  const load = async (days) => {
    const response = await fetch('/api/stats?days=' + days, {headers: {Authorization: 'tma ' + (tg ? tg.initData : '')}});
    const data = await response.json();
    if (!response.ok) throw new Error(data.text);
    return data;
  };

  let chosen = 0;
  const byPeriod = el('div', {class: 'pair'});
  const showPeriod = (data) => byPeriod.replaceChildren(funnel(data), sources(data), features(data), maker(data));
  const period = el('div', {class: 'period', role: 'group', 'aria-label': 'Период'},
    [[7, '7 дней'], [30, '30 дней'], [0, 'Всё время']].map(([days, name]) =>
      el('button', {'aria-pressed': String(days === chosen), onclick: async (event) => {
        const button = event.currentTarget;
        chosen = days;
        try {
          const data = await load(days);
          if (chosen !== days) return;
          for (const other of period.children) other.setAttribute('aria-pressed', String(other === button));
          showPeriod(data);
        } catch (error) {
          toast(error.message);
        }
      }}, name)));

  const start = async () => {
    if (tg) { tg.ready(); tg.expand(); }
    try {
      const data = await load(chosen);
      showPeriod(data);
      root.replaceChildren(
        el('h1', {}, 'Статистика'),
        el('p', {class: 'note'}, 'Все цифры без тебя: ты в друзьях почти у всех. Удалившие аккаунт видны только в строке «Удалили». Дни по UTC.'),
        tiles(data),
        el('div', {class: 'pair'}, growth(data), activity(data), cohorts(data), circle(data)),
        period, byPeriod);
    } catch (error) {
      root.replaceChildren(el('p', {class: 'note'}, error.message || 'Нет связи. Открой страницу ещё раз.'));
    }
  };
  start();
})();
