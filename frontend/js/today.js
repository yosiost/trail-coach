/* Today tab: last night's recovery, today/tomorrow, yesterday, this week */

const TODAY_METRICS = [
  ["sleep_duration", "Sleep"], ["sleep_score", "Sleep score"],
  ["hrv_rmssd", "HRV (overnight)"], ["resting_hr", "Resting HR"],
];
let todayCharts = [];
let todayRequest = 0;

function fmtMinutes(min) {
  const total = Math.round(min);
  const h = Math.floor(total / 60), m = total % 60;
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
}

function fmtMetric(key, v) {
  if (key === "sleep_duration") return fmtMinutes(v / 60);
  if (key === "hrv_rmssd") return `${Math.round(v)} ms`;
  if (key === "resting_hr") return `${Math.round(v)} bpm`;
  return `${Math.round(v)}`;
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

function metricCard(key, label, m, minNights) {
  const has = m.value != null;
  let sub;
  if (m.normal) sub = `Normal ${fmtMetric(key, m.normal.low)} – ${fmtMetric(key, m.normal.high)}`;
  else sub = `Building your normal: ${m.baseline_nights}/${minNights} nights`;
  const extra = [];
  if (m.average != null) {
    const flag = m.average_rating && m.average_rating !== "normal" ? ` (${m.average_rating})` : "";
    extra.push(`7-night avg ${fmtMetric(key, m.average)}${flag}`);
  }
  if (m.status) extra.push(`Garmin: ${m.status.toLowerCase()}`);
  return `<div class="td-card${m.rating ? ` rating-${m.rating}` : ""}">
    <span class="td-light">${m.label || ""}</span>
    <div class="td-label">${label}</div>
    <div class="td-value">${has ? fmtMetric(key, m.value) : "—"}</div>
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
  const datasets = [{
    data: days.map(d => byDate[d] ?? null), borderColor: "#f97316", backgroundColor: "#f97316",
    borderWidth: 1.5, pointRadius: 2, pointHitRadius: 8, tension: 0.2,
  }];
  if (m.normal) {
    datasets.push(
      { ...hidden, data: band(m.normal.high), fill: "+1", backgroundColor: "rgba(34,197,94,0.14)" },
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

function sessionCard(heading, plan) {
  let body;
  if (!plan.has_plan) body = `<div class="td-sub">No plan for this week.</div>`;
  else if (!plan.sessions.length) body = `<div class="td-title">Rest day</div>`;
  else body = plan.sessions.map(s => {
    const facts = [
      s.km ? `${s.km} km` : "", s.vert ? `${s.vert} m↑` : "",
      s.duration_min ? fmtMinutes(s.duration_min) : "", s.zone || "",
    ].filter(Boolean).join(" · ");
    return `<div class="td-title" dir="auto">${escHtml(s.session)}</div>
      <div class="td-sub">${escHtml(facts)}</div>
      ${s.notes ? `<div class="td-sub" dir="auto">${escHtml(s.notes)}</div>` : ""}`;
  }).join("");
  return `<div class="td-card"><div class="td-label">${heading} · ${fmtDay(plan.date)}</div>${body}</div>`;
}

function yesterdayCards(runs, source, error) {
  if (runs == null) {
    const why = source === "none" ? "No activity source connected." : (error || "Couldn't load activities.");
    return `<div class="td-card"><div class="td-sub">${escHtml(why)}</div></div>`;
  }
  if (!runs.length) return `<div class="td-card"><div class="td-sub">No runs recorded.</div></div>`;
  return runs.map(r => `<div class="td-card">
    <div class="td-title" dir="auto">${escHtml(r.name)}</div>
    <div class="td-sub">${r.distance_km} km · ${fmtMinutes(r.duration_min)} · ${r.elev_gain_m} m↑</div>
  </div>`).join("");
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

async function loadToday(force = false) {
  const body = document.getElementById("today-body");
  const request = ++todayRequest;
  if (!body.children.length) body.innerHTML = `<p class="td-note">Loading…</p>`;
  let data;
  try {
    const res = await fetch(`/api/today${force ? "?force=1" : ""}`);
    data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || res.statusText);
  } catch (e) {
    if (request === todayRequest) body.innerHTML = `<p class="td-note">Couldn't load today: ${escHtml(e.message)}</p>`;
    return;
  }
  if (request !== todayRequest) return;  // a newer load is on the way

  todayCharts.forEach(c => c.destroy());
  todayCharts = [];
  document.getElementById("today-title").textContent = `Today · ${fmtDay(data.today)}`;

  const { recovery, wellness, plan } = data;
  const cards = wellness.has_data
    ? `<div class="td-grid">${TODAY_METRICS.map(([key, label]) =>
        metricCard(key, label, recovery.metrics[key], recovery.min_baseline_nights)).join("")}</div>`
    : (wellness.connected && !wellness.missing.length && !wellness.error
        ? `<p class="td-note">No sleep, HRV or resting HR readings from Garmin yet.</p>` : "");
  const sessions = [sessionCard("Today", plan.today), sessionCard("Tomorrow", plan.tomorrow)];
  if (plan.run_done) sessions.reverse();

  body.innerHTML = `
    <h3>Last night</h3>${wellnessNote(wellness)}${cards}
    <h3>${plan.run_done ? "Next up · today's run is done" : "Sessions"}</h3>${sessions.join("")}
    <h3>Yesterday's runs</h3>${yesterdayCards(data.yesterday, data.activity_source, data.activity_error)}
    <h3>This week</h3>
    ${data.activity_error ? `<p class="td-note">${escHtml(data.activity_error)}</p>` : ""}
    ${weekTable(data.week)}`;
  if (wellness.has_data) TODAY_METRICS.forEach(([key]) => metricChart(key, recovery.metrics[key], recovery.night));
}

document.getElementById("btn-refresh-today").addEventListener("click", () => loadToday(true));
// A phone keeps the app open overnight: reload when it comes back to the front.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && document.getElementById("panel-today").classList.contains("active")) loadToday();
});
