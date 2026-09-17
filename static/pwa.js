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

function base64UrlToUint8Array(value) {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const decoded = atob((value + padding).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(decoded, (character) => character.charCodeAt(0));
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

function csrfToken() {
  const input = document.querySelector("#push-csrf-form input[name=csrfmiddlewaretoken]");
  return input ? input.value : "";
}

async function postPushJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": csrfToken(),
    },
    body: JSON.stringify(payload),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || "The server rejected the request.");
  return result;
}

async function refreshPushControls() {
  const registration = serviceWorkerRegistration || (await navigator.serviceWorker.ready);
  const subscription = await registration.pushManager.getSubscription();
  const enable = document.getElementById("push-enable");
  const disable = document.getElementById("push-disable");
  const test = document.getElementById("push-test");
  if (enable) enable.disabled = Boolean(subscription);
  if (disable) disable.disabled = !subscription;
  if (test) test.disabled = !subscription;
  setPushStatus(subscription ? "Notifications are enabled on this device." : "Notifications are disabled on this device.");
}

async function enablePush() {
  const root = pushRoot();
  const registration = serviceWorkerRegistration || (await navigator.serviceWorker.ready);
  setPushStatus("Requesting notification permission…");
  const subscription = await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: base64UrlToUint8Array(root.dataset.publicKey),
  });
  const data = subscription.toJSON();
  data.device_label = navigator.userAgentData?.platform || navigator.platform || "Browser";
  await postPushJson(root.dataset.subscribeUrl, data);
  await refreshPushControls();
}

async function disablePush() {
  const root = pushRoot();
  const registration = serviceWorkerRegistration || (await navigator.serviceWorker.ready);
  const subscription = await registration.pushManager.getSubscription();
  if (!subscription) {
    await refreshPushControls();
    return;
  }
  await postPushJson(root.dataset.unsubscribeUrl, { endpoint: subscription.endpoint });
  await subscription.unsubscribe();
  await refreshPushControls();
}

async function sendTestPush() {
  const root = pushRoot();
  await postPushJson(root.dataset.testUrl, {});
  setPushStatus("Test notification queued. It should arrive shortly.");
}

function initialisePushControls() {
  const root = pushRoot();
  if (!root || !root.dataset.publicKey) return;
  if (!("PushManager" in window) || !("Notification" in window)) {
    setPushStatus("This browser does not support Web Push.", true);
    return;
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
