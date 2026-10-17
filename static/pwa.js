"use strict";

let serviceWorkerRegistration;

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("/service-worker.js", { scope: "/" })
      .then((registration) => {
        serviceWorkerRegistration = registration;
        initialisePushControls();
      })
      .catch(() => {
        setPushStatus("The app service worker could not be registered.", true);
      });
  });
}

function pushRoot() {
  return document.getElementById("push-settings");
}

function setPushStatus(message, isError = false) {
  const status = document.getElementById("push-status");
  if (!status) return;
  status.textContent = message;
  status.classList.toggle("text-down", isError);
}

// Subscribing, unsubscribing and the test push go through kvn-notify's client,
// loaded on the notifications page by {% kvn_notify_scripts %}.
function pushClient() {
  return window.kvnNotify && window.kvnNotify.client;
}

async function refreshPushControls() {
  const subscribed = await pushClient().isSubscribed();
  const enable = document.getElementById("push-enable");
  const disable = document.getElementById("push-disable");
  const test = document.getElementById("push-test");
  if (enable) enable.disabled = subscribed;
  if (disable) disable.disabled = !subscribed;
  if (test) test.disabled = !subscribed;
  setPushStatus(subscribed ? "Notifications are enabled on this device." : "Notifications are disabled on this device.");
}

async function enablePush() {
  setPushStatus("Requesting notification permission…");
  await pushClient().subscribe();
  await refreshPushControls();
}

async function disablePush() {
  await pushClient().unsubscribe();
  await refreshPushControls();
}

async function sendTestPush() {
  await pushClient().sendTest();
  setPushStatus("Test notification queued. It should arrive shortly.");
}

function initialisePushControls() {
  const root = pushRoot();
  if (!root || root.dataset.enabled !== "true") return;
  const client = pushClient();
  if (!client || client.permission() === "unsupported") {
    setPushStatus("This browser does not support Web Push.", true);
    return;
  }
  if (client.permission() === "denied") {
    setPushStatus("Notifications are blocked for this site in the browser settings.", true);
  }

  document.getElementById("push-enable")?.addEventListener("click", () => {
    enablePush().catch((error) => setPushStatus(error.message || "Notifications could not be enabled.", true));
  });
  document.getElementById("push-disable")?.addEventListener("click", () => {
    disablePush().catch((error) => setPushStatus(error.message || "Notifications could not be disabled.", true));
  });
  document.getElementById("push-test")?.addEventListener("click", () => {
    sendTestPush().catch((error) => setPushStatus(error.message || "The test could not be queued.", true));
  });
  refreshPushControls().catch(() => setPushStatus("Notification status could not be read.", true));
}

document.addEventListener("DOMContentLoaded", () => {
  if (serviceWorkerRegistration) initialisePushControls();
});
