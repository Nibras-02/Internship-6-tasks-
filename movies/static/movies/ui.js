// Theme switch, search panel and quick genre buttons.
(function () {
  var root = document.documentElement;

  document.getElementById("theme-toggle").addEventListener("click", function () {
    var next = root.dataset.theme === "light" ? "dark" : "light";
    root.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch (e) { /* still works for this page */ }
  });

  var filters = document.getElementById("filters");
  if (!filters) return;
  var genre = filters.querySelector('[name="genre"]');
  var chips = Array.from(document.querySelectorAll(".chips a"));

  function markChip() {
    chips.forEach(function (chip) {
      var on = chip.dataset.genre === genre.value;
      chip.classList.toggle("active", on);
      if (on) chip.setAttribute("aria-current", "true"); else chip.removeAttribute("aria-current");
    });
  }
  chips.forEach(function (chip) {
    chip.addEventListener("click", function (event) {
      event.preventDefault();
      genre.value = chip.dataset.genre;
      genre.dispatchEvent(new Event("input", { bubbles: true })); // filters.js reloads the results
    });
  });
  filters.addEventListener("input", markChip);

  var more = document.getElementById("more-filters");
  more.addEventListener("click", function () {
    var open = filters.classList.toggle("more");
    more.setAttribute("aria-expanded", open);
    more.textContent = open ? "Fewer filters" : "More filters";
  });

  // The search panel opens from the search button (or the "Movies" link) in the top bar.
  var panel = document.getElementById("find");
  var search = filters.querySelector('[name="q"]');

  function openSearch() {
    panel.classList.add("open");
    window.scrollTo(0, 0);
    search.focus({ preventScroll: true });
  }
  function closeSearch() {
    var params = new URLSearchParams(location.search);
    var filtered = Array.from(params).some(function (p) { return p[1] && !(p[0] === "sort" && p[1] === "popularity"); });
    var typed = new FormData(filters);
    filtered = filtered || Array.from(typed).some(function (p) { return p[1] && !(p[0] === "sort" && p[1] === "popularity"); });
    if (filtered) location.href = filters.action; // reload the front page without filters
    else panel.classList.remove("open");
  }
  document.querySelectorAll('.topbar a[href$="#find"]').forEach(function (link) {
    link.addEventListener("click", function (event) {
      event.preventDefault();
      if (link.classList.contains("icon") && panel.classList.contains("open")) closeSearch();
      else openSearch();
    });
  });
  document.getElementById("close-search").addEventListener("click", closeSearch);
  panel.addEventListener("keydown", function (event) { if (event.key === "Escape") closeSearch(); });
  if (location.hash === "#find") openSearch();
})();
