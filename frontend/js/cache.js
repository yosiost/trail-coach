/* Trail Coach — last successful responses, retries and the loading/error states
   shared by Today, Week, Plan and Chat history. Loaded before app.js. */

const CACHE_PREFIX = "tc.cache.";
const RETRY_DELAYS = [1000, 3000];  // ms: two automatic retries

// Storage can be full, blocked or hold junk: the app then works without a cache.
function readCache(key) {
  try {
    const entry = JSON.parse(localStorage.getItem(CACHE_PREFIX + key));
    return entry && entry.data && entry.savedAt ? entry : null;
  } catch (e) { return null; }
}

function writeCache(key, data) {
  const entry = { data, savedAt: Date.now() };
  try { localStorage.setItem(CACHE_PREFIX + key, JSON.stringify(entry)); } catch (e) { /* no cache */ }
  return entry;
}

function clearCache() {
  try {
    Object.keys(localStorage).filter(k => k.startsWith(CACHE_PREFIX)).forEach(k => localStorage.removeItem(k));
  } catch (e) { /* no cache */ }
}

// GET a JSON endpoint. A network or server error is retried; a 4xx is not.
async function fetchJson(url) {
  for (let attempt = 0; ; attempt++) {
    try {
      // The only redirect an API call gets is to the login page.
      const res = await fetch(url, { redirect: "manual" });
      if (res.type === "opaqueredirect") {
        clearCache();
        location.assign("/login");
        return new Promise(() => {});  // the page is leaving
      }
      const data = await res.json();
      if (res.ok && !data.error) return data;
      const error = new Error(data.error || res.statusText);
      error.final = res.status < 500;
      throw error;
    } catch (e) {
      if (e.final || attempt >= RETRY_DELAYS.length) {
        console.warn(`${url}: ${e.message}`);
        throw e;
      }
      await new Promise(resolve => setTimeout(resolve, RETRY_DELAYS[attempt]));
    }
  }
}

// Whole local calendar days since a timestamp: 0 today, 1 yesterday.
function daysSince(savedAt) {
  const midnight = t => new Date(t).setHours(0, 0, 0, 0);
  return Math.round((midnight(Date.now()) - midnight(savedAt)) / 86400000);
}

function updatedLabel(savedAt) {
  const at = new Date(savedAt), days = daysSince(savedAt);
  const time = at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const day = days === 0 ? "" : days === 1 ? "yesterday "
    : `${at.toLocaleDateString("en-US", { month: "short", day: "numeric" })} `;
  return `Updated ${day}${time}`;
}

const retryButton = what => `<button type="button" class="btn-sec" data-retry="${what}">Retry</button>`;

// Above data that is on screen: how old it is, and whether refreshing it failed.
function staleLine(what, savedAt, failed) {
  const old = daysSince(savedAt) > 0;
  if (!old && !failed) return "";
  const text = [old ? updatedLabel(savedAt) : "", failed ? "Couldn't refresh." : ""].filter(Boolean).join(" · ");
  return `<div class="stale-line" role="status"><span>${text}</span>${failed ? retryButton(what) : ""}</div>`;
}

// Nothing to show at all.
function loadError(what, message) {
  return `<div class="load-error" role="alert"><p>${message}</p>${retryButton(what)}</div>`;
}

function setRefreshing(buttonId, on) {
  const button = document.getElementById(buttonId);
  button.classList.toggle("refreshing", on);
  button.setAttribute("aria-busy", on);
}
