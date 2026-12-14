"""python -m tracker {live,serve,replay,build-track,validate,analysis-ingest,analysis-rebuild,analysis-status,analysis-model,analysis-update,analysis-tune}"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

log = logging.getLogger("tracker")


def load_replay(args):
    """Returns (messages, meta, source_name)."""
    if args.file:
        from .sources import recording
        return recording.load(args.file), {}, "recording"
    if args.source in ("auto", "archive"):
        from .sources import archive
        try:
            msgs, path = archive.load(args.year, args.event, args.session)
            return msgs, {"path": path}, "archive"
        except archive.ArchiveUnavailable as e:
            if args.source == "archive":
                raise
            log.warning("%s", e)
            log.warning("falling back to OpenF1")
    from .sources import openf1_replay
    msgs, meta = openf1_replay.load(args.year, args.event, args.session, latency=args.latency)
    return msgs, meta, "openf1"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tracker", description="F1 live position estimator")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    lv = sub.add_parser("live", help="connect to the live timing feed")
    lv.add_argument("--port", type=int, default=8000)
    lv.add_argument("--track", help="track model name in tracks/ (default: from SessionInfo)")

    sv = sub.add_parser("serve", help="replay server with a race picker in the browser")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--speed", type=float, default=10.0)

    def replay_args(sp):
        sp.add_argument("--year", type=int, default=2025)
        sp.add_argument("--event", default="São Paulo Grand Prix")
        sp.add_argument("--session", default="Race")
        sp.add_argument("--source", choices=["auto", "archive", "openf1"], default="auto",
                        help="archive = F1 static archive (spec), openf1 = rebuilt from OpenF1")
        sp.add_argument("--file", help="replay a raw recording from recordings/ instead")
        sp.add_argument("--latency", type=float, default=1.0,
                        help="openf1 source: seconds of feed latency added to timing messages")
        sp.add_argument("--track", help="track model name in tracks/")

    rp = sub.add_parser("replay", help="replay a past session through the same pipeline")
    replay_args(rp)
    rp.add_argument("--speed", type=float, default=5.0)
    rp.add_argument("--start", type=float, default=-1.0,
                    help="minutes relative to the race start to begin (default -1)")
    rp.add_argument("--port", type=int, default=8000)

    vp = sub.add_parser("validate", help="estimate vs real positions, per-lap error stats + plot")
    replay_args(vp)

    bt = sub.add_parser("build-track", help="build tracks/<circuit>.json from OpenF1")
    bt.add_argument("--circuit", default="Interlagos")

    ai = sub.add_parser("analysis-ingest", help="download race laps/stints/weather into the analysis dataset")
    ai.add_argument("--years", type=int, nargs="+", default=None, help="default: 2023 up to the current year")
    ai.add_argument("--force", action="store_true", help="re-download races that are already stored")
    ai.add_argument("--include-sprint", action="store_true")
    sub.add_parser("analysis-rebuild", help="re-tag stored laps after changing a threshold (no download)")
    sub.add_parser("analysis-status", help="what the analysis dataset holds")
    sub.add_parser("analysis-model", help="fit the pace model, backtest it and print the result")
    sub.add_parser("analysis-update", help="download new races and add them to the accuracy log (what the page does every few hours)")
    sub.add_parser("analysis-tune", help="re-tune the in-race learning on past races and rebuild the accuracy log")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")

    if args.cmd == "analysis-update":
        from .analysis import ingest, review
        r = ingest.run(ingest.available_years(), progress=lambda s: print(f"\r[{s['done']}/{s['total']}] {s['current']:<48}", end="", flush=True))
        print(f"\nstored {r['ok']}, already stored {r['skipped']}, empty {r['empty']}, errors {r['error']}"
              + (f"\nPAUSED: {r['message']} Run again later." if r["locked"] else ""))
        from .analysis.store import Store
        print(f"{review.refresh_log(Store(), r['stored_keys'])} races added or refreshed in the accuracy log")
        return 0

    if args.cmd == "analysis-tune":
        from .analysis import review
        from .analysis.online import save_adapt
        from .analysis.store import Store
        st = Store()
        best, info = review.tune(st, progress=print)
        save_adapt(best, info)
        n = review.build_log(st, best)
        print(f"tuned on {info['races']} races before {review.HOLDOUT_FROM}: error {info['error_before']:.3f} s without learning, "
              f"{info['error_tuned']:.3f} s with. Accuracy log rebuilt for {n} races.\n{best.as_dict()}")
        return 0

    if args.cmd == "analysis-model":
        from .analysis import service
        rep = service.MODEL.compute(force=True)
        b = rep["backtest"]
        print(f"model fitted on {rep['data']['races']} dry races, {rep['data']['laps']} laps; settings {rep['params']}")
        print(f"{'':<12}{'races':>6}{'baseline':>10}{'model':>8}{'calibrated':>12}{'shape only':>12}   (mean abs error, s per lap)")
        for name in ("validation", "holdout"):
            x = b[name]
            if x["races"]:
                print(f"{name:<12}{x['races']:>6}{x['baseline']:>10.2f}{x['model']:>8.2f}{x['cal']:>12.2f}{x['oracle']:>12.2f}")
        print(f"gate: {'PASS' if rep['gate']['passed'] else 'NOT YET'}: {rep['gate']['reason']}")
        print(f"fuel burn + track evolution: {rep['fuel_seconds_per_race']:.2f} s over a race distance")
        for c in rep["caveats"]:
            print(f"note: {c}")
        return 0

    if args.cmd in ("analysis-ingest", "analysis-rebuild", "analysis-status"):
        from .analysis import ingest, service
        if args.cmd == "analysis-rebuild":
            print(f"re-tagged {ingest.rebuild()} races")
        elif args.cmd == "analysis-ingest":
            r = ingest.run(args.years or ingest.available_years(), force=args.force, include_sprint=args.include_sprint,
                           progress=lambda s: print(f"\r[{s['done']}/{s['total']}] {s['current']:<48}", end="", flush=True))
            print(f"\nstored {r['ok']}, skipped {r['skipped']}, empty {r['empty']}, errors {r['error']}"
                  + (f"\nPAUSED: {r['message']} Run again later to continue." if r["locked"] else ""))
        else:
            t = service.coverage()["totals"]
            print(f"{t['races']} races, {t['laps']} laps ({t['clean']} representative), "
                  f"{t['tyre']} with tyre data, {t['wet_races']} wet races, {t['problems']} problems")
        return 0

    if args.cmd == "build-track":
        from .trackbuild import build_track
        tr = build_track(args.circuit)
        path = tr.save()
        print(f"saved {path}: length {tr.length:.0f} m, ref lap {tr.lap_time:.3f} s, gates "
              f"{[round(g) for g in tr.gates]}, pit entry {tr.pit_entry_s:.0f} exit {tr.pit_exit_s:.0f}")
        return 0

    if args.cmd == "serve":
        from .server import run_lobby
        try:
            asyncio.run(run_lobby(args.port, args.speed))
        except KeyboardInterrupt:
            pass
        return 0

    if args.cmd == "live":
        from .server import run_live
        try:
            asyncio.run(run_live(args.track, args.port))
        except KeyboardInterrupt:
            pass
        return 0

    from .engine import Engine, track_for_session
    from .state import SessionState
    from .track import Track

    msgs, meta, src = load_replay(args)
    st = SessionState()
    for t, topic, data, initial in msgs:
        if initial and topic == "SessionInfo":
            st.load_initial(topic, data)
    track = Track.load(track_for_session(st, args.track))
    log.info("%d messages from %s, track %s", len(msgs), src, track.name)

    if args.cmd == "validate":
        from .validate import run_validation
        return run_validation(msgs, meta, src, track, args)

    from .server import run_replay
    t_start = meta.get("t_start") or next((m[0] for m in msgs if m[1] == "SessionStatus"
                                           and (m[2] or {}).get("Status") == "Started"), msgs[0][0])
    start = max(msgs[0][0], t_start + args.start * 60)
    try:
        asyncio.run(run_replay(Engine(track), msgs, start, args.speed, args.port))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
