/* Map adapter. The accessible list is always rendered by the server; the map is an
   enhancement. Providers ("google", "osm") implement the same functions so the vendor can be
   swapped without touching the page. Every location shown is an approximate area. */
(function () {
  "use strict";
  var read = function (id) { var el = document.getElementById(id); return el ? JSON.parse(el.textContent) : null; };
  var config = read("map-config") || { provider: "none" };
  var origin = read("map-origin");
  var candidates = read("candidates-data") || [];
  var mapEl = document.getElementById("map");
  var statusEl = document.getElementById("map-status");
  var loadingEl = document.getElementById("map-loading");
  var mapPanel = document.getElementById("map-panel");
  var listPanel = document.getElementById("list-panel");
  var carousel = document.getElementById("carousel");
  var boundsBtn = document.getElementById("search-bounds");
  var buttons = document.querySelectorAll("[data-view]");
  var T = (document.getElementById("map-texts") || {}).dataset || {};
  var wide = window.matchMedia("(min-width: 900px)");

  function setStatus(text) { if (statusEl) { statusEl.textContent = text || ""; statusEl.hidden = !text; } }
  function loading(on) { if (loadingEl) loadingEl.hidden = !on; }

  function show(view) {
    if (mapPanel) mapPanel.hidden = view !== "map";
    if (listPanel) listPanel.hidden = view !== "list";
    buttons.forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.view === view)); });
    if (view === "map") startMap();
  }
  buttons.forEach(function (b) { b.addEventListener("click", function () { show(b.dataset.view); }); });

  function mark(selector, id) {
    document.querySelectorAll(selector).forEach(function (c) { c.classList.toggle("selected", c.dataset.id === String(id)); });
    return document.querySelector(selector + '[data-id="' + id + '"]');
  }
  // Tapping a marker: on phones bring that person's card into the swipe row; on wide screens highlight the list card.
  function select(id, fromCarousel) {
    var mini = mark(".mini", id), card = mark(".candidate", id);
    if (adapter && adapter.byId && adapter.highlight) adapter.highlight(id);
    if (wide.matches) { if (card) card.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
    else if (mini && !fromCarousel) mini.scrollIntoView({ inline: "center", block: "nearest", behavior: "smooth" });
  }
  document.querySelectorAll("[data-details]").forEach(function (b) {
    b.addEventListener("click", function () {
      show("list");
      var card = mark(".candidate", b.dataset.details);
      if (card) { card.scrollIntoView({ block: "center" }); card.focus({ preventScroll: true }); }
    });
  });
  // Swiping the card row highlights the matching marker.
  if (carousel && "IntersectionObserver" in window) {
    var seen = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) { if (en.isIntersecting && started) select(en.target.dataset.id, true); });
    }, { root: carousel, threshold: 0.75 });
    carousel.querySelectorAll(".mini").forEach(function (m) { seen.observe(m); });
  }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script"); s.src = src; s.async = true; s.onload = resolve;
      s.onerror = function () { reject(new Error("load")); }; document.head.appendChild(s);
    });
  }
  function loadCss(href) { var l = document.createElement("link"); l.rel = "stylesheet"; l.href = href; document.head.appendChild(l); }
  var label = function (c) { return c.name + " · " + (T.approx || ""); };
  var initial = function (c) { var ch = (c.name || "?").charAt(0); return /[<>&"']/.test(ch) ? "?" : ch; };  // never inject markup into the pin

  var adapters = {
    osm: {
      init: function () {
        loadCss("https://unpkg.com/leaflet@1.9.4/dist/leaflet.css");
        loadCss("https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.css");
        loadCss("https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.Default.css");
        return loadScript("https://unpkg.com/leaflet@1.9.4/dist/leaflet.js")
          .then(function () { return loadScript("https://unpkg.com/leaflet.markercluster@1.5.3/dist/leaflet.markercluster.js"); })
          .then(function () {
            var L = window.L, self = adapters.osm;
            self.map = L.map(mapEl, { zoomControl: false, attributionControl: false }).setView([origin.lat, origin.lng], 13);
            L.control.attribution({ position: "topright", prefix: false }).addTo(self.map);  // kept clear of the card row
            L.control.zoom({ position: "topleft" }).addTo(self.map);
            L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 16, attribution: "&copy; OpenStreetMap" }).addTo(self.map);
            var ring = L.circle([origin.lat, origin.lng], { radius: origin.radius_km * 1000, color: "#0e5a54", weight: 2, fillOpacity: 0.05, interactive: false }).addTo(self.map);
            // Leave room at the bottom for the swipeable cards on phones.
            self.map.fitBounds(ring.getBounds(), { paddingBottomRight: [0, wide.matches ? 0 : 150], maxZoom: 14 });
            self.layer = L.markerClusterGroup({ showCoverageOnHover: false, maxClusterRadius: 36 }); self.map.addLayer(self.layer);
            self.byId = {};
          });
      },
      setMarkers: function (items) {
        var L = window.L, self = adapters.osm; self.layer.clearLayers(); self.byId = {};
        items.forEach(function (c) {
          var icon = L.divIcon({ className: "", html: '<div class="pin"><b>' + initial(c) + "</b></div>", iconSize: [34, 34], iconAnchor: [17, 34] });
          var m = L.marker([c.lat, c.lng], { icon: icon, title: label(c), alt: label(c), keyboard: true });
          m.on("click", function () { select(c.id); }); self.layer.addLayer(m); self.byId[c.id] = m;
        });
      },
      highlight: function (id) {
        var self = adapters.osm;
        Object.keys(self.byId).forEach(function (key) {
          var el = self.byId[key].getElement(); if (el) el.firstChild.classList.toggle("sel", key === String(id));
        });
      },
      onMove: function (fn) { adapters.osm.map.on("moveend", fn); },
      bounds: function () { var b = adapters.osm.map.getBounds(); return [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()]; }
    },
    google: {
      init: function () {
        return new Promise(function (resolve, reject) {
          window.gm_authFailure = function () { reject(new Error("auth")); };
          window.__pilotMapReady = resolve;
          loadScript("https://maps.googleapis.com/maps/api/js?key=" + encodeURIComponent(config.key) +
            "&v=weekly&language=he&region=IL&loading=async&callback=__pilotMapReady").catch(reject);
        }).then(function () { return loadScript("https://unpkg.com/@googlemaps/markerclusterer@2.5.3/dist/index.min.js"); })
          .then(function () {
            var g = window.google.maps, self = adapters.google;
            var opts = { center: origin, zoom: 13, maxZoom: 16, streetViewControl: false, mapTypeControl: false, fullscreenControl: false, gestureHandling: "greedy" };
            if (config.mapId) opts.mapId = config.mapId;
            self.map = new g.Map(mapEl, opts);
            new g.Circle({ map: self.map, center: origin, radius: origin.radius_km * 1000, strokeColor: "#0e5a54", strokeWeight: 2, fillOpacity: 0.05, clickable: false });
            self.byId = {};
          });
      },
      setMarkers: function (items) {
        var g = window.google.maps, self = adapters.google;
        if (self.cluster) self.cluster.clearMarkers();
        self.byId = {};
        var markers = items.map(function (c) {
          var m = new g.Marker({ position: { lat: c.lat, lng: c.lng }, title: label(c), label: { text: initial(c), color: "#ffffff", fontWeight: "700" } });
          m.addListener("click", function () { select(c.id); }); self.byId[c.id] = m; return m;
        });
        self.cluster = new window.markerClusterer.MarkerClusterer({ map: self.map, markers: markers });
      },
      highlight: function (id) {
        var self = adapters.google;
        Object.keys(self.byId).forEach(function (key) { self.byId[key].setZIndex(key === String(id) ? 999 : 1); });
      },
      onMove: function (fn) { adapters.google.map.addListener("dragend", fn); },
      bounds: function () { var b = adapters.google.map.getBounds().toJSON(); return [b.south, b.west, b.north, b.east]; }
    }
  };

  var started = false, adapter = adapters[config.provider];
  function fail(text) { loading(false); mapEl.hidden = true; if (carousel) carousel.hidden = true; setStatus(text); if (!wide.matches) { show("list"); if (mapPanel) mapPanel.hidden = false; } }
  function startMap() {
    if (started || !adapter || !mapEl) return;
    started = true;
    if (navigator.onLine === false) { fail(T.offline); return; }
    loading(true);
    adapter.init().then(function () {
      loading(false);
      adapter.setMarkers(candidates);
      if (candidates.length) select(candidates[0].id, true);
      // Offer "search this area" only after the person has moved the map.
      var armed = false;
      setTimeout(function () { armed = true; }, 1200);
      adapter.onMove(function () { if (armed && boundsBtn) boundsBtn.hidden = false; });
      if (boundsBtn) boundsBtn.addEventListener("click", searchBounds);
    }).catch(function () { fail(T.error); });
  }

  function searchBounds() {
    var url = mapEl.dataset.url + "?bbox=" + adapter.bounds().map(function (n) { return n.toFixed(4); }).join(",");
    boundsBtn.classList.add("skeleton");
    fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        boundsBtn.classList.remove("skeleton"); boundsBtn.hidden = true;
        if (data.error) { setStatus(data.message || T.error); return; }
        adapter.setMarkers(data.candidates);
        var visible = data.candidates.map(function (c) { return String(c.id); });
        document.querySelectorAll(".candidate, .mini").forEach(function (card) { card.hidden = visible.indexOf(card.dataset.id) === -1; });
        setStatus(data.candidates.length ? "" : T.empty);
      }).catch(function () { boundsBtn.classList.remove("skeleton"); setStatus(T.error); });
  }

  window.addEventListener("offline", function () { setStatus(T.offline); });
  window.addEventListener("online", function () { if (statusEl && statusEl.textContent === T.offline) setStatus(""); });
  // The list is the default on phones (it always works); the map is one tap away. Wide screens show both.
  if (adapter && mapEl && wide.matches) { show("map"); } else { show("list"); }
})();
