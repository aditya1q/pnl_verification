// API access with login tokens.
// - Access token: kept only in memory (not localStorage), sent as "Authorization: Bearer".
// - Refresh token: httpOnly cookie set by the backend; scripts never see it.
// A request that gets 401 refreshes the access token once and is retried.

let accessToken = null;
let refreshing = null;
const sessionEndedListeners = new Set();

// Broker whose data the requests read and write (sent as "X-Broker"; the backend picks its database).
// Login is shared by both brokers. The choice is remembered in this browser.
export const BROKER_IDS = ["MOTILAL", "HKKR"];
const BROKER_KEY = "broker";
let currentBroker = (() => {
  try { const saved = localStorage.getItem(BROKER_KEY); return BROKER_IDS.includes(saved) ? saved : BROKER_IDS[0]; }
  catch { return BROKER_IDS[0]; }
})();
const brokerListeners = new Set();

export function getBroker() {
  return currentBroker;
}

export function setBroker(broker) {
  if (!BROKER_IDS.includes(broker) || broker === currentBroker) return;
  currentBroker = broker;
  try { localStorage.setItem(BROKER_KEY, broker); } catch { /* private mode: not remembered */ }
  brokerListeners.forEach((listener) => listener());
}

export function onBrokerChange(listener) {
  brokerListeners.add(listener);
  return () => brokerListeners.delete(listener);
}

export function setAccessToken(token) {
  accessToken = token || null;
}

// Called when the session can no longer be renewed (refresh token expired or revoked).
export function onSessionEnded(listener) {
  sessionEndedListeners.add(listener);
  return () => sessionEndedListeners.delete(listener);
}

async function readJson(response) {
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!response.ok) {
    const detail = Array.isArray(data?.detail) ? data.detail.map((d) => d.msg).join("; ") : data?.detail;
    const error = new Error(detail || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return data;
}

// The backend refused the session (as opposed to a network error or a restart, which say nothing about it).
function isRejected(err) {
  return err?.status === 401 || err?.status === 403;
}

// New access token from the refresh cookie. Concurrent callers share one request.
export function refreshSession() {
  if (!refreshing) {
    refreshing = fetch("/api/auth/refresh", { method: "POST", credentials: "same-origin" })
      .then(readJson)
      .then((data) => { setAccessToken(data.access_token); return data; })
      .catch((err) => { if (isRejected(err)) setAccessToken(null); throw err; })
      .finally(() => { refreshing = null; });
  }
  return refreshing;
}

// Fetch JSON from the backend; throws an Error with the API's detail message on failure.
export async function requestJson(url, options = {}, retry = true) {
  const headers = new Headers(options.headers || {});
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  if (!headers.has("X-Broker")) headers.set("X-Broker", currentBroker);
  const response = await fetch(url, { ...options, headers, credentials: "same-origin" });
  if (response.status === 401 && retry && !url.startsWith("/api/auth/")) {
    try {
      await refreshSession();
    } catch (err) {
      if (!isRejected(err)) throw new Error("The server could not be reached. Try again in a moment.");
      sessionEndedListeners.forEach((listener) => listener());
      throw new Error("Your session has ended. Sign in again.");
    }
    return requestJson(url, options, false);
  }
  return readJson(response);
}

// POST one file as multipart form data.
export const MAX_UPLOAD_MB = 50; // same limit as the backend
export function uploadFile(url, file) {
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
    return Promise.reject(new Error(`${file.name} is larger than ${MAX_UPLOAD_MB} MB; a broker report is far smaller. Check the file.`));
  }
  const body = new FormData();
  body.append("file", file);
  return requestJson(url, { method: "POST", body });
}

export function postJson(url, body, method = "POST") {
  return requestJson(url, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}
