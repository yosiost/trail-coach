/* Coach check-in tile on Today. Loaded after today.js.

   The model is asked for one only from loadCheckin() (a Today load) and from a
   button press, never from a timer or a redraw. */

let checkinShown = null;  // {checkin, today} on screen
let checkinBusy = false;  // a request that may call the model is out
let checkinRequest = 0;

const CHECKIN_WRITING = "Writing your check-in…";

function checkinWhen(c, today) {
  return c.kind === "week" ? "This week" : dayName(c.date, today);
}

function checkinButton(action, label) {
  return `<button type="button" class="btn-sec" data-checkin="${action}">${label}</button>`;
}

function checkinTile({ checkin: c, today }) {
  const writing = checkinBusy || c.state === "pending" || c.state === "due";
  let text = c.text, buttons = "";
  if (writing) {
    text = c.text || CHECKIN_WRITING;
  } else if (c.state === "ready") {
    buttons = checkinButton("chat", "Talk to the coach") + checkinButton("generate", "Refresh");
  } else if (c.state === "offer") {
    buttons = checkinButton("generate", "Get check-in");
  } else if (c.state === "error") {
    text = "Couldn't write your check-in.";
    buttons = checkinButton("generate", "Retry");
  }
  // A limit or a failed refresh: said under the text, or alone without one.
  const notice = c.notice && !writing && c.notice !== text
    ? `<p class="td-sub" role="status">${escHtml(c.notice)}</p>` : "";
  return `<div class="td-card td-checkin">
    <div class="td-label">Coach check-in · ${checkinWhen(c, today)}</div>
    ${text ? `<p class="td-checkin-text" dir="auto">${escHtml(text)}</p>` : ""}${notice}
    ${writing && c.text ? `<p class="td-sub" role="status">${CHECKIN_WRITING}</p>` : ""}
    ${buttons ? `<div class="td-actions">${buttons}</div>` : ""}
  </div>`;
}

function paintCheckin() {
  const box = document.getElementById("td-checkin");
  if (box) box.innerHTML = checkinShown && checkinShown.checkin ? checkinTile(checkinShown) : "";
}

// The last tile from earlier today, at once.
function showCachedCheckin() {
  if (checkinShown) return;
  const cached = readCache("checkin");
  if (cached && daysSince(cached.savedAt) === 0) checkinShown = cached.data;
}

function showCheckin(data) {
  checkinShown = data;
  writeCache("checkin", data);
  paintCheckin();
}

async function checkinFetch(url, method, body) {
  const res = await fetch(url, {
    method, headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json();
  if (!res.ok || data.error) throw new Error(data.error || res.statusText);
  return data;
}

// One request that may call the model. A second is never sent while it runs.
async function makeCheckin(action) {
  if (checkinBusy) return;
  const request = checkinRequest;
  checkinBusy = true;
  paintCheckin();
  let data = null;
  try { data = await checkinFetch("/api/checkin", "POST", { action }); } catch (e) { console.warn(e.message); }
  if (request !== checkinRequest) return;  // another race now
  checkinBusy = false;
  if (data) return showCheckin(data);
  if (checkinShown && checkinShown.checkin) {
    const c = checkinShown.checkin;
    c.state = c.text ? "ready" : "error";
    c.notice = c.text ? "Couldn't write your check-in." : null;
  }
  paintCheckin();
}

async function loadCheckin() {
  if (checkinBusy) return;
  const request = checkinRequest;
  let data;
  try { data = await checkinFetch("/api/checkin", "GET"); } catch (e) { return; }  // the tile stays as it was
  if (request !== checkinRequest || checkinBusy) return;
  showCheckin(data);
  // "pending": being written for an earlier load. The server answers this
  // request when it is done, without a second model call.
  if (data.checkin && ["due", "pending"].includes(data.checkin.state)) makeCheckin("auto");
}

function resetCheckin() {
  checkinRequest++;
  checkinShown = null;
  checkinBusy = false;
}

async function talkToCoach(button) {
  button.disabled = true;
  try {
    const { session_id } = await checkinFetch("/api/checkin/chat", "POST", { key: checkinShown.checkin.key });
    switchPanel("chat");
    await loadSessionsList();
    await switchSession(session_id);
  } catch (e) {
    alert(e.message);
  }
  button.disabled = false;
}

document.getElementById("today-body").addEventListener("click", e => {
  const button = e.target.closest("[data-checkin]");
  if (!button) return;
  if (button.dataset.checkin === "chat") talkToCoach(button);
  else makeCheckin("generate");
});
