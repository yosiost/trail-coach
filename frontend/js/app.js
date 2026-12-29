/* Trail Coach — frontend logic */

// ── Panel switching ──────────────────────────────────────────────
let chatShown = false;  // Today is the default, so chat first renders hidden
function switchPanel(target) {
  // Panels without a tab of their own are reached through More.
  const tab = document.querySelector(`.nav-item[data-panel="${target}"]`) ? target : "more";
  document.querySelectorAll(".nav-item").forEach(n => {
    n.classList.toggle("active", n.dataset.panel === tab);
  });
  document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
  document.getElementById(`panel-${target}`).classList.add("active");
  if (target === "today") loadToday();
  if (target === "chat" && !chatShown) {
    chatShown = true;
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }
  if (target === "week" && !weekLoaded) openWeek();
  if (target === "plan" && !planLoaded) loadPlan();
  if (target === "progress") loadProgress();
  if (target === "course" && !courseLoaded) renderCourse();
  if (target === "race" && !raceLoaded) renderRace();
  if (target === "profile" && !profileLoaded) renderProfile();
  if (target === "trails" && !trailsLoaded) renderLocations();
  if (target === "settings" && !settingsLoaded) renderSettings();
  if (target === "admin") renderAdmin();
}

// A More page shows its skeleton (index.html) until its data is in.
function setLoading(panel, on) {
  document.querySelector(`#panel-${panel} .page`)?.classList.toggle("is-loading", on);
}

// ── Race switching: reset every race-scoped view and reload ───────
// Called after the active race changes (races.js). All race-scoped panels are
// driven by lazy-load guards + cached data; clearing them makes each refetch.
async function reloadForActiveRace() {
  weekLoaded = planLoaded = raceLoaded = profileLoaded = courseLoaded = trailsLoaded = false;
  settingsLoaded = false;
  COURSE_DATA = null; COURSE_STORY = []; RACE_ELEVATION = [];
  planRows = [];
  clearCache();
  resetToday(); resetWeek(); resetPlan(); resetAdmin();
  ["race", "profile", "course", "trails", "progress"].forEach(p => setLoading(p, true));

  // Chat threads are per-race — reload the list and open the newest (or a blank).
  resetChat();
  await startChat(newChat);

  await loadGoal().then(syncRaceTargetTime);

  const active = document.querySelector(".panel.active");
  if (active) switchPanel(active.id.replace("panel-", ""));
}

// ── Profile: course facts + cutoffs (data-driven from /api/course) ──
let profileLoaded = false;
async function renderProfile() {
  try { await loadCourseData(); } catch (e) { /* no course */ }
  setLoading("profile", false);
  const meta = document.getElementById("profile-meta");
  const wrap = document.getElementById("profile-img-wrap");
  if (!COURSE_DATA) { if (meta) meta.textContent = "No course configured yet — add one during onboarding."; profileLoaded = true; return; }
  const c = COURSE_DATA;
  if (meta) meta.innerHTML = `<strong>${c.distance_km}km · ${c.vert_m}m↑</strong>${c.high_point ? ` · High point: ${c.high_point}` : ""}${c.route ? `<br><span class="help">${c.route}</span>` : ""}`;
  const cutoffs = c.cutoffs || [];
  if (wrap) wrap.innerHTML = cutoffs.length
    ? `<div class="card"><table class="cutoff-table"><thead><tr><th>Checkpoint</th><th>Cutoff</th></tr></thead><tbody>${cutoffs.map(x => `<tr><td>${x.point}</td><td class="status-watch">${x.time}</td></tr>`).join("")}</tbody></table></div>`
    : "";
  profileLoaded = true;
}

// ── Locations: the athlete's training-location knowledge base ──────
let trailsLoaded = false;
async function renderLocations() {
  const host = document.getElementById("locations-list");
  if (!host) { trailsLoaded = true; return; }
  let refs = [];
  try { const r = await fetch("/api/references?category=trails"); if (r.ok) refs = await r.json(); } catch (e) { /* none */ }
  setLoading("trails", false);
  const items = (Array.isArray(refs) ? refs : []).filter(r => r.name !== "course_profile");
  host.innerHTML = items.length
    ? items.map(r => `<div class="card loc-card"><h2>${r.name.replace(/_/g, " ")}</h2><p>${r.content}</p></div>`).join("")
    : `<p class="card help">No training locations yet. Tell the coach about one in chat.</p>`;
  trailsLoaded = true;
}


document.querySelectorAll(".nav-item, .more-item").forEach(item => {
  item.addEventListener("click", () => switchPanel(item.dataset.panel));
});

// ── Chat (sessions stored in localStorage — survives server restarts) ─────
const messagesEl      = document.getElementById("chat-messages");
const inputEl         = document.getElementById("chat-input");
const sendBtn         = document.getElementById("chat-send");
const sessionListEl   = document.getElementById("session-list");
const chatSidebar     = document.getElementById("chat-sidebar");
const sidebarOverlay  = document.getElementById("chat-sidebar-overlay");
const btnNewChat      = document.getElementById("btn-new-chat");
const btnHistory      = document.getElementById("btn-history");
const btnCloseSidebar = document.getElementById("btn-close-sidebar");
const personaBtns     = document.querySelectorAll(".persona-btn");

const STORAGE_KEY = "trail-chat-sessions";

const PERSONA_LABELS     = { coach: "Coach", dietitian: "Dietitian", analyst: "Analyst" };
const PERSONA_PLACEHOLDER = { coach: "Ask coach…", dietitian: "Ask dietitian…", analyst: "Ask analyst…" };

// In-memory session list (metadata only; no messages). Loaded from server.
let _sessions = [];
// Full message history for the active session.
let _currentMessages = [];
let currentSessionId = null;
let currentPersona = "coach";
let sessionsState = "loading";  // until the list arrives: "ok" or "failed"
let chatRequest = 0;            // bumped by whatever takes over the thread
let chatLoading = false;        // a thread is on its way: sending would overwrite it
const SESSIONS_SKELETON = document.getElementById("session-list").innerHTML;
const THREAD_SKELETON = document.getElementById("chat-messages").innerHTML;

function setPersona(persona) {
  currentPersona = PERSONA_LABELS[persona] ? persona : "coach";
  personaBtns.forEach(b => b.classList.toggle("active", b.dataset.persona === currentPersona));
  inputEl.placeholder = PERSONA_PLACEHOLDER[currentPersona];
  const sessionMeta = _sessions.find(s => s.id === currentSessionId);
  if (sessionMeta) sessionMeta.persona = currentPersona;
}

personaBtns.forEach(btn => {
  btn.addEventListener("click", () => setPersona(btn.dataset.persona));
});

// ── Chat inspector: what the model saw on the last turn ─────────────────────
const inspectOverlay = document.getElementById("inspect-overlay");
const inspectBody    = document.getElementById("inspect-body");
let inspectText = "";

function escHtml(s) {
  return String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function approxTokens(s) { return Math.round((s || "").length / 4).toLocaleString(); }

function inspectSection(title, sub, body, open = false) {
  return `<details${open ? " open" : ""}><summary>${escHtml(title)} <span>${escHtml(sub)}</span></summary><pre>${escHtml(body)}</pre></details>`;
}

function renderInspect(t) {
  const fmtMs = ms => (ms == null ? "?" : ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`);
  const head = t.preview
    ? `Preview: no reply yet since the server started. This is what the next ${t.persona} reply would get.`
    : `Last reply · ${t.persona} · ${new Date(t.at).toLocaleString()}`;
  const timing = [`Context: ${fmtMs(t.context_ms)} ${t.context_cached ? "(cached)" : "(built)"}`];
  (t.rounds || []).forEach((r, i) => {
    const tools = r.tools.map(x => `${x.name} ${fmtMs(x.ms)}`).join(", ");
    const u = r.usage ? ` · tokens in ${r.usage.prompt ?? "?"} (cached ${r.usage.cached ?? 0}) out ${r.usage.completion ?? "?"}` : "";
    timing.push(`Model call ${i + 1}: first token ${fmtMs(r.ttft_ms)}, done ${fmtMs(r.llm_ms)}${u}${tools ? ` → tools: ${tools}` : ""}`);
  });
  if (t.total_ms != null) timing.push(`<strong>Total: ${fmtMs(t.total_ms)}</strong>`);

  const convo = (t.messages || []).map(m => `── ${m.role} ──\n${m.content}`).join("\n\n");
  let html = `<div class="ins-meta">${escHtml(head)}<br>Model: ${escHtml(t.model)}</div>`;
  html += `<div class="ins-timing">${timing.map(x => x.startsWith("<strong>") ? x : escHtml(x)).join("<br>")}</div>`;
  html += inspectSection("Live context", `${t.context.length.toLocaleString()} chars ≈ ${approxTokens(t.context)} tokens`, t.context, true);
  html += inspectSection("System prompt", `${t.system.length.toLocaleString()} chars ≈ ${approxTokens(t.system)} tokens`, t.system);
  if (!t.preview) html += inspectSection("Conversation sent", `${t.messages.length} messages`, convo);
  (t.rounds || []).forEach((r, i) => r.tools.forEach(x => {
    html += inspectSection(`Tool: ${x.name}`, `model call ${i + 1} · ${fmtMs(x.ms)}`,
      `args:\n${JSON.stringify(x.args, null, 2)}\n\nresult:\n${x.result}`);
  }));
  inspectBody.innerHTML = html;

  inspectText = [head, `Model: ${t.model}`, ...timing.map(x => x.replace(/<[^>]+>/g, "")),
    "", "=== LIVE CONTEXT ===", t.context, "", "=== SYSTEM PROMPT ===", t.system,
    ...(t.preview ? [] : ["", "=== CONVERSATION SENT ===", convo]),
    ...(t.rounds || []).flatMap((r, i) => r.tools.map(x =>
      `\n=== TOOL ${x.name} (call ${i + 1}) ===\nargs: ${JSON.stringify(x.args)}\nresult:\n${x.result}`)),
  ].join("\n");
}

async function openInspect() {
  inspectOverlay.hidden = false;
  inspectBody.textContent = "Loading…";
  try {
    const res = await fetch(`/api/chat/debug?persona=${encodeURIComponent(currentPersona)}`);
    const t = await res.json();
    if (!res.ok) throw new Error(t.error || res.statusText);
    renderInspect(t);
  } catch (e) {
    inspectBody.textContent = `Could not load: ${e.message}`;
  }
}

document.getElementById("btn-inspect").addEventListener("click", openInspect);
document.getElementById("inspect-close").addEventListener("click", () => { inspectOverlay.hidden = true; });
inspectOverlay.addEventListener("click", e => { if (e.target === inspectOverlay) inspectOverlay.hidden = true; });
document.getElementById("inspect-copy").addEventListener("click", async e => {
  try {
    await navigator.clipboard.writeText(inspectText);
    e.target.textContent = "Copied ✓";
  } catch {
    e.target.textContent = "Copy failed";
  }
  setTimeout(() => { e.target.textContent = "Copy all"; }, 1500);
});

function makeTitle(text) {
  const t = text.trim();
  if (t.length <= 50) return t;
  const cut = t.slice(0, 50);
  const sp  = cut.lastIndexOf(" ");
  return (sp > 20 ? cut.slice(0, sp) : cut) + "…";
}

function appendMsg(role, text) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.dir = "auto";
  if (role === "user" || role === "assistant") {
    // Text lives in its own element so the copy button isn't part of it.
    const body = document.createElement("div");
    body.className = "msg-text";
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "msg-copy";
    copy.title = "Copy text";
    copy.textContent = "⧉";
    copy.addEventListener("click", () => copyText(body.dataset.raw, copy));
    div.append(body, copy);
    setMsgText(div, text);
  } else {
    div.textContent = text;
  }
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return div;
}

// Replies are rendered as markdown; what the athlete typed is shown as typed.
function setMsgText(msgEl, text) {
  const body = msgEl.querySelector(".msg-text");
  if (!body) { msgEl.textContent = text; return; }
  body.dataset.raw = text;
  if (msgEl.classList.contains("assistant")) renderMarkdown(body, text);
  else body.textContent = text;
}

// Plain-text copy (no bubble styling). Falls back to a hidden textarea where
// the async clipboard API is unavailable (older iOS, non-HTTPS).
async function copyText(text, btn) {
  let ok = false;
  try {
    await navigator.clipboard.writeText(text);
    ok = true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:0;left:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    ta.remove();
  }
  if (btn) {
    const prev = btn.textContent;
    btn.textContent = ok ? "✓" : "✕";
    setTimeout(() => { btn.textContent = prev; }, 1200);
  }
}

// Live progress for one coach turn: a list of steps streamed by the server
// ({status, id} events) plus an elapsed timer. Collapses to "Thought for Ns"
// when the reply is done.
function createProgress(label) {
  const el = document.createElement("div");
  el.className = "msg thinking progress";
  const head = document.createElement("div");
  head.className = "progress-head";
  const list = document.createElement("div");
  list.className = "progress-steps";
  el.append(head, list);
  messagesEl.appendChild(el);

  const started = Date.now();
  const steps = new Map();  // id -> element
  let current = null;
  const secs = () => Math.round((Date.now() - started) / 1000);
  const tick = () => { head.textContent = `${label} is working… ${secs()}s`; };
  tick();
  const timer = setInterval(tick, 1000);

  return {
    el,
    step(text, id) {
      const key = id || text;
      let row = steps.get(key);
      if (!row) {
        if (current) current.classList.replace("active", "done");
        row = document.createElement("div");
        row.className = "progress-step active";
        steps.set(key, row);
        list.appendChild(row);
        current = row;
      }
      row.textContent = text;
      messagesEl.scrollTop = messagesEl.scrollHeight;
    },
    // Keep the reply below the steps even when tokens arrive between steps.
    placeAfter(node) { el.after(node); },
    finish() {
      clearInterval(timer);
      if (current) current.classList.replace("active", "done");
      el.classList.add("finished");
      head.textContent = `Thought for ${secs()}s · ${steps.size} step${steps.size === 1 ? "" : "s"}`;
      head.onclick = () => el.classList.toggle("expanded");
    },
    remove() { clearInterval(timer); el.remove(); },
  };
}

// Failed turn: say what happened and offer Retry (same message, no retyping)
// and Edit (puts the text back in the box).
function showTurnError(message, text, retry) {
  const div = document.createElement("div");
  div.className = "msg system turn-error";
  const msg = document.createElement("span");
  msg.textContent = message;
  const retryBtn = document.createElement("button");
  retryBtn.type = "button";
  retryBtn.textContent = "↻ Retry";
  retryBtn.addEventListener("click", () => { div.remove(); retry(); });
  const editBtn = document.createElement("button");
  editBtn.type = "button";
  editBtn.textContent = "✎ Edit";
  editBtn.addEventListener("click", () => {
    inputEl.value = text;
    inputEl.dispatchEvent(new Event("input"));
    inputEl.focus();
  });
  div.append(msg, retryBtn, editBtn);
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function openSidebar()  { chatSidebar.classList.add("open");    sidebarOverlay.classList.add("visible"); }
function closeSidebar() { chatSidebar.classList.remove("open"); sidebarOverlay.classList.remove("visible"); }

btnHistory.addEventListener("click", openSidebar);
btnCloseSidebar.addEventListener("click", closeSidebar);
sidebarOverlay.addEventListener("click", closeSidebar);

function formatSessionDate(isoStr) {
  const d        = new Date(isoStr);
  const diffDays = Math.floor((Date.now() - d) / 86400000);
  if (diffDays === 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  if (diffDays < 7)  return d.toLocaleDateString("en-US", { weekday: "short" });
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function renderSessionList() {
  sessionListEl.innerHTML = "";
  if (_sessions.length === 0 && sessionsState === "loading") {
    sessionListEl.innerHTML = SESSIONS_SKELETON;
    return;
  }
  if (_sessions.length === 0 && sessionsState === "failed") {
    sessionListEl.innerHTML = "";  // the thread says so and has the Retry
    return;
  }
  if (_sessions.length === 0) {
    sessionListEl.innerHTML = '<div style="padding:12px;color:var(--ink-muted);font-size:11px">No previous chats</div>';
    return;
  }
  _sessions.forEach(s => {
    const item = document.createElement("div");
    item.className = "session-item" + (s.id === currentSessionId ? " active" : "");
    item.dataset.id = s.id;
    const msgs = Math.ceil((s.message_count || 0) / 2);  // a check-in chat opens with one
    const personaTag = PERSONA_LABELS[s.persona] || PERSONA_LABELS.coach;
    item.innerHTML =
      `<div class="session-title">${s.title.replace(/</g, "&lt;")}</div>` +
      `<div class="session-meta">${formatSessionDate(s.updated_at)} · ${msgs} msg${msgs === 1 ? "" : "s"} · ${personaTag}</div>` +
      `<button class="session-delete" title="Delete">✕</button>`;
    item.addEventListener("click", e => {
      if (!e.target.classList.contains("session-delete")) switchSession(s.id);
    });
    item.querySelector(".session-delete").addEventListener("click", e => {
      e.stopPropagation();
      deleteSession(s.id);
    });
    sessionListEl.appendChild(item);
  });
}

async function switchSession(id) {
  const request = ++chatRequest;
  chatLoading = true;
  messagesEl.innerHTML = THREAD_SKELETON;
  closeSidebar();
  let session = null;
  try { session = await fetchJson(`/api/sessions/${id}`); } catch (e) { /* shown below */ }
  if (request !== chatRequest) return;
  chatLoading = false;
  // On failure no thread is current, so what is typed next starts a new chat.
  currentSessionId = session ? id : null;
  _currentMessages = (session && session.messages) || [];
  if (session) {
    setPersona(session.persona || "coach");
    messagesEl.innerHTML = "";
    _currentMessages.forEach(m => appendMsg(m.role, m.content));
  } else {
    messagesEl.innerHTML = loadError(`session:${id}`, "Couldn't load this chat.");
  }
  renderSessionList();
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function newChat() {
  chatRequest++;
  chatLoading = false;
  currentSessionId     = null;
  _currentMessages     = [];
  setPersona("coach");
  messagesEl.innerHTML = "";
  appendMsg("system", "New conversation — ask your coach or dietitian anything.");
  renderSessionList();
  closeSidebar();
  inputEl.focus();
}

async function deleteSession(id) {
  try {
    await fetch(`/api/sessions/${id}`, { method: "DELETE" });
  } catch (e) {
    console.error("deleteSession failed:", e);
  }
  _sessions = _sessions.filter(s => s.id !== id);
  if (id === currentSessionId) newChat();
  else renderSessionList();
}

async function loadSessionsList() {
  if (!_sessions.length) { sessionsState = "loading"; renderSessionList(); }
  try {
    const data = await fetchJson("/api/sessions");
    const listed = Array.isArray(data) ? data : [];
    // A chat started while the list was on its way may not be in it yet.
    const current = _sessions.find(s => s.id === currentSessionId);
    _sessions = current && !listed.some(s => s.id === current.id) ? [current, ...listed] : listed;
    sessionsState = "ok";
  } catch (e) {
    sessionsState = "failed";  // a list already on screen stays
  }
  renderSessionList();
}

function resetChat() {
  chatRequest++;
  chatLoading = false;
  currentSessionId = null;
  _currentMessages = [];
  _sessions = [];
  sessionsState = "loading";
  messagesEl.innerHTML = THREAD_SKELETON;
  renderSessionList();
}

// The list, then the newest thread; `empty` draws the chat when there is none.
async function startChat(empty) {
  const request = chatRequest;
  messagesEl.innerHTML = THREAD_SKELETON;
  await loadSessionsList();
  if (request !== chatRequest) return;  // the athlete has started or picked a chat
  if (sessionsState === "failed") messagesEl.innerHTML = loadError("chat", "Couldn't load your chats.");
  else if (_sessions.length) await switchSession(_sessions[0].id);
  else empty();
}

function greetChat() {
  messagesEl.innerHTML = "";
  appendMsg("system", "Trail Coach ready — ask your coach anything.");
}

// One-time migration: move any existing localStorage sessions to the server.
// Only clears localStorage after confirming the server can read them back.
async function migrateLocalStorage() {
  const raw = localStorage.getItem(STORAGE_KEY);
  if (!raw) return;
  let stored;
  try { stored = JSON.parse(raw); } catch { localStorage.removeItem(STORAGE_KEY); return; }
  if (!Array.isArray(stored) || stored.length === 0) { localStorage.removeItem(STORAGE_KEY); return; }

  const results = await Promise.allSettled(stored.map(s =>
    fetch(`/api/sessions/${s.id}`, {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify(s),
    }).then(r => r.ok ? r : Promise.reject(r.status))
  ));

  const anySucceeded = results.some(r => r.status === "fulfilled");
  if (!anySucceeded) return; // keep localStorage if server is unreachable

  // Verify at least one session is readable before wiping localStorage
  try {
    const check = await fetch("/api/sessions");
    const list  = await check.json();
    if (Array.isArray(list) && list.length > 0) {
      localStorage.removeItem(STORAGE_KEY);
    }
  } catch (e) {
    // keep localStorage
  }
}

btnNewChat.addEventListener("click", newChat);

async function sendMessage() {
  const text = inputEl.value.trim();
  if (!text || sendBtn.disabled || chatLoading) return;
  chatRequest++;
  messagesEl.querySelectorAll(".skel, .load-error").forEach(el => el.remove());
  inputEl.value = "";
  inputEl.style.height = "auto";

  // Ensure we have an active session
  let sessionMeta = _sessions.find(s => s.id === currentSessionId);
  if (!sessionMeta) {
    const now = new Date().toISOString();
    currentSessionId = Date.now().toString();
    sessionMeta = {
      id:            currentSessionId,
      title:         makeTitle(text),
      created_at:    now,
      updated_at:    now,
      message_count: 0,
      persona:       currentPersona,
    };
    _sessions.unshift(sessionMeta);
  }

  appendMsg("user", text);
  await runTurn(sessionMeta, text);
}

const RESUME_ATTEMPTS = 5;
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

// Resolves at once if the page is visible, else when it next becomes visible.
function whenVisible() {
  if (document.visibilityState === "visible") return Promise.resolve();
  return new Promise(resolve => {
    const on = () => {
      if (document.visibilityState !== "visible") return;
      document.removeEventListener("visibilitychange", on);
      resolve();
    };
    document.addEventListener("visibilitychange", on);
  });
}

function newTurnId() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
}

// A 404 only means "no turn here". If the POST itself threw, it may never
// have reached the app, so give it exactly one more chance under the same id.
function shouldRepostLostTurn(postFailed, reposted) {
  return Boolean(postFailed) && !reposted;
}

// One request/response round. On failure the user's message stays on screen
// but out of the history, and the error offers Retry, which calls this again.
async function runTurn(sessionMeta, text) {
  const sessionId = sessionMeta.id;
  sendBtn.disabled = true;
  const messages = [..._currentMessages, { role: "user", content: text }];
  _currentMessages = messages;
  const progress = createProgress(PERSONA_LABELS[currentPersona]);
  let assistantBubble = null;

  const fail = (message) => {
    progress.remove();
    if (assistantBubble) assistantBubble.remove();  // drop a half-written reply
    _currentMessages = messages.slice(0, -1);
    if (currentSessionId === sessionId) {
      showTurnError(message, text, () => runTurn(sessionMeta, text));
    }
  };

  // The turn runs on the server under this id, so a dropped stream (phone
  // backgrounded the page: Safari says "Load failed") can be resumed.
  const turnId   = newTurnId();
  const persona  = currentPersona;   // keep the retry identical to the first POST
  const postBody = JSON.stringify({ messages, persona, turn_id: turnId, session_id: sessionId });
  let received   = 0;  // data events seen; the resume point on the server
  let fullReply   = "";
  let planUpdated = false;
  let fuelUpdated = false;
  let finished    = false;
  let errored     = false;
  let postFailed  = false;  // POST threw: no response, so maybe no turn exists
  let reposted    = false;  // only re-send a lost POST once
  let lastError   = "the stream ended early";

  const postTurn = async () => {
    try {
      return await fetch("/api/chat/stream", {
        method:  "POST",
        headers: { "Content-Type": "application/json" },
        body:    postBody,
      });
    } catch (e) {
      lastError = e.message;
      return null;
    }
  };

  // Read one response's SSE events until it ends. Throws on a network drop.
  const consume = async (res) => {
    const reader  = res.body.getReader();
    const decoder = new TextDecoder();
    let sseBuffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) return;

      sseBuffer += decoder.decode(value, { stream: true });
      const parts = sseBuffer.split("\n\n");
      sseBuffer = parts.pop(); // keep any incomplete event

      for (const part of parts) {
        for (const line of part.split("\n")) {
          if (!line.startsWith("data: ")) continue;  // also skips ": keepalive"
          received++;
          let evt;
          try { evt = JSON.parse(line.slice(6)); } catch { continue; }

          if (evt.error) {
            errored = true;
            fail(`Error: ${evt.error}`);
            return;
          }

          if (evt.status) progress.step(evt.status, evt.id);

          if (evt.token !== undefined) {
            if (!assistantBubble) {
              assistantBubble = appendMsg("assistant", "");
              progress.placeAfter(assistantBubble);
            }
            fullReply += evt.token;
            setMsgText(assistantBubble, fullReply);
            messagesEl.scrollTop = messagesEl.scrollHeight;
          }

          if (evt.done) {
            finished    = true;
            planUpdated = evt.plan_updated;
            fuelUpdated = evt.fuel_updated;
          }
        }
      }
    }
  };

  try {
    const res = await postTurn();
    postFailed = res === null;  // the request may still have reached the server: resume below

    if (res && !res.ok) {
      const data = await res.json().catch(() => ({ error: res.statusText }));
      fail(`Error: ${data.error}`);
      return;
    }
    if (res) {
      try { await consume(res); } catch (e) { lastError = e.message; }
    }

    // Dropped before the final event: wait until the page is visible, then
    // pick the turn up where it left off. The server kept working meanwhile.
    for (let attempt = 0; !finished && !errored && attempt < RESUME_ATTEMPTS; attempt++) {
      await whenVisible();
      await sleep(attempt === 0 ? 300 : 1500 * attempt);
      let r;
      try {
        r = await fetch(`/api/chat/stream/${turnId}?from=${received}`);
      } catch (e) {
        lastError = e.message;
        continue;
      }
      if (r.status === 404) {
        const lost = "the server lost this reply";
        lastError = lost;
        // A cold start / proxy can swallow the POST before it starts a turn.
        // Re-send it once under the same id: turns.start() is idempotent, so
        // a turn that did start is never run twice.
        if (shouldRepostLostTurn(postFailed, reposted)) {
          reposted = true;
          const again = await postTurn();
          if (again === null) { lastError = lost; break; }  // re-send failed too
          if (!again.ok) {
            const data = await again.json().catch(() => ({ error: again.statusText }));
            fail(`Error: ${data.error}`);
            return;
          }
          try { await consume(again); } catch (e) { lastError = e.message; }
          continue;
        }
        break;
      }
      if (!r.ok) { lastError = r.statusText || `HTTP ${r.status}`; continue; }
      try { await consume(r); } catch (e) { lastError = e.message; }
    }

    if (errored) return;
    if (!finished) {
      fail(`Connection lost (${lastError}). Your message is kept. Tap Retry to send it again.`);
      return;
    }

    progress.finish();
    if (!assistantBubble) {
      assistantBubble = appendMsg("assistant", fullReply || "(no response)");
    }

    _currentMessages = [...messages, { role: "assistant", content: fullReply }];

    // Update in-memory metadata
    sessionMeta.updated_at    = new Date().toISOString();
    sessionMeta.message_count = _currentMessages.length;
    _sessions = [sessionMeta, ..._sessions.filter(s => s.id !== sessionId)];

    // Persist to server
    fetch(`/api/sessions/${sessionId}`, {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({
        title:      sessionMeta.title,
        messages:   _currentMessages,
        created_at: sessionMeta.created_at,
        updated_at: sessionMeta.updated_at,
        persona:    sessionMeta.persona || currentPersona,
      }),
    }).catch(e => console.error("session persist failed:", e));

    // Reload plan if coach updated it
    if (planUpdated) {
      planLoaded = false;
      if (document.getElementById("panel-plan").classList.contains("active")) {
        loadPlan();
      }
    }

    // Reload race fueling if the dietitian updated it
    if (fuelUpdated) {
      raceLoaded = false;
      if (document.getElementById("panel-race").classList.contains("active")) {
        renderRace();
      }
    }
  } catch (e) {
    fail(`Something went wrong (${e.message}). Your message is kept. Tap Retry to send it again.`);
  } finally {
    renderSessionList();
    sendBtn.disabled = false;
    inputEl.focus();
  }
}

sendBtn.addEventListener("click", sendMessage);
inputEl.addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(); }
});

// ── Voice dictation (browser Web Speech API) ─────────────────────────────────
// One language at a time (the API can't mix): tap the language button to cycle
// the configured list; the choice is remembered. Hidden on browsers without the
// API (e.g. Firefox). Chrome transcribes on Google's servers, Safari on Apple's
// or on-device; nothing goes through this app's server until you send.
function dictationLangLabel(code) {
  const tag = String(code || "").trim().split(/[-_]/)[0];
  return (tag || "EN").slice(0, 3).toUpperCase();
}

function buildDictationLangs({ browserLang, storedLangs, legacyLang } = {}) {
  const norm = (v) => {
    const s = String(v || "").trim().replace(/_/g, "-");
    return s;
  };
  const dedupe = (list) => {
    const out = [];
    const seen = new Set();
    for (const item of list) {
      const code = norm(item);
      if (!code) continue;
      const key = code.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(code);
    }
    return out;
  };

  if (Array.isArray(storedLangs) && storedLangs.length) {
    const list = dedupe(storedLangs);
    if (list.length) return list;
  }

  const legacy = norm(legacyLang);
  if (legacy) {
    // Preserve existing EN/HE installs (and the legacy choice) while keeping
    // both languages available, as before.
    const base = ["en-US", "he-IL"];
    return dedupe([legacy, ...base]);
  }

  const browser = norm(browserLang);
  const list = dedupe([browser, "en-US"]);
  return list.length ? list : ["en-US"];
}

// Exposed for tests (no bundler/node runtime in prod).
const _td = { buildDictationLangs, dictationLangLabel };
if (typeof window !== "undefined") window.TrailCoachDictation = _td;
if (typeof globalThis !== "undefined") globalThis.TrailCoachDictation = _td;

(function setupVoice() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return;
  const group = document.getElementById("voice-group");
  const mic   = document.getElementById("voice-mic");
  const langB = document.getElementById("voice-lang");
  let rec = null, base = "", finalText = "", discard = false, restart = false;

  function readLangs() {
    let storedLangs = null;
    let legacyLang = null;
    try {
      const raw = localStorage.getItem("voiceLangs");
      if (raw) storedLangs = JSON.parse(raw);
    } catch {}
    try { legacyLang = localStorage.getItem("voiceLang"); } catch {}
    const browserLang = (navigator.languages && navigator.languages[0]) || navigator.language || "";
    return buildDictationLangs({ browserLang, storedLangs, legacyLang });
  }

  let LANGS = readLangs().map(code => ({ code, label: dictationLangLabel(code) }));
  let langIdx = 0;
  function syncLangIdx() {
    let preferred = null;
    try { preferred = localStorage.getItem("voiceLang"); } catch {}
    const idx = LANGS.findIndex(l => l.code.toLowerCase() === String(preferred || "").toLowerCase());
    langIdx = idx >= 0 ? idx : 0;
  }
  syncLangIdx();

  const showLang = () => { if (LANGS[langIdx]) langB.textContent = LANGS[langIdx].label; };
  function refreshLangs() {
    const next = readLangs().map(code => ({ code, label: dictationLangLabel(code) }));
    if (next.length) LANGS = next;
    syncLangIdx();
    showLang();
  }
  window.TrailCoachDictation.refresh = refreshLangs;
  showLang();
  group.hidden = false;

  function stop() { if (rec) rec.stop(); }
  function discardAndStop() {  // message sent: late results must not refill the box
    if (!rec) return;
    discard = true;
    rec.onresult = null;
    rec.abort();
  }

  function start() {
    rec = new SR();
    rec.lang = LANGS[langIdx].code;
    rec.continuous = true;
    rec.interimResults = true;
    base = inputEl.value ? inputEl.value.replace(/\s*$/, " ") : "";
    finalText = "";
    discard = restart = false;
    rec.onresult = e => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) finalText += r[0].transcript;
        else interim += r[0].transcript;
      }
      inputEl.value = base + finalText + interim;
      inputEl.dispatchEvent(new Event("input"));  // auto-resize
    };
    rec.onerror = e => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        appendMsg("system", "Microphone blocked: allow it for this site in the browser settings.");
      } else if (e.error !== "no-speech" && e.error !== "aborted") {
        appendMsg("system", `Dictation error: ${e.error}`);
      }
    };
    rec.onend = () => {
      rec = null;
      mic.classList.remove("listening");
      mic.title = "Dictate";
      if (!discard) {
        inputEl.value = base + finalText || inputEl.value;  // drop a dangling interim
        inputEl.dispatchEvent(new Event("input"));
      }
      if (restart) start();  // language switched mid-dictation
    };
    rec.start();
    mic.classList.add("listening");
    mic.title = "Stop dictation";
  }

  mic.addEventListener("click", () => (rec ? stop() : start()));
  langB.addEventListener("click", () => {
    langIdx = (langIdx + 1) % LANGS.length;
    showLang();
    try { localStorage.setItem("voiceLang", LANGS[langIdx].code); } catch {}
    if (rec) { restart = true; stop(); }  // onend restarts in the new language
  });
  // Sending while dictating: stop so late results don't refill the box.
  sendBtn.addEventListener("click", discardAndStop, true);
  inputEl.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) discardAndStop(); }, true);
})();

// Old browser-only chats move to the server; the list is then read again.
migrateLocalStorage().then(loadSessionsList);

// auto-resize textarea
inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = Math.min(inputEl.scrollHeight, 120) + "px";
});

// ── Week panel ───────────────────────────────────────────────────
let weekLoaded = false;
let selectedWeekStart = null;
let detailView = false;
let lastWeekData = null;
let weekShown = null;    // {start, data, savedAt} on screen
let weekFailed = false;  // the last refresh failed
let weekDrawn = "";

const titleEl    = document.getElementById("week-title");
const summaryEl  = document.getElementById("week-summary");
const daysEl     = document.getElementById("week-days");
const weekSelect = document.getElementById("week-select");
const WEEK_SKELETON = daysEl.innerHTML;
const TITLE_SKELETON = titleEl.innerHTML;

const SOURCE_LINKS = {
  garmin: { label: "Garmin", url: id => `https://connect.garmin.com/modern/activity/${id}` },
  strava: { label: "Strava", url: id => `https://www.strava.com/activities/${id}` },
};

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Sport name before an actual; extras (not this session's sport) are dimmed.
function activityLabel(a) {
  if (!a.label) return "";
  const cls = a.counts === false ? "act-type extra" : "act-type";
  const tip = a.counts === false ? ` title="Extra activity: doesn't complete this session"` : "";
  return `<span class="${cls}"${tip}>${escapeHtml(a.label)}</span> · `;
}

function activityLink(id) {
  const src = SOURCE_LINKS[lastWeekData && lastWeekData.source];
  if (!id || !src) return "";
  return ` <a class="src-link" href="${src.url(id)}" target="_blank" title="View on ${src.label}">↗ ${src.label}</a>`;
}

const WEEK_TILES = [
  ["Run time", "time_min", v => fmtMinutes(v), "h"],
  ["Distance", "km",       v => `${Math.round(v * 10) / 10}`, "km"],
  ["Climbing", "vert_m",   v => `${Math.round(v)}`, "m"],
];

// "above" / "under" at 20% or more off plan, "on track" otherwise, null when
// there is nothing to judge. Under is measured against what was due before
// today and above against what was due through today, so today's session
// counts neither way until the day is over. In a past week both are the week.
function weekTileStatus(totals, key, started) {
  const done = totals.done && totals.done[key];
  const due = totals.before_today[key], upTo = totals.through_today[key];
  if (!started || done == null || !totals.planned[key]) return null;
  if (due && done <= due * 0.8) return "under";
  if (upTo && done >= upTo * 1.2) return "above";
  return "on track";
}

function weekTiles(data) {
  const started = data.start <= localToday();  // a future week is not judged
  return `<div class="wk-tiles">${WEEK_TILES.map(([label, key, fmt, unit]) => {
    const status = weekTileStatus(data.totals, key, started);
    const done = data.totals.done ? data.totals.done[key] : null;
    const planned = data.totals.planned[key];
    const off = status === "above" || status === "under";
    const colour = { "on track": "normal", above: "better", under: "watch" }[status];
    return `<div class="td-card${off ? " td-attention" : ""}">
      <div class="td-head"><span class="td-label">${label}</span>${
        status ? `<span class="td-light status-${colour}">${status}</span>` : ""}</div>
      <div class="td-value">${done == null ? "—" : `${fmt(done)}<span class="td-unit">${unit}</span>`}</div>
      ${planned == null ? "" : `<div class="td-sub">of ${fmt(planned)} ${unit} planned</div>`}
    </div>`;
  }).join("")}</div>`;
}

const given = v => v && v !== "0" && v !== "—";

function actualLine(a) {
  const parts = [`${a.distance_km} km`, `${a.duration_min} min`];
  if (a.elev_gain_m) parts.push(`${a.elev_gain_m} m↑`);
  if (a.avg_hr) parts.push(`${a.avg_hr} bpm (${escHtml(a.zone)})`);
  const extra = a.counts === false;
  return `<div class="td-sub wk-actual${extra ? " extra" : ""}">${extra ? "Extra · " : "Ran · "}${activityLabel(a)}${parts.join(" · ")}${activityLink(a.id)}</div>`;
}

function weekDay(row, hero) {
  const word = row.unchecked ? uncheckedText(lastWeekData.source)
    : { done: "done", missed: "missed", rest: "rest", today: "today" }[row.status];
  const colour = { done: "normal", missed: "off" }[row.status];
  const facts = [
    given(row.planned_km) ? `${row.planned_km} km` : "",
    given(row.planned_vert) ? `${row.planned_vert} m↑` : "",
    given(row.planned_zone) ? row.planned_zone : "",
  ];
  const line = facts.filter(Boolean).join(" · ");
  const actuals = row.actuals || (row.actual ? [row.actual] : []);
  const name = escHtml(row.session);
  return `<div class="${hero ? "td-hero wk-day" : "td-card td-row wk-day"}">
    <div class="td-head"><span class="td-label">${escHtml(row.day)}</span>${
      word ? `<span class="td-light${colour ? ` status-${colour}` : ""}">${word}</span>` : ""}</div>
    ${hero ? `<h2 dir="auto">${name}</h2>` : `<div class="td-title" dir="auto">${name}</div>`}
    ${line ? (hero ? `<p>${escHtml(line)}</p>` : `<div class="td-sub">${escHtml(line)}</div>`) : ""}
    ${given(row.notes) ? `<div class="td-sub wk-notes" dir="auto">${escHtml(row.notes)}</div>` : ""}
    ${actuals.map(actualLine).join("")}${hero ? ELEVATION : ""}
  </div>`;
}

// Table view: what was done (with its HR), one line pair per activity.
function weekActual(a, named, mark) {
  const extra = a.counts === false;
  const label = a.label ? escHtml(a.label) : "";
  const name = extra ? ["Extra", label].filter(Boolean).join(" · ") : named ? label : "";
  const src = a.id && SOURCE_LINKS[lastWeekData && lastWeekData.source];
  const figure = a.distance_km ? `${a.distance_km} km` : `${a.duration_min} min`;
  const figures = `${name ? `<div class="wk-kind">${name}</div>` : ""}
      <div>${figure}${src ? ` <span aria-hidden="true">↗</span>` : ""}</div>
      ${a.elev_gain_m ? `<div>${a.elev_gain_m} m↑</div>` : ""}`;
  return `<div class="wk-act${extra ? " extra" : ""}${src ? " linked" : ""}">
    <div role="cell">${mark}${src
      ? `<a class="wk-link" href="${src.url(a.id)}" target="_blank" rel="noopener" title="View on ${src.label}">${figures}</a>`
      : figures}</div>
    <div role="cell">${a.avg_hr ? `<div>${a.avg_hr}</div><div>${escHtml(a.zone)}</div>` : "—"}</div>
  </div>`;
}

function weekTableRow(row, today) {
  const planned = [
    given(row.planned_km) ? `${row.planned_km} km` : "",
    given(row.planned_vert) ? `${row.planned_vert} m↑` : "",
    given(row.planned_zone) ? row.planned_zone : "",
  ].filter(Boolean);
  const actuals = row.actuals || (row.actual ? [row.actual] : []);
  let mark = {
    done: `<div class="wk-mark status-normal">✓ Done</div>`,
    missed: `<div class="wk-mark status-off">Missed</div>`,
    unknown: `<div class="wk-mark">Unknown</div>`,
  }[row.status] || "";
  if (row.unchecked) mark = `<div class="wk-mark">${uncheckedText(lastWeekData.source)}</div>`;
  const [weekday, , date] = row.day.split(" ");
  // Name the sports only when a day's activities differ.
  const mixed = new Set(actuals.filter(a => a.counts !== false).map(a => a.label)).size > 1;
  return `<div class="wk-row${today ? " today" : ""}" role="row">
    <div role="cell"><div class="wk-mark">${escHtml(weekday)}</div>${date ? Number(date) : ""}</div>
    <div role="cell" class="wk-session" dir="auto" title="${escapeHtml(row.session)}">${escHtml(row.session)}</div>
    <div role="cell" class="wk-planned">${planned.map(p => `<div>${escHtml(p)}</div>`).join("") || "—"}</div>
    <div class="wk-done">${actuals.length
      ? actuals.map((a, i) => weekActual(a, mixed, i ? "" : mark)).join("")
      : `<div role="cell">${mark || "—"}</div><div role="cell"></div>`}</div>
  </div>`;
}

function plannedActual(rows) {
  const today = localToday();
  const cols = ["Day", "Session", "Planned", "Actual", "HR"];
  return `<div role="table" aria-label="Planned and actual">
    <div class="wk-row wk-cols" role="row">${cols.map(c => `<div role="columnheader">${c}</div>`).join("")}</div>
    ${rows.map(r => weekTableRow(r, r.date === today)).join("")}
  </div>`;
}

function renderWeek(data, note = "") {
  lastWeekData = data;
  const number = String(data.week_num).replace(/^W/i, "");
  titleEl.textContent = data.week_num ? `Week ${number} · ${data.phase}` : "No plan";
  const outage = outageLine(data.garmin_error, data.activities_as_of, data.source);
  summaryEl.innerHTML = note + (outage
    ? `<p class="td-note status-off">${escHtml(outage)}</p>` : "") + weekTiles(data);
  const next = data.rows.find(r => r.status === "today");  // one orange card per screen
  daysEl.innerHTML = !data.rows.length ? `<p class="td-note">No sessions planned this week.</p>`
    : detailView ? data.rows.map(r => weekDay(r, r === next)).join("")
    : plannedActual(data.rows);
}

function setDetailView(on) {
  detailView = on;
  const btn = document.getElementById("btn-toggle-detail");
  btn.classList.toggle("active", on);
  btn.setAttribute("aria-pressed", on);
  if (weekShown) paintWeek();
}

// The nearest planned week before (-1) or after (+1) the selected one.
function adjacentWeek(step) {
  const starts = [...weekSelect.options].map(o => o.value);
  const past = starts.filter(s => step < 0 ? s < selectedWeekStart : s > selectedWeekStart);
  return step < 0 ? past[past.length - 1] : past[0];
}

function syncWeekNav() {
  document.getElementById("btn-prev-week").disabled = !adjacentWeek(-1);
  document.getElementById("btn-next-week").disabled = !adjacentWeek(1);
}

function goToAdjacentWeek(step) {
  const start = adjacentWeek(step);
  if (!start) return;
  weekSelect.value = start;
  loadWeek(start);
}

function localToday() {
  return new Date().toLocaleDateString("en-CA");  // YYYY-MM-DD
}

function currentWeekStart() {
  const today = new Date();
  const day   = today.getDay(); // 0=Sun
  today.setDate(today.getDate() - day);
  return today.toLocaleDateString("en-CA");  // the local date, as in localToday()
}

function fillWeekSelect(weeks) {
  if (!Array.isArray(weeks)) return;
  const current = currentWeekStart();
  weekSelect.innerHTML = "";
  weeks.forEach(w => {
    const opt    = document.createElement("option");
    opt.value    = w.start;
    const start  = new Date(w.start + "T00:00:00");
    const end    = new Date(w.end   + "T00:00:00");
    const fmt    = d => d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
    let label    = `${w.week_num} · ${w.phase} (${fmt(start)}–${fmt(end)})`;
    if (w.start === current) label = "▶ " + label;
    opt.textContent = label;
    weekSelect.appendChild(opt);
  });
  weekSelect.value = selectedWeekStart || current;
  syncWeekNav();
}

async function populateWeekSelect() {
  try { fillWeekSelect(writeCache("weeks", await fetchJson("/api/weeks")).data); }
  catch (e) { /* the cached list, if any, stays */ }
}

// The week list and the week don't wait for each other.
function openWeek() {
  selectedWeekStart = currentWeekStart();
  const cached = readCache("weeks");
  if (cached) fillWeekSelect(cached.data);
  populateWeekSelect();
  loadWeek();
}

function paintWeek() {
  const age = weekShown ? daysSince(weekShown.savedAt) : 0;
  const drawn = JSON.stringify([weekShown && [weekShown.start, weekShown.data], age, weekFailed, detailView,
    age || weekFailed ? weekShown && weekShown.savedAt : 0]);
  if (drawn === weekDrawn) return;
  weekDrawn = drawn;
  if (!weekShown) {
    lastWeekData = null;
    titleEl.innerHTML = weekFailed ? "Week" : TITLE_SKELETON;
    summaryEl.innerHTML = "";
    daysEl.innerHTML = weekFailed ? loadError("week", "Couldn't load this week.") : WEEK_SKELETON;
    return;
  }
  const { data, savedAt } = weekShown;
  const today = localToday();
  // A cached "today" that has passed is just a planned day.
  const rows = data.rows.map(r => r.status === "today" && r.date !== today ? { ...r, status: "" } : r);
  renderWeek({ ...data, rows }, staleLine("week", savedAt, weekFailed));
}

let weekRequest = 0;

async function loadWeek(start = selectedWeekStart, force = false) {
  if (!start) return;
  selectedWeekStart = start;
  const request = ++weekRequest;
  syncWeekNav();
  if (!weekShown || weekShown.start !== start) {
    const cached = readCache(`week.${start}`);
    weekShown = cached && { start, ...cached };
  }
  weekFailed = false;
  paintWeek();
  setRefreshing("btn-refresh-week", true);
  let data = null;
  try { data = await fetchJson(`/api/week?start=${start}${force ? "&force=1" : ""}`); } catch (e) { /* shown below */ }
  if (request !== weekRequest) return;  // another week was picked meanwhile
  if (data) {
    weekShown = { start, ...writeCache(`week.${start}`, data) };
    weekLoaded = true;
  }
  weekFailed = !data;
  setRefreshing("btn-refresh-week", false);
  paintWeek();
}

function resetWeek() {
  weekRequest++;
  weekShown = selectedWeekStart = null;
  weekFailed = false;
  weekSelect.innerHTML = "";
  setRefreshing("btn-refresh-week", false);
  paintWeek();
}

weekSelect.addEventListener("change", () => loadWeek(weekSelect.value));
document.getElementById("btn-prev-week").addEventListener("click", () => goToAdjacentWeek(-1));
document.getElementById("btn-next-week").addEventListener("click", () => goToAdjacentWeek(1));
document.getElementById("btn-refresh-week").addEventListener("click", () => {
  if (!weekSelect.options.length) populateWeekSelect();
  loadWeek(selectedWeekStart || currentWeekStart(), true);
});
document.getElementById("btn-toggle-detail").addEventListener("click", () => setDetailView(!detailView));

// ── Full Plan panel ──────────────────────────────────────────────
let planLoaded = false;
let planRows = [];
const planWeeksEl  = document.getElementById("plan-weeks");
const planPhasesEl = document.getElementById("plan-phases");
const planFilter   = document.getElementById("plan-filter");
const planBody     = document.getElementById("plan-body");
const PLAN_SKELETON = planWeeksEl.innerHTML;
let planRequest = 0;

const shortDate = iso => new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" });
const dateSpan = (a, b) => a === b ? shortDate(a) : `${shortDate(a)} – ${shortDate(b)}`;

// Plan rows (one per day, in date order) grouped into weeks.
function planWeeks(rows) {
  const weeks = [];
  rows.forEach(r => {
    let w = weeks[weeks.length - 1];
    if (!w || w.week !== r.week) {
      w = { week: r.week, phase: r.phase, start: r.date, end: r.date, km: 0, vert: 0, rows: [] };
      weeks.push(w);
    }
    w.end = r.date;
    w.km += Number(r.km) || 0;
    w.vert += Number(r.vert) || 0;
    w.rows.push(r);
  });
  const today = localToday();
  const started = weeks.filter(w => w.start <= today);
  const latest = started[started.length - 1];
  if (latest) {
    const sixOn = new Date(`${latest.start}T00:00:00Z`);
    sixOn.setUTCDate(sixOn.getUTCDate() + 6);
    latest.current = today <= latest.end || today <= sixOn.toISOString().slice(0, 10);
  }
  return weeks;
}

function renderPhases(weeks) {
  const phases = [];
  weeks.forEach(w => {
    let p = phases[phases.length - 1];
    if (!p || p.name !== w.phase) phases.push(p = { name: w.phase, start: w.start, weeks: 0 });
    p.end = w.end;
    p.weeks++;
    p.current = p.current || w.current;
  });
  planPhasesEl.innerHTML = phases.map(p => `<div class="pl-phase${p.current ? " current" : ""}" style="flex-grow:${p.weeks}">
    <div class="td-label">${escHtml(p.name)}</div>
    <div class="td-sub">${dateSpan(p.start, p.end)}</div>
  </div>`).join("");
}

let openWeeks = new Set();  // weeks the user opened, as last seen unfiltered
let shownQuery = "";

function renderPlan() {
  const q = planFilter.value.toLowerCase();
  const matches = r => [r.week, r.session, r.phase, r.date].some(v => String(v).toLowerCase().includes(q));
  const today = localToday();
  // A filter forces weeks open, so don't read that state back.
  if (!shownQuery) openWeeks = new Set([...planWeeksEl.querySelectorAll("details[open]")].map(d => d.dataset.week));
  shownQuery = q;
  const html = planWeeks(planRows).map(w => {
    const rows = q ? w.rows.filter(matches) : w.rows;
    if (!rows.length) return "";
    const totals = [`${Math.round(w.km * 10) / 10} km`, `${Math.round(w.vert)} m↑`].join(" · ");
    return `<details class="pl-week${w.current ? " current" : ""}" data-week="${escHtml(w.week)}"${q || openWeeks.has(w.week) ? " open" : ""}>
      <summary>
        <span class="td-head"><span class="td-label">${escHtml(w.week)} · ${dateSpan(w.start, w.end)}</span>${
          w.current ? `<span class="td-light">This week</span>` : ""}</span>
        <span class="td-title">${totals}</span>
        <span class="td-sub">${escHtml(w.phase)}</span>
      </summary>
      ${rows.map(r => `<div class="pl-session${r.date < today ? " past" : ""}">
        <div class="td-label">${fmtDay(r.date)}${r.date === today ? " · Today" : ""}</div>
        <div class="td-title" dir="auto">${escHtml(r.session)}</div>
        <div class="td-sub">${escHtml([given(r.km) ? `${r.km} km` : "", given(r.vert) ? `${r.vert} m↑` : "", given(r.zone) ? r.zone : ""].filter(Boolean).join(" · "))}</div>
      </div>`).join("")}
    </details>`;
  }).join("");
  planWeeksEl.innerHTML = html || `<p class="td-note">No sessions match.</p>`;
}

function planMessage(html) {
  planPhasesEl.innerHTML = "";
  planWeeksEl.innerHTML = `<p class="td-note">${html}</p>`;
}

// "is-loading" and "no-data" hide the controls that have nothing to act on.
function setPlanState(loading, noData) {
  planBody.classList.toggle("is-loading", loading);
  planBody.classList.toggle("no-data", noData);
}

async function loadPlan() {
  const request = ++planRequest;
  const shown = planBody.querySelector(".pl-week") !== null;  // keep it while refreshing
  planBody.querySelector(".stale-line")?.remove();
  if (!shown) {
    setPlanState(true, true);
    planPhasesEl.innerHTML = "";
    planWeeksEl.innerHTML = PLAN_SKELETON;
  }
  let data = null;
  try { data = await fetchJson("/api/plan"); } catch (e) { /* shown below */ }
  if (request !== planRequest) return;
  if (!data) {
    setPlanState(false, !shown);
    if (shown) planPhasesEl.insertAdjacentHTML("beforebegin", staleLine("plan", Date.now(), true));
    else planWeeksEl.innerHTML = loadError("plan", "Couldn't load your plan.");
    return;
  }
  setPlanState(false, false);
  planRows = data;
  const range = document.getElementById("plan-range");
  range.textContent = planRows.length ? dateSpan(planRows[0].date, planRows[planRows.length - 1].date) : "";
  if (!planRows.length) {
    planMessage("No training plan yet. Tap <strong>Generate plan</strong> to have the coach build one from your goal race, or upload a CSV.");
  } else {
    renderPhases(planWeeks(planRows));
    renderPlan();
  }
  planLoaded = true;
}

function resetPlan() {
  planRequest++;
  setPlanState(true, true);
  document.getElementById("plan-range").textContent = "";
  planPhasesEl.innerHTML = "";
  planWeeksEl.innerHTML = PLAN_SKELETON;
}

// Retry buttons on every screen that can fail to load.
document.addEventListener("click", e => {
  const button = e.target.closest("[data-retry]");
  if (!button) return;
  const what = button.dataset.retry;
  if (what === "today") loadToday();
  if (what === "week") { if (!weekSelect.options.length) populateWeekSelect(); loadWeek(selectedWeekStart || currentWeekStart()); }
  if (what === "plan") loadPlan();
  if (what === "admin") { resetAdmin(); renderAdmin(); }
  if (what === "chat") startChat(greetChat);
  if (what.startsWith("session:")) switchSession(what.slice("session:".length));
});

const btnGeneratePlan = document.getElementById("btn-generate-plan");
if (btnGeneratePlan) btnGeneratePlan.addEventListener("click", async () => {
  const status = document.getElementById("plan-gen-status");
  if (!confirm("Generate a training plan from your goal race? This replaces the plan from its start week to race day; earlier weeks are kept.")) return;
  btnGeneratePlan.disabled = true;
  const label = btnGeneratePlan.textContent;
  btnGeneratePlan.textContent = "Generating…";
  status.style.display = "block";
  status.style.color = "var(--ink-muted)";
  status.textContent = "Building your plan — this can take up to a minute…";
  try {
    const res = await fetch("/api/plan/generate", { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Generation failed");
    status.style.color = "var(--status-normal)";
    status.textContent = `Done — ${data.weeks} weeks from ${data.start}, ${data.sessions} sessions. Loading…`;
    planLoaded = false; weekLoaded = false; raceLoaded = false;  // refresh dependent views
    await loadPlan();
    await populateWeekSelect();
    setTimeout(() => { status.style.display = "none"; }, 4000);
  } catch (e) {
    status.style.color = "var(--status-off)";
    status.textContent = e.message;
  } finally {
    btnGeneratePlan.disabled = false;
    btnGeneratePlan.textContent = label;
  }
});

planFilter.addEventListener("input", renderPlan);

// ── Progress panel ──────────────────────────────────────────────
let predictionChart = null;
const goalCardEl      = document.getElementById("goal-summary-card");
const analyzeBtn      = document.getElementById("btn-analyze-now");
const analyzeStatusEl = document.getElementById("analyze-status");
const historyListEl   = document.getElementById("prediction-history-list");
const goalForm        = document.getElementById("goal-edit-form");

function fmtHms(hms) {
  const parts = hms.split(":");
  return parts[2] === "00" ? `${parts[0]}:${parts[1]}` : hms;
}

async function loadGoal() {
  try {
    const res = await fetch("/api/goal");
    if (!res.ok) return null;
    return await res.json();
  } catch (e) {
    return null;
  }
}

async function loadPredictions(limit = 50) {
  try {
    const res  = await fetch(`/api/goal/predictions?limit=${limit}`);
    const data = await res.json();
    return Array.isArray(data) ? data : [];
  } catch (e) {
    return [];
  }
}

function syncRaceTargetTime(goal) {
  const el = document.getElementById("race-target-time");
  if (el && goal && !goal.error) el.textContent = `~${fmtHms(goal.aspirational_time_hms)}`;
  const meta = document.getElementById("race-meta");
  if (meta && goal && !goal.error) {
    meta.innerHTML = `<strong>${goal.race_name}</strong> · ${goal.race_date} · ${goal.distance_km}km · ${goal.vert_m}m↑ · Target <span id="race-target-time">~${fmtHms(goal.aspirational_time_hms)}</span>`;
  }
}

function renderGoalSummary(goal) {
  if (!goal || goal.error) {
    goalCardEl.innerHTML = `<div class="help">No active goal set.</div>`;
    return;
  }
  goalCardEl.innerHTML = `
    <div class="goal-card-header">
      <div class="goal-race-name">${goal.race_name}</div>
      <div class="goal-race-date">${goal.race_date} · ${goal.days_to_race}d away</div>
    </div>
    <div class="goal-card-targets">
      <div>Aspirational: <span>${fmtHms(goal.aspirational_time_hms)}</span></div>
      <div>Realistic band: <span>${fmtHms(goal.realistic_min_hms)}–${fmtHms(goal.realistic_max_hms)}</span></div>
    </div>
    <div class="goal-card-meta">${goal.distance_km}km · ${goal.vert_m}m↑</div>
  `;
  syncRaceTargetTime(goal);
}

// ── Chart colours come from tokens.css ──
function token(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// Decimal hours as h:mm.
function hoursHm(hours) {
  const min = Math.round(hours * 60);
  return `${Math.floor(min / 60)}:${String(min % 60).padStart(2, "0")}`;
}

function chartAxis(format) {
  return {
    ticks: { color: token("--ink-soft"), maxRotation: 0, autoSkipPadding: 12, ...(format && { callback: format }) },
    grid: { display: false }, border: { display: false },
  };
}

function renderPredictionChart(goal, predictions) {
  const canvas = document.getElementById("prediction-chart");
  if (!canvas) return;
  // The card keeps its size with nothing to plot, so the page does not jump.
  document.getElementById("prediction-empty").hidden = !!predictions.length;
  if (typeof Chart === "undefined") return;
  const labels = predictions.map(p =>
    new Date(p.predicted_at).toLocaleDateString("en-US", { month: "short", day: "numeric" })
  );
  const predictedHrs    = predictions.map(p => p.predicted_time_sec / 3600);
  const lowHrs          = goal ? predictions.map(() => goal.realistic_min_sec / 3600) : [];
  const highHrs         = goal ? predictions.map(() => goal.realistic_max_sec / 3600) : [];
  const aspirationalHrs = goal ? predictions.map(() => goal.aspirational_time_sec / 3600) : [];

  if (predictionChart) predictionChart.destroy();
  predictionChart = null;
  if (!predictions.length) return;
  const ink = token("--ink");
  const band = { borderWidth: 0, pointRadius: 0, pointHitRadius: 0, backgroundColor: `${ink}1f` };
  predictionChart = new Chart(canvas, {
    type: "line",
    data: {
      labels,
      datasets: [
        { ...band, label: "Realistic band", data: lowHrs, fill: "+1" },
        { ...band, label: "Realistic max", data: highHrs, fill: false },
        {
          label: "Aspirational", data: aspirationalHrs, borderColor: token("--status-better"),
          backgroundColor: token("--status-better"), borderDash: [6, 4], borderWidth: 2, pointRadius: 0, fill: false,
        },
        {
          label: "Predicted", data: predictedHrs, borderColor: ink, backgroundColor: ink,
          borderWidth: 2, pointRadius: predictedHrs.map((_, i) => i === predictedHrs.length - 1 ? 4 : 0),
          pointHoverRadius: 4, pointHitRadius: 8, fill: false, tension: 0.15, clip: false,
        },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { labels: { color: token("--ink-muted"), boxWidth: 12, boxHeight: 2,
          filter: item => item.text !== "Realistic max" } },
        tooltip: { callbacks: { label: item => `${item.dataset.label}: ${hoursHm(item.parsed.y)}` } },
      },
      scales: { x: chartAxis(), y: { ...chartAxis(v => hoursHm(v)), grace: "10%" } },
    },
  });
}

function renderPredictionHistory(predictions) {
  document.getElementById("prediction-history").hidden = !predictions.length;
  const reversed = [...predictions].reverse(); // most recent first
  historyListEl.innerHTML = reversed.map(p => `
    <div class="card prediction-item verdict-${p.verdict.replace(/[^a-z-]/g, "")}">
      <div class="prediction-item-header">
        <span class="prediction-date">${p.predicted_at.slice(0, 10)}</span>
        <span class="prediction-time">${fmtHms(p.predicted_time_hms)}</span>
        <span class="prediction-verdict">${p.verdict}</span>
      </div>
      <div class="prediction-reasoning" dir="auto">${p.reasoning.replace(/</g, "&lt;")}</div>
    </div>
  `).join("");
}

async function loadProgress() {
  const [goal, predictions] = await Promise.all([loadGoal(), loadPredictions()]);
  setLoading("progress", false);
  renderGoalSummary(goal);
  renderPredictionChart(goal, predictions);
  renderPredictionHistory(predictions);
  if (goal && !goal.error) {
    document.getElementById("goal-aspirational").value  = fmtHms(goal.aspirational_time_hms);
    document.getElementById("goal-realistic-min").value = fmtHms(goal.realistic_min_hms);
    document.getElementById("goal-realistic-max").value = fmtHms(goal.realistic_max_hms);
  }
}

const ANALYZE_TRIGGER_PROMPT =
  "Analyze my current training progress against my active race goal. Review recent weeks, " +
  "compare to the goal, and save a race prediction with your verdict.";

analyzeBtn.addEventListener("click", async () => {
  analyzeBtn.disabled = true;
  analyzeStatusEl.style.display = "";
  analyzeStatusEl.textContent = "Analyzing… (this can take a minute)";
  try {
    const res = await fetch("/api/chat", {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({
        messages: [{ role: "user", content: ANALYZE_TRIGGER_PROMPT }],
        persona:  "analyst",
      }),
    });
    const data = await res.json();
    if (data.error) {
      analyzeStatusEl.textContent = `Error: ${data.error}`;
    } else {
      analyzeStatusEl.style.display = "none";
      await loadProgress();
    }
  } catch (e) {
    analyzeStatusEl.textContent = `Network error: ${e.message}`;
  } finally {
    analyzeBtn.disabled = false;
  }
});

goalForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {
    aspirational_time:  document.getElementById("goal-aspirational").value.trim(),
    realistic_min_time: document.getElementById("goal-realistic-min").value.trim(),
    realistic_max_time: document.getElementById("goal-realistic-max").value.trim(),
  };
  try {
    const res = await fetch("/api/goal", {
      method:  "PUT",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify(body),
    });
    const data = await res.json();
    if (data.error) { alert(`Error: ${data.error}`); return; }
    await loadProgress();
  } catch (e) {
    alert(`Network error: ${e.message}`);
  }
});

// Start the app once the DOM is ready
document.addEventListener("DOMContentLoaded", async () => {
  showCachedToday();  // before any request, so the screen is not waiting on one

  // First-run gate: an unconfigured instance shows the onboarding wizard instead
  // of the (empty) app. If the check fails, fall through to the app as normal.
  try {
    const st = await (await fetch("/api/config/status")).json();
    if (st && st.onboarded === false && typeof renderOnboarding === "function") {
      clearCache();
      renderOnboarding();
      return;
    }
  } catch (e) { /* status unavailable — load the app normally */ }

  loadToday();
  startChat(greetChat);
  loadGoal().then(syncRaceTargetTime);
  if (typeof loadRaces === "function") loadRaces();

  inputEl.focus();
});

// ── Race panel (Plan + Fueling sub-views) ─────────────────────────
let raceLoaded = false;

// Per-checkpoint race pacing is not yet derived from the course data — the panel
// shows an empty state until it is (see roadmap: data-drive the Race Plan panel).
// The Fueling sub-view below is fully data-driven from /api/race/fuel.
const RACE_PLAN = [];
const STORY_END_KM = [];

// Story chapters are coarser than checkpoint sections, so several checkpoints
// can share one chapter. Show the full narrative only on the checkpoint that
// ends the chapter; give mid-chapter checkpoints a pointer to it instead of a
// duplicate paragraph.
function storyForCheckpoint(cp) {
  const i = STORY_END_KM.findIndex(e => cp.km <= e + 0.001);
  if (i < 0 || !COURSE_STORY[i]) return null;
  const isEnd = Math.abs(cp.km - STORY_END_KM[i]) < 0.001;
  const endCp = RACE_PLAN.find(c => Math.abs(c.km - STORY_END_KM[i]) < 0.001);
  return { story: COURSE_STORY[i], isEnd, endName: endCp ? endCp.name : null };
}

// Badges mark exceptions only; an ordinary checkpoint has none.
const RACE_TYPE_BADGE = {
  cutoff:     { label: "CUT",   cls: "cutoff" },
  critical:   { label: "CRUX",  cls: "critical" },
};

function renderRacePlan() {
  const tbody = document.getElementById("race-plan-tbody");
  if (!RACE_PLAN.length) {
    tbody.innerHTML = `<tr><td colspan="4" style="color:var(--ink-muted);padding:16px">Per-checkpoint pacing isn't set up yet. See the <strong>Course</strong> tab for the elevation profile, and the <strong>Fueling Plan</strong> tab for your race fueling.</td></tr>`;
    return;
  }
  tbody.innerHTML = RACE_PLAN.map((cp, i) => {
    const prev = RACE_PLAN[i - 1];
    const badge = RACE_TYPE_BADGE[cp.type];
    const badgeHtml = badge ? `<span class="race-badge race-badge-${badge.cls}">${badge.label}</span>` : "";
    const flag = cp.flag ? ` ${cp.flag}` : "";

    // Standalone section stats (this checkpoint relative to the previous one).
    let detailInner;
    if (prev) {
      const secKm   = +(cp.km - prev.km).toFixed(1);
      const secUp   = cp.up - prev.up;
      const secDown = cp.down - prev.down;
      const net     = cp.alt - prev.alt;
      const grade   = secKm > 0 ? Math.round((secUp / (secKm * 1000)) * 100) : 0;
      const cutoffLine = cp.cutoff
        ? `<div class="race-detail-cut">Cutoff ${cp.cutoff}${cp.eta ? ` · ETA ${cp.eta}` : ""}</div>` : "";
      const s = storyForCheckpoint(cp);
      let storyHtml = "";
      if (s && s.isEnd) {
        // The notes above are this same text when the checkpoint ends the chapter.
        if (s.story.text !== cp.notes) storyHtml = `<div class="race-detail-story">
             <div class="race-detail-story-label">On course · ${s.story.name}</div>
             <p dir="auto">${s.story.text}</p>
           </div>`;
      } else if (s) {
        storyHtml = `<div class="race-detail-story">
             <div class="race-detail-story-label">Part of “${s.story.name}”</div>
             <p class="race-detail-story-note">Mid-section waypoint — full course story shown under ${s.endName}.</p>
           </div>`;
      }
      detailInner = `
        <div class="race-detail-section">${prev.name} → ${cp.name}</div>
        <div class="race-detail-stats">
          <span>${secKm} km</span>
          <span class="up">↑ ${secUp}m</span>
          <span class="down">↓ ${secDown}m</span>
          <span>${net >= 0 ? "+" : ""}${net}m net</span>
          <span>~${grade}% avg</span>
        </div>
        ${cutoffLine}
        <div class="race-detail-notes" dir="auto">${cp.notes}</div>
        ${storyHtml}`;
    } else {
      detailInner = `
        <div class="race-detail-section">${cp.name} · ${cp.alt}m</div>
        <div class="race-detail-notes" dir="auto">${cp.notes}</div>`;
    }

    return `
      <tr class="race-row row-${cp.type}" data-idx="${i}">
        <td><span class="race-cp-name">${cp.name}${flag}</span> ${badgeHtml}<span class="race-chevron">›</span></td>
        <td>${cp.km}</td>
        <td>${cp.up}m</td>
        <td>${cp.eta || "—"}</td>
      </tr>
      <tr class="race-detail-row" data-detail="${i}" hidden>
        <td colspan="4"><div class="race-detail-card">${detailInner}</div></td>
      </tr>`;
  }).join("");

  tbody.querySelectorAll(".race-row").forEach(row => {
    row.addEventListener("click", () => {
      const idx = row.dataset.idx;
      const detail = tbody.querySelector(`.race-detail-row[data-detail="${idx}"]`);
      const open = !detail.hidden;
      detail.hidden = open;
      row.classList.toggle("expanded", !open);
    });
  });
}

// Fueling by aid-station segment — served from /api/race/fuel so the dietitian's
// chat edits (update_race_fuel_plan) flow straight into this panel.
async function renderRaceFuel() {
  const list = document.getElementById("race-fuel-list");
  let data;
  try {
    const res = await fetch("/api/race/fuel");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
  } catch (e) {
    list.innerHTML = `<div class="fuel-total">Couldn't load fueling plan (${e.message}).</div>`;
    return;
  }
  const segments = data.segments || [];
  list.innerHTML = segments.map(f => {
    const rate = f.rate;
    const rateCls = rate >= 80 ? "on" : rate >= 65 ? "mid" : "low";
    return `
      <div class="card fuel-card">
        <div class="fuel-card-head">
          <span class="fuel-seg" dir="auto">${f.seg}${f.flag ? ` ${f.flag}` : ""}</span>
          ${f.crux ? '<span class="td-light status-off">Crux</span>' : ""}
          <span class="fuel-rate fuel-rate-${rateCls}">~${rate} g/hr</span>
        </div>
        <div class="fuel-card-meta">${f.dur} · ${f.carbs}g carbs</div>
        <div class="fuel-card-food" dir="auto">${f.food}</div>
      </div>`;
  }).join("") +
    `<div class="fuel-total">Total ≈ ${data.total_carbs}g carbs across the race</div>`;
}

// Segmented Plan / Fueling toggle.
document.querySelectorAll(".race-seg-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    const view = btn.dataset.raceView;
    document.querySelectorAll(".race-seg-btn").forEach(b =>
      b.classList.toggle("active", b === btn));
    document.querySelectorAll(".race-view").forEach(v =>
      v.classList.toggle("active", v.id === `race-view-${view}`));
  });
});

// Build the checkpoint list from the course's segments + cutoffs (no hardcoded
// race data). Cumulative up/down are approximated from per-segment alt deltas.
function buildRacePlanFromCourse(course) {
  const segs = (course && course.segments) || [];
  if (!segs.length) return [];
  // "Lakeside — the long descent" and "Lakeside Aid" are the same place.
  const place = (name) => name.split(" — ")[0].replace(/\s+aid$/i, "");
  const cutoffFor = (name) => {
    const here = place(name);
    for (const c of (course.cutoffs || [])) {
      const point = place(c.point);
      if (point.includes(here) || here.includes(point)) return c.time;
    }
    return null;
  };
  const startName = (course.route || "").split("→")[0].trim() || "Start";
  const first = segs[0];
  const cps = [{ name: startName, km: first.from_km, alt: first.start_alt, up: 0, down: 0, cutoff: cutoffFor(startName), type: "start", notes: "" }];
  let up = 0, down = 0;
  segs.forEach((s) => {
    up += Math.max(0, s.end_alt - s.start_alt);
    down += Math.max(0, s.start_alt - s.end_alt);
    const dest = (s.name.includes("→") ? s.name.split("→").pop() : s.name).trim();
    const cutoff = cutoffFor(dest);
    const isFinish = /finish/i.test(dest);
    cps.push({ name: dest, km: s.to_km, alt: s.end_alt, up, down, cutoff, notes: s.text || "",
      type: isFinish ? "finish" : (cutoff ? "cutoff" : "aid") });
  });
  return cps;
}

async function renderRace() {
  // Everything the page shows arrives before the skeleton goes, so nothing grows later.
  const [, goal] = await Promise.allSettled([loadCourseData(), loadGoal(), renderRaceFuel()]);
  syncRaceTargetTime(goal.value);
  // Derive checkpoints + story-anchor km from the loaded course (data-driven).
  RACE_PLAN.length = 0;
  buildRacePlanFromCourse(COURSE_DATA).forEach((cp) => RACE_PLAN.push(cp));
  STORY_END_KM.length = 0;
  COURSE_STORY.forEach((ch) => STORY_END_KM.push(ch.to_km));
  renderRacePlan();
  setLoading("race", false);
  raceLoaded = true;
}

// ── Course recon (from POV video frame analysis) ──────────────────
let courseLoaded = false;

// Course data (segments + elevation) loads from the shared source of truth at
// /api/course (DB-backed, legacy-file fallback), which also backs the AI coach
// — keeping them in sync. Returns 404 when no course is configured yet.
let COURSE_STORY = [];
let RACE_ELEVATION = [];
let COURSE_DATA = null;

async function loadCourseData() {
  if (COURSE_DATA) return;
  const res = await fetch("/api/course");
  if (res.status === 404) { COURSE_STORY = []; RACE_ELEVATION = []; COURSE_DATA = null; return; }
  if (!res.ok) throw new Error(`course data ${res.status}`);
  const data = await res.json();
  COURSE_DATA = data;
  COURSE_STORY = data.segments || [];
  RACE_ELEVATION = data.elevation || [];
}

let courseChart = null;

// Aid stations (and the finish) to mark on the profile; `cutoff` is null without one.
function courseMarkers(course) {
  return buildRacePlanFromCourse(course).slice(1).map(cp =>
    ({ km: cp.km, alt: cp.alt, name: cp.name.split(" — ")[0].replace(/\s+aid$/i, ""), cutoff: cp.cutoff }));
}

// Put each label in the first of `rows` rows where it clears the one before it,
// kept inside left..right. A label with no free row gets row -1 (dot only).
function placeLabels(labels, left, right, rows) {
  const ends = Array(rows).fill(-Infinity);
  return labels.map(({ x, width }) => {
    const start = Math.max(left, Math.min(x - width / 2, right - width));
    const row = ends.findIndex(end => start >= end + 6);
    if (row >= 0) ends[row] = start + width;
    return { start, row };
  });
}

const LABEL_ROWS = 3, LABEL_HEIGHT = 14;

function markerPlugin(markers) {
  return {
    id: "aidStations",
    afterDatasetsDraw(chart) {
      const { ctx, chartArea, scales: { x, y } } = chart;
      ctx.save();
      ctx.font = `700 11px ${token("--font-sans")}`;
      const labels = markers.map(m => {
        const text = `${m.name}${m.cutoff ? ` ${m.cutoff}` : ""}`.toUpperCase();
        return { m, text, x: x.getPixelForValue(m.km), width: ctx.measureText(text).width };
      });
      const places = placeLabels(labels, 0, chart.width, LABEL_ROWS);
      const rowTop = row => chartArea.top - (LABEL_ROWS - row) * LABEL_HEIGHT;
      const colour = m => token(m.cutoff ? "--status-watch" : "--ink-soft");
      labels.forEach(({ m, x: px }, i) => {
        const py = y.getPixelForValue(m.alt);
        ctx.fillStyle = ctx.strokeStyle = colour(m);
        ctx.beginPath();
        ctx.arc(px, py, 3, 0, 2 * Math.PI);
        ctx.fill();
        if (places[i].row < 0) return;
        ctx.globalAlpha = 0.35;
        ctx.beginPath();
        ctx.moveTo(px, rowTop(places[i].row) + LABEL_HEIGHT);
        ctx.lineTo(px, py);
        ctx.stroke();
        ctx.globalAlpha = 1;
      });
      labels.forEach(({ m, text, width }, i) => {
        const { start, row } = places[i];
        if (row < 0) return;
        ctx.fillStyle = token("--tile");
        ctx.fillRect(start - 2, rowTop(row), width + 4, LABEL_HEIGHT);
        ctx.fillStyle = colour(m);
        ctx.fillText(text, start, rowTop(row) + 10);
      });
      ctx.restore();
    },
  };
}

function renderCourseChart() {
  const canvas = document.getElementById("course-elevation-chart");
  if (!canvas || typeof Chart === "undefined") return;
  if (courseChart) courseChart.destroy();
  const markers = courseMarkers(COURSE_DATA);
  const lastKm = Math.max(0, ...RACE_ELEVATION.map(p => p.km), ...markers.map(m => m.km));
  courseChart = new Chart(canvas, {
    type: "line",
    data: {
      datasets: [{
        label: "Elevation (m)", data: RACE_ELEVATION.map(p => ({ x: p.km, y: p.alt })),
        borderColor: token("--ink-soft"), backgroundColor: `${token("--tile-light")}26`,
        borderWidth: 2, pointRadius: 0, pointHoverRadius: 4, pointHitRadius: 8, fill: "start", tension: 0.2,
      }],
    },
    plugins: [markerPlugin(markers)],
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: LABEL_ROWS * LABEL_HEIGHT, right: 4 } },
      interaction: { mode: "nearest", intersect: false, axis: "x" },
      plugins: {
        legend: { display: false },
        tooltip: { displayColors: false, callbacks: {
          title: items => items.length ? `${items[0].parsed.x} km` : "", label: item => `${item.parsed.y} m` } },
      },
      scales: {
        x: { ...chartAxis(v => `${v} km`), type: "linear", min: 0, max: lastKm },
        y: chartAxis(v => `${v} m`),
      },
    },
  });
}

async function renderCourse() {
  try {
    await loadCourseData();
  } catch (e) {
    const el = document.getElementById("course-story");
    if (el) el.innerHTML = `<p class="card help">Couldn't load course data. Reload to retry.</p>`;
    setLoading("course", false);
    return;
  }
  setLoading("course", false);  // before the chart, which needs a visible box to size itself
  renderCourseChart();
  const el = document.getElementById("course-story");
  el.innerHTML = COURSE_STORY.map((ch, i) => `
    <section class="card story-chapter">
      <div class="story-chapter-num">${String(i + 1).padStart(2, "0")}</div>
      ${ch.img ? `<img class="story-chapter-img" src="/img/course/${ch.img}" alt="${ch.name}" loading="lazy" />` : ""}
      <h2>${ch.name}</h2>
      <div class="story-chapter-caption">${ch.caption}</div>
      <p dir="auto">${ch.text}</p>
    </section>
  `).join("");
  courseLoaded = true;
}
