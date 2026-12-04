// Real-time updates: fetch fresh numbers every 15 seconds while the tab is visible.
(function () {
  var box = document.getElementById("dashboard");
  var busy = false;

  function refresh() {
    if (document.hidden || busy) return;
    busy = true;
    fetch(window.location.href, { headers: { "X-Requested-With": "fetch" }, cache: "no-store" })
      .then(function (response) {
        if (!response.ok || response.redirected) throw new Error("unavailable");
        return response.text();
      })
      .then(function (html) {
        // Keep each scrolled table where the reader left it.
        var tops = Array.from(box.querySelectorAll(".scroll"), function (e) { return e.scrollTop; });
        box.innerHTML = html;
        box.querySelectorAll(".scroll").forEach(function (e, i) { e.scrollTop = tops[i] || 0; });
      })
      .catch(function () { /* keep the old numbers and try again */ })
      .finally(function () { busy = false; });
  }

  setInterval(refresh, 15000);
})();
