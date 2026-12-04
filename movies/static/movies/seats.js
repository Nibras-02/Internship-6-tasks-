// Live seat availability on the seat page, and the countdown on checkout.
(function () {
  var form = document.getElementById("seat-form");
  if (form) {
    var max = Number(form.dataset.max);
    var price = Number(form.dataset.price);
    var boxes = Array.from(form.querySelectorAll('input[name="seats"]'));
    var warning = document.getElementById("warning");

    function warn(text) {
      warning.textContent = text;
      warning.hidden = !text;
    }

    function summary() {
      var chosen = boxes.filter(function (box) { return box.checked; });
      document.getElementById("summary").textContent = chosen.length
        ? "Selected: " + chosen.map(function (b) { return b.value; }).join(", ") + " (Rs. " + chosen.length * price + ")"
        : "No seat selected";
    }

    form.addEventListener("change", function (event) {
      if (boxes.filter(function (b) { return b.checked; }).length > max) {
        event.target.checked = false;
        warn("You can choose at most " + max + " seats.");
      } else {
        warn("");
      }
      summary();
    });

    function apply(state) {
      var lost = [];
      boxes.forEach(function (box) {
        var status = "available";
        if (state.booked.indexOf(box.value) !== -1) status = "booked";
        else if (state.reserved.indexOf(box.value) !== -1) status = "reserved";
        if (status !== "available" && box.checked) {
          box.checked = false;
          lost.push(box.value);
        }
        box.disabled = status !== "available";
        box.parentElement.className = "seat " + status;
        box.parentElement.title = box.value + ": " + status;
      });
      document.getElementById("available").textContent = state.available;
      if (lost.length) warn("Seat " + lost.join(", ") + " was just taken by someone else.");
      summary();
    }

    function refresh() {
      if (document.hidden) return;
      fetch(form.dataset.url, { cache: "no-store" })
        .then(function (response) {
          if (!response.ok || response.redirected) throw new Error("unavailable");
          return response.json();
        })
        .then(apply)
        .catch(function () { /* try again at the next tick */ });
    }

    summary();
    refresh();
    setInterval(refresh, 3000);
    document.addEventListener("visibilitychange", refresh);
  }

  var countdown = document.getElementById("countdown");
  if (countdown) {
    var deadline = Date.now() + Number(countdown.dataset.seconds) * 1000;
    var output = document.getElementById("time-left");
    var timer = setInterval(tick, 500);
    function tick() {
      var left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
      output.textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
      if (left === 0) {
        clearInterval(timer);
        // The server decides: it redirects to the seat page if the hold has ended.
        setTimeout(function () { window.location.href = countdown.dataset.expiredUrl; }, 1200);
      }
    }
    tick();
  }
})();
