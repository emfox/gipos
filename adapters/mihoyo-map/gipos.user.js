// ==UserScript==
// @name         gipos: mihoyo interactive-map adapter
// @namespace    gipos
// @version      0.1.0
// @description  把 gipos 总线上的位置同步到米哈游官方互动地图（通过 URL 的 center/zoom 驱动）
// @match        https://act.mihoyo.com/ys/app/interactive-map/*
// @match        https://webstatic.mihoyo.com/ys/app/interactive-map/*
// @match        https://act.hoyolab.com/ys/app/interactive-map/*
// @run-at       document-start
// @grant        none
// @connect      127.0.0.1
// ==/UserScript==
//
// 与 kongying-web 适配器的区别：官方地图的 Leaflet 实例被打包在 webpack 里、不暴露全局，
// 但它把地图中心/缩放放在路由 query 里（#/map/2?...&center=lat,lng&zoom=z），
// 前端监听 $route.query 后调用 map.setView —— 所以直接改 URL 的 center 即可驱动它。
//
// 坐标：官方 CRS 是 L.CRS.Simple + 恒等 transformation，lat/lng 就是 zoom=0 时的像素坐标。
// 实测（2026-12-15，蒙德城）：lng=(x-1202.9)/0.7489，lat=(2919.6-y)/0.7489（x/y 为 frame 米）。
// 目前只支持 teyvat（map/2）；其它 region 会显示"该地图层暂不支持"。

/* eslint-disable no-console */
(function () {
  "use strict";

  var DEFAULTS = {
    bus: "http://127.0.0.1:8765",
    pollMs: 500,
    useStream: true,
    staleAgeS: 5,
    minConfidence: 0.55,          // 低于此置信度视为弱信号：不移动地图，箭头置灰蓝
    // 官方地图标定（米/单位）：lat=(y0-y)/mPerUnit, lng=(x-x0)/mPerUnit
    // 尺度由官方 P0 瓦片与我们参考画布做尺度搜索得 mPerUnit=1.0（峰值 0.789）；
    // x0/y0 由三个手动锚点（蒙德城 + 璃月港两次）取平均（锚点本身误差 ~±50 单位）
    calibration: {
      // bbox 取自 regions.json（frame 米）；x0/y0 由蒙德城标定点求得
      teyvat: {
        mapId: 2, x0: 1146.99, y0: 2941.99, mPerUnit: 1.0,
        minX: -2672.0752, maxX: 20072.0178, minY: -14719.6295, maxY: 5219.0841,
      },
    },
  };

  // ---------- 纯数学（可在 Node 里单测） ----------

  function frameToCenter(x, y, cal) {
    var k = cal && cal.mPerUnit;
    if (!(k > 0)) throw new Error("bad mPerUnit");
    return { lat: (cal.y0 - y) / k, lng: (x - cal.x0) / k };
  }

  function centerToFrame(lat, lng, cal) {
    var k = cal && cal.mPerUnit;
    if (!(k > 0)) throw new Error("bad mPerUnit");
    return { x: cal.x0 + lng * k, y: cal.y0 - lat * k };
  }

  function formatCenter(c) {
    // 官方 onMapMoved 就是 toFixed(2) —— 保持一致，避免我们和前端来回改 URL 形成抖动
    return c.lat.toFixed(2) + "," + c.lng.toFixed(2);
  }

  function parseCenter(s) {
    if (!s) return null;
    var parts = String(s).split(",");
    if (parts.length !== 2) return null;
    var lat = Number(parts[0]), lng = Number(parts[1]);
    if (!isFinite(lat) || !isFinite(lng)) return null;
    return { lat: lat, lng: lng };
  }

  function parseHash(hash) {
    // "#/map/2?shown_types=&center=31.50,80.26&zoom=1.00"
    var m = /^#(\/[^?]*)(?:\?(.*))?$/.exec(hash || "");
    if (!m) return null;
    var route = m[1];
    var pairs = [];
    if (m[2]) {
      m[2].split("&").forEach(function (kv) {
        if (!kv) return;
        var i = kv.indexOf("=");
        pairs.push(i < 0 ? [kv, ""] : [kv.slice(0, i), kv.slice(i + 1)]);
      });
    }
    var mm = /^\/map\/(\d+)/.exec(route);
    return { route: route, pairs: pairs, mapId: mm ? mm[1] : null };
  }

  function queryValue(parsed, key) {
    for (var i = 0; i < parsed.pairs.length; i++) {
      if (parsed.pairs[i][0] === key) return parsed.pairs[i][1];
    }
    return "";
  }

  function hashWithCenter(hash, centerStr) {
    var parsed = parseHash(hash);
    if (!parsed) return null;
    var seen = false;
    var pairs = parsed.pairs.map(function (kv) {
      if (kv[0] === "center") { seen = true; return ["center", centerStr]; }
      return kv;
    });
    if (!seen) pairs.push(["center", centerStr]);
    return "#" + parsed.route + "?" + pairs.map(function (kv) { return kv[0] + "=" + kv[1]; }).join("&");
  }


  // 玩家箭头（与小地图一致的青色箭头 + 白描边）；内联 SVG，不依赖外部资源
  var ARROW_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="26" height="26" viewBox="0 0 48 48">' +
    '<path d="M24 4 L41 42 L24 32.5 L7 42 Z" fill="#27d6ff" stroke="#ffffff" stroke-width="2.6" stroke-linejoin="round"/></svg>';
  var ARROW_SVG_WEAK = '<svg xmlns="http://www.w3.org/2000/svg" width="26" height="26" viewBox="0 0 48 48">' +
    '<path d="M24 4 L41 42 L24 32.5 L7 42 Z" fill="#7f95ab" stroke="#dfe7ee" stroke-width="2.6" stroke-linejoin="round"/></svg>';

  // ---------- 浏览器侧 ----------

  function start() {
    var bus = (typeof window !== "undefined" && window.__GIPOS_BUS) || DEFAULTS.bus;
    var state = {
      connected: false, following: true, lastCenter: "", lastError: null,
      geo: null, lastPushed: null, paused: false, lastPushAt: 0, weak: false,
    };
    var panel = makePanel();

    function setPanel(text, isError) {
      panel.text.textContent = text;
      panel.root.style.borderColor = isError ? "#c0392b" : "#2d7";
      panel.root.style.color = isError ? "#c0392b" : "#ddd";
    }

    function fail(msg) {
      state.lastError = msg;
      state.following = false;
      setPanel(msg, true);
      console.warn("[gipos]", msg);
    }

    function makePanel() {
      var root = document.createElement("div");
      root.id = "gipos-panel";
      root.style.cssText = [
        "position:fixed", "right:12px", "bottom:12px", "z-index:99999",
        "font:12px/1.4 ui-monospace,monospace", "padding:6px 8px",
        "background:rgba(0,0,0,.72)", "color:#ddd", "border:1px solid #2d7",
        "border-radius:6px", "max-width:340px", "pointer-events:auto",
      ].join(";");
      var text = document.createElement("div");
      text.textContent = "gipos: 等待总线…";
      var btn = document.createElement("button");
      btn.textContent = "暂停";
      btn.style.cssText = "margin-top:4px;font:11px ui-monospace;cursor:pointer";
      btn.onclick = function () {
        state.following = !state.following;
        btn.textContent = state.following ? "暂停" : "跟随";
        if (state.following) {
          // 先对齐当前 URL 的 center，否则监控会把"上次手动拖动后的 center"再当成一次手动移动
          var parsed = parseHash(currentHash());
          if (parsed) state.lastCenter = queryValue(parsed, "center");
          state.lastPushAt = Date.now();
          if (state.lastPushed) pushCenter(state.lastPushed);
          setArrowWeak(state.weak);
          placeDot();
          setPanel("恢复跟随…");
        } else {
          setArrowWeak(true);      // 暂停时保留箭头并置灰蓝
          placeDot();
          setPanel("已暂停跟随");
        }
      };
      root.appendChild(text);
      root.appendChild(document.createElement("br"));
      root.appendChild(btn);
      (document.body || document.documentElement).appendChild(root);
      return { root: root, text: text, btn: btn };
    }

    function currentHash() {
      return (typeof window !== "undefined" && window.location && window.location.hash) || "";
    }

    // 官方地图没有对外"加标记"入口：在 Leaflet 容器正中叠一个点（我们总把中心对到玩家）
    var dot = null;
    function setArrowWeak(weak) {
      if (dot) dot.innerHTML = weak ? ARROW_SVG_WEAK : ARROW_SVG;
    }
    function placeDot() {
      try {
        if (!dot) return;
        if (!dot.parentNode && document.body) document.body.appendChild(dot);   // 站点重渲染后补回
        var el = document.querySelector && document.querySelector(".leaflet-container");
        var r = el && el.getBoundingClientRect ? el.getBoundingClientRect() : null;
        if (!r || !(r.width > 0)) return;
        // 箭头按"玩家 world 坐标 − 当前地图 center"换算屏幕位置：
        // 跟随（center=玩家）时正好在容器中心；用户拖动后箭头留在玩家的真实地图位置，
        // 方便对照目的地（拖出容器才隐藏）。zoom 从 URL query 取，比例 2^zoom。
        var parsed = parseHash(currentHash());
        var curC = parsed ? parseCenter(queryValue(parsed, "center")) : null;
        var z = parsed ? Number(queryValue(parsed, "zoom")) : 0;
        if (!isFinite(z)) z = 0;
        var s = Math.pow(2, z);
        var pc = state.lastPushed;          // {lat, lng}（最近一次接受的位置）
        if (!curC || !pc) { dot.style.display = "none"; return; }
        var px = r.left + r.width / 2 + (pc.lng - curC.lng) * s;
        var py = r.top + r.height / 2 + (pc.lat - curC.lat) * s;
        var inside = px >= r.left && px <= r.left + r.width && py >= r.top && py <= r.top + r.height;
        dot.style.display = inside ? "block" : "none";
        dot.style.left = px + "px";
        dot.style.top = py + "px";
      } catch (e) { /* DOM 结构变了就静默 */ }
    }
    function ensureDot() {
      try {
        if (dot) { placeDot(); return; }
        dot = document.createElement("div");
        dot.id = "gipos-dot";
        dot.style.cssText = "position:fixed;width:26px;height:26px;margin:-13px 0 0 -13px;" +
          "filter:drop-shadow(0 0 2px rgba(0,0,0,.6));z-index:99998;pointer-events:none;display:none";
        dot.innerHTML = ARROW_SVG;
        setArrowWeak(false);
        (document.body || document.documentElement).appendChild(dot);
        if (window.addEventListener) window.addEventListener("resize", placeDot);
      } catch (e) {}
      placeDot();
    }

    function pushCenter(c) {
      var hash = currentHash();
      var parsed = parseHash(hash);
      if (!parsed || !parsed.mapId) return false;
      var cs = formatCenter(c);
      if (cs !== queryValue(parsed, "center")) {
        state.lastCenter = cs;
        state.lastPushAt = Date.now();
        var nh = hashWithCenter(hash, cs);
        if (nh) navigate(nh);
      } else {
        state.lastCenter = cs;
      }
      state.lastPushed = c;
      return true;
    }

    function navigate(hash) {
      try {
        var href = window.location.href || "";
        var base = href.split("#")[0];
        if (window.location.replace) window.location.replace(base + hash);
        else window.location.hash = hash;
      } catch (e) { /* 改不了 URL 就保持原样（面板会提示） */ }
    }

    function maybePauseOnUserMove() {
      // 用户拖动/缩放时，官方前端会自己把新 center 写进 URL；发现 center 不是我们写的 → 暂停跟随
      if (!state.lastCenter) return;
      if (!state.following) {
        placeDot();            // 已暂停时也按 center 是否仍等于玩家位置来显隐箭头
        return;
      }
      var parsed = parseHash(currentHash());
      if (!parsed) return;
      var cur = queryValue(parsed, "center");
      if (!cur || cur === state.lastCenter) return;
      // 刚推送后的短窗口里，center 变化可能是官方前端夹边/取整写回来的（不是用户操作）→ 跟随它，不暂停
      if (Date.now() - state.lastPushAt < 1500) {
        state.lastCenter = cur;
        return;
      }
      state.following = false;
      panel.btn.textContent = "跟随";
      placeDot();
      setPanel("已暂停跟随（检测到你手动移动了地图）");
    }

    function applyPosition(p) {
      if (!p || p.empty) { setPanel("等待第一个位置…"); return; }
      if (p.frame !== "genshin-map") { fail("不支持的坐标系：" + p.frame); return; }
      var region = p.region || "teyvat";
      // 分层地图（室内/地下/天空，layered_*）与地表共用同一套 frame 坐标 → 标定沿用 teyvat
      var cal = DEFAULTS.calibration[region]
        || (String(region).indexOf("layered") === 0 ? DEFAULTS.calibration.teyvat : null);
      if (!cal) { setPanel("该地图层暂不支持：" + region, true); return; }
      var hash = currentHash();
      var parsed = parseHash(hash);
      if (!parsed || !parsed.mapId) { setPanel("当前不是米哈游互动地图页面", true); return; }
      if (Number(parsed.mapId) !== cal.mapId) {
        setPanel("当前地图层与位置不符（页面 map/" + parsed.mapId + "，位置 " + region + "）", true);
        return;
      }
      var stale = !!p.stale || (typeof p.age === "number" && p.age > DEFAULTS.staleAgeS);
      var weakConf = typeof p.confidence === "number" && p.confidence < DEFAULTS.minConfidence;
      if (stale || weakConf) {
        // 弱信号：保持上一位置，不移动地图；箭头置灰蓝（不消失）
        state.weak = true;
        if (state.lastCenter) {
          setArrowWeak(true);
          ensureDot();
          placeDot();
        }
        setPanel(stale ? ("信号滞后 · " + (p.age || 0).toFixed(1) + " s") : ("置信度低 · " + p.confidence.toFixed(2)));
        return;
      }
      if (!state.following) {
        setPanel("已暂停（位置 " + p.x.toFixed(0) + ", " + p.y.toFixed(0) + "）");
        return;
      }
      if (p.x < cal.minX || p.x > cal.maxX || p.y < cal.minY || p.y > cal.maxY) {
        setPanel("位置超出该图层范围：(" + p.x.toFixed(0) + ", " + p.y.toFixed(0) + ")，不移动地图", true);
        return;
      }
      var c = frameToCenter(p.x, p.y, cal);
      pushCenter(c);
      state.weak = false;
      setArrowWeak(false);
      if (typeof p.heading === "number" && isFinite(p.heading)) {
        var hd = ((Number(p.heading) % 360) + 360) % 360;
        if (dot) dot.style.transform = "rotate(" + hd.toFixed(1) + "deg)";
      }
      ensureDot();
      placeDot();
      setPanel("跟随中 · " + p.x.toFixed(0) + ", " + p.y.toFixed(0) + " · conf " + (p.confidence || 0).toFixed(2));
    }

    function onStreamMessage(data) {
      if (!data) return;
      var p;
      try { p = JSON.parse(data); } catch (e) { return; }
      if (p && p.schema && p.schema.indexOf("event") >= 0) return;
      applyPosition(p);
    }

    function pollOnce() {
      fetch(bus + "/position")
        .then(function (r) { return r.json(); })
        .then(applyPosition)
        .catch(function () { setPanel("总线不可达（" + bus + "）", true); });
    }

    function connect() {
      state.connected = true;
      if (DEFAULTS.useStream && typeof window.EventSource === "function") {
        try {
          var es = new window.EventSource(bus + "/stream");
          es.addEventListener("position", function (ev) { onStreamMessage(ev.data); });
          es.onmessage = function (ev) { onStreamMessage(ev.data); };
          es.onerror = function () {
            setPanel("SSE 断开，改轮询", true);
            try { es.close(); } catch (e) {}
            startPolling();
          };
          setPanel("已连接（SSE），等待位置…");
          return;
        } catch (e) { /* 落到轮询 */ }
      }
      startPolling();
      setPanel("已连接（轮询），等待位置…");
    }

    var pollTimer = null;
    function startPolling() {
      if (pollTimer) return;
      pollTimer = setInterval(pollOnce, DEFAULTS.pollMs);
    }

    // 官方地图拖动/缩放后会把新 center/zoom 写进 URL（history.replaceState / 路由）：
    // 包一层让它变更时立刻重算箭头位置（不必等 250 ms 轮询）
    try {
      if (window.history && window.history.replaceState) {
        var _rs = window.history.replaceState;
        window.history.replaceState = function () {
          var r = _rs.apply(window.history, arguments);
          try { placeDot(); } catch (e) {}
          return r;
        };
      }
      if (window.addEventListener) {
        window.addEventListener("hashchange", function () { try { placeDot(); } catch (e) {} });
      }
    } catch (e) { /* 环境不支持就算了 */ }

    setInterval(maybePauseOnUserMove, 250);
    connect();
    window.__gipos = state;
  }

  // Node 单测入口（浏览器里没有 module）
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      frameToCenter: frameToCenter,
      centerToFrame: centerToFrame,
      formatCenter: formatCenter,
      parseCenter: parseCenter,
      parseHash: parseHash,
      queryValue: queryValue,
      hashWithCenter: hashWithCenter,
      DEFAULTS: DEFAULTS,
    };
  }
  if (typeof window !== "undefined" && window.document) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", start);
    } else {
      start();
    }
  }
})();
