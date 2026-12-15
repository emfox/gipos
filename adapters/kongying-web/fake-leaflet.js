// 极简 Leaflet 替身：只为在本地页面里验证适配器逻辑（CRS 与站点一致：线性）。
// project(ll, z) = ((lat + center0) * 2^z, (lng + center1) * 2^z)
(function () {
  "use strict";
  var CENTER = [3568, 6969];

  function LatLng(lat, lng) { this.lat = lat; this.lng = lng; }

  function CircleMarker(ll, opts) {
    this._ll = ll; this.options = opts || {};
  }
  CircleMarker.prototype.setLatLng = function (ll) { this._ll = ll; return this; };
  CircleMarker.prototype.setStyle = function (o) { Object.assign(this.options, o); return this; };
  CircleMarker.prototype.addTo = function (map) { this._map = map; map._marker = this; map.render(); return this; };

  function Marker(ll, opts) { this._ll = ll; this.options = opts || {}; }
  Marker.prototype.setLatLng = function (ll) { this._ll = ll; return this; };
  Marker.prototype.setOpacity = function (o) { this._opacity = o; return this; };
  Marker.prototype.setIcon = function (icon) { this.options = this.options || {}; this.options.icon = icon; return this; };
  Marker.prototype.addTo = function (map) { this._map = map; map._marker = this; map.render(); return this; };

  function Map(el) {
    this._el = el;
    this._zoom = -4;
    this._ll = new LatLng(0, 0);
    this._handlers = {};
    this.initialize({});
  }
  Map.prototype.initialize = function (/* opts */) {};
  Map.prototype.project = function (ll, z) {
    var s = Math.pow(2, z || 0);
    return { x: (ll.lat + CENTER[0]) * s, y: (ll.lng + CENTER[1]) * s };
  };
  Map.prototype.unproject = function (p, z) {
    var s = Math.pow(2, z || 0);
    return new LatLng(p.x / s - CENTER[0], p.y / s - CENTER[1]);
  };
  Map.prototype.getZoom = function () { return this._zoom; };
  Map.prototype.setView = function (ll, z) {
    this._ll = ll;
    if (typeof z === "number") this._zoom = z;
    this.render();
    return this;
  };
  Map.prototype.on = function (evt, cb) { (this._handlers[evt] = this._handlers[evt] || []).push(cb); return this; };
  Map.prototype.fire = function (evt) { (this._handlers[evt] || []).forEach(function (f) { f(); }); };
  Map.prototype.render = function () {
    if (!this._el) return;
    var m = this._marker;
    this._el.textContent =
      "fake map · view lat=" + this._ll.lat.toFixed(1) +
      " lng=" + this._ll.lng.toFixed(1) + " zoom=" + this._zoom +
      (m ? " · marker=" + m._ll.lat.toFixed(1) + "," + m._ll.lng.toFixed(1) : "");
  };

  window.L = {
    Map: Map,
    latLng: function (lat, lng) { return new LatLng(lat, lng); },
    circleMarker: function (ll, opts) { return new CircleMarker(ll, opts); },
    marker: function (ll, opts) { return new Marker(ll, opts); },
    divIcon: function (opts) { return { options: opts || {} }; },
  };
  window.__fakeLeaflet = { CENTER: CENTER };
})();
