// Temporary location sharing. One position per tap, only after the person ticked the agreement and
// the browser's own permission prompt was accepted. No background or continuous collection.
// The position is rounded here, before it leaves the device; the server rounds again.
(function () {
  "use strict";
  var btn = document.getElementById("share-now");
  if (!btn) return;
  var form = btn.closest("form"), status = document.getElementById("share-status"), T = document.getElementById("share-texts").dataset;
  var manual = document.getElementById("manual-area");
  btn.hidden = false;
  function say(text) { status.textContent = text; status.hidden = !text; }
  function fallback(text) {
    say(text); btn.classList.remove("is-loading");
    if (manual) { manual.open = true; var select = manual.querySelector("select"); if (select) select.focus(); }
  }
  btn.addEventListener("click", function () {
    var agree = form.querySelector("[name=agree]");
    if (agree && !agree.checked) { say(T.agree); agree.focus(); return; }
    if (!("geolocation" in navigator) || window.isSecureContext === false) { fallback(T.unsupported); return; }
    btn.classList.add("is-loading"); say(T.asking);
    navigator.geolocation.getCurrentPosition(function (pos) {
      var p = Math.pow(10, parseInt(T.decimals, 10) || 3);
      form.querySelector("[name=lat]").value = Math.round(pos.coords.latitude * p) / p;
      form.querySelector("[name=lng]").value = Math.round(pos.coords.longitude * p) / p;
      form.querySelector("[name=accuracy]").value = Math.round(pos.coords.accuracy || 0);
      form.querySelector("[name=action]").value = "position";
      form.submit();
    }, function (err) { fallback(err && err.code === 1 ? T.denied : T.unavailable); }, { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 });
  });
})();
