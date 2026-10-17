// Shows the progress of a "Check now" on the monitor page and reloads the page once
// the result is recorded. Served same-origin to satisfy the CSP.
//
// Phases: waiting for the checker -> contacting the site (up to its timeout) -> done.
// If it takes much longer than the timeout, it says so, offers a refresh link and
// keeps checking less often.
(function () {
  "use strict";

  // The button: show at once that the click was taken, and block double submits.
  document.querySelectorAll("form[data-check-now-form]").forEach(function (form) {
    form.addEventListener("submit", function () {
      var button = form.querySelector("button");
      if (!button) return;
      window.setTimeout(function () {
        button.disabled = true;
        button.lastChild.textContent = " Queuing…";
      }, 0);
    });
  });

  var box = document.getElementById("check-progress");
  if (!box) return;

  var phase = box.querySelector("[data-check-phase]");
  var hint = box.querySelector("[data-check-hint]");
  var bar = box.querySelector("[data-check-bar]");
  var refresh = box.querySelector("[data-check-refresh]");
  var statusUrl = box.dataset.statusUrl;
  var timeout = parseInt(box.dataset.timeout, 10) || 10;
  var startedAt = Date.now() - (parseFloat(box.dataset.elapsed) || 0) * 1000;
  var slowAfter = timeout + 30; // seconds
  var runningSince = null;
  var finished = false;

  function elapsed() {
    return (Date.now() - startedAt) / 1000;
  }

  function show(text, hintText) {
    phase.textContent = text;
    if (hintText !== undefined) hint.textContent = hintText;
  }

  function reloadSoon() {
    window.setTimeout(function () {
      window.location.replace(window.location.href);
    }, 1500);
  }

  function finish(result) {
    finished = true;
    box.classList.remove("check-progress-slow");
    refresh.hidden = true;
    box.classList.add(result && !result.success ? "check-progress-down" : "check-progress-done");
    bar.max = 100;
    bar.value = 100;
    show(result ? "Done: " + result.summary + "." : "Done.", "Updating the page…");
    reloadSoon();
  }

  function slow() {
    box.classList.add("check-progress-slow");
    bar.removeAttribute("value");
    show(
      "This is taking longer than usual.",
      "The checker may be busy or offline. This page keeps watching and updates when the result arrives."
    );
    refresh.hidden = false;
  }

  function update(data) {
    if (!data.pending) return finish(data.result);
    if (data.running && runningSince === null) runningSince = Date.now();
    var seconds = elapsed();
    if (seconds > slowAfter) return slow();
    if (runningSince !== null) {
      var spent = (Date.now() - runningSince) / 1000;
      bar.max = timeout;
      bar.value = Math.min(spent, timeout);
      show("Contacting the site…", "It gets up to " + timeout + " seconds to answer. The page updates by itself.");
    } else if (seconds > 4) {
      show("Waiting for the checker to pick up this check…");
    }
  }

  function poll() {
    if (finished) return;
    fetch(statusUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) throw new Error("status " + response.status);
        return response.json();
      })
      .then(update)
      .catch(function () {
        if (elapsed() > slowAfter) slow();
      })
      .then(function () {
        if (!finished) window.setTimeout(poll, elapsed() > slowAfter ? 10000 : 2000);
      });
  }

  bar.removeAttribute("value"); // indeterminate until the check starts
  window.setTimeout(poll, 1000);
})();
