// Node 单测：米哈游互动地图适配器的纯数学（换算 / URL 哈希）。
// 运行：node --test adapters/mihoyo-map/geo.test.js
const test = require("node:test");
const assert = require("node:assert");
const m = require("./gipos.user.js");

const K0 = 0.7489;
const CAL = { mapId: 2, x0: 1202.9, y0: 2919.6 };

test("frame → center → frame 往返", () => {
  for (const [x, y] of [[1263, 2896], [0, 0], [12345.5, -678.9]]) {
    const c = m.frameToCenter(x, y, K0, CAL);
    const back = m.centerToFrame(c.lat, c.lng, K0, CAL);
    assert.ok(Math.abs(back.x - x) < 1e-6);
    assert.ok(Math.abs(back.y - y) < 1e-6);
  }
});

test("标定点：蒙德城 (1263,2896) → center 31.50,80.26", () => {
  const c = m.frameToCenter(1263, 2896, K0, CAL);
  assert.ok(Math.abs(c.lat - 31.50) < 0.06, `lat ${c.lat}`);
  assert.ok(Math.abs(c.lng - 80.26) < 0.06, `lng ${c.lng}`);
  assert.match(m.formatCenter(c), /^31\.5\d,80\.2\d$/, m.formatCenter(c));
});

test("第二标定点：风起地 (1632,2634) → center 382.00,573.23", () => {
  const c = m.frameToCenter(1632, 2634, K0, CAL);
  assert.ok(Math.abs(c.lat - 382.00) < 1.0, `lat ${c.lat}`);
  assert.ok(Math.abs(c.lng - 573.23) < 1.0, `lng ${c.lng}`);
});

test("k0 非法时拒绝", () => {
  assert.throws(() => m.frameToCenter(0, 0, 0, CAL));
  assert.throws(() => m.frameToCenter(0, 0, -1, CAL));
});

test("parseHash 解析 map/2 路由与 query", () => {
  const p = m.parseHash("#/map/2?shown_types=&center=31.50,80.26&zoom=1.00");
  assert.ok(p);
  assert.strictEqual(p.route, "/map/2");
  assert.strictEqual(p.mapId, "2");
  assert.strictEqual(m.queryValue(p, "center"), "31.50,80.26");
  assert.strictEqual(m.queryValue(p, "zoom"), "1.00");
  assert.strictEqual(m.queryValue(p, "shown_types"), "");
});

test("hashWithCenter 只改 center，保留其它参数与顺序", () => {
  const h = m.hashWithCenter("#/map/2?shown_types=1,2&center=0,0&zoom=-2.50", "12.34,56.78");
  assert.strictEqual(h, "#/map/2?shown_types=1,2&center=12.34,56.78&zoom=-2.50");
});

test("hashWithCenter 没有 center 时追加", () => {
  const h = m.hashWithCenter("#/map/2?zoom=1.00", "1.00,2.00");
  assert.strictEqual(h, "#/map/2?zoom=1.00&center=1.00,2.00");
});

test("parseCenter 拒绝非数字", () => {
  assert.ok(m.parseCenter("1.5,2.5"));
  assert.strictEqual(m.parseCenter(""), null);
  assert.strictEqual(m.parseCenter("a,b"), null);
  assert.strictEqual(m.parseCenter("1,2,3"), null);
});
