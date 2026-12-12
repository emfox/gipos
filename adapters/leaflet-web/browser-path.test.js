// 无浏览器的"浏览器路径"测试：最小 DOM + 假 fetch，跑通
// start() → 抓 Leaflet 实例 → /geo 投影校验 → /position 居中 → 面板文案 / 拒收。
// 运行：node --test adapters/leaflet-web/test_browser_path.js
const test = require("node:test");
const assert = require("node:assert");

const K0 = 0.7489;
const GEO = {
  frame: "genshin-map", region: "teyvat", k0_m_per_px: K0, center: [3568, 6969], epoch: "test",
  bbox_frame: [[-16000, -12000], [9000, 5000]], span_candidates: [360, 120], cave_mask: false,
};
const POSITION_OK = {
  schema: "gipos/position/1", frame: "genshin-map", region: "teyvat",
  x: 748.9, y: -1497.8, confidence: 0.91, ts: 1794320971.5,
  stale: false, source: "manual", origin: "aaaaaaaa", seq: 3, age: 0.1, empty: false,
};

function makeEl(tag) {
  return {
    tag, style: { cssText: "" }, textContent: "", children: [],
    appendChild(child) { this.children.push(child); return child; },
    addEventListener() {},
  };
}

const flush = () => new Promise((r) => setTimeout(r, 5));

function boot(position, geoOverride) {
  const intervals = [];
  global.window = { document: null, addEventListener() {} };
  global.document = {
    readyState: "complete",
    documentElement: makeEl("html"),
    body: makeEl("body"),
    createElement: makeEl,
    getElementById: () => makeEl("div"),
    addEventListener() {},
  };
  global.window.document = global.document;
  global.window.__GIPOS_BUS = "http://bus.test";
  global.setInterval = (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; };
  global.clearInterval = () => {};
  global.fetch = (url) => {
    if (url.includes("/geo")) {
      const body = geoOverride || GEO;
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    }
    if (url.includes("/position")) {
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(position) });
    }
    return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
  };
  for (const f of ["./fake-leaflet.js", "./gipos.user.js"]) {
    delete require.cache[require.resolve(f)];
  }
  require("./fake-leaflet.js");
  require("./gipos.user.js");
  return intervals;
}

function runIntervals(intervals, ms) {
  for (const item of intervals) {
    if (ms === undefined || item.ms === ms) item.fn();
  }
}

function panelText() {
  const panel = global.document.body.children[0];
  return panel && panel.children[0] ? panel.children[0].textContent : "";
}

test("完整路径：抓实例 → 投影校验 → 居中 → 面板文案", async () => {
  const intervals = boot(POSITION_OK);
  await flush();
  runIntervals(intervals, 50);          // Leaflet 抓取轮询
  const mapEl = makeEl("div");
  const map = new window.L.Map(mapEl);
  map.setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);         // /position 轮询
  await flush();

  const state = global.window.__gipos;
  assert.ok(state.map, "应抓到 Leaflet 实例");
  const ll = state.marker._ll;
  assert.ok(Math.abs(ll.lat - 748.9 / K0) < 1e-6, `lat ${ll.lat}`);
  assert.ok(Math.abs(ll.lng - 1497.8 / K0) < 1e-6, `lng ${ll.lng}`);
  assert.ok(Math.abs(map._ll.lat - ll.lat) < 1e-6, "地图应被 setView 到同一位置");
  assert.match(panelText(), /跟随中/);
});

test("未知 frame：拒收且不移动地图", async () => {
  const bad = { ...POSITION_OK, frame: "other-map" };
  const intervals = boot(bad);
  await flush();
  runIntervals(intervals, 50);
  const mapEl = makeEl("div");
  const map = new window.L.Map(mapEl);
  map.setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);
  await flush();

  assert.match(panelText(), /不支持的坐标系/);
  assert.strictEqual(map._ll.lat, 0, "拒收时不应居中");
});

test("不可达的 region：提示但不居中", async () => {
  const other = { ...POSITION_OK, region: "enkanomiya" };
  const intervals = boot(other);
  await flush();
  runIntervals(intervals, 50);
  const mapEl = makeEl("div");
  const map = new window.L.Map(mapEl);
  map.setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(panelText(), /该地图层暂不支持/);
  assert.strictEqual(map._ll.lat, 0);
});

test("投影被改版（残差超限）：自禁用并提示", async () => {
  // 把 center 改成错的，project 期望值就对不上 → 残差超限
  const brokenGeo = { ...GEO, center: [0, 0] };
  const intervals = boot(POSITION_OK, brokenGeo);
  await flush();
  runIntervals(intervals, 50);
  new window.L.Map(makeEl("div")).setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(panelText(), /投影校验失败/);
});
