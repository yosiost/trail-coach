/* Today tab: last night's recovery, today/tomorrow, yesterday, this week */

const TODAY_METRICS = [
  ["sleep_duration", "Sleep"], ["sleep_score", "Sleep score"],
  ["hrv_rmssd", "HRV"], ["resting_hr", "Resting HR"],
];
let todayCharts = [];
let todayRequest = 0;
let todayShown = null;    // {data, savedAt} on screen
let todayFailed = false;  // the last refresh failed
let todayDrawn = "";      // what was last drawn: an unchanged refresh redraws nothing
const TODAY_SKELETON = document.getElementById("today-body").innerHTML;

function fmtMinutes(min) {
  const total = Math.round(min);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function metricParts(key, v) {
  if (key === "sleep_duration") return [fmtMinutes(v / 60), "h"];
  if (key === "hrv_rmssd") return [`${Math.round(v)}`, "ms"];
  if (key === "resting_hr") return [`${Math.round(v)}`, "bpm"];
  return [`${Math.round(v)}`, ""];
}

function fmtMetric(key, v) {
  return metricParts(key, v).filter(Boolean).join(" ");
}

function fmtDay(iso) {
  return new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

function wellnessNote(w) {
  const notes = [];
  if (w.demo) notes.push("Demo data.");
  if (!w.connected && !w.has_data) {
    notes.push("Recovery data comes from the Garmin Personal API. Create a key at connect.garmin.com/app/settings/personalApiToken, set it as GARMIN_PERSONAL_API_KEY and restart the app.");
  }
  if (w.missing.length) {
    notes.push(`Your Garmin key may not read: ${w.missing.join(", ")}. Create a key with wellness (health data) access at connect.garmin.com/app/settings/personalApiToken, set it as GARMIN_PERSONAL_API_KEY, restart the app, then press ↻.`);
  }
  if (w.error) notes.push(w.error);
  return notes.map(n => `<p class="td-note">${escHtml(n)}</p>`).join("");
}

// A tile's label -> the status word and its colour.
function metricStatus(label) {
  if (!label) return null;
  if (label === "normal" || label === "watch" || label === "off") return [label, label];
  return [label, "better"];  // "good"
}

function metricCard(key, label, m, minNights) {
  const has = m.value != null;
  const status = metricStatus(m.label);
  const [value, unit] = has ? metricParts(key, m.value) : ["—", ""];
  let sub;
  if (m.normal) {
    const [low] = metricParts(key, m.normal.low), [high, rangeUnit] = metricParts(key, m.normal.high);
    sub = `Normal ${low}–${high} ${rangeUnit}`.trim();
  }
  else sub = `Building your normal: ${m.baseline_nights}/${minNights} nights`;
  const extra = [];
  if (m.average != null) {
    const flag = m.average_rating && m.average_rating !== "normal" ? ` (${m.average_rating})` : "";
    extra.push(`7-night avg ${fmtMetric(key, m.average)}${flag}`);
  }
  return `<div class="td-card${status && (status[1] === "watch" || status[1] === "off") ? " td-attention" : ""}">
    <div class="td-head"><span class="td-label">${label}</span>${
      status ? `<span class="td-light status-${status[1]}">${status[0]}</span>` : ""}</div>
    <div class="td-value">${value}${unit ? `<span class="td-unit">${unit}</span>` : ""}</div>
    <div class="td-sub">${has ? "" : "No reading for last night. "}${escHtml(sub)}</div>
    ${extra.map(line => `<div class="td-sub">${escHtml(line)}</div>`).join("")}
    ${m.series.length ? `<div class="td-chart"><canvas id="td-chart-${key}"></canvas></div>` : ""}
  </div>`;
}

function metricChart(key, m, night) {
  const canvas = document.getElementById(`td-chart-${key}`);
  if (!canvas || typeof Chart === "undefined") return;
  const byDate = Object.fromEntries(m.series.map(p => [p.date, p.value]));
  // Every night of the 4 weeks, so a missing one shows as a gap.
  const days = Array.from({ length: 28 }, (_, i) => {
    const d = new Date(`${night}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() - (27 - i));
    return d.toISOString().slice(0, 10);
  });
  const band = v => days.map(() => v);
  const hidden = { borderWidth: 0, pointRadius: 0, pointHitRadius: 0 };
  // Line and band follow the tile: light ink on a dark tile, dark ink on a light one.
  const style = getComputedStyle(canvas);
  const light = canvas.closest(".td-attention") != null;
  const line = style.getPropertyValue(light ? "--ink-dark" : "--ink").trim();
  const data = days.map(d => byDate[d] ?? null);
  const last = data.reduce((found, v, i) => v == null ? found : i, -1);
  // Solid last point; a night between two gaps has no line, so it gets a dot too.
  const dots = data.map((v, i) => v == null ? 0 : i === last ? 3.5 : data[i - 1] == null && data[i + 1] == null ? 2 : 0);
  const datasets = [{
    data, borderColor: line, backgroundColor: line, pointBackgroundColor: line,
    borderWidth: 2, pointRadius: dots, pointHoverRadius: 4, pointHitRadius: 8, tension: 0.2, clip: false,
  }];
  if (m.normal) {
    datasets.push(
      { ...hidden, data: band(m.normal.high), fill: "+1", backgroundColor: `${line}22` },
      { ...hidden, data: band(m.normal.low) },
    );
  }
  todayCharts.push(new Chart(canvas, {
    type: "line",
    data: { labels: days, datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "nearest", intersect: false, axis: "x" },
      plugins: {
        legend: { display: false },
        tooltip: {
          displayColors: false,
          filter: item => item.datasetIndex === 0,
          callbacks: { title: items => items.length ? fmtDay(items[0].label) : "", label: item => fmtMetric(key, item.parsed.y) },
        },
      },
      scales: { x: { display: false }, y: { display: false, grace: "10%" } },
    },
  }));
}

// Topographic decoration: contour lines behind the header, one elevation line on the hero.
const CONTOURS = `<svg class="td-contours" viewBox="0 0 400 180" preserveAspectRatio="none" aria-hidden="true">${
  [0, 24, 48, 72, 96, 120, 144].map(y =>
    `<path d="M0 ${y + 22}C60 ${y - 6} 120 ${y + 2} 180 ${y + 20}S310 ${y + 44} 400 ${y + 6}"/>`).join("")}</svg>`;
const ELEVATION = `<svg class="td-elevation" viewBox="0 0 120 22" aria-hidden="true"><path d="M1 20L18 14L29 17L47 5L58 11L70 8L86 2L99 13L119 9"/></svg>`;

function sessionFacts(s) {
  return [
    s.km ? `${s.km} km` : "", s.vert ? `${s.vert} m↑` : "",
    s.duration_min ? `${fmtMinutes(s.duration_min)} h` : "", s.zone || "",
  ].filter(Boolean).join(" · ");
}

function todayHeader(data) {
  const goal = data.goal
    ? `${data.goal.name} · ${new Date(`${data.goal.date}T00:00:00`).toLocaleDateString("en-US", { month: "long" })}`
    : "";
  return `<header class="td-header">${CONTOURS}
    <p class="td-eyebrow">${fmtDay(data.today)}${goal ? ` · <span dir="auto">${escHtml(goal)}</span>` : ""}</p>
    <h1>${escHtml(data.verdict.headline)}</h1>
    <p class="td-lead">${escHtml(data.verdict.reason)}</p>
  </header>`;
}

function dayName(iso, today) {
  const days = Math.round((new Date(`${iso}T00:00:00Z`) - new Date(`${today}T00:00:00Z`)) / 86400000);
  return { "-1": "Yesterday", "0": "Today", "1": "Tomorrow" }[days] || fmtDay(iso);
}

function heroCard(next, today, source) {
  const s = next.session;
  return `<div class="td-hero">
    <div class="td-label">Next · ${dayName(next.date, today)}</div>
    <h2 dir="auto">${escHtml(s.session)}</h2>
    <p>${escHtml(sessionFacts(s))}</p>
    ${s.notes ? `<p dir="auto">${escHtml(s.notes)}</p>` : ""}
    ${s.status === "unchecked" ? `<p>${uncheckedText(source)}</p>` : ""}${ELEVATION}
  </div>`;
}

function sessionRow(when, title, facts, status, notes, source) {
  const colour = { done: "normal", missed: "off" }[status];
  const word = status === "unchecked" ? uncheckedText(source) : status;
  return `<div class="td-card td-row">
    <div class="td-head"><span class="td-label">${when}</span>${
      status ? `<span class="td-light${colour ? ` status-${colour}` : ""}">${word}</span>` : ""}</div>
    <div class="td-title" dir="auto">${escHtml(title)}</div>
    ${facts ? `<div class="td-sub">${escHtml(facts)}</div>` : ""}
    ${notes ? `<div class="td-sub" dir="auto">${escHtml(notes)}</div>` : ""}
  </div>`;
}

// What to say when activities couldn't be fetched and saved ones are shown. A
// message the athlete can act on (rejected key, permission) is kept.
function outageLine(error, asOf, source) {
  if (!asOf) return error || "";
  const name = source === "strava" ? "Strava" : "Garmin";
  const passing = /temporarily unavailable|rate limit/i.test(error || "");
  return `${passing || !error ? `${name} unavailable` : error}. Showing activities as of ${asOf}.`;
}

function uncheckedText(source) {
  return `Couldn't check ${source === "strava" ? "Strava" : "Garmin"}`;
}

// Every session of a day except the one on the hero card; says when there is none.
function dayRows(plan, today, next, source) {
  const when = dayName(plan.date, today);
  if (!plan.has_plan) return sessionRow(when, "No plan for this week.", "", null);
  if (!plan.sessions.length) return sessionRow(when, "Rest day", "", null);
  const hero = next && next.date === plan.date
    ? plan.sessions.findIndex(s => s.session === next.session.session && s.status !== "done") : -1;
  return plan.sessions.filter((_, i) => i !== hero)
    .map(s => sessionRow(when, s.session, sessionFacts(s), s.status, s.notes, source)).join("");
}

// What was run yesterday, and any planned session that was missed.
function yesterdayRows(data, today) {
  const runs = data.yesterday;
  const when = dayName(data.plan.yesterday.date, today);  // a cached copy may be older
  if (runs == null && !data.yesterday_unchecked) {
    const why = data.activity_source === "none" ? "No activity source connected." : (data.activity_error || "Couldn't load activities.");
    return sessionRow(when, why, "", null);
  }
  const rows = (runs || []).map(r => sessionRow(when, r.name,
    `${r.distance_km} km · ${fmtMinutes(r.duration_min)} h · ${r.elev_gain_m} m↑`, "done"));
  // With no run to show, a completed yoga or strength session gets its own row.
  data.plan.yesterday.sessions.filter(s => s.status === "missed" || s.status === "unchecked"
      || (s.status === "done" && !(runs || []).length))
    .forEach(s => rows.push(sessionRow(when, s.session, sessionFacts(s), s.status, "", data.activity_source)));
  return rows.join("") || sessionRow(when,
    runs == null ? `${uncheckedText(data.activity_source)}.` : "No runs recorded.", "", null);
}

function weekTable(week) {
  const rows = [["Run time", "time_min", fmtMinutes], ["Distance", "km", v => `${v} km`], ["Climbing", "vert_m", v => `${Math.round(v)} m`]];
  return `<div class="td-card"><table class="td-week">
    <thead><tr><th></th><th>Done</th><th>Planned</th><th>4-wk avg</th></tr></thead>
    <tbody>${rows.map(([label, key, fmt]) => {
      const t = week.totals[key];
      const show = v => v == null ? "—" : fmt(v);
      return `<tr><td>${label}</td><td>${show(t.done)}</td><td>${show(t.planned)}</td><td>${show(t.avg_4w)}</td></tr>`;
    }).join("")}</tbody></table></div>`;
}

// Which week a date is in, counted from `start`, the first day of any week.
function weekOf(iso, start) {
  const day = d => Date.parse(`${d}T00:00:00Z`) / 86400000;
  return Math.floor((day(iso) - day(start)) / 7);
}

// Draws whatever there is: cached or fresh data, the skeleton, or the error.
function paintToday() {
  const body = document.getElementById("today-body");
  // A copy from an earlier day: "today" has moved on since the server said it.
  const age = todayShown ? daysSince(todayShown.savedAt) : 0;
  const drawn = JSON.stringify([todayShown && todayShown.data, age, todayFailed,
    age || todayFailed ? todayShown && todayShown.savedAt : 0]);
  if (drawn === todayDrawn) return;
  todayDrawn = drawn;
  todayCharts.forEach(c => c.destroy());
  todayCharts = [];
  if (!todayShown) {
    body.innerHTML = todayFailed ? loadError("today", "Couldn't load today.") : TODAY_SKELETON;
    return;
  }

  const { data, savedAt } = todayShown;
  const date = new Date(`${data.today}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + age);
  const today = date.toISOString().slice(0, 10);
  const { recovery, wellness, plan } = data;
  const cards = wellness.has_data
    ? `<div class="td-grid">${TODAY_METRICS.map(([key, label]) =>
        metricCard(key, label, recovery.metrics[key], recovery.min_baseline_nights)).join("")}</div>`
    : (wellness.connected && !wellness.missing.length && !wellness.error
        ? `<p class="td-note">No sleep, HRV or resting HR readings from Garmin yet.</p>` : "");
  const next = data.next && data.next.date >= today ? data.next : null;
  // Rows for today and tomorrow. A day whose only session is on the hero adds none.
  const source = data.activity_source;
  const rows = dayRows(plan.today, today, next, source) + dayRows(plan.tomorrow, today, next, source);
  const outage = data.activity_as_of ? outageLine(data.activity_error, data.activity_as_of, source) : "";

  body.innerHTML = `
    ${todayHeader(data)}${staleLine("today", savedAt, todayFailed)}
    ${outage ? `<p class="td-note">${escHtml(outage)}</p>` : ""}
    <div id="td-checkin"></div>
    ${wellnessNote(wellness)}${cards}
    ${next ? heroCard(next, today, source) : ""}
    <h3>Sessions</h3>${rows}${yesterdayRows(data, today)}
    ${weekOf(today, data.week.start) === weekOf(data.today, data.week.start) ? `<h3>This week</h3>
    ${data.activity_error && !outage ? `<p class="td-note">${escHtml(data.activity_error)}</p>` : ""}
    ${weekTable(data.week)}` : ""}`;
  if (wellness.has_data) TODAY_METRICS.forEach(([key]) => metricChart(key, recovery.metrics[key], recovery.night));
  paintCheckin();  // checkin.js
}

// The last response, at once: no request needed.
function showCachedToday() {
  todayShown = todayShown || readCache("today");
  showCachedCheckin();
  paintToday();
  if (todayShown) setRefreshing("btn-refresh-today", true);
}

async function loadToday(force = false) {
  const request = ++todayRequest;
  todayFailed = false;
  showCachedToday();
  setRefreshing("btn-refresh-today", true);
  let data = null;
  try { data = await fetchJson(`/api/today${force ? "?force=1" : ""}`); } catch (e) { /* shown below */ }
  if (request !== todayRequest) return;  // a newer load is on the way
  if (data) todayShown = writeCache("today", data);
  todayFailed = !data;
  setRefreshing("btn-refresh-today", false);
  paintToday();
  if (data) loadCheckin();  // after Today is on screen: it may take a while
}

// Another race: nothing on screen or in flight belongs to it.
function resetToday() {
  todayRequest++;
  todayShown = null;
  todayFailed = false;
  resetCheckin();
  setRefreshing("btn-refresh-today", false);
  paintToday();
}

document.getElementById("btn-refresh-today").addEventListener("click", () => loadToday(true));
// A phone keeps the app open overnight: reload when it comes back to the front.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && document.getElementById("panel-today").classList.contains("active")) loadToday();
});
