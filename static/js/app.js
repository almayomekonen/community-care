/* Small progressive enhancements. Every screen works without this file. */
(function () {
  "use strict";
  var bar = document.getElementById("navprogress");
  function progress(on) { if (bar) bar.classList.toggle("on", on); }
  window.addEventListener("pageshow", function () {
    progress(false);
    document.querySelectorAll(".is-loading").forEach(function (b) { b.classList.remove("is-loading"); });
  });

  // Loading feedback + double-submit guard on every form.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form.dataset.busy) { e.preventDefault(); return; }
    form.dataset.busy = "1";
    var btn = e.submitter || form.querySelector("button[type=submit]");
    if (btn) btn.classList.add("is-loading");
    if (form.hasAttribute("data-noprogress")) { setTimeout(function () { if (btn) btn.classList.remove("is-loading"); delete form.dataset.busy; }, 1500); return; }
    progress(true);
    setTimeout(function () { delete form.dataset.busy; }, 8000);
  });
  document.addEventListener("click", function (e) {
    var a = e.target.closest("a[href]");
    if (a && a.origin === location.origin && !a.target && !a.hasAttribute("download") && !e.metaKey && !e.ctrlKey && a.getAttribute("href").charAt(0) !== "#") progress(true);
  });

  // Number stepper (− / +).
  document.querySelectorAll("[data-step]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = btn.parentElement.querySelector("input");
      var next = (parseInt(input.value, 10) || 0) + parseInt(btn.dataset.step, 10);
      input.value = Math.min(parseInt(input.max, 10) || 99, Math.max(parseInt(input.min, 10) || 0, next));
    });
  });

  // Time presets: fill the two date-time fields in local time.
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function local(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes()); }
  document.querySelectorAll("[data-preset]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var p = btn.dataset.preset.split("|"), day = new Date();
      day.setDate(day.getDate() + parseInt(p[0], 10));
      var s = new Date(day), e = new Date(day), a = p[1].split(":"), b = p[2].split(":");
      s.setHours(+a[0], +a[1], 0, 0); e.setHours(+b[0], +b[1], 0, 0);
      var scope = btn.closest("form");
      scope.querySelector("[name=start]").value = local(s);
      scope.querySelector("[name=end]").value = local(e);
      scope.querySelector("[name=end]").dispatchEvent(new Event("change", { bubbles: true }));
    });
  });
  // When a start time is picked and the end is empty, suggest start + 3 hours.
  document.querySelectorAll("form [name=start]").forEach(function (start) {
    start.addEventListener("change", function () {
      var end = start.form.querySelector("[name=end]");
      if (end && !end.value && start.value) { var d = new Date(start.value); d.setHours(d.getHours() + 3); end.value = local(d); }
    });
  });

  // Chat: start at the newest message; grow the composer with its text.
  var chat = document.querySelector(".chat");
  if (chat && chat.lastElementChild && location.hash === "#chat") chat.lastElementChild.scrollIntoView({ block: "center" });
  document.querySelectorAll(".composer textarea").forEach(function (t) {
    t.addEventListener("input", function () { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 120) + "px"; });
  });

  // First invalid field: bring it into view (helps with the on-screen keyboard).
  var bad = document.querySelector(".field.has-error");
  if (bad) bad.scrollIntoView({ block: "center" });

  if ("serviceWorker" in navigator && location.protocol !== "file:") {
    window.addEventListener("load", function () { navigator.serviceWorker.register("/sw.js").catch(function () {}); });
  }
})();
// Confirm before destructive actions (forms marked with data-confirm). Registered in the capture
// phase so a cancelled confirmation never shows the loading state.
document.addEventListener("submit", function (e) {
  var message = e.target.getAttribute && e.target.getAttribute("data-confirm");
  if (message && !window.confirm(message)) { e.preventDefault(); e.stopImmediatePropagation(); }
}, true);

// "Use my location": asked only when the person taps the button. The position is rounded to
// about 1 km here, before it leaves the device; the server rounds again and stores only that.
(function () {
  var btn = document.getElementById("use-location");
  if (!btn) return;
  var form = btn.closest("form"), lat = form.querySelector("[name=lat]"), lng = form.querySelector("[name=lng]"), area = form.querySelector("[name=area]");
  var status = document.getElementById("location-status"), T = document.getElementById("location-texts").dataset;
  var areas = JSON.parse((document.getElementById("pilot-areas") || { textContent: "[]" }).textContent);
  function say(text, bad) { status.textContent = text; status.hidden = !text; status.className = "note " + (bad ? "" : "info"); }
  function km(a, b) { var r = Math.PI / 180, x = (b.lng - a.lng) * r * Math.cos((a.lat + b.lat) * r / 2), y = (b.lat - a.lat) * r; return Math.sqrt(x * x + y * y) * 6371; }
  function fallback(text) { lat.value = ""; lng.value = ""; say(text, true); btn.classList.remove("is-loading"); area.focus(); }
  btn.addEventListener("click", function () {
    if (!("geolocation" in navigator) || window.isSecureContext === false) { fallback(T.unsupported); return; }
    btn.classList.add("is-loading"); say(T.asking);
    navigator.geolocation.getCurrentPosition(function (pos) {
      var here = { lat: Math.round(pos.coords.latitude * 100) / 100, lng: Math.round(pos.coords.longitude * 100) / 100 };
      var best = null;
      areas.forEach(function (a) { var d = km(here, a); if (!best || d < best.d) best = { id: a.id, d: d }; });
      if (!best || best.d > 5) { fallback(T.outside); return; }
      lat.value = here.lat; lng.value = here.lng; area.value = String(best.id);
      btn.classList.remove("is-loading"); say(T.ok);
    }, function (err) { fallback(err && err.code === 1 ? T.denied : T.unavailable); }, { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 });
  });
  // Choosing an area by hand afterwards means "do not use my device location".
  area.addEventListener("change", function () { if (lat.value) { lat.value = ""; lng.value = ""; say(T.cleared); } });
})();
