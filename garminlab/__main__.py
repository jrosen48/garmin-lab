"""Command line: python -m garminlab <command>

  inspect <export.zip>      show what Garmin's export contains
  import-export <export.zip>  load the export: years of day-level history from its
                            JSON; minute-level history and workout recordings
                            from its FIT files
  sync                      fetch new days from Garmin Connect, rebuild, publish
  backfill --from --to      fetch minute-level history for an older date range
  transform [--all]         re-parse cached raw files into the warehouse
  publish                   write the app's Parquet files
  status                    what the warehouse covers
  demo                      build synthetic data so the app runs before real data
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

from . import config, export_import, fit_import, publish, store, sync


def _show(title: str, d: dict) -> None:
    print(title)
    for k, v in d.items():
        print(f"  {k:<22} {v}")


def cmd_inspect(args) -> None:
    src = Path(args.source).expanduser()
    print(f"{'kind':<14} {'files':>5} {'records':>8}  {'dates':<23} pattern")
    for g in export_import.inspect(src):
        span = f"{g['first']}..{g['last']}" if g["first"] else ""
        print(f"{g['kind']:<14} {g['files']:>5} {g['records']:>8}  {span:<23} {g['pattern']}")
        if args.keys:
            print(f"{'':<14} keys: {', '.join(g['keys'][:60])}")
    fit = fit_import.census(src)
    read = ", ".join(f"{fit[k]} {k}" for k in ("monitoring", "sleep", "hrv", "workout") if fit[k])
    print(f"\nFIT files in archive: {sum(fit.values())}. Read by import-export: {read or 'none'}. "
          f"Ignored (other kinds): {fit['other']}.")
    print("kind '-' means the importer ignores that file. Add --keys to see field names.")


def cmd_import(args) -> None:
    cfg = config.load()
    src = Path(args.source).expanduser()
    report = export_import.run(cfg, src)
    if not report:
        print("No recognised files. Run `inspect` on the archive and send me the output.")
        return
    print("Day-level history (JSON):")
    for kind, r in report.items():
        flag = "" if r["parsed"] else "   <-- nothing parsed; layout may have changed"
        print(f"  {kind:<16} files {r['files']:>4}  records {r['records']:>7}  parsed {r['parsed']:>7}{flag}")
    if not args.no_fit:
        _show_fit(fit_import.run(cfg, src))
    _show("Published:", publish.run(cfg)["rows"])


def _show_fit(report: dict) -> None:
    files = report["files"]
    print("Minute-level history (FIT files): "
          + (", ".join(f"{n} {kind}" for kind, n in sorted(files.items())) or "none found"))
    for metric, (n, days, lo, hi) in report["series"].items():
        print(f"  {metric:<16} {n:>9} points over {days:>5} days   {lo} .. {hi}")
    print(f"  {'sleep stages':<16} {report['sleep nights']:>9} nights")
    print(f"  {'HRV summary':<16} {report['hrv nights']:>9} nights")
    w = report["workouts"]
    if w["workouts"]:
        print(f"Workout recordings: {w['workouts']} ({w['first']} .. {w['last']}), "
              f"{w['points']} trace points, {w['laps']} laps; "
              f"{w['matched']} paired with the {w['activities']} activities in the JSON")
    if report["errors"]:
        print(f"  {len(report['errors'])} files could not be read, for example "
              f"{report['errors'][0][0]}: {report['errors'][0][1]}")


def _fetch_and_build(cfg, start: date, end: date, what: str, force: bool) -> None:
    changed = sync.fetch(cfg, start, end, what=what, force=force)
    if changed:
        _show("Parsed:", sync.transform(cfg, changed))
        _show("Published:", publish.run(cfg)["rows"])


def cmd_sync(args) -> None:
    cfg = config.load()
    start = date.today() - timedelta(days=args.days) if args.days else sync.default_start(cfg)
    _fetch_and_build(cfg, start, date.today(), "all", args.force)


def cmd_backfill(args) -> None:
    cfg = config.load()
    start = date.fromisoformat(getattr(args, "from"))
    end = date.fromisoformat(args.to) if args.to else date.today()
    _fetch_and_build(cfg, start, end, args.what, args.force)


def cmd_transform(args) -> None:
    cfg = config.load()
    _show("Parsed:", sync.transform(cfg, None))
    _show("Published:", publish.run(cfg)["rows"])


def cmd_publish(args) -> None:
    meta = publish.run(config.load())
    _show("Published:", meta["rows"])


def cmd_status(args) -> None:
    cfg = config.load()
    con = store.connect(cfg.warehouse)
    print(f"Warehouse: {cfg.warehouse}")
    for table in ("daily", "sleep"):
        n, lo, hi = con.execute(f"SELECT count(*), min(date), max(date) FROM {table}").fetchone()
        print(f"  {table:<14} {n:>9} days   {lo} .. {hi}")
    for metric, n, days, lo, hi in con.execute(
            "SELECT metric, count(*), count(DISTINCT date), min(date), max(date) "
            "FROM intraday GROUP BY metric ORDER BY metric").fetchall():
        print(f"  {metric:<14} {n:>9} points over {days} days   {lo} .. {hi}")
    n = con.execute("SELECT count(*) FROM activities").fetchone()[0]
    print(f"  {'activities':<14} {n:>9}")
    n, points = con.execute("SELECT count(*), sum(points) FROM workouts").fetchone()
    print(f"  {'workouts':<14} {n:>9} recordings, {points or 0} trace points")
    con.close()


def cmd_demo(args) -> None:
    from . import demo
    demo.build(days=args.days, years=args.years)


def main() -> None:
    p = argparse.ArgumentParser(prog="garminlab", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("inspect"); s.add_argument("source"); s.add_argument("--keys", action="store_true")
    s.set_defaults(fn=cmd_inspect)
    s = sub.add_parser("import-export"); s.add_argument("source")
    s.add_argument("--no-fit", action="store_true", help="day-level JSON only; skip the FIT files")
    s.set_defaults(fn=cmd_import)
    s = sub.add_parser("sync")
    s.add_argument("--days", type=int, help="re-fetch this many days back (default: since last sync)")
    s.add_argument("--force", action="store_true", help="re-download days already cached")
    s.set_defaults(fn=cmd_sync)
    s = sub.add_parser("backfill")
    s.add_argument("--from", required=True, help="YYYY-MM-DD")
    s.add_argument("--to", help="YYYY-MM-DD (default today)")
    s.add_argument("--what", choices=["intraday", "daily", "all"], default="intraday")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_backfill)
    s = sub.add_parser("transform"); s.add_argument("--all", action="store_true"); s.set_defaults(fn=cmd_transform)
    sub.add_parser("publish").set_defaults(fn=cmd_publish)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    s = sub.add_parser("demo")
    s.add_argument("--days", type=int, default=120, help="days of minute-level demo data")
    s.add_argument("--years", type=int, default=3, help="years of day-level demo history")
    s.set_defaults(fn=cmd_demo)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
