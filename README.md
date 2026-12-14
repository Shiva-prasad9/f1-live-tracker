# f1-live-tracker

Hobby project: every F1 car's **estimated** position on a real track map in the browser,
for races and sprints, using only timing data that needs **no login**.

Real GPS positions (`Position.z` / `CarData.z`) need an F1 TV subscription. The free timing
topics (`TimingData`, `LapCount`, `DriverList`, `TrackStatus`, `SessionStatus`, `SessionInfo`,
`TimingAppData`) don't, so positions are estimated from timing events with a dead-reckoning
observer that is corrected by measurement updates.

## Quick start

You need **Python 3.10 or newer** (check with `python3 --version`) and an internet connection the first time.

```bash
git clone https://github.com/Shiva-prasad9/f1-live-tracker.git
cd f1-live-tracker
python3 run.py          # Windows: python run.py
```

1. It sets itself up on the first run (about a minute) and asks what you want:
   - **1 = Replay**: opens a race picker in the browser. Choose a year (2024 onwards) and a race or sprint, or the saved
     2026 São Paulo GP recording, which works offline. Race data and the track map are downloaded from
     [OpenF1](https://openf1.org) when you pick one, then cached on your computer (first load takes under a minute).
   - **2 = Live**: connect to the live F1 timing feed. Cars show up while a session is running. The track map for
     the circuit is built automatically at start-up, so start live mode **before** the session begins
     (OpenF1 is locked during live sessions).
2. It prints a link, **http://localhost:8000**, and opens it in your browser.
3. **Ctrl+C** in the terminal to stop.

Skip the question with `python3 run.py replay` or `python3 run.py live`.

In the page:
- **Replay:** **☰ Races** reopens the picker. Speed buttons (1x to 50x), pause (`Space`), restart (⟲).
- **Hover** a car or a name in the table for its lap times, gap and tyres. **Click** to pin it.
- **B** switches the background effects off. Add `?wx=rain` to the link to preview the rain effect.

### First-run extras

- **The Analysis page starts empty.** The lap dataset behind the forecasts is not part of the download (it is about 150 MB
  and built from OpenF1). Open **Analysis → Data → Update dataset**, or run `python3 -m tracker analysis-ingest` from the
  project folder, once. It takes a few minutes per season, can be stopped and resumed, and the server then keeps it
  up to date by itself. The tracker page, replays and live mode work without it (the Δ pace column just does not appear).
- **Updating later:** `git pull`, then restart `python3 run.py`. New dependencies are installed automatically.

### Running it on another computer, a server or a phone

- **Any computer:** Windows, macOS or Linux with Python 3.10+ and internet. Nothing else to install: `run.py` creates
  its own `.venv` inside the project folder. Delete the folder to remove everything.
- **Phone or another device on your Wi-Fi:** the server listens on all network interfaces. Find the computer's address
  (e.g. `192.168.1.20`) and open `http://192.168.1.20:8000` on the other device. If it does not load, allow Python
  through the computer's firewall.
- **A remote server or cloud VM:** run `python3 run.py replay --no-browser` (or `live`) there. The page has **no login**,
  so do not expose the port to the internet. Reach it with an SSH tunnel instead:
  `ssh -L 8000:localhost:8000 you@your-server`, then open http://localhost:8000 on your own computer.
- **Live mode** only needs outbound internet to F1's public timing feed. Keep it running as long as you want: every
  session is recorded to `recordings/`.

### Data and disclaimer

Unofficial hobby project, not affiliated with or endorsed by Formula 1, the FIA or any team. Timing comes from F1's
public live-timing feed and race history from [OpenF1](https://openf1.org); please respect their terms and do not
hammer their servers. Positions are estimates, not GPS, and predictions are statistical, not betting advice.

### Trouble?
- *"python3: command not found"*: install Python from https://www.python.org/downloads/ (on Windows tick "Add python.exe to PATH").
- *Live shows a finished or empty session*: nothing is running right now. Use Replay, or try again on a race weekend.
- *Replay picker says OpenF1 is locked or unreachable*: OpenF1 is closed while a real session is on and reopens soon after.
  The saved São Paulo recording at the top of the picker still works.
- *Other circuits are experimental*: the accuracy numbers below are for Interlagos only.
- *Port 8000 busy*: it picks the next free port and prints the link, or pass `--port 9000`.
- *Positions look a bit off*: they are **estimates** from timing data (no GPS needed), typically within about 40 m, see "Real race" below.

## For developers

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt      # adds pytest + matplotlib
pytest                                   # the full suite, about 40 s

python -m tracker live                                   # same as run.py live
python -m tracker serve                                  # same as run.py replay (race picker in the browser)
python -m tracker replay --file replays/sao-paulo-2026-race.jsonl.gz --speed 10 --start 0
python -m tracker replay --year 2025 --event "São Paulo Grand Prix" --session Race   # rebuilt from OpenF1 (needs internet, not during a live session)
python -m tracker validate --year 2025 --event "São Paulo Grand Prix" --session Race # error vs real GPS, writes a plot
python -m tracker build-track --circuit Interlagos       # tracks/interlagos.json is committed
python -m tracker analysis-ingest                        # lap dataset, 2023 onwards (resumable; a few minutes per season)
python -m tracker analysis-status                        # what the dataset holds
python -m tracker analysis-rebuild                       # re-tag laps after changing a threshold, no download
python -m tracker analysis-model                         # fit the pace model, backtest it, print the verdict
python -m tracker analysis-update                        # download new races and add them to the accuracy log (the page does this every 6 h)
python -m tracker analysis-tune                          # re-tune the in-race learning on past races, rebuild the accuracy log
```

## Lap time forecast

Open **Analysis** (top right of the tracker, or `/analysis`). It is built around one idea: predict every driver's lap
time from earlier seasons, learn from the race as it happens, then check how close we were.

- **Next race**: the forecast for the next race on the calendar (found from OpenF1, or pick any circuit), from the
  previous seasons at that circuit. Choose a one-stop tyre plan (first tyre, second tyre, stop lap) and see each
  driver's predicted lap time for every lap, plus a table ranking the drivers and giving a typical lap on each tyre.
  Before the race this is about 1.4 s per lap off on average, because cars change from year to year.
- **During the race** (the tracker's timing tower): after every lap the model updates two things for that driver, how
  much quicker or slower than expected they are today and how fast their tyres wear, and predicts the next lap with
  that (lap 5 predicts lap 6). Each lap's prediction is made *before* the lap, so the error is a real forecasting
  error. The tower shows predicted against actual (Δ), and the chart of the pinned car marks its predicted next lap.
- **Predicted vs actual**: pick any past race and driver: actual lap times against the prediction made one lap ahead, the
  before-race forecast, and the error per driver and tyre. These come from replaying every stored race lap by lap
  through the same predictor the live page uses.
- **Every chart** shows its values as you move over it (not only over the dots: the card follows the lap under the
  pointer, on a phone a tap), and every legend names what is *Actual* (solid dot = representative lap, hollow dot = not
  representative: traffic, pit stop, safety car, slow lap; ▲ = off the scale) and what is *Predicted*.
- **Driver duel**: pick any two drivers (quick picks: every pair of teammates, and the pairs that shared the most clear-air
  laps) and see the gap between them predicted against actual. *Past race*: the verdict ("BEA was quicker by 0.32 s per lap;
  the model expected 0.10 s and called it; before the race it expected CAM, wrong"), the gap lap by lap, and both drivers' lap
  times. *Next race*: the predicted gap for a tyre plan, with how reliable such a prediction has been: over 6,955 driver pairs in
  past races, an expected gap under 0.1 s per lap was right only 55% of the time (a coin flip), 0.25 to 0.5 s was right 76%,
  and over half a second 93% or more. A single lap is noisy, so only laps where both drivers were in clear air are scored.
- **Live duel**: on the tracker, the **⚔ Duel** button opens a card where you pick two cars and follow the predicted and actual
  gap lap by lap, with the model's gap for the next lap. Both cars are ringed on the map (A and B, joined by a dashed line),
  so the tracking is never lost.
- **Accuracy**: how the error has moved race by race and season by season, error by tyre, the learning settings (they
  can be re-tuned on past races, never on the latest season) and the automatic update.
- **Learning from new data**: while the server runs it checks every 6 hours for newly finished races, downloads them
  and adds them to the accuracy log (it pauses by itself during a live session; switch it off on the Accuracy tab).
  Recent races count more in the model, and the model is refitted whenever new races arrive.

Measured on 69 replayed races, one lap ahead, on representative laps: **0.34 to 0.37 s** on 2024 and 2025, and
**0.49 s on 2026, which was never used to choose the settings**, against 0.79 s for the same model without the
in-race learning and about 1.4 s for the history-only forecast. Tyre-to-tyre differences are small (within about
0.15 s) and uncertain by roughly 0.1 s, so the per-tyre table is a guide, not a ranking.

The **Data** and **Model** tabs hold the supporting detail: the dataset below, and the backtest of the underlying model.

## Lap dataset (analysis)

The **Data** tab of that page shows the lap dataset: every race lap from 2023
onwards with its tyre, weather and traffic context, each lap tagged as *representative* of true pace or excluded
with a reason (lap 1, in/out-lap, safety car, traffic, slow lap). It is the base for lap-time prediction and
tyre-degradation work. "Update dataset" on that page (or `analysis-ingest`) downloads from OpenF1; it only fetches
missing races and pauses cleanly if OpenF1 is locked during a live session. Data lives in
`data/analysis/analysis.db` (git-ignored); the raw payloads are kept so `analysis-rebuild` can re-tag without
downloading. Code: `tracker/analysis/` (never imports the server). Races that OpenF1 has no laps for (e.g. the
cancelled 2023 Emilia Romagna GP) show as "No data". Every unfamiliar term (representative lap, lap status,
conditions, Δ…) has an **ⓘ** icon: hover it, tap it on a phone, or tab to it, for a plain-language definition
(`web/tips.js` holds the glossary).
The race-laps chart on the Dataset tab also draws the model's **predicted lap time** (dashed, for the chosen driver
or the field median) and the table has Predicted and Actual − pred. columns: the prediction is for a lap in clear air,
so the gap above it is roughly what traffic, a mistake or a safety car cost. Wet races have no prediction.

### Pace model

The **Pace model** tab fits a regression on the representative dry laps (log lap time = race level + fuel burn +
tyre compound and degradation + driver), then backtests it: every race is predicted using only the races before
it, with settings tuned on pre-2026 races so that 2026 is an untouched test. It reports the error against
"same as last year", and whether the model passes the gate (calibrated error under 1 s, beating the baseline in
70% of races). Result with the 2023-2026 data: about 0.92 s per lap on the 2026 holdout after recalibrating on the
first 5 laps, against 2.6 s for the baseline, but about 1.4 s before the race, so it is meant for live use with
calibration rather than as a stand-alone forecast. The tab also shows tyre degradation per circuit (compare
circuits, not compounds: compound choice is strategic, so compound differences are unreliable) and a driver pace
ranking. A **Predicted vs actual** section plots any backtested race: a scatter of predicted against actual lap
time and a lap-by-lap chart (for one driver or the field median) so you can see how closely the model follows the
race. The report is cached in `data/analysis/model_report.json` and rebuilt when the dataset changes.

Live mode saves every raw feed message to `recordings/<date>.jsonl` (git-ignored); replay it with
`python -m tracker replay --file recordings/<date>.jsonl`. `replays/` holds the bundled recording.

### Lap time vs prediction (Δ pace)

In live mode and in replays of races, the timing tower shows a **Δ** column: each car's last lap minus what the
pace model predicts for that car on its tyre, tyre age, fuel load and track temperature. Negative (green) is
quicker than predicted, positive (orange) slower; laps in traffic, in the pits or under a safety car are faded, and
hovering a car shows the predicted time and its last three representative laps (an "Off pace" badge appears when
those average 0.8 s off). A small chart at the bottom of the tower plots the car you hover or pin: its actual lap times against the model's
prediction. Toggle the column with the **Δ pace** button or the `D` key. It needs only what the free live feed
carries (lap times, intervals, tyres, weather), never car telemetry, and works from the dataset above (run
`analysis-ingest` once; without it the column simply does not appear).

How it behaves: before the race the level comes from past races at the circuit and is labelled an *estimate*
(it can be seconds off); after 10 representative laps it is calibrated on the race itself, and replays of a past
race only learn from races before it. Wet running pauses it, and it stays paused after rain until a full window of
dry laps has been driven, because the track keeps changing. On real races the live path matched the offline lap
table on 98% of laps and was about 0.5 to 0.7 s off on representative laps once calibrated.

## Race-day checklist (São Paulo GP)

1. `python3 run.py live` **about 15 minutes before lights out**.
   The log should show `subscribed: DriverList, …, TimingData, …` and `session: São Paulo Grand Prix Race`.
2. Open http://localhost:8000. Before the start the cars sit on the grid in grid order.
3. At the start the log prints `race start at …`. If it also prints `race start corrected …`, the
   `Started` status marked the formation lap; cars are re-launched from the start time implied by
   the first sector-1 time (a one-off jump about 25 s after lights out).
4. If the page freezes: the client reconnects by itself (watch for `reconnecting` in the log). The
   page reconnects to the server by itself too, so a browser refresh is all you need.
5. If anything breaks, the raw feed is in `recordings/<UTC date>.jsonl` (every message, as received).
   Fix, then replay it: `python -m tracker replay --file recordings/2026-11-08.jsonl --speed 10`.
6. If you start mid-race, cars are placed after their last completed sector and snap into place at
   their next sector event (≤ ~30 s).

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    L[live: SignalR Core<br/>wss://livetiming.formula1.com/signalrcore<br/>no auth]
    A[replay: F1 static archive<br/>*.jsonStream]
    O[replay: OpenF1<br/>rebuilt timing messages]
    R[replay: own recording<br/>recordings/*.jsonl]
  end
  L -- raw messages --> REC[(recordings/date.jsonl)]
  L & A & O & R -->|"(t, topic, data, initial)"| S[SessionState<br/>deep-merge deltas<br/>detect events]
  S -->|gate / pit / out / status events| E[Estimator<br/>per-car dead reckoning<br/>+ gate corrections]
  T[(tracks/interlagos.json<br/>centreline, v_ref, gates, pit)] --> E
  E -->|snapshot 10 Hz| W[aiohttp<br/>WebSocket /ws]
  W --> B[browser canvas<br/>rAF interpolation + timing tower]
  O -.->|"ground truth: OpenF1 location"| V[validate]
  A -.->|"ground truth: Position.z"| V
  E --> V
```

| Module | Role |
|---|---|
| `tracker/sources/live.py` | SignalR Core client (mirrors FastF1 3.9 `livetiming/client.py` without the F1-account token): pre-negotiate for the `AWSALBCORS` cookie, `Subscribe`, hub method `feed`, auto-reconnect, raw recording |
| `tracker/sources/archive.py` | F1 static archive: `Index.json` → meeting → session `Path` → `<Topic>.jsonStream`; `Position.z` decoding (base64 + raw deflate) for validation |
| `tracker/sources/openf1_replay.py` | Fallback replay: rebuilds live-format messages from OpenF1 laps/positions/intervals/pits/stints/race control |
| `tracker/merge.py`, `tracker/state.py` | Deep merge of partial updates (incl. `"0","1",…`-keyed lists), event detection |
| `tracker/track.py`, `tracker/trackbuild.py` | Track model and its builder from OpenF1 |
| `tracker/estimator.py` | The observer |
| `tracker/server.py`, `web/` | Server, replay/live loops, front end |
| `tracker/validate.py` | Error vs real positions |

## The estimator

State per car: race distance `D = lap·L + s` and pace factor `k`.

- **Predict:** `ds/dt = k · f · v_ref(s)`, implemented exactly as reference time:
  `τ(D) += k·f·dt`, where `v_ref` comes from a clean fast lap. `f = 0.6` under SC/VSC (`TrackStatus` 4/6/7)
  and 0 under a red flag.
- **Measurements:** a `TimingData` `Sectors[i].Value` that changes to a new non-empty value means the car
  passed gate `i+1` (S1 end, S2 end, line). A `NumberOfLaps` increment is also a line crossing.
  Duplicates within 3 s are dropped. An identical value re-sent more than 20 s after the last crossing still
  counts (the same sector time to the millisecond happens).
- **Crossing time:** the message timestamp, refined with the sector-time chain:
  `t_cross = min_n(t_msg_n − Σ sector times) + Σ sector times`. This removes feed jitter, though not a
  constant latency floor.
- **Correction:** the measured position, propagated to "now", is blended in with τ = 0.5 s (~95% in 1.5 s).
  A car never moves backwards; when it's ahead of the measurement it slows to as little as 15% speed.
  Errors > 400 m snap (rejoin/reconnect).
- **Pace:** `k ← 0.6k + 0.4·(ref sector time / measured sector time)`, clamped to 0.85–1.10, only from green,
  non-out-lap sectors that started at a measured gate.
- **Gate hold:** from 80 m past an unreported gate the car decelerates and stops at +120 m (crash, spin, slow lap).
- **Start:** before `Started` the cars sit on the grid (8 m per slot, ±3 m stagger). After it they launch at
  10 m/s² capped by `v_ref`. The first lap-1 S1 time confirms the start (see checklist).
- **Pits:** `InPit` → drawn moving along the pit lane. `InPit` false → rejoin at pit exit with `k·0.92` until
  the next gate.
- **Retired/Stopped** → grey, in the OUT list.
- **No gate event yet** (joined mid-session): the car is placed at its last completed sector, then follows
  "where the leader was `GapToLeader` seconds ago" (2.5 min of leader history) until its own first gate.
  `+1 LAP` gaps don't use this.
- **Order:** a car is never drawn ahead of (or within 6 m of) the car in front of it in `Position`.

## Validation

### Data access status (7 Nov 2026)

- **Live feed:** works without a login (verified during São Paulo qualifying: full initial state and
  deltas for all the timing topics; `Position.z` is not delivered).
- **F1 static archive** (`livetiming.formula1.com/static/…`): **returns 401 to anonymous requests.**
  FastF1 3.9 now signs in with an F1 account for it, and its public mirror
  (`livetiming-mirror.fastf1.dev`) returned 404 for every path tried. `--source archive` is implemented to
  the spec and will work if the archive reopens. With `--source auto` (default) it falls back to OpenF1.
- **OpenF1** (`api.openf1.org`): free and no login for historical data, **except while a live F1 session is
  running**, when the whole API needs a paid key.

So the replay validation uses **OpenF1**: timing messages are rebuilt from OpenF1 laps/sectors, with a
1.0 ± 0.3 s feed latency added. Ground truth is **OpenF1 `location`**, the same x/y signal as `Position.z`
at ~3.7 Hz.

### Synthetic test (`tests/test_synthetic.py`)

20 cars on the reference profile, pace spread ~2.3%, ±1.5% random pace per sector, feed latency
0.3–1.0 s, one pit stop, one car stopping on track:

| | mean | p95 | max |
|---|---|---|---|
| lap 1 | 31–37 m | 65–76 m | 94–106 m |
| laps 2+ | 22–24 m | 43–47 m | 82–108 m |

The spec's target was "error below 50 m". That holds for p95 but **not for the maximum**. The residual is the
injected sector-to-sector pace noise (up to ±0.36 s per sector) plus the 0.3 s latency floor (a constant
~20 m lag). Gate events alone can't reveal either, so the test asserts p95 < 50 m and max < 120 m
(lap 1: p95 < 100 m).

### Real race: 2025 São Paulo GP

Replay of the real 2025 race through the same pipeline (`python -m tracker validate --year 2025
--event "São Paulo Grand Prix" --session Race`). Timing messages are rebuilt from OpenF1 lap/sector data
with a simulated 1.0 ± 0.3 s feed latency; ground truth is OpenF1 GPS location projected onto the
centreline. The error is measured on the *drawn* position (what the page shows). 190,821 samples, every
0.5 s per car on track:

| | mean | median | p95 | p99 | within 50 m | within 100 m |
|---|---|---|---|---|---|---|
| all cars | 66.8 m | 41.6 m | 203 m | 511 m | 61 % | 90 % |

- **The `< 50 m` target is not met** (61 % of samples; the synthetic test also misses it for the maximum).
  Typical error is ~40 m; 90 % of the time a car is drawn within 100 m of its real position.
- **Bias −55 m** (drawn behind the truth) is almost exactly the simulated 1 s latency at ~190 km/h; the real
  latency of the live feed is unknown (see limitations).
- **Tail:** 0.6 % of samples from cars still running are above 600 m. The worst cases are cars that stopped
  on track: the replay only reports them retired much later than the live feed would, and the estimator has
  no other stop signal, so it keeps driving them to the next gate and holds them there (cars 5 and 16 here).
- **Bug found by this run and fixed:** the "never draw a car ahead of the car in front" constraint used a
  stale `Position` order (e.g. right after a pit exit) and dragged every car behind it back by up to half a
  lap for ~10 s. It now only nudges violations below 80 m. This took the mean from 141 m to 67 m and p95
  from 701 m to 203 m.

## Known limitations

- **Accuracy is bounded by the gates:** only 3 measurements per lap. Between gates the car follows
  a reference lap scaled by its recent pace, so lifts, battles, traffic and mistakes are invisible until the next gate.
- **Feed latency floor is unknown:** the live feed's delay between a car crossing a gate and the message
  timestamp is not observable without GPS. The jitter is removed, the constant part isn't
  (`ASSUMED_LATENCY` in `estimator.py`, default 0).
- **Lap 1** has no pace information; cars follow the reference profile from a standing start.
- **SC/VSC** uses a fixed 0.6 speed factor; behind the safety car, cars bunch up in ways this doesn't model.
- **Pit lane** drawing is time-based (22 s traversal), not measured.
- **`SessionStatus: Started` semantics** in races (lights out vs formation lap) couldn't be checked against
  the archive; see the start confirmation above.
- **Track models:** only `tracks/interlagos.json` is committed. Every other circuit is built on demand from OpenF1
  (from the very race you replay, because layouts change between years) and cached in `data/tracks/`. That needs
  OpenF1, which is locked while a live session runs, so live mode builds its track at start-up and shows a
  message instead of a map if it can't. Accuracy has only been measured at Interlagos.
- **Mini-sectors:** `Sectors[i].Segments[j].Status` changes probably mark mini-sector passes (~20 per lap). Using
  them as extra gates would likely cut the error a lot but needs their positions (future work).

## License

MIT, see [LICENSE](LICENSE).
