// Admin panel: maintenance actions and one-off data fixes. Each action previews
// before it writes and says what it wrote. Loaded after app.js and checkin.js.

// ── Session types: fill in the Type of plan days that have none ───
const TYPE_NAMES = { quality: "Quality", long: "Long", easy: "Easy", other: "Other" };
let typesRequest = 0;    // bumped by a newer load or a race switch: older responses are dropped
let typesPreview = null; // proposed types on screen, not saved yet
let typesBusy = false;   // a model call or a save is running

const typesEl = id => document.getElementById(`admin-types${id}`);

function sayTypes(text, color = "var(--ink-muted)") {
  typesEl("-status").style.color = color;
  typesEl("-status").textContent = text;
}

// The list and the buttons under it: nothing, a preview to check, or what was saved.
function showTypes(items, { pending, editing = false }) {
  const list = typesEl("-list");
  list.replaceChildren(...items);
  list.hidden = !items.length;
  typesEl("-actions").hidden = !editing;
  typesEl("-fill").hidden = editing || !pending;
}

function typeRow(day, control) {
  const item = document.createElement("li");
  const label = document.createElement(control.tagName === "SELECT" ? "label" : "div");
  label.className = "types-row";
  const name = document.createElement("span");
  name.className = "types-session";
  name.dir = "auto";
  name.textContent = day.session;
  const when = document.createElement("span");
  when.className = "types-date";
  when.textContent = new Date(`${day.date}T00:00:00`)
    .toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
  // A row with no type already says so in its dropdown.
  if (day.unsure && day.type) {
    const mark = document.createElement("span");
    mark.className = "types-unsure";
    mark.textContent = "Unsure";
    when.append(" ", mark);
  }
  label.append(when, name, control);
  item.append(label);
  return item;
}

function typeSelect(day) {
  const select = document.createElement("select");
  if (!day.type) select.add(new Option("No type", ""));
  for (const [value, text] of Object.entries(TYPE_NAMES)) select.add(new Option(text, value));
  select.value = day.type;
  return select;
}

function savedType(day) {
  const span = document.createElement("span");
  span.className = "types-type";
  span.textContent = TYPE_NAMES[day.type];
  return span;
}

async function fillTypes() {
  const request = ++typesRequest, fill = typesEl("-fill");  // a status load still running is now stale
  typesBusy = fill.disabled = true;
  sayTypes("Reading your plan…");
  try {
    const data = await checkinFetch("/api/session-types/preview", "POST");
    if (request !== typesRequest) return;  // another race now
    typesPreview = data.days.length ? data : null;
    showTypes(data.days.map(d => typeRow(d, typeSelect(d))), { pending: false, editing: !!typesPreview });
    sayTypes(typesPreview ? "" : "Every session has a type.");
  } catch (e) {
    if (request === typesRequest) sayTypes(e.message, "var(--status-off)");
  } finally {
    if (request === typesRequest) typesBusy = fill.disabled = false;
  }
}

async function saveTypes() {
  const request = typesRequest, save = typesEl("-save"), preview = typesPreview;
  const selects = typesEl("-list").querySelectorAll("select");
  const days = preview.days.map((d, i) => ({ date: d.date, session: d.session, type: selects[i].value }));
  typesBusy = save.disabled = true;
  try {
    const done = await checkinFetch("/api/session-types", "POST", { race_id: preview.race_id, days });
    if (request !== typesRequest) return;
    typesPreview = null;
    showTypes(done.written.map(d => typeRow(d, savedType(d))), { pending: done.pending });
    resetCheckin();
    clearCache();
    weekLoaded = false; planLoaded = false;
    if (done.saved) sayTypes(`Saved ${done.saved} day${done.saved === 1 ? "" : "s"} ✓`, "var(--status-normal)");
    else sayTypes("Nothing saved.");
  } catch (e) {
    if (request === typesRequest) sayTypes(e.message, "var(--status-off)");
  } finally {
    if (request === typesRequest) typesBusy = save.disabled = false;
  }
}

// Runs each time the page is opened. A preview or a running call is left alone.
async function renderAdmin() {
  if (typesPreview || typesBusy) return;
  const request = ++typesRequest;
  const error = document.getElementById("admin-error");
  error.innerHTML = "";
  let pending = null, message = "";
  try { pending = (await fetchJson("/api/session-types")).pending; } catch (e) { message = "Couldn't load Admin."; }
  if (request !== typesRequest) return;
  setLoading("admin", false);
  typesEl("").hidden = pending === null;
  if (pending === null) {
    error.innerHTML = loadError("admin", message);
    return;
  }
  typesEl("-fill").onclick = fillTypes;
  typesEl("-save").onclick = saveTypes;
  typesEl("-cancel").onclick = () => {
    typesPreview = null;
    showTypes([], { pending: true });
    sayTypes("");
  };
  typesEl("-fill").disabled = typesEl("-save").disabled = false;
  showTypes([], { pending });
  sayTypes(pending ? "" : "Every session has a type.");
}

// The active race changed: what was on screen belongs to the other one.
function resetAdmin() {
  typesRequest++;
  typesPreview = null;
  typesBusy = false;
  setLoading("admin", true);
}
