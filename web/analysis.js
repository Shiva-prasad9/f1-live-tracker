"use strict";
// Lap dataset page: coverage, update job, and a per-race lap chart + table.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const COMPOUND = { SOFT: ["S", "var(--soft)"], MEDIUM: ["M", "var(--medium)"], HARD: ["H", "var(--hard)"],
  INTERMEDIATE: ["I", "var(--inter)"], WET: ["W", "var(--wet)"] };
const compound = (c) => COMPOUND[c] || ["?", "var(--unk)"];
const REASON = { no_time: "No lap time", lap1: "Lap 1", pit_in: "In-lap", pit_out: "Out-lap",
  neutralised: "Safety car / flag", traffic: "Traffic", slow: "Slow lap" };
const PAGE = 100;

const S = { pred: null, predCache: {}, cov: null, season: null, key: null, driver: "all", onlyClean: false, race: null, shown: PAGE, polling: false };

function lapTime(t) {
  if (t == null) return "–";
  const m = Math.floor(t / 60), s = t - m * 60;
  return m ? `${m}:${s.toFixed(3).padStart(6, "0")}` : s.toFixed(3);
}
const sec = (v) => (v == null ? "–" : v.toFixed(3));
const pct = (v) => (v == null || !Number.isFinite(v) ? "–" : `${Math.round(v * 100)}%`);
const ratio = (a, b) => (b ? a / b : null);
const num = (n) => Number(n).toLocaleString();

async function getJSON(url, opts) {
  const r = await fetch(url, opts);
  const body = await r.json().catch(() => ({}));
  // an answer with no JSON body is the web server saying it has no such page: it is an older copy of the app, still
  // running from before this feature existed (the page files are read fresh, the server's code only when it starts)
  if (r.status === 404 && !body.error) throw new Error("This server is running an older version of the app that does not have this feature yet. Stop it (Ctrl+C in its terminal) and start it again with  python3 run.py.");
  if (!r.ok) throw new Error(body.error || `request failed (${r.status})`);
  return body;
}
function remember(k, v) { try { localStorage.setItem("analysis." + k, v); } catch (e) { /* private mode */ } }
function recall(k) { try { return localStorage.getItem("analysis." + k); } catch (e) { return null; } }

// ---- dataset summary + update ----------------------------------------------------------------
function renderStats() {
  const t = S.cov.totals;
  const cards = [
    [num(t.races), "races stored", "races_stored"], [num(t.laps), "laps", "laps"],
    [t.laps ? pct(t.clean / t.laps) : "–", "representative laps", "representative"],
    [t.laps ? pct(t.tyre / t.laps) : "–", "laps with tyre data", "tyre_data"],
    [num(t.wet_races), "wet races", "wet_races"],
  ];
  if (t.problems) cards.push([num(t.problems), "races with no data", "no_data"]);
  if (t.warnings) cards.push([num(t.warnings), "races to check", "to_check"]);
  $("stats").innerHTML = cards.map(([v, l, k]) => `<div class="stat"><b>${v}</b><span>${l}${tipIcon(k)}</span></div>`).join("");
}

function renderSeasonSelects() {
  const years = S.cov.years;
  const have = [...new Set(S.cov.sessions.map((s) => s.year))];
  $("seasons").innerHTML = `<option value="all">All seasons (${years[0]}–${years.at(-1)})</option>` +
    years.slice().reverse().map((y) => `<option value="${y}">${y} only</option>`).join("");
  const opts = (have.length ? have : years).slice().sort((a, b) => b - a);
  if (!opts.includes(S.season)) S.season = opts[0];
  $("season").innerHTML = opts.map((y) => `<option value="${y}">${y}</option>`).join("");
  $("season").value = S.season;
}

function setNote(text, cls = "") { const n = $("jobnote"); n.textContent = text; n.className = "note " + cls; }

function showJob(j) {
  const running = j.state === "running";
  $("update").disabled = running;
  $("progress").hidden = !running;
  if (running) {
    $("barfill").style.width = j.total ? `${Math.round((100 * j.done) / j.total)}%` : "4%";
    setNote(j.total ? `Downloading ${j.done + 1} of ${j.total}: ${j.current}` : j.current);
  } else if (j.state === "done") {
    setNote(`Finished: ${j.ok} downloaded, ${j.skipped} already stored` + (j.empty ? `, ${j.empty} with no data yet` : "") +
      (j.error ? `, ${j.error} failed` : "") + ".", j.error ? "warn" : "ok");
  } else if (j.state === "locked") {
    setNote("OpenF1 is locked while a real F1 session is running. Progress is saved; press Update again after the session.", "warn");
  } else if (j.state === "error") {
    setNote(`The update failed: ${j.message}`, "err");
  }
}

async function poll() {
  if (S.polling) return;
  S.polling = true;
  try {
    for (let tick = 0; ; tick++) {
      const j = await getJSON("/api/analysis/status");
      showJob(j);
      if (j.state !== "running") break;
      await new Promise((r) => setTimeout(r, 1500));
      if (tick % 4 === 3) await loadCoverage(false); // keep the summary cards live while downloading
    }
    await loadCoverage(true);
  } catch (e) { setNote(`Lost contact with the server: ${e.message}`, "err"); }
  S.polling = false;
}

$("update").addEventListener("click", async () => {
  const v = $("seasons").value;
  const years = v === "all" ? S.cov.years : [Number(v)];
  try {
    await getJSON("/api/analysis/ingest", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ years }) });
    setNote("Starting…");
    poll();
  } catch (e) { setNote(e.message, "err"); }
});

// ---- race list ---------------------------------------------------------------------------------
function statusChip(s) {
  if (s.status === "ok") {
    const cond = s.wet ? `<span class="chip wet">Wet</span>` : `<span class="chip ok">Dry</span>`;
    const warn = s.issues && s.issues.length ? ` <span class="chip warn" title="${esc(s.issues.join(". "))}">Check</span>` : "";
    return cond + warn;
  }
  if (s.status === "empty") return `<span class="chip warn" title="${esc(s.note)}">No data</span>`;
  if (s.status === "error") return `<span class="chip bad" title="${esc(s.note)}">Error</span>`;
  return `<span class="chip">Pending</span>`;
}

function seasonSessions() { return S.cov.sessions.filter((s) => s.year === S.season); }

function renderRaces() {
  const list = seasonSessions();
  if (!list.length) {
    $("races").innerHTML = `<div class="empty"><b>No races stored for ${S.season} yet</b>Choose the seasons above and press “Update dataset”.</div>`;
    return;
  }
  $("races").innerHTML = `<table><thead><tr><th class="sm-hide">Rd</th><th>Race</th><th class="sm-hide">Date</th><th class="n sm-hide">Laps${tipIcon("laps")}</th>
    <th class="n">Representative${tipIcon("representative")}</th><th class="n sm-hide">Tyre data${tipIcon("tyre_data")}</th><th class="n sm-hide">Weather data${tipIcon("weather_data")}</th><th>Conditions${tipIcon("conditions")}</th></tr></thead><tbody>` +
    list.map((s, i) => `<tr class="pick ${s.session_key === S.key ? "sel" : ""}" tabindex="0" data-key="${s.session_key}">
      <td class="muted sm-hide">${i + 1}</td><td>${esc(s.meeting_name)}</td><td class="muted sm-hide">${esc((s.date_start || "").slice(0, 10))}</td>
      <td class="n sm-hide">${s.n_laps ?? "–"}</td><td class="n">${s.status === "ok" ? pct(ratio(s.n_clean, s.n_laps)) : "–"}</td>
      <td class="n sm-hide">${s.status === "ok" ? pct(s.pct_tyre) : "–"}</td><td class="n sm-hide">${s.status === "ok" ? pct(s.pct_weather) : "–"}</td>
      <td>${statusChip(s)}</td></tr>`).join("") + `</tbody></table>`;
}

$("races").addEventListener("click", (e) => { const tr = e.target.closest("tr.pick"); if (tr) selectRace(Number(tr.dataset.key)); });
$("races").addEventListener("keydown", (e) => {
  const tr = e.target.closest("tr.pick");
  if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); selectRace(Number(tr.dataset.key)); }
});

function renderRaceSelect() {
  const list = seasonSessions().filter((s) => s.status === "ok");
  $("race").innerHTML = list.length ? list.map((s) => `<option value="${s.session_key}">${esc(s.meeting_name)}</option>`).join("")
    : `<option value="">No races stored</option>`;
  if (!list.some((s) => s.session_key === S.key)) S.key = list.length ? list.at(-1).session_key : null;
  $("race").value = S.key ?? "";
}

// ---- race detail -------------------------------------------------------------------------------
async function selectRace(key) {
  S.key = key; S.driver = "all"; S.shown = PAGE;
  $("race").value = key; renderRaces(); remember("race", key);
  await loadRace();
}

async function loadRace() {
  if (S.key == null) { S.race = null; renderDriverSelect(); renderDetail(); return; }
  $("detail").innerHTML = `<div class="empty">Loading laps…</div>`;
  S.pred = null;
  try { S.race = await getJSON(`/api/analysis/race?session_key=${S.key}`); }
  catch (e) { $("detail").innerHTML = `<div class="empty"><b>Could not load this race</b>${esc(e.message)}</div>`; return; }
  renderDriverSelect(); renderDetail();
  loadPredictions(S.key);
}

// The model's prediction for every lap, drawn as a dashed line; arrives a moment after the laps themselves.
async function loadPredictions(key) {
  if (!S.predCache[key]) {
    try { S.predCache[key] = await getJSON(`/api/analysis/race/predictions?session_key=${key}`); }
    catch (e) { S.predCache[key] = { available: false, reason: "it could not be loaded." }; }
  }
  if (S.key !== key) return;                                   // the user moved on to another race meanwhile
  const r = S.predCache[key];
  S.pred = { available: !!r.available, reason: r.reason || "", map: new Map((r.preds || []).map(([d, n, v]) => [`${d}|${n}`, v])) };
  renderDetail();
}
const predOf = (l) => (S.pred && S.pred.available ? S.pred.map.get(`${l.driver}|${l.lap}`) : undefined);

function renderDriverSelect() {
  const ds = S.race ? S.race.drivers : [];
  $("driver").innerHTML = `<option value="all">All drivers</option>` +
    ds.map((d) => `<option value="${d.driver}">${esc(d.acronym || "#" + d.driver)}${d.name ? " · " + esc(d.name) : ""}</option>`).join("");
  $("driver").value = S.driver;
}

function visibleLaps() {
  let laps = S.race.laps.filter((l) => l.lap_time != null);
  if (S.driver !== "all") laps = laps.filter((l) => String(l.driver) === String(S.driver));
  if (S.onlyClean) laps = laps.filter((l) => l.clean);
  return laps;
}

const driverName = () => {
  const m = {};
  for (const d of S.race.drivers) m[d.driver] = d.acronym || `#${d.driver}`;
  return (n) => m[n] || `#${n}`;
};

function renderDetail() {
  if (!S.race) {
    $("detail").innerHTML = `<div class="empty"><b>No lap data yet</b>Press “Update dataset” above to download the races.</div>`;
    return;
  }
  const s = S.race.session, laps = visibleLaps();
  const head = `<div class="raceline"><b>${esc(s.meeting_name)} ${s.year}</b><span>${s.race_laps} laps</span>
    <span>${pct(ratio(s.n_clean, s.n_laps))} representative${tipIcon("representative")}</span><span>${s.wet ? "Wet conditions" : "Dry"}</span>${(S.cov.sessions.find((x) => x.session_key === s.session_key) || {}).issues?.length ? `<span class="chip warn">Check: ${esc(S.cov.sessions.find((x) => x.session_key === s.session_key).issues.join(". "))}</span>` : ""}</div>`;
  const ch = chart(laps);
  $("detail").innerHTML = head + ch.html + table(laps);
  chartHover($("detail").querySelector("svg.chart"), ch.hover);
  const more = $("more");
  if (more) more.addEventListener("click", () => { S.shown += PAGE; renderDetail(); });
}

// Lap time chart: filled dot = representative lap (colour = tyre), hollow = excluded.
function chart(laps) {
  if (!laps.length) return { html: `<div class="empty">No laps match these filters.</div>`, hover: null };
  const narrow = window.innerWidth < 640;   // phone: fewer units across, so labels stay readable
  const W = narrow ? 480 : 960, H = narrow ? 360 : 340, L = narrow ? 48 : 60, R = 12, T = 14, B = 34;
  const clean = laps.filter((l) => l.clean).map((l) => l.lap_time).sort((a, b) => a - b);
  const pool = clean.length ? clean : laps.map((l) => l.lap_time).sort((a, b) => a - b);
  const med = pool[Math.floor(pool.length / 2)];
  let y0 = Math.floor((pool[0] - 0.3) * 2) / 2, y1 = Math.ceil((med * 1.1) * 2) / 2;
  const predicted = laps.map(predOf).filter((v) => v != null);
  if (predicted.length) y0 = Math.min(y0, Math.floor((Math.min(...predicted) - 0.3) * 2) / 2);   // keep the prediction in view
  if (y1 - y0 < 2) y1 = y0 + 2;
  const maxLap = S.race.session.race_laps || Math.max(...laps.map((l) => l.lap));
  const X = (n) => L + ((n - 1) / Math.max(1, maxLap - 1)) * (W - L - R);
  const Y = (t) => T + (1 - (t - y0) / (y1 - y0)) * (H - T - B);
  const step = (y1 - y0) / 5;
  const yt = Array.from({ length: 6 }, (_, i) => y0 + i * step);
  const xt = []; for (let n = 1; n <= maxLap; n += maxLap > 40 ? 10 : 5) xt.push(n);
  const one = S.driver !== "all", nm = driverName();
  let off = 0;
  const items = [];                                                         // what the hover card is built from
  const dots = laps.map((l) => {
    const [, col] = compound(l.compound), over = l.lap_time > y1, x = X(l.lap).toFixed(1), y = over ? T + 5 : Y(l.lap_time);
    const pr = predOf(l);
    items.push({ x: X(l.lap), y, lap: l.lap, marks: [{ x: X(l.lap), y, color: col }, ...(pr != null && !over ? [{ x: X(l.lap), y: Y(pr), color: "#7fb4ff" }] : [])], html:
      `<div class="h">${esc(nm(l.driver))} · lap ${l.lap}</div>` + hrow("Actual lap time", `<b>${lapTime(l.lap_time)}</b>`, col) +
      (pr != null ? hrow("Predicted (clear air)", `<b>${lapTime(pr)}</b>`, "#7fb4ff") + hrow("Actual − predicted", `<b>${l.lap_time >= pr ? "+" : "−"}${Math.abs(l.lap_time - pr).toFixed(2)} s</b>`) : "") +
      `<div class="m">${l.compound ? l.compound[0] + l.compound.slice(1).toLowerCase() + ", " + l.tyre_age + " laps old" : "tyre unknown"} · ${l.clean ? "representative lap" : "not representative: " + (REASON[l.reason] || l.reason)}${l.gap_ahead != null ? " · " + l.gap_ahead.toFixed(1) + " s behind the car ahead" : ""}</div>` });
    if (over) { off++; return `<path d="M${x} ${T}l5 8.5h-10z" fill="${col}" fill-opacity=".75"/>`; }
    return l.clean ? `<circle cx="${x}" cy="${Y(l.lap_time).toFixed(1)}" r="3.4" fill="${col}"/>`
      : `<circle cx="${x}" cy="${Y(l.lap_time).toFixed(1)}" r="2.8" fill="none" stroke="${col}" stroke-opacity="${one ? ".85" : ".5"}" stroke-width="1.4"/>`;
  }).join("");
  const line = one ? `<polyline fill="none" stroke="#5b6275" stroke-width="1.2" points="${laps.filter((l) => l.clean && l.lap_time <= y1).map((l) => `${X(l.lap).toFixed(1)},${Y(l.lap_time).toFixed(1)}`).join(" ")}"/>` : "";
  // the prediction: one run per stretch of consecutive laps (it breaks at pit stops, which have no prediction);
  // for the whole field it is the median prediction of the cars shown on each lap
  const byLap = new Map();
  for (const l of laps) { const v = predOf(l); if (v != null) (byLap.get(l.lap) || byLap.set(l.lap, []).get(l.lap)).push(v); }
  const pts = [...byLap].sort((a, b) => a[0] - b[0]).map(([n, v]) => [n, v.slice().sort((a, b) => a - b)[Math.floor(v.length / 2)]]);
  const runs = []; let run = [];
  for (const [n, v] of pts) { if (run.length && n - run.at(-1)[0] > 1) { runs.push(run); run = []; } run.push([n, v]); }
  if (run.length) runs.push(run);
  const predLine = runs.filter((r) => r.length > 1).map((r) => `<polyline fill="none" stroke="#7fb4ff" stroke-width="1.7" stroke-dasharray="6 3" points="${r.map(([n, v]) => `${X(n).toFixed(1)},${Y(v).toFixed(1)}`).join(" ")}"/>`).join("");
  const predItems = S.pred && S.pred.available && pts.length ? [lgLine("#7fb4ff", "6 3", `Clear-air prediction${one ? "" : " (field median)"}` + tipIcon("lap_pred"), 1.7)]
    : S.pred && !S.pred.available ? [`<span class="it">No prediction: ${esc(S.pred.reason)}</span>`] : [];
  const present = [...new Set(laps.map((l) => l.compound || "?"))];
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${narrow ? 12.5 : 11.5}px" role="img" aria-label="Lap time against lap number">
    ${yt.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}" stroke="#2a2e38"/><text x="${L - 8}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${lapTime(t).slice(0, -2)}</text>`).join("")}
    ${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}
    <text x="${(L + W - R) / 2}" y="${H - 0}" text-anchor="middle">Lap</text>
    ${line}${predLine}${dots}</svg>
    ${lgGroup("Actual lap time", [lgDot("#c3c7d0", false, "Representative lap" + tipIcon("representative")), lgDot("#c3c7d0", true, "Not representative: traffic, pit stop, safety car, slow lap"),
      ...(off ? [lgTri("#c3c7d0", `Off the scale (${off}): hover for the time`)] : [])])}
    ${lgGroup("Tyre", present.map((c) => lgDot(compound(c === "?" ? null : c)[1], false, c === "?" ? "Unknown tyre" : c[0] + c.slice(1).toLowerCase())))}
    ${predItems.length ? lgGroup("Predicted", predItems) : ""}
    <div class="lg"><span>Move over the chart to see the values.${tipIcon("chart_dots")}</span></div>`;
  // one driver: the card follows the lap you point at; the whole field: the card shows the dot nearest to the pointer
  return { html, hover: one ? { groups: items, mode: "x", top: T, bottom: H - B } : { groups: items, mode: "near", maxDist: 14 } };
}

function predCells(l) {
  const v = predOf(l);
  if (v == null) return `<td class="n muted sm-hide">–</td><td class="n muted sm-hide">–</td>`;
  const d = l.lap_time - v;
  return `<td class="n muted sm-hide">${lapTime(v)}</td><td class="n sm-hide ${d >= 0.3 ? "slow" : d <= -0.3 ? "fast" : "muted"}">${d >= 0 ? "+" : "−"}${Math.abs(d).toFixed(2)}</td>`;
}

function table(laps) {
  if (!laps.length) return "";
  const nm = driverName();
  const rows = laps.slice(0, S.shown);
  const body = rows.map((l) => {
    const [letter, col] = compound(l.compound);
    return `<tr><td>${l.lap}</td><td>${esc(nm(l.driver))}</td><td class="n"><b>${lapTime(l.lap_time)}</b></td>${predCells(l)}
      <td class="n muted sm-hide">${sec(l.s1)}</td><td class="n muted sm-hide">${sec(l.s2)}</td><td class="n muted sm-hide">${sec(l.s3)}</td>
      <td><i class="dot" style="background:${col}"></i><span class="sm-hide">${l.compound ? l.compound[0] + l.compound.slice(1).toLowerCase() : "–"}</span></td>
      <td class="n sm-hide">${l.tyre_age ?? "–"}</td><td class="n sm-hide">${l.gap_ahead == null ? "–" : l.gap_ahead.toFixed(1) + " s"}</td>
      <td>${l.clean ? `<span class="chip ok">Representative</span>` : `<span class="chip warn">${esc(REASON[l.reason] || l.reason)}</span>`}</td></tr>`;
  }).join("");
  return `<div class="scroll" style="margin-top:16px"><table><thead><tr><th>Lap</th><th>Driver</th><th class="n">Time</th><th class="n sm-hide">Predicted${tipIcon("lap_pred")}</th><th class="n sm-hide">Actual − pred.${tipIcon("lap_delta")}</th>
    <th class="n sm-hide">S1${tipIcon("sectors")}</th><th class="n sm-hide">S2</th><th class="n sm-hide">S3</th><th>Tyre${tipIcon("tyre")}</th><th class="n sm-hide">Age${tipIcon("tyre_age")}</th><th class="n sm-hide">Gap ahead${tipIcon("gap_ahead")}</th><th>Status${tipIcon("lap_status")}</th></tr></thead>
    <tbody>${body}</tbody></table></div>
    <div class="more muted">Showing ${rows.length} of ${laps.length} laps ${rows.length < laps.length ? `<button class="ghost" id="more">Show ${Math.min(PAGE, laps.length - rows.length)} more</button>` : ""}</div>`;
}

// ---- wiring --------------------------------------------------------------------------------------
$("season").addEventListener("change", async () => {
  S.season = Number($("season").value); remember("season", S.season);
  renderRaces(); renderRaceSelect(); S.driver = "all"; await loadRace();
});
$("race").addEventListener("change", () => selectRace(Number($("race").value)));
$("driver").addEventListener("change", () => { S.driver = $("driver").value; S.shown = PAGE; renderDetail(); });
$("onlyclean").addEventListener("change", () => { S.onlyClean = $("onlyclean").checked; S.shown = PAGE; remember("clean", S.onlyClean ? 1 : 0); renderDetail(); });

async function loadCoverage(full) {
  S.cov = await getJSON("/api/analysis/coverage");
  renderStats();
  if (!full) return;
  renderSeasonSelects(); renderRaces(); renderRaceSelect();
  await loadRace();
}

(async function init() {
  const y = Number(recall("season")); if (y) S.season = y;
  const k = Number(recall("race")); if (k) S.key = k;
  S.onlyClean = recall("clean") === "1"; $("onlyclean").checked = S.onlyClean;
  try {
    await loadCoverage(true);
    const j = await getJSON("/api/analysis/status");
    if (j.state === "running") poll(); else if (j.state === "locked" || j.state === "error") showJob(j);
  } catch (e) {
    $("stats").innerHTML = ""; $("races").innerHTML = `<div class="empty"><b>Could not reach the dataset</b>${esc(e.message)}</div>`;
  }
})();

// ---- tabs ----------------------------------------------------------------------------------------
const TABS = ["next", "review", "duel", "acc", "data", "model"];
const TAB_HOOKS = {};                       // name -> function that loads the tab the first time (registered below / in forecast.js)
function showTab(name) {
  if (!TABS.includes(name)) name = "next";
  for (const t of TABS) {
    $("tab-" + t).hidden = t !== name;
    $("t-" + t).setAttribute("aria-selected", String(t === name));
  }
  try { history.replaceState(null, "", name === "next" ? location.pathname : "#" + name); } catch (e) { /* ignore */ }
  if (TAB_HOOKS[name]) TAB_HOOKS[name]();
}
for (const t of TABS) $("t-" + t).addEventListener("click", () => showTab(t));
TAB_HOOKS.model = () => loadModel();

// ---- pace model ----------------------------------------------------------------------------------
const M = { report: null, filter: "holdout", sort: "circuit", loading: false };
const secs = (v) => (v == null ? "–" : `${v.toFixed(2)} s`);

async function loadModel() {
  if (M.report || M.loading) return;
  M.loading = true;
  $("model").innerHTML = `<div class="loading"><span class="spin"></span>Fitting the model and backtesting it on every race. The first time takes about half a minute.</div>`;
  try {
    for (;;) {
      const r = await getJSON("/api/analysis/model");
      if (r.state === "ready") { M.report = r.report; renderModel(); break; }
      if (r.state === "error") { $("model").innerHTML = `<div class="card empty"><b>The model could not be fitted</b>${esc(r.message)}</div>`; break; }
      await new Promise((res) => setTimeout(res, 2000));
    }
  } catch (e) { $("model").innerHTML = `<div class="card empty"><b>Could not reach the server</b>${esc(e.message)}</div>`; }
  M.loading = false;
}

function renderModel() {
  const r = M.report, b = r.backtest, h = b.holdout, g = r.gate;
  const hold = h.races ? h : b.validation, label = h.races ? `${r.holdout_from} holdout, ${h.races} races` : `${b.validation.races} races`;
  const verdict = g.passed === null ? `<span class="chip warn">No holdout yet</span>`
    : g.passed ? `<span class="chip ok">Passes the backtest</span>` : `<span class="chip bad">Not yet accurate enough</span>`;
  const cards = [
    [secs(hold.baseline), "Same as last year", "the number to beat", false, "baseline"],
    [secs(hold.model), "Model, before the race", "history only", false, "model_pre"],
    [secs(hold.cal), `Model, after ${r.calib_laps} laps`, "how live use will look", true, "model_cal"],
    [secs(hold.oracle), "Shape only", "best case: true race level", false, "shape_only"],
  ];
  const settings = r.params;
  $("model").innerHTML = `
    <h2>Does it work?${tipIcon("backtest")}</h2>
    <div class="card verdict">${verdict}${tipIcon("gate")}<div><b>${g.passed ? "Once recalibrated, lap times are predicted to within " + hold.cal.toFixed(2) + " s" : "The calibrated model is not accurate enough yet"}</b>
      <p>${esc(g.reason)}. Every race is predicted using only the races before it; ${esc(String(r.holdout_from))} was never used to choose the settings.</p></div></div>
    <div class="spacer"></div>
    <div class="stats">${cards.map(([v, t, s, best, k]) => `<div class="stat ${best ? "best" : ""}"><b>${v}</b><span>${t}${tipIcon(k)}</span><small>${s}</small></div>`).join("")}</div>
    <p class="note">Average error${tipIcon("err")} per lap, ${esc(label)}${tipIcon("holdout")}. Lower is better. "Shape only" shows how much of the error is the race's overall pace level rather than tyres, fuel and drivers.</p>

    <h2>Race by race${tipIcon("backtest")}</h2>
    <div class="filters"><label class="f">Show <select id="mfilter">
      <option value="holdout">${r.holdout_from} (untouched test)</option><option value="validation">Before ${r.holdout_from}</option><option value="all">All races</option></select></label></div>
    <div class="card xscroll" id="mraces"></div>

    <h2>Predicted vs actual lap times${tipIcon("scatter")}</h2>
    <div class="filters"><label class="f">Race <select id="pvrace"></select></label>
      <label class="f">Driver <select id="pvdrv"><option value="all">All drivers</option></select></label>
      <span class="pvsum" id="pvsum"></span></div>
    <div class="pvgrid" id="pvgrid">
      <div class="card"><div class="ctitle">Predicted vs actual${tipIcon("scatter")}</div><div id="pvscatter"></div></div>
      <div class="card"><div class="ctitle">Lap by lap${tipIcon("lapline")}</div><div id="pvlaps"></div></div>
    </div>

    <h2>Tyre degradation${tipIcon("degradation")}</h2>
    <div class="filters"><label class="f">Sort by <select id="msort">
      <option value="circuit">Circuit (A–Z)</option><option value="MEDIUM">Medium, most degradation first</option>
      <option value="HARD">Hard, most degradation first</option><option value="SOFT">Soft, most degradation first</option></select></label></div>
    <div class="card xscroll" id="mdeg"></div>
    <p class="note">Seconds lost per lap of tyre age (laps 5 to 15), at the circuit's usual track temperature. ${esc(r.caveats[0])}</p>
    <p class="note">Burning fuel and the track rubbering in make a car about <b>${Math.abs(r.fuel_seconds_per_race).toFixed(1)} s</b> faster over a race distance, in line with the roughly 3 s expected from fuel alone.</p>

    <h2>Driver pace${tipIcon("against_field")}</h2>
    <div class="card xscroll" id="mdrv"></div>
    <p class="note">Each driver's effect on lap time against the field average, after allowing for tyres, fuel and circuit. It combines driver and car, and leans on recent races.</p>

    <h2>Read with care</h2>
    <div class="card"><ul class="notes" style="margin:0">${r.caveats.slice(1).map((c) => `<li>${esc(c)}</li>`).join("")}</ul>
      <details><summary>Model settings chosen by testing</summary><ul>
        <li>Races count half as much every ${settings.half_life} days.</li>
        <li>Driver effects are pulled towards zero with strength ${settings.lam_driver}; circuit differences with strength ${settings.lam_circuit}.</li>
        <li>Fitted on ${num(r.data.races)} dry races and ${num(r.data.laps)} representative laps, built ${esc(r.built_at.slice(0, 10))}.</li></ul></details></div>`;
  $("mfilter").value = M.filter; $("msort").value = M.sort;
  $("mfilter").addEventListener("change", () => { M.filter = $("mfilter").value; renderRaceTable(); });
  $("msort").addEventListener("change", () => { M.sort = $("msort").value; renderDegTable(); });
  renderRaceTable(); renderDegTable(); renderDriverTable(); initPredVsActual();
}

function renderRaceTable() {
  const r = M.report, all = r.backtest.races;
  const rows = all.filter((x) => M.filter === "all" || (M.filter === "holdout" ? x.year >= r.holdout_from : x.year < r.holdout_from));
  if (!rows.length) { $("mraces").innerHTML = `<div class="empty">No races in this group yet.</div>`; return; }
  $("mraces").innerHTML = `<table><thead><tr><th>Race</th><th class="n sm-hide">Laps tested</th><th class="n sm-hide">Same as last year${tipIcon("baseline")}</th><th class="n">Before the race${tipIcon("model_pre")}</th>
    <th class="n">After ${r.calib_laps} laps${tipIcon("model_cal")}</th><th class="n sm-hide">Shape only${tipIcon("shape_only")}</th><th class="n sm-hide">Driver ranking${tipIcon("rank")}</th></tr></thead><tbody>` +
    rows.map((x) => `<tr><td>${x.year} ${esc(x.name || x.circuit)}</td><td class="n dim sm-hide">${x.n_laps}</td><td class="n dim sm-hide">${secs(x.baseline)}</td>
      <td class="n">${secs(x.model)}</td><td class="n ${x.cal < x.baseline ? "good" : ""}">${secs(x.cal)}</td><td class="n dim sm-hide">${secs(x.oracle)}</td>
      <td class="n dim sm-hide">${x.rank_corr == null ? "–" : x.rank_corr.toFixed(2)}</td></tr>`).join("") + `</tbody></table>`;
}

function renderDegTable() {
  const rows = M.report.degradation, first = rows[0];
  let rest = rows.slice(1);
  const key = (x) => (x.compounds[M.sort] ? x.compounds[M.sort].deg : -1);
  rest = M.sort === "circuit" ? rest.slice().sort((a, b) => a.circuit.localeCompare(b.circuit)) : rest.slice().sort((a, b) => key(b) - key(a));
  const cell = (x, c) => {
    const v = x.compounds[c];
    return v ? `<td class="n cellbar" title="${v.laps} laps"><i style="width:${Math.min(100, (v.deg / 0.12) * 100)}%"></i>${v.deg.toFixed(3)}</td>` : `<td class="n dim" title="Not enough laps on this tyre here">–</td>`;
  };
  const line = (x, cls) => `<tr class="${cls}"><td>${esc(x.circuit)}</td><td class="muted sm-hide">${x.last_year ?? ""}</td><td class="n dim sm-hide">${Math.round(x.track_temp)}°C</td>
    ${cell(x, "SOFT")}${cell(x, "MEDIUM")}${cell(x, "HARD")}</tr>`;
  $("mdeg").innerHTML = `<table><thead><tr><th>Circuit</th><th class="sm-hide">Last race</th><th class="n sm-hide">Track</th><th class="n">Soft</th><th class="n">Medium</th><th class="n">Hard</th></tr></thead><tbody>` +
    line(first, "first") + rest.map((x) => line(x, "")).join("") + `</tbody></table>`;
}

function renderDriverTable() {
  const ds = M.report.drivers;
  if (!ds.length) { $("mdrv").innerHTML = `<div class="empty">No recent drivers.</div>`; return; }
  const lo = ds[0].effect_pct, hi = ds.at(-1).effect_pct;
  $("mdrv").innerHTML = `<table><thead><tr><th class="n">#</th><th>Driver</th><th class="sm-hide">Team</th><th class="n">Against field${tipIcon("against_field")}</th><th>Faster ← → slower</th><th class="n sm-hide">Laps</th></tr></thead><tbody>` +
    ds.map((d, i) => `<tr><td class="n muted">${i + 1}</td><td><b>${esc(d.driver)}</b> <span class="muted sm-hide">${esc(d.name || "")}</span></td><td class="muted sm-hide">${esc(d.team || "")}</td>
      <td class="n">${d.effect_pct > 0 ? "+" : ""}${d.effect_pct.toFixed(2)}%</td>
      <td><div class="dv"><i style="width:${6 + (94 * (d.effect_pct - lo)) / Math.max(1e-9, hi - lo)}%"></i></div></td><td class="n dim sm-hide">${num(d.laps)}</td></tr>`).join("") + `</tbody></table>`;
}




// ---- predicted vs actual for one backtested race --------------------------------------------------
const PV = { cache: {}, key: null, drv: "all" };
const q = (arr, p) => { const a = arr.slice().sort((x, y) => x - y); return a[Math.min(a.length - 1, Math.max(0, Math.round(p * (a.length - 1))))]; };
const median = (a) => q(a, 0.5);
const compColor = (c) => compound(c)[1];

function initPredVsActual() {
  const races = M.report.backtest.races.slice().reverse();           // newest first
  const sel = $("pvrace");
  if (!races.length) { $("pvgrid").style.display = "none"; $("pvsum").textContent = "No backtested races yet."; return; }
  sel.innerHTML = races.map((x) => `<option value="${x.session_key}">${x.year} ${esc(x.name || x.circuit)}</option>`).join("");
  PV.key = races.some((x) => x.session_key === PV.key) ? PV.key : races[0].session_key;
  sel.value = PV.key;
  sel.addEventListener("change", () => { PV.key = Number(sel.value); PV.drv = "all"; loadPredVsActual(); });
  $("pvdrv").addEventListener("change", () => { PV.drv = $("pvdrv").value; drawPredVsActual(); });
  loadPredVsActual();
}

async function loadPredVsActual() {
  $("pvsum").textContent = "Loading…";
  if (!PV.cache[PV.key]) {
    try { PV.cache[PV.key] = await getJSON(`/api/analysis/model/race?session_key=${PV.key}`); }
    catch (e) { $("pvsum").textContent = e.message; $("pvscatter").innerHTML = $("pvlaps").innerHTML = ""; return; }
  }
  const d = PV.cache[PV.key];
  const n = {}; for (const l of d.laps) n[l.d] = (n[l.d] || 0) + 1;
  const order = d.drivers.slice().sort((x, y) => n[y] - n[x] || x.localeCompare(y));      // drivers with the most laps first
  $("pvdrv").innerHTML = `<option value="all">All drivers</option>` + order.map((x) => `<option value="${esc(x)}">${esc(x)} (${n[x]} laps)</option>`).join("");
  $("pvdrv").value = PV.drv;
  drawPredVsActual();
}

function drawPredVsActual() {
  const d = PV.cache[PV.key];
  if (!d) return;
  const mine = PV.drv === "all" ? d.laps : d.laps.filter((l) => l.d === PV.drv);
  const scored = mine.filter((l) => !l.early);
  const err = scored.length ? scored.reduce((a, l) => a + Math.abs(l.actual - l.pred), 0) / scored.length : null;
  const pre = d.mae_pre != null && PV.drv === "all" ? `; before the race, from history alone, it was ${d.mae_pre.toFixed(2)} s` : "";
  $("pvsum").innerHTML = `${esc(d.name)} ${d.year}: after calibrating on laps 2 to ${d.calib_laps}, the average error is <b>${err == null ? "–" : err.toFixed(2) + " s"}</b> per lap over ${scored.length} laps${PV.drv === "all" ? "" : " by " + esc(PV.drv)}${pre}.`;
  const sc = scatterSvg(scored), lp = lapsSvg(d, mine);
  $("pvscatter").innerHTML = sc.html; chartHover($("pvscatter").querySelector("svg"), sc.hover);
  $("pvlaps").innerHTML = lp.html; chartHover($("pvlaps").querySelector("svg"), lp.hover);
}

function axis(lo, hi, n) { return Array.from({ length: n }, (_, i) => lo + ((hi - lo) * i) / (n - 1)); }

function scatterSvg(laps) {
  if (laps.length < 5) return { html: `<div class="empty">Too few laps to plot.</div>`, hover: null };
  const W = 420, H = 380, L = 52, R = 12, T = 10, B = 44, vals = laps.flatMap((l) => [l.actual, l.pred]);
  const lo = Math.floor(q(vals, 0.005) - 0.3), hi = Math.ceil(q(vals, 0.995) + 0.3);
  const X = (v) => L + ((Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo)) * (W - L - R);
  const Y = (v) => T + (1 - (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo)) * (H - T - B);
  const ticks = axis(lo, hi, 5);
  const band = `${X(lo)},${Y(lo + 1)} ${X(hi - 1)},${Y(hi)} ${X(hi)},${Y(hi)} ${X(hi)},${Y(hi - 1)} ${X(lo + 1)},${Y(lo)} ${X(lo)},${Y(lo)}`;
  const items = laps.map((l) => ({ x: X(l.pred), y: Y(l.actual), marks: [{ x: X(l.pred), y: Y(l.actual), color: compColor(l.comp) }], html:
    `<div class="h">${esc(l.d)} · lap ${l.lap}</div>` + hrow("Predicted", `<b>${lapTime(l.pred)}</b>`, "#7fb4ff") + hrow("Actual", `<b>${lapTime(l.actual)}</b>`, compColor(l.comp)) +
    hrow("Actual − predicted", `<b>${l.actual - l.pred >= 0 ? "+" : "−"}${Math.abs(l.actual - l.pred).toFixed(2)} s</b>`) +
    `<div class="m">${l.comp[0] + l.comp.slice(1).toLowerCase()}, ${l.age} laps old</div>` }));
  const dots = laps.map((l) => `<circle cx="${X(l.pred).toFixed(1)}" cy="${Y(l.actual).toFixed(1)}" r="2.8" fill="${compColor(l.comp)}" fill-opacity=".7"/>`).join("");
  const html = `<svg class="pv" viewBox="0 0 ${W} ${H}" role="img" aria-label="Predicted against actual lap time">
    <polygon points="${band}" fill="#4c8dff" fill-opacity=".12"/>
    ${ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}" stroke="#2a2e38"/><text x="${L - 6}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${lapTime(t).replace(/\.\d+$/, "")}</text>`).join("")}
    ${ticks.map((t) => `<text x="${X(t).toFixed(1)}" y="${H - B + 16}" text-anchor="middle">${lapTime(t).replace(/\.\d+$/, "")}</text>`).join("")}
    <line x1="${X(lo)}" y1="${Y(lo)}" x2="${X(hi)}" y2="${Y(hi)}" stroke="#7fb4ff" stroke-width="1.2" stroke-dasharray="4 3"/>
    ${dots}
    <text x="${(L + W - R) / 2}" y="${H - 6}" text-anchor="middle" class="ttl">Predicted lap time</text>
    <text transform="translate(12 ${(T + H - B) / 2}) rotate(-90)" text-anchor="middle" class="ttl">Actual lap time</text></svg>
    ${lgGroup("Actual lap (each dot)", ["Soft", "Medium", "Hard"].map((c) => lgDot(compColor(c.toUpperCase()), false, c)))}
    ${lgGroup("Predicted", [lgLine("#7fb4ff", "4 3", "Perfect prediction (on the line)", 1.4), `<span class="it"><svg width="16" height="10"><rect width="16" height="10" fill="#4c8dff" fill-opacity=".2"/></svg>Within ±1 s</span>`])}
    <div class="lg"><span>Above the line: slower than predicted. Move over a dot to see its values.</span></div>`;
  return { html, hover: { groups: items, mode: "near", maxDist: 14 } };
}

function lapsSvg(d, mine) {
  if (mine.length < 5) return { html: `<div class="empty">Too few laps to plot.</div>`, hover: null };
  const W = 640, H = 380, L = 56, R = 12, T = 10, B = 44;
  const byLap = {};
  for (const l of mine) (byLap[l.lap] = byLap[l.lap] || []).push(l);
  const field = PV.drv === "all";
  const pts = Object.keys(byLap).map(Number).sort((a, b) => a - b).map((n) => {
    const g = byLap[n];
    return field ? { lap: n, actual: median(g.map((l) => l.actual)), pred: median(g.map((l) => l.pred)), early: g[0].early, comp: null, d: `${g.length} drivers` }
      : { lap: n, actual: g[0].actual, pred: g[0].pred, early: g[0].early, comp: g[0].comp, d: g[0].d, age: g[0].age };
  });
  const vals = pts.flatMap((p) => [p.actual, p.pred]);
  const lo = Math.floor(q(vals, 0.01) - 0.3), hi = Math.ceil(q(vals, 0.99) + 0.3), maxLap = Math.max(...pts.map((p) => p.lap)), minLap = Math.min(...pts.map((p) => p.lap));
  const X = (n) => L + ((n - minLap) / Math.max(1, maxLap - minLap)) * (W - L - R);
  const Y = (v) => T + (1 - (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo)) * (H - T - B);
  const ticks = axis(lo, hi, 5), xt = []; for (let n = Math.ceil(minLap / 10) * 10; n <= maxLap; n += 10) xt.push(n);
  const line = pts.map((p) => `${X(p.lap).toFixed(1)},${Y(p.pred).toFixed(1)}`).join(" ");
  const dots = pts.map((p) => {
    const col = p.comp ? compColor(p.comp) : "#e8e8ea";
    return p.early ? `<circle cx="${X(p.lap).toFixed(1)}" cy="${Y(p.actual).toFixed(1)}" r="3" fill="none" stroke="${col}" stroke-width="1.4"/>`
      : `<circle cx="${X(p.lap).toFixed(1)}" cy="${Y(p.actual).toFixed(1)}" r="3" fill="${col}"/>`;
  }).join("");
  const groups = pts.map((p) => ({ x: X(p.lap), marks: [{ x: X(p.lap), y: Y(p.actual), color: p.comp ? compColor(p.comp) : "#e8e8ea" }, { x: X(p.lap), y: Y(p.pred), color: "#7fb4ff" }], html:
    `<div class="h">Lap ${p.lap} · ${esc(p.d)}${field ? " (median)" : ""}</div>` + hrow("Actual", `<b>${lapTime(p.actual)}</b>`, p.comp ? compColor(p.comp) : "#e8e8ea") +
    hrow("Predicted", `<b>${lapTime(p.pred)}</b>`, "#7fb4ff") + hrow("Actual − predicted", `<b>${p.actual - p.pred >= 0 ? "+" : "−"}${Math.abs(p.actual - p.pred).toFixed(2)} s</b>`) +
    `<div class="m">${p.comp ? p.comp[0] + p.comp.slice(1).toLowerCase() + ", " + p.age + " laps old · " : ""}${p.early ? "early lap, used to calibrate the model" : "scored lap"}</div>` }));
  const html = `<svg class="pv" viewBox="0 0 ${W} ${H}" role="img" aria-label="Actual lap times and predicted lap times by lap">
    ${ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}" stroke="#2a2e38"/><text x="${L - 6}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${lapTime(t).replace(/\.\d+$/, "")}</text>`).join("")}
    ${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - B + 16}" text-anchor="middle">${n}</text>`).join("")}
    <polyline points="${line}" fill="none" stroke="#7fb4ff" stroke-width="1.6" stroke-dasharray="5 3"/>
    ${dots}
    <text x="${(L + W - R) / 2}" y="${H - 6}" text-anchor="middle" class="ttl">Lap</text>
    <text transform="translate(12 ${(T + H - B) / 2}) rotate(-90)" text-anchor="middle" class="ttl">Lap time</text></svg>
    ${lgGroup("Actual lap time", [lgDot(field ? "#e8e8ea" : "#c3c7d0", false, field ? "Field median, scored lap" : "Scored lap"), lgDot(field ? "#e8e8ea" : "#c3c7d0", true, "Early lap, used to calibrate")])}
    ${field ? "" : lgGroup("Tyre", [...new Set(pts.map((p) => p.comp))].map((c) => lgDot(compColor(c), false, c[0] + c.slice(1).toLowerCase())))}
    ${lgGroup("Predicted", [lgLine("#7fb4ff", "5 3", field ? "Field median prediction" : "Prediction for this driver", 1.6)])}
    <div class="lg"><span>Move over the chart to see the values for each lap.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B } };
}
