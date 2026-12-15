// 无浏览器的"浏览器路径"测试：最小 DOM + 假 location + 假 fetch，跑通
// start() → /position → 改 URL 的 center → 面板文案；stale/未知 frame/图层/手动拖动。
// 运行：node --test adapters/mihoyo-map/browser-path.test.js
const test = require("node:test");
const assert = require("node:assert");

const POSITION_OK = {
  schema: "gipos/position/1", frame: "genshin-map", region: "teyvat",
  x: 1263, y: 2896, confidence: 0.91, ts: 1794320971.5,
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

function boot(position, opts) {
  opts = opts || {};
  const intervals = [];
  const location = {
    href: "https://act.mihoyo.com/ys/app/interactive-map/index.html?lang=zh-cn#/map/2?shown_types=&center=0.00,0.00&zoom=1.00",
    hash: opts.hash || "#/map/2?shown_types=&center=0.00,0.00&zoom=1.00",
    replace(u) {
      this.href = String(u);
      const i = String(u).indexOf("#");
      this.hash = i >= 0 ? String(u).slice(i) : "";
    },
  };
  global.window = { document: null, addEventListener() {}, location };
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
    if (String(url).includes("/position")) {
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(position) });
    }
    return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
  };
  delete require.cache[require.resolve("./gipos.user.js")];
  require("./gipos.user.js");
  return { intervals, location };
}

function runIntervals(intervals, ms) {
  for (const item of intervals) if (ms === undefined || item.ms === ms) item.fn();
}

function panelText() {
  const panel = global.document.body.children[0];
  return panel && panel.children[0] ? panel.children[0].textContent : "";
}

test("位置 → 改 URL center → 面板文案", async () => {
  const { intervals, location } = boot(POSITION_OK);
  await flush();
  runIntervals(intervals, 500);            // /position 轮询
  await flush();
  assert.match(location.hash, /center=45\.9\d,116\.0\d/, `hash=${location.hash}`);
  assert.match(location.hash, /zoom=1\.00/, "应保留 zoom");
  assert.match(location.hash, /shown_types=/, "应保留其它参数");
  assert.match(panelText(), /跟随中/);
});

test("stale 不发新位置", async () => {
  const { intervals, location } = boot({ ...POSITION_OK, stale: true, age: 9 });
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(location.hash, /center=0\.00,0\.00/, "stale 不应改 center");
  assert.match(panelText(), /信号滞后/);
});

test("未知 frame：拒收", async () => {
  const { intervals, location } = boot({ ...POSITION_OK, frame: "other-map" });
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(location.hash, /center=0\.00,0\.00/);
  assert.match(panelText(), /不支持的坐标系/);
});

test("不支持的 region：提示且不动地图", async () => {
  const { intervals, location } = boot({ ...POSITION_OK, region: "chasm_underground" });
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(location.hash, /center=0\.00,0\.00/);
  assert.match(panelText(), /该地图层暂不支持/);
});

test("用户手动移动地图 → 暂停跟随", async () => {
  const { intervals, location } = boot(POSITION_OK);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(panelText(), /跟随中/);
  // 模拟：官方前端把用户拖动后的 center 写回 URL（先离开"刚推送"的时间窗）
  global.window.__gipos.lastPushAt = 0;
  location.hash = "#/map/2?shown_types=&center=100.00,200.00&zoom=1.00";
  runIntervals(intervals, 250);            // 监控定时器
  assert.match(panelText(), /已暂停跟随/);
  assert.strictEqual(global.window.__gipos.following, false);
});

test("非 map/2 页面：不驱动", async () => {
  const { intervals, location } = boot(POSITION_OK, { hash: "#/map/9?center=0.00,0.00&zoom=1.00" });
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(location.hash, /center=0\.00,0\.00/);
  assert.match(panelText(), /地图层与位置不符/);
});

test("刚推送后官方夹边改写 center：不暂停（跟随它）", async () => {
  const { intervals, location } = boot(POSITION_OK);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(panelText(), /跟随中/);
  // 官方前端把越界/取整后的 center 写回 URL
  location.hash = "#/map/2?shown_types=&center=30.00,80.00&zoom=1.00";
  runIntervals(intervals, 250);
  assert.strictEqual(global.window.__gipos.following, true, "夹边改写不应触发暂停");
  assert.match(panelText(), /跟随中/);
});

test("位置超出图层范围：不移动地图", async () => {
  const { intervals, location } = boot({ ...POSITION_OK, x: 50000, y: -50000 });
  await flush();
  runIntervals(intervals, 500);
  await flush();
  assert.match(location.hash, /center=0\.00,0\.00/, "越界不应改 center");
  assert.match(panelText(), /超出该图层范围/);
});

test("暂停后点『跟随』：不会立刻再判手动移动，并重新居中", async () => {
  const { intervals, location } = boot(POSITION_OK);
  await flush();
  runIntervals(intervals, 500);
  await flush();
  global.window.__gipos.lastPushAt = 0;
  location.hash = "#/map/2?shown_types=&center=100.00,200.00&zoom=1.00";
  runIntervals(intervals, 250);
  assert.strictEqual(global.window.__gipos.following, false, "手动拖动后应暂停");
  const btn = global.document.body.children[0].children[2];
  btn.onclick();
  assert.strictEqual(global.window.__gipos.following, true, "点按钮后应恢复");
  runIntervals(intervals, 250);          // 监控定时器
  assert.strictEqual(global.window.__gipos.following, true, "恢复后不应立刻又被判手动移动");
  await flush();
  assert.match(location.hash, /center=45\.9\d,116\.0\d/, "恢复后应立即推回玩家位置");
});

test("弱信号（stale/低置信度）：不移动地图，箭头置灰蓝且不清除", async () => {
  let cur = POSITION_OK;
  const intervals = [];
  const location = {
    href: "https://act.mihoyo.com/ys/app/interactive-map/index.html?lang=zh-cn#/map/2?shown_types=&center=0.00,0.00&zoom=1.00",
    hash: "#/map/2?shown_types=&center=0.00,0.00&zoom=1.00",
    replace(u) { this.href = String(u); const i = String(u).indexOf("#"); this.hash = i >= 0 ? String(u).slice(i) : ""; },
  };
  global.window = { document: null, addEventListener() {}, location };
  global.document = { readyState: "complete", documentElement: makeEl("html"), body: makeEl("body"),
    createElement: makeEl, getElementById: () => makeEl("div"), addEventListener() {} };
  global.window.document = global.document;
  global.window.__GIPOS_BUS = "http://bus.test";
  global.setInterval = (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; };
  global.clearInterval = () => {};
  global.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(cur) });
  delete require.cache[require.resolve("./gipos.user.js")];
  require("./gipos.user.js");
  await flush();
  runIntervals(intervals, 500);            // 正常位置
  await flush();
  const goodHash = location.hash;
  assert.match(goodHash, /center=45\.9\d,116\.0\d/);
  const dots = () => global.document.body.children.filter((c) => c.innerHTML && c.innerHTML.indexOf("svg") >= 0);
  assert.ok(dots().length >= 1, "应有箭头元素");
  assert.ok(dots()[0].innerHTML.indexOf("#27d6ff") >= 0, "正常时箭头为青色");

  cur = { ...POSITION_OK, x: 1300, y: 2900, stale: true, confidence: null, age: 9 };  // stale
  runIntervals(intervals, 500);
  await flush();
  assert.strictEqual(location.hash, goodHash, "stale 不应移动地图");
  assert.ok(dots()[0].innerHTML.indexOf("#7f95ab") >= 0, "stale 箭头应置灰蓝");
  assert.match(panelText(), /信号滞后/);

  cur = { ...POSITION_OK, x: 1300, y: 2900, confidence: 0.3 };  // 峰值过低
  runIntervals(intervals, 500);
  await flush();
  assert.strictEqual(location.hash, goodHash, "低置信度不应移动地图");
  assert.ok(dots()[0].innerHTML.indexOf("#7f95ab") >= 0, "低置信度箭头应置灰蓝（且不清除）");
  assert.match(panelText(), /置信度低/);
});

test("点暂停：箭头保留并置灰蓝；拖动地图后隐藏", async () => {
  const intervals = [];
  const location = {
    href: "https://act.mihoyo.com/ys/app/interactive-map/index.html?lang=zh-cn#/map/2?shown_types=&center=0.00,0.00&zoom=1.00",
    hash: "#/map/2?shown_types=&center=0.00,0.00&zoom=1.00",
    replace(u) { this.href = String(u); const i = String(u).indexOf("#"); this.hash = i >= 0 ? String(u).slice(i) : ""; },
  };
  global.window = { document: null, addEventListener() {}, location };
  const container = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 400, height: 300 }) };
  global.document = { readyState: "complete", documentElement: makeEl("html"), body: makeEl("body"),
    createElement: makeEl, getElementById: () => makeEl("div"), addEventListener() {},
    querySelector: (sel) => (sel === ".leaflet-container" ? container : null) };
  global.window.document = global.document;
  global.window.__GIPOS_BUS = "http://bus.test";
  global.setInterval = (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; };
  global.clearInterval = () => {};
  global.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(POSITION_OK) });
  delete require.cache[require.resolve("./gipos.user.js")];
  require("./gipos.user.js");
  await flush();
  runIntervals(intervals, 500);
  await flush();
  const dot = global.document.body.children.find((c) => c.id === "gipos-dot");
  assert.ok(dot, "应有箭头");
  assert.strictEqual(dot.style.display, "block", "跟随中应显示");
  const btn = global.document.body.children[0].children[2];
  btn.onclick();                                   // 暂停
  assert.strictEqual(dot.style.display, "block", "暂停时箭头应保留");
  assert.ok(dot.innerHTML.indexOf("#7f95ab") >= 0, "暂停时箭头置灰蓝");
  global.window.__gipos.lastPushAt = 0;
  location.hash = "#/map/2?shown_types=&center=99.00,99.00&zoom=1.00";   // 模拟用户拖动
  runIntervals(intervals, 250);
  assert.strictEqual(dot.style.display, "block", "拖动后箭头应仍可见（按玩家真实位置显示）");
  assert.notStrictEqual(dot.style.left, "200px", "拖动后箭头不应还在中心");
});
