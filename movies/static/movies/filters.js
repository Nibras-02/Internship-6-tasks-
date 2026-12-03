// Updates the results (and the match count) without reloading the whole page.
// If JavaScript is off, the form still works using the Apply button.
const form = document.getElementById("filters");
const results = document.getElementById("results");
let timer;
let controller;

async function loadResults(query) {
  if (controller) controller.abort(); // drop an older, slower request
  controller = new AbortController();
  results.classList.add("loading");
  try {
    const response = await fetch(`${form.action}?${query}`, {
      headers: { "X-Requested-With": "fetch" },
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok) throw new Error(response.status);
    results.innerHTML = await response.text();
    history.replaceState(null, "", `?${query}`);
    results.classList.remove("loading");
  } catch (error) {
    if (error.name !== "AbortError") window.location.search = query; // normal page load
  }
}

function applyFilters() {
  clearTimeout(timer);
  loadResults(new URLSearchParams(new FormData(form)).toString());
}

form.addEventListener("input", () => {
  clearTimeout(timer);
  timer = setTimeout(applyFilters, 350); // wait until the user pauses typing
});

form.addEventListener("submit", (event) => {
  event.preventDefault();
  applyFilters();
});

// Pagination links inside the results also update in place.
results.addEventListener("click", (event) => {
  const link = event.target.closest(".pages a");
  if (!link) return;
  event.preventDefault();
  loadResults(link.getAttribute("href").slice(1));
});
