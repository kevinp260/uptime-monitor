// Instant search on the monitors page. All rows are already in the page, so typing
// just hides the ones that don't match the name or URL; nothing is fetched.
//   - The search button (or "/") opens the field; Escape or the button again clears it.
//   - Enter opens the first matching monitor.
//   - The query is kept in the address (?q=...) so the page's automatic refresh keeps it.
(function () {
  "use strict";
  var box = document.querySelector("[data-monitor-search]");
  if (!box) return;
  var toggle = box.querySelector("[data-search-toggle]");
  var input = box.querySelector("input");
  var rows = Array.prototype.slice.call(document.querySelectorAll("tr[data-search]"));
  var empty = document.querySelector("[data-search-empty]");

  function apply(query) {
    var terms = query.toLowerCase().split(/\s+/).filter(Boolean);
    var shown = 0;
    rows.forEach(function (row) {
      var text = row.getAttribute("data-search");
      var match = terms.every(function (term) { return text.indexOf(term) !== -1; });
      row.hidden = !match;
      if (match) shown += 1;
    });
    if (empty) empty.hidden = shown > 0;
    remember(query.trim());
  }

  function remember(query) {
    try {
      var url = new URL(window.location.href);
      if (query) url.searchParams.set("q", query);
      else url.searchParams.delete("q");
      window.history.replaceState(null, "", url.toString());
    } catch (e) { /* the address is a convenience only */ }
  }

  function open(focus) {
    input.hidden = false;
    box.classList.add("is-open");
    toggle.setAttribute("aria-expanded", "true");
    toggle.setAttribute("aria-label", "Clear search");
    if (focus) input.focus();
  }

  function close() {
    input.value = "";
    apply("");
    input.hidden = true;
    box.classList.remove("is-open");
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "Search monitors");
    toggle.focus();
  }

  toggle.addEventListener("click", function () {
    if (input.hidden) open(true);
    else close();
  });

  input.addEventListener("input", function () { apply(input.value); });

  input.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
    } else if (event.key === "Enter") {
      var first = rows.filter(function (row) { return !row.hidden; })[0];
      var link = first && first.querySelector("a.service-name");
      if (link) window.location.href = link.href;
    }
  });

  // "/" opens the search from anywhere on the page, unless the user is typing.
  document.addEventListener("keydown", function (event) {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
    var el = document.activeElement;
    var tag = el && el.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (el && el.isContentEditable)) return;
    event.preventDefault();
    open(true);
  });

  // Restore a search kept in the address, e.g. after the automatic refresh.
  var saved = new URLSearchParams(window.location.search).get("q");
  if (saved) {
    input.value = saved;
    open(false);
    apply(saved);
  }
})();
