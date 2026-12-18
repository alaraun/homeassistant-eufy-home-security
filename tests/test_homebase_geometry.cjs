const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const file = path.join(
  __dirname,
  '../custom_components/eufy_home_security/frontend/eufy-homebase-card.js'
);

function load(source) {
  return vm.runInNewContext(
    source + '\nEufyHomebaseCard;',
    {
      HTMLElement: class {},
      customElements: {
        get: () => undefined,
        define: () => {}
      },
      window: { customCards: [] },
      console: { info: () => {} }
    }
  );
}

const Candidate = load(
  fs.readFileSync(file, 'utf8')
);

function card(Class, width, count, inset = 0) {
  const c = Object.create(Class.prototype);

  c._w = width;
  c._inset = inset;
  c._page = 0;

  const devices = Array.from(
    { length: count },
    (_, i) => ({ device_id: `synthetic-${i}` })
  );

  c._devs = () => devices;

  return c;
}

// Original compact layout contract.
function compactGeometry(W, count) {
  const narrow = W < 460;
  const cap = narrow ? 6 : 8;
  const per = Math.min(count, cap);
  const rows = per <= 2 ? 1 :
    narrow ? (per <= 4 ? 2 : 3) : 2;
  const cols = narrow || per <= 4 ? 1 : 2;
  const slotW = Math.min(
    136, Math.floor((W - 116) / (2 * cols))
  );
  const D = Math.max(rows * 92, 166) + 12;
  const cx = W / 2;
  const hubY = Math.round(D / 2) - 8;
  const xs = Array.from(
    { length: cols },
    (_, c) => 4 + slotW / 2 + c * slotW
  );
  const order = [...xs, ...xs.map(x => W - x).reverse()];
  const slots = [];

  for (let r = 0; r < rows; r++) {
    const y = Math.round(
      D / 2 + (r - (rows - 1) / 2) * 92 - 16
    );
    for (const x of order) {
      slots.push({ x: Math.round(x), y });
    }
  }

  return {
    D, cx, hubY, slotW,
    slots: slots.slice(0, Math.max(per, 1)),
    rows, cols, cap
  };
}

const widths = [
  300, 360, 400, 459, 460, 461, 480,
  595, 596, 600, 800, 835, 836, 837,
  1000, 1075, 1076, 1077, 1306,
  1312, 1314, 1315, 1316, 1317,
  1440, 1920, 2560
];

const cases = widths.flatMap(w =>
  Array.from({ length: 65 }, (_, n) => [w, n])
);

test('Compact cards retain eight-device pagination', () => {
  const c = card(Candidate, 800, 14);

  assert.equal(c._cap(), 8);
  assert.equal(c._pages(), 2);
});

test('All 14 devices fit on one page', () => {
  const c = card(Candidate, 1312, 14);
  const g = c._geom(1312);

  assert.equal(g.cap, 16);
  assert.equal(c._pages(), 1);
  assert.equal(g.slots.length, 14);
  assert.equal(g.cols, 4);
  assert.equal(g.rows, 2);
  assert.equal(g.D, 196);
});

test('Desktop pagination boundary', () => {
  for (const n of [14, 16, 17]) {
    const c = card(Candidate, 1312, n);

    assert.equal(c._cap(), 16);
    assert.equal(c._pages(), n <= 16 ? 1 : 2);
  }
});

test('Additional column breakpoints', () => {
  const expected = [
    [835, 8],
    [836, 12],
    [1075, 12],
    [1076, 16],
    [1315, 16],
    [1316, 20],
    [1920, 28]
  ];

  for (const [w, cap] of expected) {
    assert.equal(
      card(Candidate, w, 64)._cap(),
      cap,
      `width=${w}`
    );
  }
});

test('Original compact geometry preserved', () => {
  for (const [w, n] of cases) {
    if (w < 460 || n <= 8) {
      const old = compactGeometry(w, n);
      const next = card(Candidate, w, n)._geom(w);

      assert.equal(
        JSON.stringify(next),
        JSON.stringify(old),
        `width=${w}, devices=${n}`
      );
    }
  }
});

test('Capacity, pages and slots remain consistent', () => {
  for (const [w, n] of cases) {
    const c = card(Candidate, w, n);
    const g = c._geom(w);
    const msg = `width=${w}, devices=${n}`;

    assert.ok(g.cap > 0, msg);
    assert.equal(c._cap(), g.cap, msg);

    assert.equal(
      c._pages(),
      Math.max(1, Math.ceil(n / g.cap)),
      msg
    );

    assert.equal(
      g.slots.length,
      Math.max(1, Math.min(n, g.cap)),
      msg
    );
  }
});

test('All device positions remain inside drawing', () => {
  for (const [w, n] of cases) {
    const g = card(Candidate, w, n)._geom(w);

    for (const s of g.slots) {
      const msg = `width=${w}, devices=${n}`;

      assert.ok(Number.isFinite(s.x), msg);
      assert.ok(Number.isFinite(s.y), msg);
      assert.ok(s.x >= 0 && s.x <= w, msg);
      assert.ok(s.y >= 0 && s.y < g.D, msg);
    }
  }
});

test('Expanded layouts have sufficient device spacing', () => {
  for (const [w, n] of cases) {
    const g = card(Candidate, w, n)._geom(w);

    // Existing compact layouts are checked separately
    // against their original upstream geometry.
    if (g.cols <= 2) continue;

    assert.ok(g.slotW >= 120);

    for (let i = 0; i < g.slots.length; i++) {
      for (let j = i + 1; j < g.slots.length; j++) {
        const a = g.slots[i];
        const b = g.slots[j];

        assert.ok(
          Math.abs(a.x - b.x) >= g.slotW - 1 ||
          Math.abs(a.y - b.y) >= 86,
          `width=${w}, devices=${n}, slots=${i}/${j}`
        );
      }
    }
  }
});

test('Geometry independent of active tab', () => {
  for (const [w, n] of cases) {
    const c = card(Candidate, w, n);
    const before = JSON.stringify(c._geom(w));

    for (const tab of [
      null, 'devices', 'schedule',
      'groups', 'settings', 'status'
    ]) {
      c._open = tab;

      assert.equal(
        JSON.stringify(c._geom(w)),
        before,
        `width=${w}, devices=${n}, tab=${tab}`
      );
    }
  }
});

test('Observed width fluctuations preserve drawing height', () => {
  for (let w = 1304; w <= 1314; w++) {
    const c = card(Candidate, w, 14);
    const g = c._geom(w);

    assert.equal(g.D, 196);
    assert.equal(g.cap, 16);
    assert.equal(c._pages(), 1);
  }
});

test('Card border inset uses correct effective width', () => {
  for (const [w, n] of cases) {
    const c = card(Candidate, w + 2, n, 2);

    assert.equal(
      c._cap(),
      c._geom(w).cap,
      `width=${w}, devices=${n}`
    );
  }
});

test('Selecting a device opens its correct page', () => {
  for (const [w, n] of cases) {
    if (!n) continue;

    const c = card(Candidate, w, n);

    for (let i = 0; i < n; i++) {
      const id = `synthetic-${i}`;

      c._pick(id);

      assert.equal(c._dev, id);
      assert.equal(
        c._page,
        Math.floor(i / c._cap()),
        `width=${w}, devices=${n}, selected=${i}`
      );
    }
  }
});

console.log(
  `Regression matrix: ${widths.length} widths × ` +
  `65 device counts = ${cases.length} configurations`
);
