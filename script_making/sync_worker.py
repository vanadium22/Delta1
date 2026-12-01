"""Bounded background copy entry point; does not load a GUI or HTTP server."""
import argparse
import json
from datetime import date
from pathlib import Path
import sys

from .storage import Settings, sync_reports
from .downloads import DOWNLOADS, sync_download


def main(argv=None):
    parser = argparse.ArgumentParser(description="同步本地日报")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--only-missing", action="store_true")
    parser.add_argument("--kind", choices=list(DOWNLOADS))
    parser.add_argument("--as-of", type=date.fromisoformat, help="北京时间日期截止点（不含该日）")
    parser.add_argument("--report-dates", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    settings = Settings(args.root)
    try:
        dates = [date.fromisoformat(day) for day in json.load(sys.stdin)] if args.report_dates else ()
        result = (sync_download(settings, args.kind, args.as_of, required_dates=dates, latest_first=args.report_dates,
                                progress=(lambda line: print(line, file=sys.stderr, flush=True)) if args.report_dates else None)
                  if args.kind else
                  sync_reports(settings.get(), settings.data_path(), args.as_of, only_missing=args.only_missing))
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
