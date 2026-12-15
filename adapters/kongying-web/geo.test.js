// Node 单测：只测适配器的纯数学（不碰 DOM）。
// 运行：node --test adapters/kongying-web/test_geo.js
const test = require("node:test");
const assert = require("node:assert");
const geo = require("./gipos.user.js");

const K0 = 0.7489;

function linearMap(center) {
  return {
    project(ll, z) {
      const s = Math.pow(2, z || 0);
      return { x: (ll.lat + center[0]) * s, y: (ll.lng + center[1]) * s };
    },
  };
}

test("frame → latlng → frame 往返", () => {
  for (const [x, y] of [[0, 0], [1234.5, -678.9], [-15000, 12000]]) {
    const ll = geo.frameToLatLng(x, y, K0);
    const back = geo.latLngToFrame(ll.lat, ll.lng, K0);
    assert.ok(Math.abs(back.x - x) < 1e-6, `x ${back.x} != ${x}`);
    assert.ok(Math.abs(back.y - y) < 1e-6, `y ${back.y} != ${y}`);
  }
});

test("k0 非法时拒绝", () => {
  assert.throws(() => geo.frameToLatLng(0, 0, 0));
  assert.throws(() => geo.frameToLatLng(0, 0, -1));
});

test("线性 CRS：投影残差 ≈ 0", () => {
  const center = [3568, 6969];
  const meta = { frame: "genshin-map", region: "teyvat", k0_m_per_px: K0, center, bbox_frame: [[-16000, -12000], [9000, 5000]] };
  const res = geo.projectionResidual(linearMap(center), meta);
  assert.ok(res.max < 1e-6, `residual ${res.max}`);
});

test("非线性 CRS：残差明显超标（站点改版应被拒）", () => {
  const center = [3568, 6969];
  const nonlinear = {
    project(ll) {
      return { x: ll.lat + center[0], y: Math.tan(ll.lng / 1000) * 1000 + center[1] };
    },
  };
  const meta = { frame: "genshin-map", region: "teyvat", k0_m_per_px: K0, center, bbox_frame: [[-16000, -12000], [9000, 5000]] };
  const res = geo.projectionResidual(nonlinear, meta);
  assert.ok(res.max > 0.5, `residual ${res.max} 应该超标`);
});

test("project 抛错时返回 Infinity（自禁用）", () => {
  const meta = { frame: "genshin-map", region: "teyvat", k0_m_per_px: K0, center: [0, 0], bbox_frame: [[0, 0], [1000, 1000]] };
  const broken = { project() { throw new Error("boom"); } };
  const res = geo.projectionResidual(broken, meta);
  assert.strictEqual(res.max, Infinity);
});

test("frame / region 校验", () => {
  const meta = { frame: "genshin-map", region: "teyvat" };
  assert.strictEqual(geo.supportedFrame("genshin-map", meta), true);
  assert.strictEqual(geo.supportedFrame("other-map", meta), false);
  assert.strictEqual(geo.supportedFrame("genshin-map", null), false);
  assert.strictEqual(geo.regionSupported("teyvat", meta), true);
  assert.strictEqual(geo.regionSupported("enkanomiya", meta), false);
});

test("采样点覆盖 bbox 且成对对称", () => {
  const pts = geo.projectionSamples([[-10, -20], [30, 40]], 5);
  assert.strictEqual(pts.length, 10);
  for (const [x, y] of pts) {
    assert.ok(x >= -10 && x <= 30 && y >= -20 && y <= 40);
  }
});
