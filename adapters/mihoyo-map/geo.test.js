// Node 单测：米哈游互动地图适配器的纯数学（换算 / URL 哈希）。
// 运行：node --test adapters/mihoyo-map/geo.test.js
const test = require("node:test");
const assert = require("node:assert");
const m = require("./gipos.user.js");

const CAL = { mapId: 2, x0: 1229.48, y0: 2907.75, mPerUnit: 1.0242 };

test("frame → center → frame 往返", () => {
  for (const [x, y] of [[1263, 2896], [0, 0], [12345.5, -678.9]]) {
    const c = m.frameToCenter(x, y, CAL);
    const back = m.centerToFrame(c.lat, c.lng, CAL);
    assert.ok(Math.abs(back.x - x) < 1e-6);
    assert.ok(Math.abs(back.y - y) < 1e-6);
  }
});

test("标定点：蒙德城 (1263,2896) 与 璃月港 (139,-44) 的最小二乘拟合", () => {
  const a = m.frameToCenter(1263, 2896, CAL);
  const b = m.frameToCenter(139, -44, CAL);
  // 与手拖取点的残差：lat ~20 单位、lng ~50 单位以内
  assert.ok(Math.abs(a.lat - 31.50) < 25, `A lat ${a.lat}`);
  assert.ok(Math.abs(a.lng - 80.26) < 55, `A lng ${a.lng}`);
  assert.ok(Math.abs(b.lat - 2862.00) < 25, `B lat ${b.lat}`);
  assert.ok(Math.abs(b.lng + 1112.26) < 55, `B lng ${b.lng}`);
});

test("第三参考点：风起地方向 (1632,2634) 落在东/南方向", () => {
  const c = m.frameToCenter(1632, 2634, CAL);
  assert.ok(c.lng > 300 && c.lat > 200, `lng ${c.lng} lat ${c.lat}`);
});

test("mPerUnit 非法时拒绝", () => {
  assert.throws(() => m.frameToCenter(0, 0, { mapId: 2, x0: 0, y0: 0, mPerUnit: 0 }));
  assert.throws(() => m.frameToCenter(0, 0, { mapId: 2, x0: 0, y0: 0, mPerUnit: -1 }));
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
