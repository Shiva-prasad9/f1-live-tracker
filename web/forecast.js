"use strict";
// Next race (forecast), Predicted vs actual (the race review, lap by lap) and Accuracy (how we have done, tuning, updates).
// Uses the helpers of analysis.js ($, esc, getJSON, lapTime, compound, q) and tips.js (tipIcon).

const loading = (msg) => `<div class="loading"><span class="spin"></span>${msg}</div>`;
const err2 = (v) => (v == null ? "–" : `${v.toFixed(2)} s`);
const sgn = (v) => (v == null ? "–" : `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)} s`);
const teamColour = (c) => (c ? `#${c}` : "#8b8f98");
const tyreName = (c) => c[0] + c.slice(1).toLowerCase();
const tyreCol = (c) => compound(c)[1];
const mmss = (t) => lapTime(t).replace(/\.\d+$/, "");

// phones get a narrower drawing (fewer units across), so labels and lines stay readable when it is scaled to the screen
const small = () => window.innerWidth < 640;
const dims = (wide, tall) => (small() ? { W: 480, H: tall, L: 50, fs: 12.5 } : { W: wide, H: tall, L: 60, fs: 11.5 });

// scales for a line chart, plus grid lines with lap-time labels
function scales(W, H, L, R, T, B, x0, x1, lo, hi) {
  const X = (n) => L + ((n - x0) / Math.max(1, x1 - x0)) * (W - L - R);
  const Y = (v) => T + (1 - (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo)) * (H - T - B);
  const grid = Array.from({ length: 5 }, (_, i) => lo + ((hi - lo) * i) / 4).map((t) =>
    `<line x1="${L}" x2="${W - R}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}" stroke="#2a2e38"/><text x="${L - 6}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${lapTime(t).slice(0, -2)}</text>`).join("");
  return { X, Y, grid };
}
const domain = (vals, pad = 0.3) => {
  const v = vals.filter((x) => x != null && isFinite(x));
  return [Math.floor((q(v, 0.005) - pad) * 2) / 2, Math.ceil((q(v, 0.995) + pad) * 2) / 2];
};
// split a list of {lap, v} into runs of consecutive laps with a value (breaks at pit stops and gaps)
function runsOf(pts) {
  const out = []; let cur = [];
  for (const p of pts) {
    if (p == null || p.v == null || (cur.length && p.lap - cur.at(-1).lap > 1)) { if (cur.length) out.push(cur); cur = []; }
    if (p != null && p.v != null) cur.push(p);
  }
  if (cur.length) out.push(cur);
  return out;
}
const poly = (run, X, Y, stroke, w, dash) => run.length < 2 ? "" :
  `<polyline fill="none" stroke="${stroke}" stroke-width="${w}" ${dash ? `stroke-dasharray="${dash}"` : ""} stroke-linejoin="round" points="${run.map((p) => `${X(p.lap).toFixed(1)},${Y(p.v).toFixed(1)}`).join(" ")}"/>`;

// =====================================================================================================
// NEXT RACE
// =====================================================================================================
const N = { meta: null, key: null, first: "MEDIUM", second: "HARD", pit: null, data: null, driver: null, token: 0, timer: null };

TAB_HOOKS.next = async function () {
  if (N.meta) return;
  $("next").innerHTML = loading("Finding the next race…");
  try { N.meta = await getJSON("/api/forecast/next"); }
  catch (e) { $("next").innerHTML = `<div class="card empty"><b>Could not load the forecast</b>${esc(e.message)}</div>`; return; }
  const cs = N.meta.circuits, up = N.meta.upcoming;
  if (!cs.length) {
    $("next").innerHTML = `<div class="card empty"><b>There is no race data to forecast from yet</b>Open the <b>Data</b> tab and press “Update dataset”.</div>`;
    return;
  }
  N.key = up && cs.some((c) => c.circuit_key === up.circuit_key) ? up.circuit_key : cs[0].circuit_key;
  nextShell();
  loadForecast();
};

function nextShell() {
  const cs = N.meta.circuits, up = N.meta.upcoming;
  const opt = (c) => `<option value="${c.circuit_key}">${esc(c.meeting)}${up && up.circuit_key === c.circuit_key ? " (next)" : ""}</option>`;
  const tyres = (sel) => ["SOFT", "MEDIUM", "HARD"].map((t) => `<option value="${t}" ${t === sel ? "selected" : ""}>${tyreName(t)}</option>`).join("");
  $("next").innerHTML = `
    <div class="card hero" id="nx-hero">${loading("Predicting…")}</div>
    <div class="controls">
      <label class="f">Race<select id="nx-race">${cs.map(opt).join("")}</select></label>
      <label class="f">First tyre<select id="nx-first">${tyres(N.first)}</select></label>
      <label class="f">Second tyre<select id="nx-second">${tyres(N.second)}</select></label>
      <label class="f">Stop on lap${tipIcon("plan")}<input type="number" id="nx-pit" min="4" step="1"></label>
      <label class="f">Driver<select id="nx-driver"></select></label>
    </div>
    <div class="stack">
      <div class="card"><div class="cardtitle"><b>Predicted lap by lap</b><span id="nx-sub"></span></div><div id="nx-chart"></div></div>
      <div class="card xscroll" id="nx-table"></div>
    </div>`;
  $("nx-race").value = N.key;
  $("nx-race").addEventListener("change", () => { N.key = Number($("nx-race").value); N.pit = null; loadForecast(); });
  $("nx-first").addEventListener("change", () => { N.first = $("nx-first").value; loadForecast(); });
  $("nx-second").addEventListener("change", () => { N.second = $("nx-second").value; loadForecast(); });
  $("nx-pit").addEventListener("input", () => { clearTimeout(N.timer); N.timer = setTimeout(() => { N.pit = Number($("nx-pit").value) || null; loadForecast(); }, 450); });
  $("nx-driver").addEventListener("change", () => { N.driver = $("nx-driver").value; drawNext(); });
}

async function loadForecast() {
  const token = ++N.token;
  $("nx-chart").innerHTML = loading("Predicting…");
  let d;
  try { d = await getJSON(`/api/forecast?circuit_key=${N.key}&first=${N.first}&second=${N.second}` + (N.pit ? `&pit=${N.pit}` : "")); }
  catch (e) { d = { available: false, reason: e.message }; }
  if (token !== N.token) return;
  N.data = d;
  if (!d.available) {
    $("nx-hero").innerHTML = `<div class="eyebrow">Next race</div><h2>No forecast</h2><div class="sub">${esc(d.reason)}</div>`;
    $("nx-chart").innerHTML = $("nx-table").innerHTML = ""; return;
  }
  N.pit = d.pit; $("nx-pit").value = d.pit; $("nx-pit").max = d.laps - 4;
  if (!N.driver || !d.drivers.some((x) => x.driver === N.driver)) N.driver = d.drivers[0].driver;
  $("nx-driver").innerHTML = d.drivers.map((x) => `<option value="${esc(x.driver)}">${esc(x.driver)}${x.name ? " · " + esc(x.name) : ""}</option>`).join("");
  $("nx-driver").value = N.driver;
  drawNext();
}

function drawNext() {
  const d = N.data, up = N.meta.upcoming, isNext = up && up.circuit_key === d.circuit_key;
  const date = isNext ? new Date(up.date).toLocaleDateString(undefined, { day: "numeric", month: "long" }) : null;
  const pre = N.meta.error, post = N.meta.learned_error;
  $("nx-hero").innerHTML = `<div class="eyebrow">${isNext ? "Next race" : "Forecast"}</div>
    <h2>${esc(isNext ? up.name : d.meeting)}</h2>
    <div class="sub">${esc(d.circuit)}${date ? " · " + date : ""} · ${d.laps} laps · built from the ${d.last_year} race here and ${d.drivers.length} drivers</div>
    <div class="hnote">Predicted from earlier seasons only${tipIcon("forecast")}${pre ? `: expect about <b>${pre.toFixed(1)} s</b> per lap of error before the race` : ""}.
      Once it starts, the model learns each driver${tipIcon("learning")} lap by lap${post ? ` and the error falls to about <b>${post.toFixed(1)} s</b>` : ""} (see <b>Predicted vs actual</b>).</div>`;
  $("nx-sub").textContent = `${tyreName(d.plan[0])} to lap ${d.pit - 1}, stop, then ${tyreName(d.plan[1])} · track ${d.track_temp}°C assumed`;
  const nc = nextChart(d);
  $("nx-chart").innerHTML = nc.html;
  chartHover($("nx-chart").querySelector("svg"), nc.hover);
  const lead = d.drivers[0].avg;
  $("nx-table").innerHTML = `<table><thead><tr><th class="n">#</th><th>Driver</th><th class="sm-hide">Team</th>
    <th class="n">Race average${tipIcon("plan")}</th><th class="n">Gap</th>
    <th class="n sm-hide">Soft${tipIcon("typical_lap")}</th><th class="n sm-hide">Medium</th><th class="n sm-hide">Hard</th></tr></thead><tbody>` +
    d.drivers.map((x, i) => `<tr class="pickd ${x.driver === N.driver ? "seld" : ""}" data-d="${esc(x.driver)}"><td class="n muted">${i + 1}</td>
      <td><i class="tdot" style="background:${teamColour(x.colour)}"></i><b>${esc(x.driver)}</b> <span class="muted sm-hide">${esc(x.name || "")}</span></td>
      <td class="muted sm-hide">${esc(x.team || "")}</td><td class="n"><b>${lapTime(x.avg)}</b></td><td class="n muted">${i ? "+" + (x.avg - lead).toFixed(2) : "–"}</td>
      ${["SOFT", "MEDIUM", "HARD"].map((c) => `<td class="n muted sm-hide">${lapTime(x.ref[c])}</td>`).join("")}</tr>`).join("") + `</tbody></table>`;
  $("nx-table").querySelectorAll("tr.pickd").forEach((tr) => tr.addEventListener("click", () => { N.driver = tr.dataset.d; $("nx-driver").value = N.driver; drawNext(); }));
}

function nextChart(d) {
  const { W, H, L, fs } = dims(960, small() ? 330 : 340), R = 14, T = 12, B = 34;
  const all = d.drivers.flatMap((x) => x.laps);
  const [lo, hi] = domain(all, 0.4);
  const { X, Y, grid } = scales(W, H, L, R, T, B, 2, d.laps, lo, hi);
  const sel = d.drivers.find((x) => x.driver === N.driver);
  const pts = (x) => x.laps.map((v, i) => (i === 0 ? null : { lap: i + 1, v }));
  const others = d.drivers.filter((x) => x !== sel).map((x) => runsOf(pts(x)).map((r) => poly(r, X, Y, "#5b6275", 1, "")).join("")).join("");
  const col = (i) => tyreCol(i === 0 ? d.plan[0] : d.plan[1]);              // the chosen driver: one colour per tyre
  const line = runsOf(pts(sel)).map((r, i) => poly(r, X, Y, col(i), 2.6, "")).join("");
  const xt = []; for (let n = 10; n <= d.laps; n += 10) xt.push(n);
  const stop = `<line x1="${X(d.pit).toFixed(1)}" x2="${X(d.pit).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="#7fb4ff" stroke-dasharray="3 4" stroke-opacity=".5"/><text x="${X(d.pit) + 4}" y="${T + 11}" style="fill:#7fb4ff">stop</text>`;
  const groups = [];                                                      // hover: one card per lap
  for (let n = 2; n <= d.laps; n++) {
    const v = sel.laps[n - 1], first = n < d.pit, comp = first ? d.plan[0] : d.plan[1], age = first ? n - 1 : n - (d.pit + 1);
    if (v == null) { groups.push({ x: X(n), html: `<div class="h">Lap ${n}</div><div class="m">${n === d.pit ? "In-lap" : "Out-lap"}: not predicted, it includes the stop</div>`, marks: [] }); continue; }
    const field = d.drivers.map((x) => [x.driver, x.laps[n - 1]]).filter(([, t]) => t != null).sort((a, b) => a[1] - b[1]);
    groups.push({ x: X(n), marks: [{ x: X(n), y: Y(v), color: col(first ? 0 : 1) }], html:
      `<div class="h">Lap ${n} · ${esc(sel.driver)}</div>` + hrow("Predicted lap time", `<b>${lapTime(v)}</b>`, tyreCol(comp)) +
      hrow("Tyre", `${tyreName(comp)}, ${age} laps old`) + hrow("Fastest predicted", `${esc(field[0][0])} ${lapTime(field[0][1])}`) +
      hrow("Slowest predicted", `${esc(field.at(-1)[0])} ${lapTime(field.at(-1)[1])}`) });
  }
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${fs}px" role="img" aria-label="Predicted lap times by lap for ${esc(sel.driver)} and the other drivers">
    ${grid}${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}<text x="${(L + W - R) / 2}" y="${H}" text-anchor="middle">Lap</text>
    ${others}${stop}${line}</svg>
    ${lgGroup("Predicted", [lgLine(tyreCol(d.plan[0]), "", `${esc(sel.driver)} on ${tyreName(d.plan[0])}`, 2.6), lgLine(tyreCol(d.plan[1]), "", `${esc(sel.driver)} on ${tyreName(d.plan[1])}`, 2.6), lgLine("#5b6275", "", "Other drivers", 1.4)])}
    <div class="lg"><span>Move over the chart to see the values. The line breaks at the stop: the in-lap and out-lap are not predicted. There are no actual lap times yet: the race has not been run.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B } };
}

// =====================================================================================================
// RACE REVIEW
// =====================================================================================================
const R_ = { races: null, key: null, driver: null, cache: {}, show: { pre: true, static: false } };

TAB_HOOKS.review = async function () {
  if (R_.races) return;
  $("review").innerHTML = loading("Loading the accuracy log…");
  try { A.data = A.data || await getJSON("/api/review/accuracy"); }
  catch (e) { $("review").innerHTML = `<div class="card empty"><b>Could not load</b>${esc(e.message)}</div>`; return; }
  R_.races = A.data.races.slice().reverse();                      // newest first
  if (!R_.races.length) {
    $("review").innerHTML = `<div class="card empty"><b>No races in the accuracy log yet</b>Open the <b>Accuracy</b> tab and press “Check for new races now”, or run <code>python -m tracker analysis-ingest</code>.</div>`;
    R_.races = null; return;
  }
  R_.key = R_.races[0].session_key;
  $("review").innerHTML = `
    <div class="controls">
      <label class="f">Race<select id="rv-race">${R_.races.map((r) => `<option value="${r.session_key}">${r.year} ${esc(r.name)}</option>`).join("")}</select></label>
      <label class="f">Driver<select id="rv-driver"></select></label>
    </div>
    <div class="kpis" id="rv-kpis"></div>
    <div class="card"><div class="cardtitle"><b id="rv-title">Predicted vs actual</b><span id="rv-sub"></span></div>
      <div class="toggles"><label><input type="checkbox" id="rv-pre" checked> Before-race forecast${tipIcon("model_pre")}</label>
        <label><input type="checkbox" id="rv-static"> Model without learning${tipIcon("model_only")}</label></div>
      <div id="rv-chart"></div><div class="note" id="rv-driverline"></div></div>
    <div class="card xscroll" style="margin-top:12px" id="rv-table"></div>`;
  $("rv-race").addEventListener("change", () => { R_.key = Number($("rv-race").value); R_.driver = null; loadReviewRace(); });
  $("rv-driver").addEventListener("change", () => { R_.driver = $("rv-driver").value; drawReview(); });
  $("rv-pre").addEventListener("change", () => { R_.show.pre = $("rv-pre").checked; drawReview(); });
  $("rv-static").addEventListener("change", () => { R_.show.static = $("rv-static").checked; drawReview(); });
  loadReviewRace();
};

async function loadReviewRace() {
  $("rv-chart").innerHTML = loading("Loading…");
  if (!R_.cache[R_.key]) {
    try { R_.cache[R_.key] = await getJSON(`/api/review/race?session_key=${R_.key}`); }
    catch (e) { $("rv-chart").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  }
  const d = R_.cache[R_.key];
  const ds = d.drivers.filter((x) => x.n >= 5);
  if (!R_.driver || !ds.some((x) => x.driver === R_.driver)) R_.driver = (ds.slice().sort((a, b) => b.n - a.n)[0] || d.drivers[0]).driver;
  $("rv-driver").innerHTML = ds.map((x) => `<option value="${esc(x.driver)}">${esc(x.driver)}${x.name ? " · " + esc(x.name) : ""}</option>`).join("");
  $("rv-driver").value = R_.driver;
  drawReview();
}

function drawReview() {
  const d = R_.cache[R_.key], r = d.race;
  const gain = r.static && r.adaptive ? Math.round((1 - r.adaptive / r.static) * 100) : null;
  $("rv-kpis").innerHTML = [
    [err2(r.pre), "Before the race", "history only", "model_pre", false],
    [err2(r.static), "Model without learning", "race level calibrated, nothing learned about drivers", "model_only", false],
    [err2(r.adaptive), "One lap ahead, with learning", gain != null ? `${gain}% smaller than without learning` : "", "one_ahead", true],
  ].map(([v, t, s, k, hot]) => `<div class="kpi ${hot ? "hot" : ""}"><b>${v}</b><span>${t}${tipIcon(k)}</span><small>${s}</small></div>`).join("");
  const me = d.drivers.find((x) => x.driver === R_.driver);
  $("rv-title").textContent = `${r.name} ${r.year}: ${R_.driver}`;
  $("rv-sub").textContent = me ? `average error ${err2(me.adaptive)} over ${me.n} representative laps` : "";
  const rc = reviewChart(d);
  $("rv-chart").innerHTML = rc.html;
  chartHover($("rv-chart").querySelector("svg"), rc.hover);
  const tyre = me ? Object.entries(me.tyres).map(([c, v]) => `${tyreName(c)} ${err2(v.adaptive)} (${v.n} laps)`).join(" · ") : "";
  $("rv-driverline").innerHTML = me ? `${esc(R_.driver)}: ${err2(me.adaptive)} with learning, ${err2(me.static)} without, ${err2(me.pre)} before the race. By tyre: ${tyre || "–"}. Bias${tipIcon("bias")} ${sgn(me.bias)}.` : "";
  $("rv-table").innerHTML = `<table><thead><tr><th>Driver</th><th class="sm-hide">Team</th><th class="n">Laps</th><th class="n">Before race${tipIcon("model_pre")}</th>
    <th class="n sm-hide">Without learning${tipIcon("model_only")}</th><th class="n">With learning${tipIcon("one_ahead")}</th><th class="n sm-hide">Bias${tipIcon("bias")}</th></tr></thead><tbody>` +
    d.drivers.filter((x) => x.n >= 5).map((x) => `<tr class="pickd ${x.driver === R_.driver ? "seld" : ""}" data-d="${esc(x.driver)}"><td><i class="tdot" style="background:${teamColour(x.colour)}"></i><b>${esc(x.driver)}</b></td>
      <td class="muted sm-hide">${esc(x.team || "")}</td><td class="n muted">${x.n}</td><td class="n muted">${err2(x.pre)}</td><td class="n muted sm-hide">${err2(x.static)}</td>
      <td class="n"><b>${err2(x.adaptive)}</b></td><td class="n muted sm-hide">${sgn(x.bias)}</td></tr>`).join("") + `</tbody></table>`;
  $("rv-table").querySelectorAll("tr.pickd").forEach((tr) => tr.addEventListener("click", () => { R_.driver = tr.dataset.d; $("rv-driver").value = R_.driver; drawReview(); }));
}

const WHY = { lap1: "first lap", pit: "pit stop", neutralised: "safety car or flag", traffic: "in traffic", slow: "slow lap", wet: "wet", tyre: "tyre unknown", laps: "race length unknown" };

function reviewChart(d) {
  const mine = d.laps.filter((l) => l[0] === R_.driver);        // [driver, lap, comp, age, clean, reason, actual, pre, static, adaptive]
  if (mine.length < 5) return { html: `<div class="empty">Too few laps for this driver.</div>`, hover: null };
  const { W, H, L, fs } = dims(960, small() ? 340 : 360), R = 14, T = 12, B = 34;
  const isPit = (l) => l[5] === "pit";
  const ok = mine.filter((l) => !isPit(l));
  const vals = ok.flatMap((l) => [l[4] ? l[6] : null, l[9], R_.show.pre ? l[7] : null, R_.show.static ? l[8] : null]);
  const [lo, hi] = domain(vals, 0.4);
  const maxLap = Math.max(...mine.map((l) => l[1])), minLap = Math.min(...mine.map((l) => l[1]));
  const { X, Y, grid } = scales(W, H, L, R, T, B, minLap, maxLap, lo, hi);
  const series = (i) => mine.map((l) => (isPit(l) ? null : { lap: l[1], v: l[i] }));
  const lines = (R_.show.pre ? runsOf(series(7)).map((r) => poly(r, X, Y, "#8b8f98", 1.4, "5 4")).join("") : "") +
    (R_.show.static ? runsOf(series(8)).map((r) => poly(r, X, Y, "#9a7fd0", 1.4, "2 3")).join("") : "") +
    runsOf(series(9)).map((r) => poly(r, X, Y, "#7fb4ff", 2.2, "")).join("");
  let off = 0;
  const dots = ok.map((l) => {
    const c = tyreCol(l[2] || ""), x = X(l[1]).toFixed(1);
    if (l[6] > hi || l[6] < lo) {                                  // off the scale: a triangle on the edge instead of a dot that looks like data
      off++;
      return l[6] > hi ? `<path d="M${x} ${T + 1}l5 8.5h-10z" fill="${c}" fill-opacity=".8"/>` : `<path d="M${x} ${H - B - 1}l5 -8.5h-10z" fill="${c}" fill-opacity=".8"/>`;
    }
    return l[4] ? `<circle cx="${x}" cy="${Y(l[6]).toFixed(1)}" r="3.6" fill="${c}"/>`
      : `<circle cx="${x}" cy="${Y(l[6]).toFixed(1)}" r="3" fill="none" stroke="${c}" stroke-opacity=".85" stroke-width="1.5"/>`;
  }).join("");
  const xt = []; for (let n = Math.ceil(minLap / 10) * 10; n <= maxLap; n += 10) xt.push(n);
  const pits = mine.filter(isPit).map((l) => `<line x1="${X(l[1]).toFixed(1)}" x2="${X(l[1]).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="#2f3442" stroke-dasharray="2 4"/>`).join("");
  const tyres = [...new Set(ok.map((l) => l[2]).filter(Boolean))];
  const groups = mine.map((l) => {                                // hover: one card per lap
    const c = tyreCol(l[2] || ""), pit = isPit(l), pred = pit ? null : l[9];
    const marks = [];
    if (!pit) marks.push({ x: X(l[1]), y: Y(l[6]), color: c });
    if (pred != null) marks.push({ x: X(l[1]), y: Y(pred), color: "#7fb4ff" });
    const status = pit ? "Pit lap: it includes the stop, so it is not predicted" : l[4] ? "Representative lap" : `Not representative: ${WHY[l[5]] || l[5] || "excluded"}`;
    return { x: X(l[1]), marks, html: `<div class="h">Lap ${l[1]} · ${esc(R_.driver)}</div>` +
      hrow("Actual lap time", `<b>${lapTime(l[6])}</b>`, c) +
      (pred != null ? hrow("Predicted (with learning)", `<b>${lapTime(pred)}</b>`, "#7fb4ff") + hrow("Actual − predicted", `<b>${sgn(l[6] - pred)}</b>`) : "") +
      (!pit && R_.show.pre && l[7] != null ? hrow("Before the race", lapTime(l[7]), "#8b8f98") : "") +
      (!pit && R_.show.static && l[8] != null ? hrow("Without learning", lapTime(l[8]), "#9a7fd0") : "") +
      `<div class="m">${l[2] ? tyreName(l[2]) + ", " + l[3] + " laps old" : "tyre unknown"} · ${status}</div>` };
  });
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${fs}px" role="img" aria-label="Actual and predicted lap times of ${esc(R_.driver)}">
    ${grid}${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}<text x="${(L + W - R) / 2}" y="${H}" text-anchor="middle">Lap</text>
    ${pits}${lines}${dots}</svg>
    ${lgGroup("Actual lap time", [lgDot("#c3c7d0", false, "Representative lap"), lgDot("#c3c7d0", true, "Not representative: traffic, safety car, slow lap" + tipIcon("representative")),
      ...(off ? [lgTri("#c3c7d0", `Off the scale (${off}): hover for the time`)] : [])])}
    ${lgGroup("Tyre", tyres.map((c) => lgDot(tyreCol(c), false, tyreName(c))))}
    ${lgGroup("Predicted", [lgLine("#7fb4ff", "", "One lap ahead, with learning" + tipIcon("one_ahead"), 2.4), ...(R_.show.pre ? [lgLine("#8b8f98", "5 4", "Before the race", 1.6)] : []),
      ...(R_.show.static ? [lgLine("#9a7fd0", "2 3", "Without learning", 1.6)] : [])])}
    <div class="lg"><span>Move over the chart to see the values. Dotted vertical lines are pit stops.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B } };
}

// =====================================================================================================
// ACCURACY
// =====================================================================================================
const A = { data: null, auto: null, polling: false };

TAB_HOOKS.acc = async function () {
  $("acc").innerHTML = loading("Loading…");
  try { A.data = await getJSON("/api/review/accuracy"); A.auto = await getJSON("/api/analysis/auto"); }
  catch (e) { $("acc").innerHTML = `<div class="card empty"><b>Could not load</b>${esc(e.message)}</div>`; return; }
  drawAcc();
};

function drawAcc() {
  const a = A.data, s = a.seasons.filter((x) => x.pre != null).at(-1) || a.seasons.at(-1);
  if (!a.races.length) {
    $("acc").innerHTML = `<div class="card empty"><b>No accuracy history yet</b>It is built from the downloaded races. Use “Check for new races now” below.</div><div id="acc-update"></div>`;
    drawUpdateCard(); return;
  }
  const gain = s && s.static ? Math.round((1 - s.adaptive / s.static) * 100) : null;
  $("acc").innerHTML = `
    <div class="kpis">${[[err2(s.pre), "Before the race", "history only", "model_pre", false], [err2(s.static), "Model without learning", "", "model_only", false],
      [err2(s.adaptive), "One lap ahead, with learning", gain != null ? `${gain}% smaller than without` : "", "one_ahead", true]].map(([v, t, sub, k, hot]) =>
      `<div class="kpi ${hot ? "hot" : ""}"><b>${v}</b><span>${t}${tipIcon(k)}</span><small>${sub}</small></div>`).join("")}</div>
    <p class="note" style="margin-top:-4px">Average error per lap in ${s.year} over ${s.races} races (${s.year >= a.holdout_from ? "never used to choose the settings" : "used to choose the settings"}). Lower is better.</p>
    <div class="card" style="margin-top:12px"><div class="cardtitle"><b>Are we getting better?</b><span>one-lap-ahead error of every race, in order</span></div><div id="acc-trend"></div></div>
    <div class="two" style="margin-top:12px">
      <div class="card xscroll"><div class="cardtitle"><b>Error by tyre${tipIcon("tyre_error")}</b></div><div id="acc-tyres"></div></div>
      <div class="card"><div class="cardtitle"><b>Learning settings${tipIcon("retune")}</b></div><div id="acc-tune"></div></div>
    </div>
    <div id="acc-update" style="margin-top:12px"></div>`;
  const tc = trendChart(a);
  $("acc-trend").innerHTML = tc.html;
  chartHover($("acc-trend").querySelector("svg"), tc.hover);
  $("acc-tyres").innerHTML = `<table><thead><tr><th>Tyre</th><th class="n sm-hide">Laps</th><th class="n sm-hide">Before race</th><th class="n">With learning</th><th class="n">Bias${tipIcon("bias")}</th></tr></thead><tbody>` +
    a.tyres.map((t) => `<tr><td><i class="dot" style="background:${tyreCol(t.comp)}"></i>${tyreName(t.comp)}</td><td class="n muted sm-hide">${num(t.n)}</td><td class="n muted sm-hide">${err2(t.pre)}</td>
      <td class="n"><b>${err2(t.adaptive)}</b></td><td class="n muted">${sgn(t.bias)}</td></tr>`).join("") + `</tbody></table>
    <p class="note">The tyre with the biggest error is where the model understands least, and where tuning effort should go.</p>`;
  drawTune(); drawUpdateCard();
}

function trendChart(a) {
  const rs = a.races;
  const { W, H, L, fs } = dims(960, 300), R = 14, T = 12, B = 38;
  const vals = rs.flatMap((r) => [r.adaptive, r.static, r.pre]).filter((v) => v != null);
  const hi = Math.ceil(Math.min(Math.max(...vals), 3) * 2) / 2;
  const X = (i) => L + (i / Math.max(1, rs.length - 1)) * (W - L - R), Y = (v) => T + (1 - Math.min(hi, v) / hi) * (H - T - B);
  const grid = Array.from({ length: Math.round(hi / 0.5) + 1 }, (_, i) => i * 0.5).map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}" stroke="#2a2e38"/><text x="${L - 6}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${t.toFixed(1)} s</text>`).join("");
  const series = (k, col, w, dash, r) => {
    const pts = rs.map((x, i) => [i, x[k]]).filter(([, v]) => v != null);
    return `<polyline fill="none" stroke="${col}" stroke-width="${w}" ${dash ? `stroke-dasharray="${dash}"` : ""} stroke-linejoin="round" points="${pts.map(([i, v]) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(" ")}"/>` +
      pts.map(([i, v]) => `<circle cx="${X(i).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="${r}" fill="${col}"/>`).join("");
  };
  const seps = []; rs.forEach((r, i) => { if (i && r.year !== rs[i - 1].year) seps.push(i); });
  const years = [...new Set(rs.map((r) => r.year))].map((y) => { const idx = rs.map((r, i) => (r.year === y ? i : -1)).filter((i) => i >= 0); return `<text x="${((X(idx[0]) + X(idx.at(-1))) / 2).toFixed(1)}" y="${H - 14}" text-anchor="middle">${y}</text>`; }).join("");
  const groups = rs.map((r, i) => ({ x: X(i), marks: ["adaptive", "static", "pre"].filter((k) => r[k] != null).map((k) => ({ x: X(i), y: Y(r[k]), color: { adaptive: "#7fb4ff", static: "#9a7fd0", pre: "#8b8f98" }[k] })),
    html: `<div class="h">${r.year} ${esc(r.name)}</div>` + hrow("With learning", `<b>${err2(r.adaptive)}</b>`, "#7fb4ff") + hrow("Without learning", err2(r.static), "#9a7fd0") +
      (r.pre != null ? hrow("Before the race", err2(r.pre), "#8b8f98") : `<div class="m">No before-race forecast: no earlier race at this circuit</div>`) + `<div class="m">${r.n} representative laps</div>` }));
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${fs}px" role="img" aria-label="One-lap-ahead error of every race">
    ${grid}${seps.map((i) => `<line x1="${((X(i) + X(i - 1)) / 2).toFixed(1)}" x2="${((X(i) + X(i - 1)) / 2).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="#343947" stroke-dasharray="3 4"/>`).join("")}${years}
    ${series("pre", "#8b8f98", 1.4, "5 4", 2.2)}${series("static", "#9a7fd0", 1.4, "2 3", 2.2)}${series("adaptive", "#7fb4ff", 2.4, "", 3)}</svg>
    ${lgGroup("Average error of each race", [lgLine("#7fb4ff", "", "With learning, one lap ahead" + tipIcon("one_ahead"), 2.4), lgLine("#9a7fd0", "2 3", "Without learning" + tipIcon("model_only"), 1.6), lgLine("#8b8f98", "5 4", "Before the race" + tipIcon("model_pre"), 1.6)])}
    <div class="lg"><span>Move over the chart to see each race. Every point is the average of that race's representative laps.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B, maxDist: 30 } };
}

function drawTune() {
  const a = A.data, s = a.adapt, i = a.adapt_info || {};
  const start = Math.sqrt(s.sd_delta ** 2 + s.q_delta) * 90;               // doubt about a driver before the first lap is learned from
  const li = (k, v, d) => `<li><b>${k}: ${v}</b><span class="muted"> ${d}</span></li>`;
  $("acc-tune").innerHTML = `<p class="note" style="margin-top:0">${i.races ? `Chosen on ${i.races} races before ${a.holdout_from}: ${i.error_before.toFixed(2)} s error without learning, ${i.error_tuned.toFixed(2)} s with.` : "Default settings: not tuned yet."}</p>
    <ul class="notes" style="margin:0">
      ${li("Driver pace", "±" + start.toFixed(2) + " s", "how far a driver may be from the model before their laps say otherwise")}
      ${li("Tyre wear", "±" + ((s.sd_gamma * 90) / 10).toFixed(3) + " s per lap", "how far a tyre's wear may be from the model")}
      ${li("Lap noise", (s.sd_noise * 90).toFixed(2) + " s", "treated as chance, not as something to learn from")}
    </ul>
    <div style="margin-top:10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap"><button class="ghost" id="tune-btn">Re-tune on past races</button><span class="note" id="tune-note" style="margin:0"></span></div>`;
  $("tune-btn").addEventListener("click", async () => {
    try { await fetch("/api/review/tune", { method: "POST" }); } catch (e) { /* shown below */ }
    pollTune();
  });
  pollTune(true);
}

async function pollTune(once) {
  const note = $("tune-note"), btn = $("tune-btn");
  for (;;) {
    let t; try { t = await getJSON("/api/review/tune"); } catch (e) { return; }
    if (!note) return;
    if (t.state === "running") { btn.disabled = true; note.textContent = t.message; if (once) once = false; await new Promise((r) => setTimeout(r, 2000)); continue; }
    btn.disabled = false;
    if (t.state === "done" && !once) { note.textContent = "Done. Reloading…"; A.data = await getJSON("/api/review/accuracy"); R_.races = null; R_.cache = {}; drawAcc(); }
    else if (t.state === "error") note.textContent = `Failed: ${t.message}`;
    return;
  }
}

function ago(sec) {
  if (sec == null) return "not yet since the server started";
  const s = Math.max(0, Date.now() / 1000 - sec);
  return s < 90 ? "just now" : s < 5400 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`;
}

function drawUpdateCard() {
  const au = A.auto;
  $("acc-update").innerHTML = `<div class="card"><div class="cardtitle"><b>Keeping it up to date${tipIcon("auto_update")}</b></div>
    <label class="check"><input type="checkbox" id="auto-on" ${au.enabled ? "checked" : ""}> Check for new races automatically, every ${au.interval_h} hours</label>
    <div class="note">${au.enabled ? `Last check: ${ago(au.last_run)}.` : "Automatic checks are off."} New races are downloaded and added to the accuracy log, so this page keeps learning from every race.</div>
    <div style="margin-top:8px;display:flex;gap:10px;align-items:center;flex-wrap:wrap"><button class="primary" id="upd-btn">Check for new races now</button><span class="note" id="upd-note" style="margin:0"></span></div></div>`;
  $("auto-on").addEventListener("change", async () => {
    A.auto = await (await fetch("/api/analysis/auto", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: $("auto-on").checked }) })).json();
    drawUpdateCard();
  });
  $("upd-btn").addEventListener("click", async () => {
    const r = await fetch("/api/analysis/ingest", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ years: Array.from({ length: new Date().getFullYear() - 2022 }, (_, i) => 2023 + i) }) });
    if (!r.ok && r.status !== 409) { $("upd-note").textContent = (await r.json()).error || "Could not start."; return; }
    pollUpdate();
  });
  pollUpdate(true);
}

async function pollUpdate(once) {
  if (A.polling) return;
  A.polling = true;
  try {
    for (;;) {
      const j = await getJSON("/api/analysis/status"), note = $("upd-note"), btn = $("upd-btn");
      if (!note) break;
      if (j.state === "running") { btn.disabled = true; note.textContent = j.total ? `Downloading ${j.done + 1} of ${j.total}: ${j.current}` : (j.current || "Working…"); once = false; await new Promise((r) => setTimeout(r, 1500)); continue; }
      btn.disabled = false;
      if (!once) {
        note.textContent = j.state === "locked" ? "OpenF1 is closed during a live session. It will be tried again later." : j.state === "error" ? `Failed: ${j.message}` : `Up to date. ${j.ok} new, ${j.skipped} already stored. ${j.message || ""}`;
        if (j.state === "done" && j.ok) { A.data = await getJSON("/api/review/accuracy"); R_.races = null; R_.cache = {}; N.meta = null; drawAcc(); }
      }
      break;
    }
  } finally { A.polling = false; }
}

// open on the tab named in the address (#review, #acc, ...), else the forecast
showTab(location.hash.replace("#", "") || "next");
