"use strict";
// Driver duel: the gap between two drivers, predicted against actual (past race) or predicted (next race).
// Gap on a lap = time of B minus time of A: positive means A was quicker. Uses helpers from analysis.js / forecast.js / tips.js.

const DA = "#ff9a62", DB = "#5fd6c8";                      // fixed duel colours: teammates share a team colour, so team colours cannot tell them apart
const D = { mode: "past", ready: false, a: null, b: null, key: null, circuit: null, first: "MEDIUM", second: "HARD", pit: null,
  races: [], roster: [], data: null, token: 0, rel: null, timer: null };
const gapSign = (v) => (v == null ? "–" : `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)} s`);
const pc = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const dname = (k) => (D.data ? D.data[k].driver : k);
const gapName = (v) => `${esc(dname(v >= 0 ? "a" : "b"))} +${Math.abs(v).toFixed(2)} s`;      // who is quicker, and by how much
const gapWho = (v) => `${esc(dname(v >= 0 ? "a" : "b"))} ${Math.abs(v).toFixed(2)} s quicker`;

TAB_HOOKS.duel = async function () {
  if (D.ready) return;
  $("duel").innerHTML = loading("Loading…");
  try {
    A.data = A.data || await getJSON("/api/review/accuracy");
    N.meta = N.meta || await getJSON("/api/forecast/next");
    D.rel = await getJSON("/api/duel/reliability");
  } catch (e) { $("duel").innerHTML = `<div class="card empty"><b>Could not load</b>${esc(e.message)}</div>`; return; }
  D.races = A.data.races.slice().reverse();
  if (!D.races.length) { $("duel").innerHTML = `<div class="card empty"><b>No races in the accuracy log yet</b>Open the <b>Accuracy</b> tab and check for new races.</div>`; return; }
  D.key = D.races[0].session_key;
  const up = N.meta.upcoming, cs = N.meta.circuits;
  D.circuit = up && cs.some((c) => c.circuit_key === up.circuit_key) ? up.circuit_key : (cs[0] || {}).circuit_key;
  D.ready = true;
  duelShell();
  await loadRoster();
};

function duelShell() {
  $("duel").innerHTML = `
    <div class="card" style="margin-bottom:12px">Watching a race live? Open the <a href="/" style="color:#7fb4ff">live tracker</a> and press <b>⚔ Duel</b>: it follows two cars
      lap by lap, with both marked on the map${tipIcon("duel_live")}.</div>
    <div class="controls">
      <div class="seg" role="group" aria-label="Which race"><button id="dl-past" aria-pressed="true">Past race</button><button id="dl-next" aria-pressed="false">Next race</button></div>
      <label class="f">Race<select id="dl-race"></select></label>
      <span id="dl-plan" hidden style="display:none;gap:12px;align-items:flex-end;flex-wrap:wrap">
        <label class="f">First tyre<select id="dl-first"><option>SOFT</option><option selected>MEDIUM</option><option>HARD</option></select></label>
        <label class="f">Second tyre<select id="dl-second"><option>SOFT</option><option>MEDIUM</option><option selected>HARD</option></select></label>
        <label class="f">Stop on lap${tipIcon("plan")}<input type="number" id="dl-pit" min="4" step="1"></label></span>
      <label class="f">Driver A<select id="dl-a"></select></label>
      <button class="swap" id="dl-swap" title="Swap A and B">⇄</button>
      <label class="f">Driver B<select id="dl-b"></select></label>
    </div>
    <div class="chips" id="dl-chips"></div>
    <div id="dl-verdict"></div>
    <div class="stack" style="margin-top:12px">
      <div class="card"><div class="cardtitle"><b id="dl-t1"></b><span id="dl-s1"></span></div><div id="dl-c1"></div></div>
      <div class="card"><div class="cardtitle"><b id="dl-t2"></b><span id="dl-s2"></span></div><div id="dl-c2"></div></div>
    </div>`;
  const setMode = (m) => {
    D.mode = m;
    $("dl-past").setAttribute("aria-pressed", String(m === "past")); $("dl-next").setAttribute("aria-pressed", String(m === "next"));
    $("dl-plan").style.display = m === "next" ? "flex" : "none";
    fillRaces(); loadRoster();
  };
  $("dl-past").addEventListener("click", () => setMode("past"));
  $("dl-next").addEventListener("click", () => setMode("next"));
  $("dl-race").addEventListener("change", () => { if (D.mode === "past") D.key = Number($("dl-race").value); else { D.circuit = Number($("dl-race").value); D.pit = null; } loadRoster(); });
  for (const id of ["first", "second"]) $("dl-" + id).addEventListener("change", () => { D[id] = $("dl-" + id).value; loadDuel(); });
  $("dl-pit").addEventListener("input", () => { clearTimeout(D.timer); D.timer = setTimeout(() => { D.pit = Number($("dl-pit").value) || null; loadDuel(); }, 450); });
  $("dl-a").addEventListener("change", () => { D.a = $("dl-a").value; loadDuel(); });
  $("dl-b").addEventListener("change", () => { D.b = $("dl-b").value; loadDuel(); });
  $("dl-swap").addEventListener("click", () => { [D.a, D.b] = [D.b, D.a]; $("dl-a").value = D.a; $("dl-b").value = D.b; loadDuel(); });
  fillRaces();
}

function fillRaces() {
  const sel = $("dl-race");
  if (D.mode === "past") {
    sel.innerHTML = D.races.map((r) => `<option value="${r.session_key}">${r.year} ${esc(r.name)}</option>`).join(""); sel.value = D.key;
  } else {
    const up = N.meta.upcoming;
    sel.innerHTML = N.meta.circuits.map((c) => `<option value="${c.circuit_key}">${esc(c.meeting)}${up && up.circuit_key === c.circuit_key ? " (next)" : ""}</option>`).join(""); sel.value = D.circuit;
  }
}

async function loadRoster() {
  $("dl-verdict").innerHTML = loading("Loading drivers…");
  let roster = [];
  try {
    if (D.mode === "past") {
      R_.cache[D.key] = R_.cache[D.key] || await getJSON(`/api/review/race?session_key=${D.key}`);
      roster = R_.cache[D.key].drivers.filter((x) => x.n >= 3).sort((p, q) => q.n - p.n).map((x) => ({ driver: x.driver, name: x.name, team: x.team, colour: x.colour, n: x.n }));
      D.pairs = await getJSON(`/api/duel/pairs?session_key=${D.key}`);
    } else {
      const f = await getJSON(`/api/forecast?circuit_key=${D.circuit}&first=${D.first}&second=${D.second}` + (D.pit ? `&pit=${D.pit}` : ""));
      if (!f.available) { $("dl-verdict").innerHTML = `<div class="card empty"><b>No forecast</b>${esc(f.reason)}</div>`; return; }
      roster = f.drivers.map((x) => ({ driver: x.driver, name: x.name, team: x.team, colour: x.colour }));
      D.pit = f.pit; $("dl-pit").value = f.pit; $("dl-pit").max = f.laps - 4;
    }
  } catch (e) { $("dl-verdict").innerHTML = `<div class="card empty"><b>Could not load</b>${esc(e.message)}</div>`; return; }
  D.roster = roster;
  const have = (c) => roster.some((x) => x.driver === c);
  if (!have(D.a) || !have(D.b) || D.a === D.b) {                    // default to the two teammates of the first team that has two
    const teams = {}; for (const x of roster) (teams[x.team] = teams[x.team] || []).push(x);
    // past race: the teammates who shared the most clear-air laps (that is what a duel is scored on); next race: the first team
    if (D.mode === "past" && D.pairs && D.pairs.length) {
      const best = D.pairs.find((p) => p.teammates && p.n >= 10) || D.pairs[0];
      [D.a, D.b] = [best.a, best.b];
    } else {
      const pair = Object.values(teams).filter((t) => t.length >= 2)[0] || roster.slice(0, 2);
      [D.a, D.b] = [pair[0].driver, pair[1].driver];
    }
  }
  const opts = roster.map((x) => `<option value="${esc(x.driver)}">${esc(x.driver)}${x.name ? " · " + esc(x.name) : ""}</option>`).join("");
  $("dl-a").innerHTML = opts; $("dl-b").innerHTML = opts; $("dl-a").value = D.a; $("dl-b").value = D.b;
  const teams = {}; for (const x of roster) (teams[x.team] = teams[x.team] || []).push(x);
  const chip = (a, b, colour, note, title) => `<button data-a="${esc(a)}" data-b="${esc(b)}" title="${esc(title)}"><i class="tdot" style="background:${teamColour(colour)}"></i>${esc(a)} vs ${esc(b)}${note ? ` <span class="muted">${note}</span>` : ""}</button>`;
  if (D.mode === "past" && D.pairs) {
    const mates = D.pairs.filter((p) => p.teammates), others = D.pairs.filter((p) => !p.teammates).slice(0, 4);
    $("dl-chips").innerHTML = `<span>Teammates:</span>` + mates.map((p) => chip(p.a, p.b, p.colour, `${p.n} laps`, `${p.team}: ${p.n} laps where both were in clear air`)).join("") +
      (others.length ? `<span style="margin-left:8px">Most laps together:</span>` + others.map((p) => chip(p.a, p.b, p.colour, `${p.n} laps`, `${p.n} laps where both were in clear air`)).join("") : "");
  } else {
    $("dl-chips").innerHTML = `<span>Teammate duels:</span>` + Object.entries(teams).filter(([, t]) => t.length >= 2).map(([team, t]) => chip(t[0].driver, t[1].driver, t[0].colour, "", team)).join("");
  }
  $("dl-chips").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => { D.a = b.dataset.a; D.b = b.dataset.b; $("dl-a").value = D.a; $("dl-b").value = D.b; loadDuel(); }));
  loadDuel();
}

async function loadDuel() {
  const token = ++D.token;
  if (D.a === D.b) { $("dl-verdict").innerHTML = `<div class="card empty"><b>Pick two different drivers</b></div>`; return; }
  $("dl-verdict").innerHTML = loading("Comparing…");
  let d;
  try {
    d = D.mode === "past" ? await getJSON(`/api/duel/past?session_key=${D.key}&a=${encodeURIComponent(D.a)}&b=${encodeURIComponent(D.b)}`)
      : await getJSON(`/api/duel/next?circuit_key=${D.circuit}&a=${encodeURIComponent(D.a)}&b=${encodeURIComponent(D.b)}&first=${D.first}&second=${D.second}` + (D.pit ? `&pit=${D.pit}` : ""));
  } catch (e) { if (token === D.token) $("dl-verdict").innerHTML = `<div class="card empty"><b>Could not compare</b>${esc(e.message)}</div>`; return; }
  if (token !== D.token) return;
  D.data = d;
  document.querySelectorAll("#dl-chips button").forEach((b) => b.classList.toggle("on", b.dataset.a === D.a && b.dataset.b === D.b));
  D.mode === "past" ? drawPastDuel(d) : drawNextDuel(d);
}

const kpiHtml = (items) => `<div class="kpis">${items.map(([v, t, s, k, hot]) => `<div class="kpi ${hot ? "hot" : ""}"><b>${v}</b><span>${t}${k ? tipIcon(k) : ""}</span><small>${s || ""}</small></div>`).join("")}</div>`;

// ---------------------------------------------------------------------------------------------------
function drawPastDuel(d) {
  const s = d.summary, A_ = d.a.driver, B_ = d.b.driver;
  $("dl-t1").innerHTML = `Gap between ${esc(A_)} and ${esc(B_)}${tipIcon("duel_gap")}`;
  $("dl-s1").textContent = `${d.race.year} ${d.race.name}`;
  $("dl-t2").textContent = "Both drivers' lap times"; $("dl-s2").textContent = "actual and predicted";
  if (!s.enough) {
    $("dl-verdict").innerHTML = `<div class="card empty"><b>Not enough clear-air laps to compare</b>${esc(A_)} and ${esc(B_)} were hardly ever both free of traffic on the same lap in this race
      (${s.n} usable laps, at least 3 are needed). Try other drivers, or another race.</div>`;
  } else {
    const q = s.quicker_actual === "a" ? A_ : B_;
    const preRight = s.pre != null && Math.sign(s.pre) === Math.sign(s.actual);
    $("dl-verdict").innerHTML = `<div class="card hero"><div class="eyebrow">The duel</div>
      <h2><span style="color:${s.quicker_actual === "a" ? DA : DB}">${esc(q)}</span> was quicker by ${Math.abs(s.actual).toFixed(2)} s per lap</h2>
      <div class="sub">over ${s.n} laps where both were in clear air · <span style="color:${DA}">● ${esc(A_)}</span> against <span style="color:${DB}">● ${esc(B_)}</span></div>
      <div class="hnote">The model, learning as the race went, expected <b>${gapWho(s.pred)}</b> <span class="chip ${s.agree ? "ok" : "bad"}">${s.agree ? "called it" : "missed"}</span>
        ${s.pre != null ? ` Before the race it expected <b>${gapWho(s.pre)}</b> <span class="chip ${preRight ? "ok" : "warn"}">${preRight ? "right" : "wrong"}</span>` : ""}</div></div>
      ${kpiHtml([[gapName(s.pred), "Predicted gap (with learning)", "quicker, per lap", "duel_gap", false], [gapName(s.actual), "Actual gap", "quicker, per lap", null, true],
        [`${s.lap_hits} of ${s.n}`, "Laps where the model picked the quicker driver", pc(s.lap_hit_rate), "duel_called", false], [err2(s.lap_error), "Typical miss of the gap on one lap", "single laps are noisy", null, false]])}`;
  }
  const c1 = gapChart(d), c2 = twoDriverChart(d);
  $("dl-c1").innerHTML = c1.html; chartHover($("dl-c1").querySelector("svg"), c1.hover);
  $("dl-c2").innerHTML = c2.html; chartHover($("dl-c2").querySelector("svg"), c2.hover);
}

function gscale(W, H, L, R, T, B, x0, x1, m) {
  const X = (n) => L + ((n - x0) / Math.max(1, x1 - x0)) * (W - L - R);
  const Y = (v) => T + (1 - (Math.min(m, Math.max(-m, v)) + m) / (2 * m)) * (H - T - B);
  const step = m > 3 ? 1 : 0.5, ticks = []; for (let t = -m; t <= m + 1e-9; t += step) ticks.push(Math.round(t * 100) / 100);
  const grid = ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}" stroke="${t === 0 ? "#8b8f98" : "#2a2e38"}" stroke-width="${t === 0 ? 1.4 : 1}"/>` +
    `<text x="${L - 6}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${t === 0 ? "0" : (t > 0 ? "+" : "−") + Math.abs(t).toFixed(1)}</text>`).join("");
  return { X, Y, grid };
}

function gapChart(d) {
  const laps = d.laps;
  if (laps.length < 5) return { html: `<div class="empty">Too few shared laps to plot.</div>`, hover: null };
  const { W, H, L, fs } = dims(960, small() ? 330 : 340), R = 14, T = 12, B = 34;
  const vals = laps.flatMap((r) => [r.clean ? r.gap : null, r.gap_pred]).filter((v) => v != null);
  const m = Math.max(1, Math.ceil(Math.max(Math.abs(q(vals, 0.03)), Math.abs(q(vals, 0.97))) * 2 + 0.4) / 2);
  const x0 = laps[0].lap, x1 = laps.at(-1).lap;
  const { X, Y, grid } = gscale(W, H, L, R, T, B, x0, x1, m);
  const A_ = d.a.driver, B_ = d.b.driver;
  const dots = laps.map((r) => {
    const x = X(r.lap).toFixed(1);
    if (Math.abs(r.gap) > m) return `<path d="M${x} ${r.gap > 0 ? T + 1 : H - B - 1}l5 ${r.gap > 0 ? 8.5 : -8.5}h-10z" fill="#c3c7d0" fill-opacity=".8"/>`;
    return r.clean ? `<circle cx="${x}" cy="${Y(r.gap).toFixed(1)}" r="3.6" fill="#e8e8ea"/>` : `<circle cx="${x}" cy="${Y(r.gap).toFixed(1)}" r="3" fill="none" stroke="#9aa0ad" stroke-width="1.4"/>`;
  }).join("");
  const pred = runsOf(laps.map((r) => ({ lap: r.lap, v: r.gap_pred }))).map((r) => poly(r, X, Y, "#7fb4ff", 2.2, "")).join("");
  const pre = d.summary.pre != null ? `<line x1="${L}" x2="${W - R}" y1="${Y(d.summary.pre).toFixed(1)}" y2="${Y(d.summary.pre).toFixed(1)}" stroke="#8b8f98" stroke-width="1.5" stroke-dasharray="6 4"/>` : "";
  const why = (k) => ({ lap1: "first lap", neutralised: "safety car or flag", traffic: "in traffic", slow: "slow lap", wet: "wet", tyre: "tyre unknown" }[k] || "excluded");
  const groups = laps.map((r) => ({ x: X(r.lap), marks: [{ x: X(r.lap), y: Y(r.gap), color: "#e8e8ea" }, ...(r.gap_pred != null ? [{ x: X(r.lap), y: Y(r.gap_pred), color: "#7fb4ff" }] : [])], html:
    `<div class="h">Lap ${r.lap}</div>` + hrow(`${esc(A_)} lap time`, lapTime(r.a), DA) + hrow(`${esc(B_)} lap time`, lapTime(r.b), DB) +
    hrow("Actual gap", `<b>${gapSign(r.gap)}</b>`) + (r.gap_pred != null ? hrow("Predicted gap", `<b>${gapSign(r.gap_pred)}</b>`, "#7fb4ff") : "") +
    `<div class="m">${r.gap >= 0 ? esc(A_) : esc(B_)} quicker · ${r.clean ? "both in clear air" : [r.a_clean ? "" : `${esc(A_)}: ${why(r.a_why)}`, r.b_clean ? "" : `${esc(B_)}: ${why(r.b_why)}`].filter(Boolean).join(", ")}</div>` }));
  const xt = []; for (let n = Math.ceil(x0 / 10) * 10; n <= x1; n += 10) xt.push(n);
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${fs}px" role="img" aria-label="Gap between ${esc(A_)} and ${esc(B_)} lap by lap">
    ${grid}${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}<text x="${(L + W - R) / 2}" y="${H}" text-anchor="middle">Lap</text>
    <text x="${L + 8}" y="${T + 12}" style="fill:${DA}">↑ ${esc(A_)} quicker</text><text x="${L + 8}" y="${H - B - 6}" style="fill:${DB}">↓ ${esc(B_)} quicker</text>
    ${pre}${pred}${dots}</svg>
    ${lgGroup("Actual gap", [lgDot("#e8e8ea", false, "Both drivers in clear air"), lgDot("#9aa0ad", true, "One or both affected: traffic, pit stop, safety car…")])}
    ${lgGroup("Predicted gap", [lgLine("#7fb4ff", "", "With learning, one lap ahead" + tipIcon("one_ahead"), 2.2), ...(d.summary.pre != null ? [lgLine("#8b8f98", "6 4", "Expected before the race (average)", 1.5)] : [])])}
    <div class="lg"><span>Above the zero line ${esc(A_)} was quicker, below it ${esc(B_)}. Move over the chart to see each lap.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B } };
}

function twoDriverChart(d) {
  const sa = d.series.a, sb = d.series.b;                     // [lap, actual, pred, pre, clean, reason, comp, age]
  const { W, H, L, fs } = dims(960, small() ? 340 : 360), R = 14, T = 12, B = 34;
  const ok = (r) => r[5] !== "pit" && r[1] != null;
  const vals = [...sa, ...sb].filter(ok).flatMap((r) => [r[4] ? r[1] : null, r[2]]);
  if (vals.filter((v) => v != null).length < 8) return { html: `<div class="empty">Too few laps to plot.</div>`, hover: null };
  const [lo, hi] = domain(vals, 0.4);
  const laps = [...sa, ...sb].map((r) => r[0]), x0 = Math.min(...laps), x1 = Math.max(...laps);
  const { X, Y, grid } = scales(W, H, L, R, T, B, x0, x1, lo, hi);
  const series = (rows, col) => {
    const line = runsOf(rows.map((r) => (ok(r) ? { lap: r[0], v: r[2] } : null))).map((r) => poly(r, X, Y, col, 2, "")).join("");
    const dots = rows.filter(ok).map((r) => {
      const x = X(r[0]).toFixed(1);
      if (r[1] > hi || r[1] < lo) return `<path d="M${x} ${r[1] > hi ? T + 1 : H - B - 1}l5 ${r[1] > hi ? 8.5 : -8.5}h-10z" fill="${col}" fill-opacity=".8"/>`;
      return r[4] ? `<circle cx="${x}" cy="${Y(r[1]).toFixed(1)}" r="3.4" fill="${col}"/>` : `<circle cx="${x}" cy="${Y(r[1]).toFixed(1)}" r="2.8" fill="none" stroke="${col}" stroke-width="1.4"/>`;
    }).join("");
    return line + dots;
  };
  const byA = new Map(sa.map((r) => [r[0], r])), byB = new Map(sb.map((r) => [r[0], r]));
  const groups = [...new Set(laps)].sort((p, q2) => p - q2).map((n) => {
    const ra = byA.get(n), rb = byB.get(n), marks = [], rows = [];
    for (const [r, col, nm] of [[ra, DA, d.a.driver], [rb, DB, d.b.driver]]) {
      if (!r || r[1] == null) continue;
      if (r[5] !== "pit") marks.push({ x: X(n), y: Y(r[1]), color: col });
      rows.push(hrow(`${esc(nm)} actual`, `<b>${lapTime(r[1])}</b>`, col) + (r[2] != null && r[5] !== "pit" ? hrow(`${esc(nm)} predicted`, lapTime(r[2]), "#7fb4ff") : "") +
        `<div class="m">${esc(nm)}: ${r[6] ? tyreName(r[6]) + ", " + r[7] + " laps old · " : ""}${r[5] === "pit" ? "pit lap" : r[4] ? "representative lap" : "not representative"}</div>`);
    }
    return { x: X(n), marks, html: `<div class="h">Lap ${n}</div>${rows.join("")}` };
  });
  const xt = []; for (let n = Math.ceil(x0 / 10) * 10; n <= x1; n += 10) xt.push(n);
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${fs}px" role="img" aria-label="Lap times of ${esc(d.a.driver)} and ${esc(d.b.driver)}">
    ${grid}${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}<text x="${(L + W - R) / 2}" y="${H}" text-anchor="middle">Lap</text>
    ${series(sa, DA)}${series(sb, DB)}</svg>
    ${lgGroup("Actual lap time", [lgDot(DA, false, `${esc(d.a.driver)}: representative lap`), lgDot(DB, false, `${esc(d.b.driver)}: representative lap`), lgDot("#c3c7d0", true, "Hollow: not representative (traffic, safety car…)" + tipIcon("representative"))])}
    ${lgGroup("Predicted", [lgLine(DA, "", `${esc(d.a.driver)} one lap ahead`, 2), lgLine(DB, "", `${esc(d.b.driver)} one lap ahead`, 2)])}
    <div class="lg"><span>Move over the chart to see both drivers' times on that lap. Pit laps are not drawn.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B } };
}

// ---------------------------------------------------------------------------------------------------
function drawNextDuel(d) {
  const A_ = d.a.driver, B_ = d.b.driver;
  $("dl-t1").textContent = `Predicted lap times, ${A_} and ${B_}`; $("dl-s1").textContent = `${tyreName(d.plan[0])}, stop on lap ${d.pit}, ${tyreName(d.plan[1])}`;
  $("dl-t2").innerHTML = `Predicted gap${tipIcon("duel_gap")}`; $("dl-s2").textContent = "above zero: " + A_ + " quicker";
  if (!d.available) { $("dl-verdict").innerHTML = `<div class="card empty"><b>No forecast</b>${esc(d.reason)}</div>`; return; }
  const g = d.avg_gap, who = g >= 0 ? A_ : B_, rel = d.reliability;
  const tone = rel && rel.hit_rate >= 0.9 ? ["ok", "Confident"] : rel && rel.hit_rate >= 0.7 ? ["warn", "Likely"] : ["warn", "Too close to call"];
  const relRows = D.rel.bins.filter((b) => b.n).map((b) => {
    const cur = rel && b.lo === rel.lo;
    return `<span class="${cur ? "cur" : ""}">${b.lo.toFixed(2)}${b.hi > 50 ? "+" : "–" + b.hi.toFixed(2)} s</span><span><i class="bar2" style="width:${Math.round((b.hit_rate || 0) * 100)}%;${cur ? "background:#ff9a62" : ""}"></i></span><span class="${cur ? "cur" : ""}">${pc(b.hit_rate)} right · ${num(b.n)} pairs</span>`;
  }).join("");
  $("dl-verdict").innerHTML = `<div class="card hero"><div class="eyebrow">${esc(d.meeting)}: before the race</div>
    <h2><span style="color:${g >= 0 ? DA : DB}">${esc(who)}</span> is predicted ${Math.abs(g).toFixed(2)} s per lap quicker <span class="chip ${tone[0]}" style="vertical-align:middle">${tone[1]}</span></h2>
    <div class="sub"><span style="color:${DA}">● ${esc(A_)}</span> against <span style="color:${DB}">● ${esc(B_)}</span> over a ${d.laps}-lap race</div>
    <div class="hnote">${rel ? `In past races, when the model expected a gap this size it picked the quicker driver <b>${pc(rel.hit_rate)}</b> of the time (${num(rel.n)} driver pairs)${tipIcon("duel_reliability")}.` : ""}
      On average the expected race gap has been off by about ${d.typical_miss.toFixed(1)} s, so this is a lean, not a result. Once the race starts, the live duel takes over.</div></div>
    <div class="card" style="margin-top:12px"><div class="cardtitle"><b>How reliable is a predicted gap?${tipIcon("duel_reliability")}</b><span>${num(D.rel.pairs)} driver pairs in past races</span></div>
      <div class="rel">${relRows}</div></div>`;
  const c1 = nextCurves(d), c2 = nextGap(d);
  $("dl-c1").innerHTML = c1.html; chartHover($("dl-c1").querySelector("svg"), c1.hover);
  $("dl-c2").innerHTML = c2.html; chartHover($("dl-c2").querySelector("svg"), c2.hover);
}

function nextCurves(d) {
  const { W, H, L, fs } = dims(960, small() ? 330 : 340), R = 14, T = 12, B = 34;
  const [lo, hi] = domain([...d.a_laps, ...d.b_laps], 0.4);
  const { X, Y, grid } = scales(W, H, L, R, T, B, 2, d.laps, lo, hi);
  const pts = (arr) => arr.map((v, i) => (i === 0 ? null : { lap: i + 1, v }));
  const lines = runsOf(pts(d.a_laps)).map((r) => poly(r, X, Y, DA, 2.4, "")).join("") + runsOf(pts(d.b_laps)).map((r) => poly(r, X, Y, DB, 2.4, "")).join("");
  const stop = `<line x1="${X(d.pit).toFixed(1)}" x2="${X(d.pit).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="#7fb4ff" stroke-dasharray="3 4" stroke-opacity=".5"/><text x="${X(d.pit) + 4}" y="${T + 11}" style="fill:#7fb4ff">stop</text>`;
  const groups = [];
  for (let n = 2; n <= d.laps; n++) {
    const va = d.a_laps[n - 1], vb = d.b_laps[n - 1];
    if (va == null || vb == null) { groups.push({ x: X(n), html: `<div class="h">Lap ${n}</div><div class="m">${n === d.pit ? "In-lap" : "Out-lap"}: not predicted, it includes the stop</div>`, marks: [] }); continue; }
    groups.push({ x: X(n), marks: [{ x: X(n), y: Y(va), color: DA }, { x: X(n), y: Y(vb), color: DB }], html: `<div class="h">Lap ${n}</div>` +
      hrow(`${esc(d.a.driver)} predicted`, `<b>${lapTime(va)}</b>`, DA) + hrow(`${esc(d.b.driver)} predicted`, `<b>${lapTime(vb)}</b>`, DB) + hrow("Gap", `<b>${gapWho(vb - va)}</b>`) });
  }
  const xt = []; for (let n = 10; n <= d.laps; n += 10) xt.push(n);
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${fs}px" role="img" aria-label="Predicted lap times">${grid}
    ${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}<text x="${(L + W - R) / 2}" y="${H}" text-anchor="middle">Lap</text>${stop}${lines}</svg>
    ${lgGroup("Predicted lap time", [lgLine(DA, "", esc(d.a.driver), 2.4), lgLine(DB, "", esc(d.b.driver), 2.4)])}
    <div class="lg"><span>Move over the chart for the values. There are no actual times yet: the race has not been run.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B } };
}

function nextGap(d) {
  const { W, H, L, fs } = dims(960, small() ? 300 : 260), R = 14, T = 12, B = 34;
  const valid = d.gap.filter((v) => v != null), m = Math.max(0.5, Math.ceil(Math.max(...valid.map(Math.abs)) * 2 + 0.2) / 2);
  const { X, Y, grid } = gscale(W, H, L, R, T, B, 2, d.laps, m);
  const line = runsOf(d.gap.map((v, i) => (i === 0 ? null : { lap: i + 1, v }))).map((r) => poly(r, X, Y, "#7fb4ff", 2.4, "")).join("");
  const groups = d.gap.map((v, i) => (i === 0 || v == null ? null : { x: X(i + 1), marks: [{ x: X(i + 1), y: Y(v), color: "#7fb4ff" }],
    html: `<div class="h">Lap ${i + 1}</div>` + hrow("Predicted gap", `<b>${gapSign(v)}</b>`, "#7fb4ff") + `<div class="m">${gapWho(v)}</div>` })).filter(Boolean);
  const xt = []; for (let n = 10; n <= d.laps; n += 10) xt.push(n);
  const html = `<svg class="chart" viewBox="0 0 ${W} ${H}" style="--fs:${fs}px" role="img" aria-label="Predicted gap lap by lap">${grid}
    ${xt.map((n) => `<text x="${X(n).toFixed(1)}" y="${H - 12}" text-anchor="middle">${n}</text>`).join("")}<text x="${(L + W - R) / 2}" y="${H}" text-anchor="middle">Lap</text>
    <text x="${L + 8}" y="${T + 12}" style="fill:${DA}">↑ ${esc(d.a.driver)} quicker</text><text x="${L + 8}" y="${H - B - 6}" style="fill:${DB}">↓ ${esc(d.b.driver)} quicker</text>${line}</svg>
    ${lgGroup("Predicted gap", [lgLine("#7fb4ff", "", `Gap between ${esc(d.a.driver)} and ${esc(d.b.driver)}`, 2.4)])}
    <div class="lg"><span>The gap moves as tyres age and fuel burns off. Move over the chart for the values.</span></div>`;
  return { html, hover: { groups, mode: "x", top: T, bottom: H - B } };
}

// open on the tab named in the address (#review, #duel, #acc, ...), else the forecast. This is the last script on the page,
// so every tab has registered its loader by now.
showTab(location.hash.replace("#", "") || "next");
