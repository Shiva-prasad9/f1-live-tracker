"use strict";
// Plain-language definitions shown in a small popup from an "i" icon (hover, keyboard focus or tap).
// Used by both pages. In HTML write <i data-info="key"></i>; in JS use tipIcon("key").
// One entry per line: key: [title, text]. The text is our own HTML (never data from the server).
const TIPS = {
  representative: ["Representative lap", "A lap that shows what the car can really do, so the model can learn from it. A lap is <b>not</b> representative if it is: lap 1; an in-lap or out-lap (pit stop); under a safety car, VSC or red flag; in traffic (less than 1.5 s behind another car, where dirty air slows it); or more than 7% slower than the race median (a spin, damage). Excluded laps stay in the table with the reason."],
  races_stored: ["Races stored", "Completed races downloaded from OpenF1 onto this computer."],
  laps: ["Laps", "Every timed lap by every driver in the stored races."],
  tyre_data: ["Tyre data", "Share of laps where the tyre (soft, medium, hard…) and how many laps old it is are known from OpenF1. The model needs both."],
  weather_data: ["Weather data", "Share of laps that have a track temperature reading from the weather feed."],
  wet_races: ["Wet races", "A race counts as wet when more than 10% of its laps were driven in rain or on intermediate/wet tyres. The model learns from dry races only."],
  no_data: ["Races with no data", "OpenF1 has no lap data for these races: they were cancelled, or the data is not published yet. Pressing Update dataset tries them again."],
  to_check: ["Races to check", "Races whose data looks incomplete (for example the gaps to other cars are missing, so traffic cannot be detected) or where very few laps are representative. They are still used, but treat them with care."],
  conditions: ["Conditions", "<b>Dry</b> or <b>Wet</b> (see Wet races). <b>No data</b>: OpenF1 has no laps for this race. <b>Check</b>: the data may be incomplete, hover the chip to see why."],
  update: ["Update dataset", "Downloads race data from OpenF1 for the seasons you choose. It only fetches races that are missing (and races that finished in the last two days, which may still be filling in), so it is safe to stop and run again. A season takes a few minutes."],
  sectors: ["Sector times", "Each lap is split into three parts, S1, S2 and S3, timed in seconds."],
  tyre: ["Tyre", "S soft, M medium, H hard, I intermediate, W wet. The colours match the chart."],
  tyre_age: ["Tyre age", "Laps already done on this set of tyres before this lap. 0 means brand new."],
  gap_ahead: ["Gap ahead", "Median time gap to the car in front during the lap. Under 1.5 s counts as traffic."],
  lap_status: ["Lap status", "<b>Representative</b>, or the reason the lap is left out: Lap 1, In-lap, Out-lap, Safety car / VSC / red flag, Traffic, Slow lap, or a missing lap time or start time."],
  only_clean: ["Representative laps only", "Hides the excluded laps, leaving just the laps the model learns from."],
  chart_dots: ["Lap time chart", "Each dot is a lap and the colour is the tyre. Filled dots are representative laps, hollow dots were left out (hover a dot for the reason). Very slow laps, such as pit stops, can fall off the top of the chart."],
  gate: ["Passes the backtest", "The model must be accurate on races it has never seen: after calibration its average error is at most 1.0 s per lap and it beats “same as last year” in at least 70% of races. Measured on the 2026 races that were set aside."],
  holdout: ["Untouched test", "Races from the latest season that were set aside. The model's settings were chosen using earlier races only, so this is an honest test on new races."],
  backtest: ["Backtest", "To test the model, every race is predicted using only the races before it, then compared with what really happened."],
  err: ["Average error", "The mean gap between the actual and the predicted lap time, in seconds per lap. Lower is better."],
  baseline: ["Same as last year", "The number to beat: every lap is predicted as the median lap time of the previous race at that circuit, ignoring tyres, fuel and drivers."],
  model_pre: ["Model, before the race", "Uses history only: the circuit's pace in past races, this season's shift, plus tyre, fuel and driver effects. It can be seconds off because cars change from year to year."],
  model_cal: ["Model, after 5 laps", "The same model, but the race's overall pace level is set from the first 5 laps of the race. This is how it works live."],
  shape_only: ["Shape only", "The best case: the pace level is taken from the whole race. The error that remains is caused by tyres, fuel, drivers and lap-to-lap noise."],
  rank: ["Driver ranking", "How well the model's pre-race driver order matched the race: 1 means the same order, 0 means no relation."],
  degradation: ["Tyre degradation", "Seconds a tyre loses per lap as it ages (laps 5 to 15), at the circuit's usual track temperature. Compare circuits, not compounds: differences between compounds are not reliable."],
  against_field: ["Against field", "A driver's effect on lap time compared with the average driver, after allowing for tyres, fuel and circuit. Negative is faster. It mixes driver and car, and leans on recent races."],
  scatter: ["Predicted vs actual", "Each dot is a lap: the predicted time across, the actual time up. A dot on the diagonal was predicted perfectly; above it the car was slower than predicted. The shaded band is ±1 s. Uses the “after 5 laps” model."],
  lapline: ["Lap by lap", "Actual lap times (dots) against the model's prediction (line) for the chosen driver, or the field's median for each lap. Hollow dots are the early laps used to calibrate the model."],
  lap_pred: ["Predicted lap time", "What the model expects this car to do on its tyre, tyre age, fuel load and track temperature <b>in clear air</b>, learned from earlier races and calibrated on the first laps of this race. Dots above the dashed line were slower than that (traffic, a mistake, a pit lap), dots below it faster. Pit laps have no prediction, and neither do wet races."],
  lap_delta: ["Actual minus predicted", "Positive (orange) means the lap was slower than predicted, negative (green) quicker. Large positive values are usually traffic, a safety car or a pit lap: the gap is roughly what the lap lost."],
  duel_gap: ["Gap between the drivers", "The lap time of driver B minus driver A on the same lap, so a positive gap means A was quicker and a negative gap means B was. It is drawn above the zero line when A is quicker. Only laps where both drivers were in clear air are used for the scores, because a driver stuck in traffic says nothing about who is quicker."],
  duel_called: ["Called the quicker driver", "On how many of the comparable laps the predicted gap pointed at the same driver as the real one. A single lap is noisy (about half a second), so the average gap over the race is the fairer test."],
  duel_reliability: ["How reliable is a predicted gap?", "From every pair of drivers in 69 past races: when the history-only forecast expected one driver to be quicker by about this much, how often was that driver really quicker over the race. Under 0.1 s per lap it is close to a coin flip; over half a second it is almost always right."],
  duel_live: ["Duel", "Pick two cars and see the gap between them predicted against actual, lap by lap, with the next lap's predicted gap. Both cars are marked on the map."],
  delta: ["Δ pace", "The last lap time minus the time the model predicted for that car before the lap, on its tyre, tyre age, fuel load and track temperature, and learning from that driver's own laps so far. Negative (green) is quicker than predicted, positive (orange) slower. It is faded when the lap was in traffic, in the pits or under a safety car. It needs the lap dataset (Forecast page)."],
  forecast: ["Forecast before the race", "Predicted from earlier seasons at this circuit only: how fast the circuit was last time, how this season's cars compare, each driver's pace, the tyre, its age, the fuel burnt and the track temperature. It is typically a second or more off per lap, because cars change from year to year. Once the race starts the model corrects itself."],
  plan: ["Tyre plan", "A one-stop race: the first tyre, the second tyre and the lap you stop on. The in-lap and out-lap have no prediction because they include the stop. Change them to see how each plan changes the predicted lap times."],
  typical_lap: ["Typical lap per tyre", "The predicted lap time for each driver on that tyre, 8 laps old, half-way through the race, so tyres can be compared at the same point. The three tyres here are within about 0.15 s of each other and each difference is uncertain by roughly ±0.1 s (checked against teammates on different tyres on the same lap), so read them as a guide, not a ranking."],
  learning: ["Learns during the race", "After every lap the model updates two things for that driver: how much faster or slower than expected they are today, and how quickly their tyres are wearing. The next lap is predicted with that, so if a driver is quicker than the model expected, the following predictions move down."],
  one_ahead: ["One lap ahead", "Each lap is predicted before it is driven, using only the laps already completed (lap 6 from laps 1 to 5). The error is the gap to what really happened, so it measures forecasting, not just how well the model fits."],
  model_only: ["Model without learning", "The same prediction without the in-race learning: the race's overall pace level is set from the laps driven so far, but nothing is learned about the individual driver."],
  bias: ["Bias", "The average of actual minus predicted. Positive means the driver was on average slower than predicted, negative faster. Unlike the error, it shows which direction the prediction leans."],
  auto_update: ["Automatic update", "While this server is running it checks every few hours for newly finished races, downloads them and adds them to the accuracy log. It pauses by itself during a live session, when OpenF1 is closed to requests."],
  retune: ["Re-tune", "Tries different learning settings on past races (before the latest season) and keeps the ones with the smallest one-lap-ahead error, then rebuilds the accuracy log. It takes a couple of minutes. The latest season is kept out so it stays an honest test."],
  tyre_error: ["Error by tyre", "Average error and bias on each tyre across all races. A tyre with a larger error, or a bias that leans one way, is one the model understands less well."],
  pace_state: ["Estimate, calibrated, paused", "<b>Estimate</b>: before enough laps are in, the pace level comes from past races and can be seconds off. <b>Calibrated</b>: after 10 representative laps the level comes from this race itself. <b>Paused</b>: the model only knows dry running, so it stops in the wet and stays off until a full window of dry laps has been driven."],
  pacechart: ["Lap time vs prediction", "Dots are this car's laps: filled for representative laps, hollow for traffic or safety-car laps. The dashed line is what the model predicted for each lap; it moves with tyre age and fuel. Pit laps are not drawn. Click a car to chart it."],
};

const tipIcon = (key) => !TIPS[key] ? (console.warn("tipIcon: no glossary entry for", key), "")
  : `<span class="info" tabindex="0" role="button" data-tip="${key}" aria-label="What is this? ${TIPS[key][0].replace(/"/g, "")}">i</span>`;

(function () {
  const css = document.createElement("style");
  css.textContent = `
    .info { display: inline-flex; align-items: center; justify-content: center; box-sizing: border-box; width: 15px; height: 15px;
      margin-left: 6px; border: 1px solid currentColor; border-radius: 50%; font: italic 700 10px/1 Georgia, "Times New Roman", serif;
      opacity: .65; cursor: help; vertical-align: 1px; user-select: none; text-transform: none; letter-spacing: 0; }
    .info:hover, .info:focus-visible, .info.open { opacity: 1; color: #7fb4ff; }
    .info:focus-visible { outline: 2px solid #7fb4ff; outline-offset: 2px; }
    #tip { position: fixed; z-index: 1000; max-width: 310px; padding: 10px 12px; border-radius: 10px; background: #232833;
      border: 1px solid #3a4152; box-shadow: 0 8px 28px #000a; color: #e8e8ea; font: 12.5px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif;
      text-transform: none; letter-spacing: 0; font-weight: 400; pointer-events: none; opacity: 0; transition: opacity .12s; }
    #tip.show { opacity: 1; } #tip b { color: #fff; } #tip .t { display: block; font-weight: 700; font-size: 13px; margin-bottom: 3px; color: #fff; }`;
  document.head.appendChild(css);
  const pop = document.createElement("div");
  pop.id = "tip"; pop.setAttribute("role", "tooltip");
  document.body.appendChild(pop);
  let cur = null;

  function hide() { pop.classList.remove("show"); if (cur) cur.classList.remove("open"); cur = null; }
  function show(el) {
    const g = TIPS[el.dataset.tip];
    if (!g) return;
    if (cur && cur !== el) cur.classList.remove("open");
    cur = el; el.classList.add("open");
    pop.innerHTML = `<span class="t">${g[0]}</span>${g[1]}`;
    const r = el.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
    let left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), innerWidth - w - 8);
    let top = r.bottom + 8;
    if (top + h > innerHeight - 8) top = Math.max(8, r.top - h - 8);
    pop.style.left = left + "px"; pop.style.top = top + "px";
    pop.classList.add("show");
  }
  const icon = (e) => (e.target.closest ? e.target.closest(".info") : null);
  const hover = (e) => e.pointerType === "mouse" || e.pointerType === "pen";     // touch has no hover: it uses taps (below)
  document.addEventListener("pointerover", (e) => { const el = icon(e); if (el && hover(e)) show(el); });
  document.addEventListener("pointerout", (e) => { if (icon(e) && hover(e) && !(e.relatedTarget && e.relatedTarget.closest && e.relatedTarget.closest(".info") === icon(e))) hide(); });
  document.addEventListener("focusin", (e) => { const el = icon(e); if (el && el.matches(":focus-visible")) show(el); });   // keyboard only
  document.addEventListener("focusout", (e) => { if (icon(e)) hide(); });
  document.addEventListener("click", (e) => {
    const el = icon(e);
    if (el) {
      e.preventDefault(); e.stopPropagation();                      // an icon inside a label or row must not trigger it
      const open = cur === el && pop.classList.contains("show");
      if (e.pointerType === "touch" && open) hide(); else show(el);  // tap again to close; a mouse click just keeps it open
    } else hide();
  }, true);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); });
  window.addEventListener("scroll", hide, true);

  // ---- chart hover (shared by every chart on both pages) and legend pieces ----------------------------------
  const hcss = document.createElement("style");
  hcss.textContent = `
    #ctip { position: fixed; z-index: 999; min-width: 150px; max-width: 300px; padding: 9px 11px; border-radius: 10px; background: #232833;
      border: 1px solid #3a4152; box-shadow: 0 8px 26px #000a; color: #e8e8ea; font: 12.5px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
      pointer-events: none; opacity: 0; transition: opacity .06s; font-variant-numeric: tabular-nums; }
    #ctip.show { opacity: 1; } #ctip .h { font-weight: 700; color: #fff; margin-bottom: 3px; }
    #ctip .r { display: flex; justify-content: space-between; gap: 14px; } #ctip .r span:first-child { color: #9aa0ad; }
    #ctip .m { color: #9aa0ad; font-size: 11.5px; margin-top: 3px; } #ctip i.s { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; }
    svg.hoverable { touch-action: pan-y; cursor: crosshair; }
    .lg { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 14px; margin-top: 6px; font-size: 12.5px; color: #9aa0ad; }
    .lg .gh { color: #e8e8ea; font-weight: 700; margin-right: -4px; } .lg .it { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
    .lg svg { flex: none; }`;
  document.head.appendChild(hcss);
  const ctip = document.createElement("div");
  ctip.id = "ctip"; ctip.setAttribute("role", "tooltip");
  document.body.appendChild(ctip);
  const hideC = () => ctip.classList.remove("show");
  document.addEventListener("click", (e) => { if (!(e.target.closest && e.target.closest("svg.hoverable"))) hideC(); }, true);
  window.addEventListener("scroll", hideC, true);

  // chartHover(svg, {groups, mode, maxDist, top, bottom}): move over a chart and see its values.
  //   groups: [{x, y, html, marks: [{x, y, color}]}] in the svg's own coordinates
  //   mode "x"    the group nearest in x (line charts: any point of the line works, not just the dots)
  //   mode "near" the group nearest in x and y within maxDist (scatter plots)
  window.chartHover = function (svg, spec) {
    if (!svg || !spec || !spec.groups || !spec.groups.length) return;
    svg.classList.add("hoverable");
    const NS = "http://www.w3.org/2000/svg", vb = svg.viewBox.baseVal;
    const top = spec.top ?? vb.y, bottom = spec.bottom ?? vb.y + vb.height;
    const layer = document.createElementNS(NS, "g");
    layer.setAttribute("pointer-events", "none");
    svg.appendChild(layer);
    const toSvg = (e) => { const pt = svg.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY; return pt.matrixTransform(svg.getScreenCTM().inverse()); };
    const clear = () => { layer.replaceChildren(); hideC(); };
    function move(e) {
      const p = toSvg(e), near = spec.mode === "near", maxD = spec.maxDist ?? (near ? 16 : 40);
      let best = null, bd = Infinity;
      for (const g of spec.groups) {
        const d = near ? Math.hypot(g.x - p.x, g.y - p.y) : Math.abs(g.x - p.x);
        if (d < bd) { bd = d; best = g; }
      }
      if (!best || bd > maxD) { clear(); return; }
      layer.replaceChildren();
      if (!near) {
        const l = document.createElementNS(NS, "line");
        for (const [k, v] of [["x1", best.x], ["x2", best.x], ["y1", top], ["y2", bottom], ["stroke", "#e8e8ea"], ["stroke-opacity", ".35"], ["stroke-width", "1"]]) l.setAttribute(k, v);
        layer.appendChild(l);
      }
      for (const m of best.marks || []) {
        const c = document.createElementNS(NS, "circle");
        for (const [k, v] of [["cx", m.x], ["cy", m.y], ["r", 6], ["fill", "none"], ["stroke", m.color || "#fff"], ["stroke-width", "2"]]) c.setAttribute(k, v);
        layer.appendChild(c);
      }
      ctip.innerHTML = best.html; ctip.classList.add("show");
      const w = ctip.offsetWidth, h = ctip.offsetHeight;
      let left = e.clientX + 16, topPx = e.clientY + 14;
      if (left + w > innerWidth - 8) left = e.clientX - w - 16;
      if (topPx + h > innerHeight - 8) topPx = Math.max(8, e.clientY - h - 14);
      ctip.style.left = Math.max(8, left) + "px"; ctip.style.top = topPx + "px";
    }
    svg.addEventListener("pointermove", move);
    svg.addEventListener("pointerdown", move);
    svg.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") clear(); });
  };
  // one row of a hover card: label on the left, value on the right
  window.hrow = (label, value, swatch) => `<div class="r"><span>${swatch ? `<i class="s" style="background:${swatch}"></i>` : ""}${label}</span><span>${value}</span></div>`;

  // legend pieces: a coloured dot (solid or hollow) and a line (solid or dashed), as small inline drawings
  window.lgDot = (color, hollow, label) => `<span class="it"><svg width="12" height="12" viewBox="0 0 12 12"><circle cx="6" cy="6" r="4.2" ${hollow ? `fill="none" stroke="${color}" stroke-width="1.6"` : `fill="${color}"`}/></svg>${label}</span>`;
  window.lgTri = (color, label) => `<span class="it"><svg width="12" height="12" viewBox="0 0 12 12"><path d="M6 2 L10.5 10 L1.5 10 Z" fill="${color}" fill-opacity=".8"/></svg>${label}</span>`;
  window.lgLine = (color, dash, label, w = 2) => `<span class="it"><svg width="24" height="10" viewBox="0 0 24 10"><line x1="1" y1="5" x2="23" y2="5" stroke="${color}" stroke-width="${w}" ${dash ? `stroke-dasharray="${dash}"` : ""} stroke-linecap="round"/></svg>${label}</span>`;
  window.lgGroup = (title, items) => `<div class="lg"><span class="gh">${title}</span>${items.join("")}</div>`;

  // <i data-info="key"></i> in static HTML becomes an icon
  document.querySelectorAll("[data-info]").forEach((n) => { n.outerHTML = tipIcon(n.dataset.info); });
})();
