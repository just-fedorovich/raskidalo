'use strict';
/* Булавки с лицами для первого входа (Этап 16). Сцена — один SVG: на маленьком
   экране она уменьшается целиком и ничего не перекрывает. */
(() => {
  const SVG = 'http://www.w3.org/2000/svg';
  const INK = '#1B1614';
  const COLORS = {red: '#E4261C', yellow: '#FFC72C', pink: '#FFA8CB', sky: '#8FD3FF', dark: '#7E0D08', ink: INK};
  const node = (name, attrs, ...children) => {
    const el = document.createElementNS(SVG, name);
    for (const key in attrs) el.setAttribute(key, attrs[key]);
    el.append(...children);
    return el;
  };

  /* Лицо: (x, y) — центр головки. look — куда смотрят глаза, mood — smile | big | sad. */
  const face = (x, y, r, look, mood) => {
    const parts = [];
    for (const side of [-1, 1]) {
      const ex = x + side * r * .36 + r * .03, ey = y - r * .1;
      parts.push(node('circle', {cx: ex, cy: ey, r: r * .315, fill: '#fff'}),
        node('circle', {cx: ex + look[0] * r * .11, cy: ey + look[1] * r * .11, r: r * .18, fill: INK}));
    }
    const my = y + r * .5, mw = r * .26, open = mood === 'big';
    const dip = {smile: r * .2, big: r * .42, sad: -r * .18}[mood];
    parts.push(node('path', {d: `M${x - mw} ${my}Q${x} ${my + dip} ${x + mw} ${my}${open ? 'Z' : ''}`,
      fill: open ? INK : 'none', stroke: INK, 'stroke-width': r * .11, 'stroke-linecap': 'round', 'stroke-linejoin': 'round'}));
    return parts;
  };

  /* Булавка: (x, y) — остриё, lean — сдвиг головки вбок, delay — чтобы качались вразнобой. */
  const pin = (x, y, r, color, {lean = 0, look = [1, -.7], mood = 'smile', needle = 'ink', length = 2, delay = 0} = {}) => {
    const cx = x + lean, cy = y - r * length;
    const n = Math.hypot(lean, r * length);
    const ux = r * length / n * r * .1, uy = lean / n * r * .1;
    const g = node('g', {class: 'sway'},
      node('path', {d: `M${x} ${y}L${cx + ux} ${cy + uy}L${cx - ux} ${cy - uy}Z`, fill: COLORS[needle],
        stroke: COLORS[needle], 'stroke-width': Math.max(2, r * .05), 'stroke-linejoin': 'round'}),
      node('circle', {cx, cy, r, fill: COLORS[color]}), ...face(cx, cy, r, look, mood));
    g.style.transformOrigin = `${x}px ${y}px`;
    g.style.animationDelay = `${-delay}s`;
    return g;
  };

  /* Пустое место для друга. */
  const ghost = (x, y, r, lean = 0) => {
    const cx = x + lean, cy = y - r * 2;
    const line = {stroke: INK, 'stroke-width': 3, 'stroke-linecap': 'round', fill: 'none'};
    return node('g', {},
      node('path', {...line, 'stroke-dasharray': '5 7', d: `M${x} ${y}L${cx} ${cy + r}`}),
      node('circle', {...line, 'stroke-dasharray': '7 8', cx, cy, r}),
      node('path', {...line, d: `M${cx - 8} ${cy}h16M${cx} ${cy - 8}v16`}));
  };

  /* Головка с лицом для карты. */
  const head = (color, look = [0, .6], mood = 'big') => node('svg', {viewBox: '0 0 100 100', 'aria-hidden': 'true'},
    node('circle', {cx: 50, cy: 50, r: 50, fill: COLORS[color]}), ...face(50, 50, 50, look, mood));

  const scene = (w, h, ...parts) => node('svg', {class: 'scene', viewBox: `0 0 ${w} ${h}`,
    preserveAspectRatio: 'xMidYMax meet', 'aria-hidden': 'true'}, ...parts);

  /* Экран телефона, где среди пустых значков стоит наш. */
  const homescreen = () => {
    const box = (x, y, size, fill) => node('rect', {x, y, width: size, height: size, rx: size * .26, fill});
    const parts = [node('path', {d: 'M57 380V46a34 34 0 0 1 34-34h208a34 34 0 0 1 34 34v334', fill: '#fff', stroke: INK, 'stroke-width': 6})];
    for (let i = 0; i < 12; i++) {
      if (![5, 6, 9, 10].includes(i)) parts.push(box(79 + i % 4 * 61, 52 + Math.floor(i / 4) * 88, 48, '#DDF1FF'));
    }
    return [...parts, box(133, 132, 124, COLORS.red), pin(190, 246, 34, 'yellow', {lean: 8, look: [.6, -.6], mood: 'big'})];
  };

  const confetti = () => {
    const colors = ['yellow', 'pink', 'sky', 'ink'];
    const svg = node('svg', {class: 'confetti', viewBox: '0 0 390 330', preserveAspectRatio: 'xMidYMin slice', 'aria-hidden': 'true'});
    for (let i = 0; i < 28; i++) {
      const x = 8 + Math.random() * 374, y = 6 + Math.random() * 300;
      const fill = COLORS[colors[i % 4]];
      const bit = i % 3 ? node('rect', {x, y, width: 7, height: 15, rx: 2, fill, transform: `rotate(${Math.random() * 180} ${x} ${y})`})
        : node('circle', {cx: x, cy: y, r: 5, fill});
      const g = node('g', {class: 'fall'}, bit);
      g.style.animationDelay = `${Math.random() * .5}s`;
      svg.append(g);
    }
    return svg;
  };

  window.Faces = {pin, ghost, head, scene, homescreen, confetti, COLORS};
})();
