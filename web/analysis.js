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

const S = { cov: null, season: null, key: null, driver: "all", onlyClean: false, race: null, shown: PAGE, polling: false };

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
  if (!r.ok) throw new Error(body.error || `request failed (${r.status})`);
  return body;
}
function remember(k, v) { try { localStorage.setItem("analysis." + k, v); } catch (e) { /* private mode */ } }
function recall(k) { try { return localStorage.getItem("analysis." + k); } catch (e) { return null; } }

// ---- dataset summary + update ----------------------------------------------------------------
function renderStats() {
  const t = S.cov.totals;
  const cards = [
    [num(t.races), "races stored"], [num(t.laps), "laps"],
    [t.laps ? pct(t.clean / t.laps) : "–", "representative laps"],
    [t.laps ? pct(t.tyre / t.laps) : "–", "laps with tyre data"],
    [num(t.wet_races), "wet races"],
  ];
  if (t.problems) cards.push([num(t.problems), "races with no data"]);
  if (t.warnings) cards.push([num(t.warnings), "races to check"]);
  $("stats").innerHTML = cards.map(([v, l]) => `<div class="stat"><b>${v}</b><span>${l}</span></div>`).join("");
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
  $("races").innerHTML = `<table><thead><tr><th>Rd</th><th>Race</th><th>Date</th><th class="n">Laps</th>
    <th class="n">Representative</th><th class="n">Tyre data</th><th class="n">Weather data</th><th>Conditions</th></tr></thead><tbody>` +
    list.map((s, i) => `<tr class="pick ${s.session_key === S.key ? "sel" : ""}" tabindex="0" data-key="${s.session_key}">
      <td class="muted">${i + 1}</td><td>${esc(s.meeting_name)}</td><td class="muted">${esc((s.date_start || "").slice(0, 10))}</td>
      <td class="n">${s.n_laps ?? "–"}</td><td class="n">${s.status === "ok" ? pct(ratio(s.n_clean, s.n_laps)) : "–"}</td>
      <td class="n">${s.status === "ok" ? pct(s.pct_tyre) : "–"}</td><td class="n">${s.status === "ok" ? pct(s.pct_weather) : "–"}</td>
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
  try { S.race = await getJSON(`/api/analysis/race?session_key=${S.key}`); }
  catch (e) { $("detail").innerHTML = `<div class="empty"><b>Could not load this race</b>${esc(e.message)}</div>`; return; }
  renderDriverSelect(); renderDetail();
}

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
    <span>${pct(ratio(s.n_clean, s.n_laps))} representative</span><span>${s.wet ? "Wet conditions" : "Dry"}</span>${(S.cov.sessions.find((x) => x.session_key === s.session_key) || {}).issues?.length ? `<span class="chip warn">Check: ${esc(S.cov.sessions.find((x) => x.session_key === s.session_key).issues.join(". "))}</span>` : ""}</div>`;
  $("detail").innerHTML = head + chart(laps) + table(laps);
  const more = $("more");
  if (more) more.addEventListener("click", () => { S.shown += PAGE; renderDetail(); });
}

// Lap time chart: filled dot = representative lap (colour = tyre), hollow = excluded.
function chart(laps) {
  if (!laps.length) return `<div class="empty">No laps match these filters.</div>`;
  const narrow = window.innerWidth < 640;   // phone: fewer units across, so labels stay readable
  const W = narrow ? 480 : 960, H = narrow ? 360 : 340, L = narrow ? 48 : 60, R = 12, T = 14, B = 34;
  const clean = laps.filter((l) => l.clean).map((l) => l.lap_time).sort((a, b) => a - b);
  const pool = clean.length ? clean : laps.map((l) => l.lap_time).sort((a, b) => a - b);
  const med = pool[Math.floor(pool.length / 2)];
  let y0 = Math.floor((pool[0] - 0.3) * 2) / 2, y1 = Math.ceil((med * 1.1) * 2) / 2;
  if (y1 - y0 < 2) y1 = y0 + 2;
  const maxLap = S.race.session.race_laps || Math.max(...laps.map((l) => l.lap));
  const X = (n) => L + ((n - 1) / Math.max(1, maxLap - 1)) * (W - L - R);
  const Y = (t) => T + (1 - (t - y0) / (y1 - y0)) * (H - T - B);
  const step = (y1 - y0) / 5;
  const yt = Array.from({ length: 6 }, (_, i) => y0 + i * step);
  const xt = []; for (let n = 1; n <= maxLap; n += maxLap > 40 ? 10 : 5) xt.push(n);
  let off = 0;
  const dots = laps.filter((l) => { if (l.lap_time > y1) { off++; return false; } return true; }).map((l) => {
    const [letter, col] = compound(l.compound);
    const tip = `${driverName()(l.driver)} · lap ${l.lap} · ${lapTime(l.lap_time)} · ${l.compound ? l.compound.toLowerCase() + ", " + l.tyre_age + " laps old" : "tyre unknown"}` +
      ` · ${l.clean ? "representative" : REASON[l.reason] || l.reason}`;
    return l.clean
      ? `<circle cx="${X(l.lap).toFixed(1)}" cy="${Y(l.lap_time).toFixed(1)}" r="3.4" fill="${col}"><title>${esc(tip)}</title></circle>`
      : `<circle cx="${X(l.lap).toFixed(1)}" cy="${Y(l.lap_time).toFixed(1)}" r="2.6" fill="none" stroke="${col}" stroke-opacity="${S.driver === "all" ? ".3" : ".7"}" stroke-width="1.3"><title>${esc(tip)}</title></circle>`;
  }).join("");
  const line = S.driver !== "all"
    ? `<polyline fill="none" stroke="#5b6275" stroke-width="1.2" points="${laps.filter((l) => l.clean && l.lap_time <= y1).map((l) => `${X(l.lap).toFixed(1)},${Y(l.lap_time).toFixed(1)}`).join(" ")}"/>` : "";
  const present = [...new Set(laps.map((l) => l.compound || "?"))];
  const legend = present.map((c) => `<span><i class="dot" style="background:${compound(c === "?" ? null : c)[1]}"></i>${c === "?" ? "Unknown tyre" : c[0] + c.slice(1).toLowerCase()}</span>`).join("");
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${narrow ? 12.5 : 11.5}px" role="img" aria-label="Lap time against lap number">
    ${yt.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}" stroke="#2a2e38"/><text x="${L - 8}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${lapTime(t).slice(0, -2)}</text>`).join("")}
    ${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}
    <text x="${(L + W - R) / 2}" y="${H - 0}" text-anchor="middle">Lap</text>
    ${line}${dots}</svg>
    <div class="legend">${legend}<span><i class="hollow"></i>Not representative (hover a dot for the reason)</span>${off ? `<span>${off} slower laps are off the scale</span>` : ""}</div>`;
}

function table(laps) {
  if (!laps.length) return "";
  const nm = driverName();
  const rows = laps.slice(0, S.shown);
  const body = rows.map((l) => {
    const [letter, col] = compound(l.compound);
    return `<tr><td>${l.lap}</td><td>${esc(nm(l.driver))}</td><td class="n"><b>${lapTime(l.lap_time)}</b></td>
      <td class="n muted">${sec(l.s1)}</td><td class="n muted">${sec(l.s2)}</td><td class="n muted">${sec(l.s3)}</td>
      <td><i class="dot" style="background:${col}"></i>${l.compound ? l.compound[0] + l.compound.slice(1).toLowerCase() : "–"}</td>
      <td class="n">${l.tyre_age ?? "–"}</td><td class="n">${l.gap_ahead == null ? "–" : l.gap_ahead.toFixed(1) + " s"}</td>
      <td>${l.clean ? `<span class="chip ok">Representative</span>` : `<span class="chip warn">${esc(REASON[l.reason] || l.reason)}</span>`}</td></tr>`;
  }).join("");
  return `<div class="scroll" style="margin-top:16px"><table><thead><tr><th>Lap</th><th>Driver</th><th class="n">Time</th>
    <th class="n">S1</th><th class="n">S2</th><th class="n">S3</th><th>Tyre</th><th class="n">Age</th><th class="n">Gap ahead</th><th>Status</th></tr></thead>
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
function showTab(name) {
  for (const t of ["data", "model"]) {
    $("tab-" + t).hidden = t !== name;
    $("t-" + t).setAttribute("aria-selected", String(t === name));
  }
  try { history.replaceState(null, "", name === "model" ? "#model" : location.pathname); } catch (e) { /* ignore */ }
  if (name === "model") loadModel();
}
$("t-data").addEventListener("click", () => showTab("data"));
$("t-model").addEventListener("click", () => showTab("model"));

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
    [secs(hold.baseline), "Same as last year", "the number to beat", false],
    [secs(hold.model), "Model, before the race", "history only", false],
    [secs(hold.cal), `Model, after ${r.calib_laps} laps`, "how live use will look", true],
    [secs(hold.oracle), "Shape only", "best case: true race level", false],
  ];
  const settings = r.params;
  $("model").innerHTML = `
    <h2>Does it work?</h2>
    <div class="card verdict">${verdict}<div><b>${g.passed ? "Once recalibrated, lap times are predicted to within " + hold.cal.toFixed(2) + " s" : "The calibrated model is not accurate enough yet"}</b>
      <p>${esc(g.reason)}. Every race is predicted using only the races before it; ${esc(String(r.holdout_from))} was never used to choose the settings.</p></div></div>
    <div class="spacer"></div>
    <div class="stats">${cards.map(([v, t, s, best]) => `<div class="stat ${best ? "best" : ""}"><b>${v}</b><span>${t}</span><small>${s}</small></div>`).join("")}</div>
    <p class="note">Average error per lap, ${esc(label)}. Lower is better. "Shape only" shows how much of the error is the race's overall pace level rather than tyres, fuel and drivers.</p>

    <h2>Race by race</h2>
    <div class="filters"><label class="f">Show <select id="mfilter">
      <option value="holdout">${r.holdout_from} (untouched test)</option><option value="validation">Before ${r.holdout_from}</option><option value="all">All races</option></select></label></div>
    <div class="card xscroll" id="mraces"></div>

    <h2>Tyre degradation</h2>
    <div class="filters"><label class="f">Sort by <select id="msort">
      <option value="circuit">Circuit (A–Z)</option><option value="MEDIUM">Medium, most degradation first</option>
      <option value="HARD">Hard, most degradation first</option><option value="SOFT">Soft, most degradation first</option></select></label></div>
    <div class="card xscroll" id="mdeg"></div>
    <p class="note">Seconds lost per lap of tyre age (laps 5 to 15), at the circuit's usual track temperature. ${esc(r.caveats[0])}</p>
    <p class="note">Burning fuel and the track rubbering in make a car about <b>${Math.abs(r.fuel_seconds_per_race).toFixed(1)} s</b> faster over a race distance, in line with the roughly 3 s expected from fuel alone.</p>

    <h2>Driver pace</h2>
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
  renderRaceTable(); renderDegTable(); renderDriverTable();
}

function renderRaceTable() {
  const r = M.report, all = r.backtest.races;
  const rows = all.filter((x) => M.filter === "all" || (M.filter === "holdout" ? x.year >= r.holdout_from : x.year < r.holdout_from));
  if (!rows.length) { $("mraces").innerHTML = `<div class="empty">No races in this group yet.</div>`; return; }
  $("mraces").innerHTML = `<table><thead><tr><th>Race</th><th class="n sm-hide">Laps tested</th><th class="n sm-hide">Same as last year</th><th class="n">Before the race</th>
    <th class="n">After ${r.calib_laps} laps</th><th class="n sm-hide">Shape only</th><th class="n sm-hide" title="How well the model's driver ranking matched the race (1 = perfect)">Driver ranking</th></tr></thead><tbody>` +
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
  $("mdrv").innerHTML = `<table><thead><tr><th class="n">#</th><th>Driver</th><th class="sm-hide">Team</th><th class="n">Against field</th><th>Faster ← → slower</th><th class="n sm-hide">Laps</th></tr></thead><tbody>` +
    ds.map((d, i) => `<tr><td class="n muted">${i + 1}</td><td><b>${esc(d.driver)}</b> <span class="muted sm-hide">${esc(d.name || "")}</span></td><td class="muted sm-hide">${esc(d.team || "")}</td>
      <td class="n">${d.effect_pct > 0 ? "+" : ""}${d.effect_pct.toFixed(2)}%</td>
      <td><div class="dv"><i style="width:${6 + (94 * (d.effect_pct - lo)) / Math.max(1e-9, hi - lo)}%"></i></div></td><td class="n dim sm-hide">${num(d.laps)}</td></tr>`).join("") + `</tbody></table>`;
}

if (location.hash === "#model") showTab("model");
