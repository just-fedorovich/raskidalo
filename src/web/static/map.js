'use strict';
/* Карта с булавками: суша одним контуром, без границ и подписей стран.
   Остриё стоит в городе, а головки раздвигаются, чтобы не закрывать друг друга. */
(() => {
  const W = window.WORLD;
  const SVG = 'http://www.w3.org/2000/svg';
  const rad = Math.PI / 180;
  const project = (lat, lon) => [
    (lon + 180) * rad * W.k,
    W.top - W.k * Math.log(Math.tan(Math.PI / 4 + Math.max(-56, Math.min(80, lat)) * rad / 2)),
  ];
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const node = (name, attrs, parent) => {
    const el = document.createElementNS(SVG, name);
    for (const key in attrs) el.setAttribute(key, attrs[key]);
    parent.append(el);
    return el;
  };

  class PinMap {
    /* pins: {lat, lon, text, label, aria, me, loose, face, who}. loose — булавка лежит на боку:
       друг показывает только страну. face — лицо вместо буквы (первый вход).
       who — кружок с фото друга. */
    constructor(box, pins, {onPick, picked = -1, still = false, near = 8, top = 0, size = 44} = {}) {
      this.box = box;
      this.near = near; // во сколько раз можно приблизить к «вся карта по ширине»
      this.size = size; // головка вместе с полем вокруг неё
      box.style.setProperty('--pin', `${size}px`);
      this.top = top; // сколько места сверху занято подписью поверх карты
      this.picked = picked;
      box.classList.add('map');
      const svg = node('svg', {'aria-hidden': 'true', preserveAspectRatio: 'none'}, box);
      this.svg = svg;
      node('path', {class: 'land', d: W.d}, svg);
      // Появляется, когда карту сдвинули: иначе своих можно потерять из виду.
      this.home = document.createElement('button');
      this.home.className = 'all';
      this.home.textContent = 'Все свои';
      this.home.hidden = true;
      this.home.addEventListener('click', () => { this.touched = false; this.home.hidden = true; this.fit(); });
      this.needles = node('svg', {class: 'needles', 'aria-hidden': 'true'}, box);
      this.pins = pins.map((pin, i) => {
        const [x, y] = project(pin.lat, pin.lon);
        const head = document.createElement('button');
        head.className = 'pin' + (pin.me ? ' me' : '');
        head.setAttribute('aria-label', pin.aria || pin.label);
        const dot = document.createElement('i');
        dot.textContent = pin.text;
        if (pin.face) { head.classList.add('face'); dot.replaceChildren(pin.face); }
        if (pin.who) { head.classList.add('who'); dot.replaceChildren(...pin.who); }
        head.append(dot);
        head.addEventListener('click', () => { if (!this.moved && onPick) onPick(i); });
        const label = document.createElement('span');
        label.className = 'label';
        label.textContent = pin.label;
        label.setAttribute('aria-hidden', 'true');
        box.append(label, head);
        return {...pin, x, y, head, label, line: node('path', {}, this.needles)};
      });
      this.pins.forEach((p) => { p.lw = p.label.offsetWidth; p.lh = p.label.offsetHeight; });
      box.append(this.home);
      if (!still) this.listen();
      this.watch = new ResizeObserver(() => this.resize());
      this.watch.observe(box);
      this.resize();
      this.pick(picked);
    }

    destroy() { this.watch.disconnect(); }

    resize() {
      const w = this.box.clientWidth, h = this.box.clientHeight;
      if (!w || !h || (w === this.w && h === this.h)) return;
      const first = !this.w;
      this.w = w; this.h = h;
      this.min = Math.max(w / W.w, h / W.h);
      this.max = this.min * 14;
      if (first || !this.touched) this.fit(); else this.draw();
    }

    fit() {
      const {w, h} = this;
      // Булавок ещё нет: показываем то место, где раскидало большинство.
      const spots = this.pins.length ? this.pins : [[60, -5], [35, 55]].map((q) => project(...q)).map(([x, y]) => ({x, y}));
      const xs = spots.map((p) => p.x), ys = spots.map((p) => p.y);
      const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
      // Одного города мало, чтобы узнать место: показываем не меньше куска материка.
      const side = W.w / this.near;
      this.scale = clamp(
        Math.min((w - 120) / Math.max(x1 - x0, side), (h - 130) / Math.max(y1 - y0, side * .7)),
        this.min, this.max);
      this.cx = (x0 + x1) / 2;
      this.cy = (y0 + y1) / 2 - this.top / 2 / this.scale;
      this.draw();
    }

    draw() {
      if (this.frame) return;
      this.frame = requestAnimationFrame(() => { this.frame = 0; this.paint(); });
    }

    paint() {
      const {w, h, scale} = this;
      this.home.hidden = !this.touched || !this.pins.length;
      const vw = w / scale, vh = h / scale;
      this.cx = clamp(this.cx, vw / 2, W.w - vw / 2);
      this.cy = clamp(this.cy, vh / 2, W.h - vh / 2);
      const left = this.cx - vw / 2, top = this.cy - vh / 2;
      this.svg.setAttribute('viewBox', `${left} ${top} ${vw} ${vh}`);
      const heads = this.pins.map((p, i) => {
        const tx = (p.x - left) * scale, ty = (p.y - top) * scale;
        // Наклон у каждой свой, но постоянный: карта не должна «дышать».
        const lean = ((i * 47) % 5 - 2) * 7;
        return p.loose
          ? {tx, ty, x: tx, y: ty}
          : {tx, ty, x: tx + lean, y: ty - this.size};
      });
      this.spread(heads);
      this.pins.forEach((p, i) => {
        const q = heads[i];
        p.head.style.transform = `translate(${q.x}px,${q.y}px)`;
        p.line.setAttribute('d', p.loose
          ? `M${q.x} ${q.y}L${q.x + this.size} ${q.y - 12}`
          : `M${q.tx} ${q.ty}L${q.x} ${q.y}`);
      });
      this.labels(heads);
    }

    /* Расталкиваем головки. Лежачая булавка занимает место вместе с иглой. */
    spread(heads) {
      const GAP = this.size + 2, edge = this.size / 2 + 4;
      for (let step = 0; step < 80; step++) {
        let calm = true;
        for (let i = 0; i < heads.length; i++) for (let j = i + 1; j < heads.length; j++) {
          const a = heads[i], b = heads[j];
          let dx = b.x - a.x, dy = b.y - a.y;
          let d = Math.hypot(dx, dy);
          if (d >= GAP) continue;
          if (d < .01) { dx = Math.cos(i + j * 2); dy = Math.sin(i + j * 2); d = 1; }
          const push = (GAP - d) / 2 + .2;
          a.x -= dx / d * push; a.y -= dy / d * push;
          b.x += dx / d * push; b.y += dy / d * push;
          calm = false;
        }
        // Город на экране — значит, и головка на экране, даже у самого края.
        for (const q of heads) {
          if (q.tx < 0 || q.tx > this.w || q.ty < 0 || q.ty > this.h - 28) continue;
          q.x = clamp(q.x, edge, this.w - edge);
          q.y = clamp(q.y, edge, this.h - edge - 28);
        }
        if (calm) break;
      }
    }

    /* Подпись ставим туда, где она никому не мешает, иначе прячем: город виден
       и в карточке внизу. Выбранная булавка подписывается первой. */
    labels(heads) {
      const half = this.size / 2 - 3;
      const taken = heads.map((q) => [q.x - half, q.y - half, q.x + half, q.y + half]);
      const free = (r) => r[0] > 2 && r[1] > 2 && r[2] < this.w - 2 && r[3] < this.h - 30 &&
        taken.every((t) => r[2] < t[0] || r[0] > t[2] || r[3] < t[1] || r[1] > t[3]);
      const order = this.pins.map((p, i) => i).sort((a, b) =>
        (b === this.picked) - (a === this.picked) || !!this.pins[b].me - !!this.pins[a].me);
      for (const i of order) {
        const p = this.pins[i], q = heads[i];
        const r = this.size / 2 + (i === this.picked ? 7 : 1);
        // Головка ушла за край или под карточку: подпись без неё только путает.
        const seen = q.x > -half && q.x < this.w + half && q.y > -half && q.y < this.h - 28;
        const spot = seen && [
          [q.x + r, q.y - p.lh / 2], [q.x - r - p.lw, q.y - p.lh / 2],
          [q.x - p.lw / 2, q.y - r - p.lh], [q.x - p.lw / 2, q.y + r],
        ].slice(p.loose ? 2 : 0).map(([x, y]) => [x, y, x + p.lw, y + p.lh]).find(free);
        p.label.style.visibility = spot ? 'visible' : 'hidden';
        if (spot) {
          taken.push(spot);
          p.label.style.transform = `translate(${spot[0]}px,${spot[1]}px)`;
        }
      }
    }

    pick(index) {
      this.picked = index;
      this.pins.forEach((p, i) => {
        p.head.classList.toggle('on', i === index);
        p.head.style.zIndex = i === index ? 2 : 1;
      });
      this.draw();
    }

    zoom(factor, x, y) {
      const next = clamp(this.scale * factor, this.min, this.max);
      // Точка под пальцами остаётся под пальцами.
      this.cx += (x - this.w / 2) * (1 / this.scale - 1 / next);
      this.cy += (y - this.h / 2) * (1 / this.scale - 1 / next);
      this.scale = next;
      this.touched = true;
      this.draw();
    }

    listen() {
      const fingers = new Map();
      const at = (e) => { const b = this.box.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
      const spreadOf = () => {
        const [a, b] = [...fingers.values()];
        return [Math.hypot(a[0] - b[0], a[1] - b[1]), (a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      };
      let path = 0;
      this.box.addEventListener('pointerdown', (e) => {
        if (!fingers.size) { path = 0; this.moved = false; }
        if (fingers.size < 2) fingers.set(e.pointerId, at(e));
      });
      window.addEventListener('pointermove', this.onMove = (e) => {
        const old = fingers.get(e.pointerId);
        if (!old) return;
        const now = at(e);
        if (fingers.size === 2) {
          const [d0, x0, y0] = spreadOf();
          fingers.set(e.pointerId, now);
          const [d1, x1, y1] = spreadOf();
          this.cx -= (x1 - x0) / this.scale; this.cy -= (y1 - y0) / this.scale;
          if (d0 > 0) this.zoom(d1 / d0, x1, y1);
          this.moved = true;
          return;
        }
        fingers.set(e.pointerId, now);
        const dx = now[0] - old[0], dy = now[1] - old[1];
        path += Math.hypot(dx, dy);
        if (path < 6) return; // дрожание пальца — это ещё нажатие
        this.moved = this.touched = true;
        this.cx -= dx / this.scale; this.cy -= dy / this.scale;
        this.draw();
      });
      const up = this.onUp = (e) => fingers.delete(e.pointerId);
      window.addEventListener('pointerup', up);
      window.addEventListener('pointercancel', up);
      this.box.addEventListener('wheel', (e) => {
        e.preventDefault();
        this.zoom(Math.exp(-e.deltaY / 300), ...at(e));
      }, {passive: false});
      const stop = this.destroy.bind(this);
      this.destroy = () => {
        stop();
        window.removeEventListener('pointermove', this.onMove);
        window.removeEventListener('pointerup', up);
        window.removeEventListener('pointercancel', up);
      };
    }
  }
  window.PinMap = PinMap;
})();
