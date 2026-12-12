// ==UserScript==
// @name         gipos: leaflet-web adapter
// @namespace    gipos
// @version      0.1.0
// @description  把 gipos 总线上的位置居中显示在网页地图（Leaflet）上
// @match        https://v3.yuanshen.site/*
// @match        http://127.0.0.1/*
// @run-at       document-start
// @grant        none
// @connect      127.0.0.1
// ==/UserScript==
//
// 契约：只用 docs/interfaces.md 的 /position 与 /geo；不修改站点源码、不 fork。
// 站点改版（CRS/实例抓取失败）时自禁用并提示，不静默失效。

/* eslint-disable no-console */
(function () {
  "use strict";

  var DEFAULTS = {
    bus: "http://127.0.0.1:8765",
    frame: "genshin-map",
    pollMs: 500,
    projectionTolerancePx: 0.5,
    staleAgeS: 5,
  };

  // ---------- 纯数学（可在 Node 里单测） ----------

  function frameToLatLng(x, y, k0) {
    if (!(k0 > 0)) throw new Error("bad k0");
    return { lat: x / k0, lng: -y / k0 };
  }

  function latLngToFrame(lat, lng, k0) {
    return { x: lat * k0, y: -lng * k0 };
  }

  function projectionSamples(bbox, n) {
    n = n || 5;
    var x0 = bbox[0][0], y0 = bbox[0][1], x1 = bbox[1][0], y1 = bbox[1][1];
    var pts = [];
    for (var i = 0; i < n; i++) {
      var t = (i + 1) / (n + 1);
      pts.push([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t]);
      pts.push([x0 + (x1 - x0) * t, y1 + (y0 - y1) * t]);
    }
    return pts;
  }

  // map.project 与站点线性 CRS 的期望值之差（像素），用于发现改版
  function projectionResidual(map, geo, bbox) {
    var pts = projectionSamples(bbox || geo.bbox_frame, 5);
    var max = 0, worst = null;
    for (var i = 0; i < pts.length; i++) {
      var ll = frameToLatLng(pts[i][0], pts[i][1], geo.k0_m_per_px);
      var got;
      try {
        got = map.project(ll, 0);
      } catch (e) {
        return { max: Infinity, worst: null, error: String(e) };
      }
      var want = { x: ll.lat + geo.center[0], y: ll.lng + geo.center[1] };
      var d = Math.hypot(got.x - want.x, got.y - want.y);
      if (d > max) { max = d; worst = { ll: ll, got: got, want: want }; }
    }
    return { max: max, worst: worst };
  }

  function supportedFrame(frame, geo) {
    return !!geo && geo.frame === frame;
  }

  function regionSupported(region, geo) {
    if (!geo || !geo.region) return false;
    return geo.region === region;
  }

  // ---------- 浏览器侧 ----------

  function start() {
    var bus = (typeof window !== "undefined" && window.__GIPOS_BUS) || DEFAULTS.bus;
    var state = {
      map: null, marker: null, following: true, geo: null,
      lastSeq: null, lastError: null, paused: false,
    };
    var panel = makePanel();

    function log(msg) {
      state.lastError = null;
      setPanel(msg);
    }

    function fail(msg) {
      state.lastError = msg;
      state.following = false;
      setPanel(msg, true);
      console.warn("[gipos]", msg);
    }

    function setPanel(text, isError) {
      panel.text.textContent = text;
      panel.root.style.borderColor = isError ? "#c0392b" : "#2d7";
      panel.root.style.color = isError ? "#c0392b" : "#ddd";
    }

    function makePanel() {
      var root = document.createElement("div");
      root.id = "gipos-panel";
      root.style.cssText = [
        "position:fixed", "right:12px", "bottom:12px", "z-index:99999",
        "font:12px/1.4 ui-monospace,monospace", "padding:6px 8px",
        "background:rgba(0,0,0,.72)", "color:#ddd", "border:1px solid #2d7",
        "border-radius:6px", "max-width:320px", "pointer-events:auto",
      ].join(";");
      var text = document.createElement("div");
      text.textContent = "gipos: 等待总线…";
      var btn = document.createElement("button");
      btn.textContent = "跟随";
      btn.style.cssText = "margin-top:4px;font:11px ui-monospace;cursor:pointer";
      btn.onclick = function () {
        state.following = !state.following;
        btn.textContent = state.following ? "暂停" : "跟随";
      };
      root.appendChild(text);
      root.appendChild(document.createElement("br"));
      root.appendChild(btn);
      (document.body || document.documentElement).appendChild(root);
      return { root: root, text: text, btn: btn };
    }

    // 抓 Leaflet 实例：document-start 起轮询 window.L，patch initialize
    function hookLeaflet() {
      var tries = 0;
      var timer = setInterval(function () {
        tries++;
        if (window.L && window.L.Map && window.L.Map.prototype) {
          clearInterval(timer);
          var proto = window.L.Map.prototype;
          var orig = proto.initialize;
          if (typeof orig !== "function") { fail("Leaflet 结构异常：Map.prototype.initialize 缺失"); return; }
          proto.initialize = function () {
            state.map = this;
            proto.initialize = orig;   // 只抓一次
            var r = orig.apply(this, arguments);
            onMapReady();
            return r;
          };
          return;
        }
        if (tries > 600) fail("30 s 内没等到 Leaflet（window.L）");
      }, 50);
    }

    function onMapReady() {
      try {
        state.marker = window.L.circleMarker(window.L.latLng(0, 0), {
          radius: 6, color: "#2d7", weight: 2, fillOpacity: 0.6,
        }).addTo(state.map);
        state.map.on("dragstart", function () { state.following = false; setPanel("已暂停跟随（拖动）"); });
        state.map.on("zoomstart", function () { state.following = false; setPanel("已暂停跟随（缩放）"); });
      } catch (e) {
        fail("适配器初始化失败：" + e);
        return;
      }
      loadGeo().then(pollLoop).catch(function (e) { fail(String(e && e.message || e)); });
    }

    function loadGeo() {
      var region = "teyvat";
      return fetch(bus + "/geo?frame=" + DEFAULTS.frame + "&region=" + region)
        .then(function (r) {
          if (!r.ok) throw new Error("GET /geo -> " + r.status);
          return r.json();
        })
        .then(function (geo) {
          state.geo = geo;
          var res = projectionResidual(state.map, geo, geo.bbox_frame);
          if (!isFinite(res.max) || res.max > DEFAULTS.projectionTolerancePx) {
            throw new Error("投影校验失败（残差 " + (res.max === Infinity ? "∞" : res.max.toFixed(2)) + " px）：站点 CRS 可能改版");
          }
          setPanel("已连接 · " + geo.region + " · epoch " + (geo.epoch || "?"));
        });
    }

    function pollLoop() {
      var timer = setInterval(function () { pollOnce(); }, DEFAULTS.pollMs);
      window.addEventListener("beforeunload", function () { clearInterval(timer); });
    }

    function pollOnce() {
      fetch(bus + "/position")
        .then(function (r) { return r.json(); })
        .then(applyPosition)
        .catch(function () { setPanel("总线不可达（" + bus + "）", true); });
    }

    function applyPosition(p) {
      if (!state.geo) return;
      if (p.empty) { setPanel("等待第一个位置…"); return; }
      if (!supportedFrame(p.frame, state.geo)) { fail("不支持的坐标系：" + p.frame); return; }
      if (!regionSupported(p.region || "teyvat", state.geo)) {
        setPanel("该地图层暂不支持：" + p.region, true);
        return;
      }
      var ll = frameToLatLng(p.x, p.y, state.geo.k0_m_per_px);
      var stale = !!p.stale || (typeof p.age === "number" && p.age > DEFAULTS.staleAgeS);
      try {
        state.marker.setStyle({ color: stale ? "#888" : "#2d7" });
        state.marker.setLatLng(ll);
      } catch (e) { /* 站点改版时 marker API 可能变，忽略 */ }
      if (stale) { setPanel("信号滞后 · " + (p.age || 0).toFixed(1) + " s"); return; }
      if (!state.following) { setPanel("已暂停（位置 " + p.x.toFixed(0) + ", " + p.y.toFixed(0) + "）"); return; }
      state.map.setView(ll, state.map.getZoom(), { animate: false });
      setPanel("跟随中 · " + p.x.toFixed(0) + ", " + p.y.toFixed(0) + " · conf " + (p.confidence || 0).toFixed(2));
    }

    window.__gipos = state;
    hookLeaflet();
  }

  // Node 单测入口（浏览器里没有 module）
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      frameToLatLng: frameToLatLng,
      latLngToFrame: latLngToFrame,
      projectionResidual: projectionResidual,
      projectionSamples: projectionSamples,
      supportedFrame: supportedFrame,
      regionSupported: regionSupported,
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
