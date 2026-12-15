// 无浏览器的"浏览器路径"测试：最小 DOM + 假 fetch，跑通
// start() → 抓 Leaflet 实例 → /geo 投影校验 → /position 居中 → 面板文案 / 拒收。
// 运行：node --test adapters/kongying-web/test_browser_path.js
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

function boot(position, geoOverride, withEventSource) {
  const intervals = [];
  const esInstances = [];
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
  if (withEventSource) {
    // 假 EventSource：记录实例，测试里驱动 emit("position", payload) / onerror()
    global.window.EventSource = function (url) {
      this.url = url;
      this.listeners = {};
      this.addEventListener = (t, fn) => { (this.listeners[t] = this.listeners[t] || []).push(fn); };
      this.close = () => { this.closed = true; };
      esInstances.push(this);
    };
  }
  global.setInterval = (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; };
  global.clearInterval = () => {};
  global.fetch = (url) => {
    if (url.includes("/geo")) {
      const body = geoOverride || GEO;
      // 与真实总线一致：未知 region/不匹配的 geo → 404（否则消费端会无限重试）
      const m = /[?&]region=([^&]+)/.exec(String(url));
      const reg = m ? decodeURIComponent(m[1]) : "teyvat";
      if (reg !== (body.region || "teyvat")) {
        return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({ error: "unknown frame/region" }) });
      }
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
  return withEventSource ? { intervals, esInstances } : intervals;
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

test("SSE：position 事件 → 标记跟随；未知 region 不崩", async () => {
  const { intervals, esInstances } = boot(POSITION_OK, null, true);
  await flush();
  runIntervals(intervals, 50);
  const map = new window.L.Map(makeEl("div"));
  map.setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);
  await flush();

  const es = esInstances[0];
  assert.ok(es, "应建立 SSE 连接");
  assert.ok(es.url.endsWith("/stream"), "SSE 地址应为 /stream");
  assert.ok(global.window.__gipos.marker, "应已有标记");

  // 推送一条新位置（x/y = 0）
  es.listeners.position[0]({ data: JSON.stringify({ ...POSITION_OK, x: 0, y: 0, seq: 4 }) });
  await flush();
  const ll = global.window.__gipos.marker._ll;
  assert.ok(Math.abs(ll.lat) < 1e-9 && Math.abs(ll.lng) < 1e-9, "SSE 位置应更新标记");
});

test("弱信号（stale/低置信度）：不移动地图，箭头灰蓝", async () => {
  const intervals = boot({ ...POSITION_OK, stale: true, confidence: null, age: 9 });
  await flush();
  runIntervals(intervals, 50);
  const map = new window.L.Map(makeEl("div"));
  map.setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.strictEqual(map._ll.lat, 0, "stale 不应移动地图");
  const st = global.window.__gipos;
  assert.ok(st.marker, "应有箭头");
  assert.strictEqual(st.marker._ll.lat, 0, "stale 不应移动箭头位置");
  const html = st.marker.options.icon && st.marker.options.icon.options
    ? String(st.marker.options.icon.options.html) : "";
  assert.ok(html.indexOf("#7f95ab") >= 0, "stale 箭头应置灰蓝");
  assert.match(panelText(), /信号滞后/);
});

test("低置信度：不移动地图", async () => {
  const intervals = boot({ ...POSITION_OK, confidence: 0.3 });
  await flush();
  runIntervals(intervals, 50);
  const map = new window.L.Map(makeEl("div"));
  map.setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.strictEqual(map._ll.lat, 0, "低置信度不应移动地图");
  assert.match(panelText(), /置信度低/);
});

test("位置超出图层 bbox：不移动地图", async () => {
  const intervals = boot({ ...POSITION_OK, x: 50000, y: -50000 });
  await flush();
  runIntervals(intervals, 50);
  const map = new window.L.Map(makeEl("div"));
  map.setView(window.L.latLng(0, 0), -4);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.strictEqual(map._ll.lat, 0, "越界不应移动地图");
  assert.match(panelText(), /超出该图层范围/);
});
