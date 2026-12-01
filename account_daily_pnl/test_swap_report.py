from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from .swap_report import VALUATION_COLUMNS, VALUATION_SHEET, check_swap, check_swap_history, sync_swap
from script_making.storage import filename
from shared_data.io import sha256


def make_swap(root, day, value=None, *, rows=None, columns=VALUATION_COLUMNS):
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename("swap", day)
    book = Workbook()
    book.active.title = "收益总览"
    book.active["K5"] = value if value is not None else datetime.fromisoformat(day)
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
                worker.return_value.returncode = 0
                worker.return_value.stdout = json.dumps({"ok": True, "warnings": []})
                def complete(*_args, **_kwargs):
                    make_swap(base, "2026-11-20")
                    return worker.return_value
                worker.side_effect = complete
                discovered, _ = check_swap_history(base, days, retry_days={"2026-11-19"})
                self.assertEqual(json.loads(worker.call_args.kwargs["input"]), ["2026-11-19", "2026-11-20"])
                self.assertEqual(discovered["2026-11-18"], existing)
                self.assertEqual(discovered["2026-11-19"], retry)
                self.assertEqual(set(discovered), set(days))
                check_swap_history(base, days)
                worker.assert_called_once()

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
