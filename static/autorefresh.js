// Reloads monitoring pages that opt in with <body data-autorefresh="seconds">.
// Pauses while the tab is hidden or the user is typing, and refreshes as soon as a
// stale tab becomes visible again. Served same-origin to satisfy the CSP.
(function () {
  "use strict";
  var seconds = parseInt(document.body && document.body.dataset.autorefresh, 10);
  if (!seconds || seconds < 15) return;
  var interval = seconds * 1000;
  var loadedAt = Date.now();

  function busy() {
    var el = document.activeElement;
    if (!el) return false;
    var tag = el.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
  }

  function maybeReload() {
    if (document.visibilityState !== "visible" || busy()) return;
    if (Date.now() - loadedAt >= interval) window.location.reload();
  }

  window.setInterval(maybeReload, 5000);
  document.addEventListener("visibilitychange", maybeReload);
})();
