/* Coach check-in tile on Today. Loaded after today.js.

   The model is asked for one only from loadCheckin() (a Today load) and from a
   button press, never from a timer or a redraw. */

let checkinShown = null;  // {checkin, today} on screen
let checkinBusy = false;  // a request that may call the model is out
let checkinRequest = 0;
let checkinConfirm = null;  // key of the check-in whose rewrite is being confirmed

const CHECKIN_WRITING = "Writing your check-in…";

function checkinWhen(c, today) {
  return c.kind === "week" ? "This week" : dayName(c.date, today);
}

function checkinButton(action, label, off = false) {
  return `<button type="button" class="btn-sec" data-checkin="${action}"${off ? " disabled" : ""}>${label}</button>`;
}

// A button whose effect isn't obvious, with a line saying what it does.
function hinted(button, hint) {
  return `<div class="td-action">${button}<p class="td-sub">${hint}</p></div>`;
}

// Talk to the coach, and Rewrite: which asks before it calls the model.
function readyButtons(c) {
  const chat = hinted(checkinButton("chat", "Talk to the coach"),
    `Opens a chat about this ${c.kind === "week" ? "week" : "session"}. Same chat each time.`);
  if (c.rewrites_left === 0) {
    return chat + hinted(checkinButton("ask", "Rewrite", true), "No rewrites left today");
  }
  if (checkinConfirm !== c.key) {
    return chat + hinted(checkinButton("ask", "Rewrite"), "Writes a new check-in from the same data.");
  }
  return `${chat}<div class="td-action">
    <p class="td-checkin-ask" role="status">Write this check-in again? Uses 1 of today's ${c.day_cap || 2}.</p>
    <div class="td-actions-row">${checkinButton("generate", "Rewrite")}${checkinButton("cancel", "Cancel")}</div>
  </div>`;
}

function checkinTile({ checkin: c, today }) {
  const writing = checkinBusy || c.state === "pending" || c.state === "due";
  let text = c.text, buttons = "";
  if (writing) {
    text = c.text || CHECKIN_WRITING;
  } else if (c.state === "ready") {
    buttons = readyButtons(c);
  } else if (c.state === "offer") {
    buttons = hinted(checkinButton("generate", "Get check-in"), "Writes a short comment from your data.");
  } else if (c.state === "error") {
    text = "Couldn't write your check-in.";
    buttons = hinted(checkinButton("generate", "Retry"), "Tries to write it again.");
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
  checkinConfirm = null;
  // A button is for the check-in on screen, which may no longer be the due one.
  const key = action === "generate" ? checkinShown.checkin.key : undefined;
  checkinBusy = true;
  paintCheckin();
  let data = null;
  try { data = await checkinFetch("/api/checkin", "POST", { action, key }); } catch (e) { console.warn(e.message); }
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
  checkinConfirm = null;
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
  const action = button.dataset.checkin;
  if (action === "chat") talkToCoach(button);
  else if (action === "generate") makeCheckin("generate");
  else {
    checkinConfirm = action === "ask" ? checkinShown.checkin.key : null;
    paintCheckin();
  }
});
