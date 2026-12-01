from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

from openpyxl import Workbook

from .swap_report import HISTORY_STATUS, VALUATION_COLUMNS, VALUATION_SHEET, check_swap, check_swap_history, sync_swap
from script_making.storage import filename
from shared_data.io import sha256


def make_swap(root, day, value=None, *, rows=None, columns=VALUATION_COLUMNS, legacy=False):
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename("swap", day)
    book = Workbook()
    book.active.title = "总表" if legacy else "收益总览"
    book.active["J5" if legacy else "K5"] = value if value is not None else datetime.fromisoformat(day)
    sheet = book.create_sheet(VALUATION_SHEET)
    sheet.append(("估值",))
    sheet.append(columns)
    if rows is None:
        rows = [{"合约编号": "TEST", "标的物代码": "000852.SH"}]
    for row in rows:
        sheet.append(tuple(row.get(name) for name in columns))
    book.save(path)
    book.close()
    return path


class SwapReportTests(unittest.TestCase):
    def test_history_checks_only_missing_and_prior_bad_dates(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            existing = make_swap(base, "2026-11-18")
            retry = make_swap(base, "2026-11-19")
            days = ["2026-11-18", "2026-11-19", "2026-11-20"]
            with patch("account_daily_pnl.swap_report.Settings") as settings, \
                    patch("account_daily_pnl.swap_report.subprocess.run") as worker:
                settings.return_value.data_path.return_value = base
                def complete(command, **kwargs):
                    if "--history-scan" in command:
                        pending = json.loads(kwargs["input"])
                        self.assertEqual(pending, ["2026-11-19", "2026-11-20"])
                        payload = {"candidates": {day: [f"share/{day}.xlsx"] for day in pending}, "warnings": []}
                    else:
                        make_swap(base, command[-1])
                        payload = {}
                    return CompletedProcess(command, 0, json.dumps({"ok": True, **payload}))
                worker.side_effect = complete
                discovered, _ = check_swap_history(base, days, retry_days={"2026-11-19"})
                self.assertEqual(discovered["2026-11-18"], existing)
                self.assertEqual(discovered["2026-11-19"], retry)
                self.assertEqual(set(discovered), set(days))
                check_swap_history(base, days)
                self.assertEqual(worker.call_count, 3)

    def test_history_continues_past_slow_day_and_distinguishes_unlisted_dates(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            days = ["2026-02-24", "2026-03-03", "2026-03-04"]
            slow, unlisted, good = days
            candidates = {day: [f"share/{day}.xlsx"] for day in (slow, good)}

            def run_worker(_repo, args, _payload, timeout):
                if args == ["--history-scan"]:
                    return {"candidates": candidates, "warnings": []}
                if args[-1] == slow:
                    raise TimeoutExpired(args, timeout)
                make_swap(base, good)
                return {}

            with patch("account_daily_pnl.swap_report.Settings") as settings, \
                    patch("account_daily_pnl.swap_report.history_worker", side_effect=run_worker) as worker:
                settings.return_value.data_path.return_value = base
                paths, notes = check_swap_history(base, days)
                self.assertEqual(set(paths), {good})
                self.assertIn("单日文件读取超时", notes[0])
                self.assertEqual(worker.call_args.args[1][-1], good)
                status = json.loads((base / HISTORY_STATUS).read_text(encoding="utf-8"))
                self.assertEqual(status["timed_out"], [slow])
                self.assertEqual(status["source_unlisted"], [unlisted])

    def test_latest_and_history_discover_legacy_dated_partitions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "share"
            legacy = make_swap(source / "2026" / "02", "2026-02-24", "2026年2月24日", legacy=True)
            newest = make_swap(source, "2026-03-04")
            book = make_swap(source, "2026-03-03")
            flat = source / book.name
            book.replace(flat)

            class FakeSettings:
                def get(self):
                    return {"source_root": str(source)}
                def data_path(self):
                    return root / "archive"

            for path, day in ((legacy, "2026-02-24"), (flat, "2026-03-03"), (newest, "2026-03-04")):
                result = sync_swap(FakeSettings(), "2026-03-04", eligible_days={day})
                self.assertEqual(result["date"], day)
                self.assertEqual(result["files"]["swap"]["sha256"], sha256(path))

            original_iterdir = Path.iterdir

            def inaccessible(path):
                if path == source / "2026-03-04":
                    raise PermissionError("dated share folder is inaccessible")
                return original_iterdir(path)

            with patch.object(Path, "iterdir", inaccessible):
                result = sync_swap(FakeSettings(), "2026-03-04")
            self.assertEqual(result["date"], "2026-03-03")
            self.assertIn("2026-03-04 无法列出", result["warnings"][0])

    def test_history_budget_preserves_partial_archive_for_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            days = ["2026-02-24", "2026-03-04"]

            def mock_worker(_repo, args, _payload, timeout):
                if args == ["--history-scan"]:
                    return {"candidates": {day: [f"{day}.xlsx"] for day in days}, "warnings": []}
                self.assertEqual(timeout, 5)
                make_swap(base, args[-1])
                return {}

            with (patch("account_daily_pnl.swap_report.Settings") as settings,
                  patch("account_daily_pnl.swap_report.history_worker", side_effect=mock_worker) as worker,
                  patch("account_daily_pnl.swap_report.monotonic", side_effect=[0, 175, 181])):
                settings.return_value.data_path.return_value = base
                paths, notes = check_swap_history(base, days)
            self.assertEqual(set(paths), {days[0]})
            self.assertEqual(worker.call_count, 2)
            self.assertIn("留待续跑", notes[-1])
            state = json.loads((base / HISTORY_STATUS).read_text(encoding="utf-8"))
            self.assertEqual(state["remaining"], [days[1]])

    def test_sync_latest_fallback_and_date_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = root / "reports"
            old = make_swap(base, "2026-11-18")
            make_swap(base, "2026-11-19", datetime(2026, 11, 18))
            future = make_swap(base, "2026-11-20")

            class FakeSettings:
                def __init__(self, folder):
                    self.root = folder
                def data_path(self):
                    return base

            with patch("account_daily_pnl.swap_report.Settings", FakeSettings), \
                    patch("account_daily_pnl.swap_report.subprocess.run") as worker:
                worker.return_value.returncode = 0
                worker.return_value.stdout = json.dumps({"ok": True, "date": "2026-11-18"})
                result = check_swap(root, "2026-11-19")
                self.assertEqual(result["date"], "2026-11-18")
                self.assertEqual(result["path"], str(old.resolve()))
                self.assertIn("K5", result["notes"][0])
                self.assertNotEqual(result["path"], str(future.resolve()))
                self.assertIn("2026-11-19", worker.call_args.args[0])
                self.assertEqual(result["source_date"], "2026-11-18")
                make_swap(base, "2026-11-19")
                self.assertEqual(check_swap(root, "2026-11-19", local_only=True)["date"], "2026-11-19")
                self.assertEqual(check_swap(root, "2026-11-19", local_only=True,
                                            eligible_days={"2026-11-18"})["date"], "2026-11-18")
                self.assertEqual(worker.call_count, 1)

    def test_syncs_swap_without_requiring_review_file_and_reuses_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            make_swap(source, "2026-11-18")
            make_swap(source, "2026-11-19")
            make_swap(source, "2026-11-20")

            class FakeSettings:
                def get(self):
                    return {"source_root": str(source)}
                def data_path(self):
                    return root / "archive"

            first = sync_swap(FakeSettings(), "2026-11-19")
            self.assertEqual(first["date"], "2026-11-19")
            archive = root / "archive"
            saved = archive / "2026-11-19" / filename("swap", "2026-11-19")
            original = sha256(saved)
            self.assertTrue(sync_swap(FakeSettings(), "2026-11-19")["reused"])
            make_swap(source, "2026-11-19", columns=VALUATION_COLUMNS[:-1])
            self.assertEqual(sync_swap(FakeSettings(), "2026-11-19")["date"], "2026-11-18")
            make_swap(source, "2026-11-19", rows=[])
            self.assertEqual(sync_swap(FakeSettings(), "2026-11-19")["date"], "2026-11-18")
            self.assertEqual(sha256(saved), original)
            edited = make_swap(source, "2026-11-19", rows=[{"合约编号": "R1"}])
            result = sync_swap(FakeSettings(), "2026-11-19")
            self.assertEqual(sha256(saved), sha256(edited))
            previous = result["files"]["swap"]["previous_version"]
            self.assertEqual(sha256(archive / previous), original)
