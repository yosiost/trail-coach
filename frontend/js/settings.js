// Settings panel — race/goal editor + coach/dietitian persona config.
// Split out of app.js; loaded after it (references its globals at runtime only).
// ── Settings: coach & dietitian personas ─────────────────────────
let settingsLoaded = false;
async function loadSettingsGoal() {
  const form = document.getElementById("settings-goal-form");
  if (!form) return;
  try {
    const g = await (await fetch("/api/goal")).json();
    if (!g || g.error) return;
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v ?? ""; };
    set("sg-name", g.race_name); set("sg-date", g.race_date);
    set("sg-dist", g.distance_km); set("sg-vert", g.vert_m);
    set("sg-asp", g.aspirational_time_hms); set("sg-lo", g.realistic_min_hms); set("sg-hi", g.realistic_max_hms);
  } catch (e) { /* no goal yet */ }
  const status = document.getElementById("settings-goal-status");
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    status.textContent = ""; status.style.color = "var(--ink-muted)";
    const val = id => document.getElementById(id).value.trim();
    try {
      const res = await fetch("/api/goal", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          race_name: val("sg-name"), race_date: val("sg-date"),
          distance_km: val("sg-dist"), vert_m: val("sg-vert"),
          aspirational_time: val("sg-asp"), realistic_min_time: val("sg-lo"), realistic_max_time: val("sg-hi"),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Save failed");
      status.style.color = "var(--status-normal)"; status.textContent = "Saved ✓";
      // dependent views may change (race plan / this week / progress)
      raceLoaded = false; weekLoaded = false; profileLoaded = false;
      if (typeof loadGoal === "function") loadGoal().then(syncRaceTargetTime);
    } catch (e) { status.style.color = "var(--status-off)"; status.textContent = e.message; }
  };
}

async function loadSettingsTimezone() {
  const input = document.getElementById("sg-timezone");
  const btn = document.getElementById("settings-tz-save");
  const status = document.getElementById("settings-tz-status");
  if (!input || !btn) return;
  try {
    const cfg = await (await fetch("/api/config/status")).json();
    if (cfg && cfg.athlete_timezone) input.value = cfg.athlete_timezone;
    else input.value = "Asia/Jerusalem";
  } catch (e) { /* leave default */ }
  btn.onclick = async () => {
    status.textContent = ""; status.style.color = "var(--ink-muted)";
    const timezone = (input.value || "").trim();
    try {
      const res = await fetch("/api/config/timezone", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ timezone }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Save failed");
      status.style.color = "var(--status-normal)"; status.textContent = "Saved ✓";
    } catch (e) { status.style.color = "var(--status-off)"; status.textContent = e.message; }
  };
}

async function loadCheckinMode() {
  const select = document.getElementById("sg-checkins");
  const btn = document.getElementById("settings-checkins-save");
  const status = document.getElementById("settings-checkins-status");
  const fail = e => { status.style.color = "var(--status-off)"; status.textContent = e.message; };
  status.textContent = "";
  try { select.value = (await checkinFetch("/api/checkin/mode", "GET")).mode; } catch (e) { fail(e); }
  btn.onclick = async () => {
    status.textContent = "";
    try {
      await checkinFetch("/api/checkin/mode", "PUT", { mode: select.value });
      resetCheckin();
      clearCache();
      status.style.color = "var(--status-normal)"; status.textContent = "Saved ✓";
    } catch (e) { fail(e); }
  };
}

async function loadContentLanguage() {
  const select = document.getElementById("sc-language");
  const save = document.getElementById("settings-language-save");
  const translate = document.getElementById("settings-translate");
  const status = document.getElementById("settings-language-status");
  let state;
  const show = next => {
    state = next;
    select.innerHTML = state.languages.map(l => `<option>${l}</option>`).join("");
    select.value = state.language;
    translate.textContent = "Translate plan notes";
    translate.hidden = !state.notes;
  };
  const call = async (url, options) => {
    const res = await fetch(url, options);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Request failed");
    return data;
  };
  const fail = e => { status.style.color = "var(--status-off)"; status.textContent = e.message; };
  const say = text => { status.style.color = "var(--ink-muted)"; status.textContent = text; };
  say("");
  try { show(await call("/api/content-language")); } catch (e) { return fail(e); }

  save.onclick = async () => {
    say("");
    try {
      show(await call("/api/content-language", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language: select.value }),
      }));
      say("Saved ✓");
    } catch (e) { fail(e); }
  };
  translate.onclick = async () => {
    try {
      show(await call("/api/content-language"));  // the plan may have changed since
      if (!state.notes) return say("Nothing to translate.");
      if (!confirm(`Translate ${state.notes} plan note(s) of the active race to ${state.language}?\n\n` +
          `Cost: ${state.calls} model call(s) to ${state.model}, billed to your AI key. ` +
          `The current notes are overwritten.`)) return;
      translate.disabled = true;
      say("Translating…");
      const done = await call("/api/content-language/translate", { method: "POST" });
      show(await call("/api/content-language"));
      say(`Translated ${done.notes} note(s) ✓`);
      weekLoaded = false; planLoaded = false;
    } catch (e) { fail(e); }
    finally { translate.disabled = false; }
  };
}

async function renderSettings() {
  if (typeof loadRaces === "function") loadRaces();
  await loadSettingsGoal();
  await loadSettingsTimezone();
  await loadCheckinMode();
  await loadContentLanguage();
  let cfg = { coach: { mode: "generic", text: "" }, dietitian: { mode: "generic", text: "" } };
  try { cfg = await (await fetch("/api/persona/config")).json(); } catch (e) { /* use defaults */ }
  const coachEd = renderPersonaEditor("coach", cfg.coach);
  const dietEd = renderPersonaEditor("dietitian", cfg.dietitian);
  const coachHost = document.getElementById("settings-coach");
  const dietHost = document.getElementById("settings-diet");
  coachHost.innerHTML = ""; dietHost.innerHTML = "";
  coachHost.appendChild(coachEd.el); dietHost.appendChild(dietEd.el);

  const status = document.getElementById("settings-status");
  document.getElementById("settings-save").onclick = async () => {
    status.textContent = "";
    let coach, diet;
    try { coach = coachEd.getConfig(); diet = dietEd.getConfig(); }
    catch (e) { status.textContent = e.message; return; }
    try {
      for (const [persona, c] of [["coach", coach], ["dietitian", diet]]) {
        const res = await fetch("/api/persona/config", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ persona, ...c }),
        });
        if (!res.ok) throw new Error((await res.json()).error || "Save failed");
      }
      status.textContent = "Saved ✓";
    } catch (e) { status.textContent = e.message; }
  };
  loadDictationSettings();
  settingsLoaded = true;
}

function loadDictationSettings() {
  const input = document.getElementById("sd-langs");
  const btn = document.getElementById("settings-dictation-save");
  const status = document.getElementById("settings-dictation-status");
  if (!input || !btn) return;
  let stored = null;
  try {
    const raw = localStorage.getItem("voiceLangs");
    if (raw) stored = JSON.parse(raw);
  } catch {}
  if (Array.isArray(stored) && stored.length) {
    input.value = stored.join(", ");
  } else {
    // Show the effective default (browser language + en-US) without persisting,
    // so the user sees what will be used.
    try {
      const browserLang = (navigator.languages && navigator.languages[0]) || navigator.language || "";
      const fn = window.TrailCoachDictation && window.TrailCoachDictation.buildDictationLangs;
      if (fn) {
        const legacy = localStorage.getItem("voiceLang");
        const list = fn({ browserLang, storedLangs: null, legacyLang: legacy });
        input.value = list.join(", ");
      }
    } catch {}
  }
  btn.onclick = () => {
    status.textContent = ""; status.style.color = "var(--ink-muted)";
    const raw = input.value.trim();
    const parts = raw ? raw.split(/[,\s]+/).map(s => s.trim()).filter(Boolean) : [];
    try {
      if (parts.length) {
        localStorage.setItem("voiceLangs", JSON.stringify(parts));
      } else {
        // Empty = reset to browser default; clear stored list and legacy choice.
        localStorage.removeItem("voiceLangs");
        localStorage.removeItem("voiceLang");
      }
      // Refresh the live mic toggle if present.
      if (window.TrailCoachDictation && typeof window.TrailCoachDictation.refresh === "function") {
        window.TrailCoachDictation.refresh();
      }
      status.style.color = "var(--status-normal)"; status.textContent = "Saved ✓";
    } catch (e) {
      status.style.color = "var(--status-off)"; status.textContent = e.message || "Could not save";
    }
  };
}
