import os
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from script_making.storage import ReportError
from shared_data.io import atomic_json
from shared_data.paths import DataPaths

from .baseline import ACCOUNTS, BASE_DAY
from .daily_cache import CACHE_FILENAME, CACHE_VERSION
from .ledger import POSITIONS
from .series import SERIES_FILENAME
from .strategy_pnl import DESK, FIELDS, GROUPS, SETTLED_FIELDS, latest_report, source_reports, summarize
from .strategy_reconciliation import BOOK_NAME, CHART_NAME, publish_strategy, reconcile


def make_report(folder, day, rows):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"D1策略台日报_{day}.xlsx"
    book = Workbook()
    book.active.title = "总表"
    book.active["J5"] = date.fromisoformat(day)
    sheet = book.create_sheet("合约信息")
    sheet.append(["合约估值", None])
    sheet.append([*FIELDS, "合约编号"])
    for row in rows:
        sheet.append([*row, "test-contract"])
    book.save(path)
    book.close()
    return path


class StrategyPnlTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_aggregates_ledger_rows_preserving_start_date_and_etf_subset(self):
        rows = [
            (DESK, "2026-01-05", "IF2612.CFE", "沪深300股指期货", "CNY", 7, -2, -6, 1),
            (DESK, "2026-01-05", "159629.SZ", "１０００ETF", "CNY", 8, 1, 2, 3),
            (DESK, "2026-01-05", "159629.SZ", "1000ETF", "CNY", -3, 0, 0, 0),
            (DESK, "2026-01-06", "510050.SH", "上证50ETF", "CNY", -1, 0, -2, 0),
            (DESK, "2026-01-06", "159593.SZ", "中证A50ETF", "CNY", -4, 0, 10, 0),
            (DESK, "2026-01-06", "600000.SH", "样本个股", "CNY", 12, 0, 1, 0),
            (DESK, "2026-01-06", "T2612.CFE", "国债期货", "CNY", 100, 0, 0, 0),
            ("其他交易对手", "2026-01-06", "600000.SH", "样本个股", "CNY", 100, 0, 0, 0),
        ]
        result = summarize(make_report(self.root, "2026-11-19", rows))
        self.assertEqual(result["desk_rows"], 7)
        self.assertEqual([value["rows"] for value in result["totals"].values()], [1, 4, 1, 3, 1])
        self.assertEqual([Decimal(value["realized"]) for value in result["totals"].values()], [5, 1, 12, 5, -4])
        self.assertEqual([Decimal(value["unrealized"]) for value in result["totals"].values()], [-5, 13, 1, 3, 10])
        self.assertEqual(result["by_start_date"]["2026-01-05"][GROUPS[3]]["rows"], 2)
        self.assertEqual(result["index_etfs"]["上证50"]["rows"], 1)
        self.assertEqual(result["unclassified"][0]["code"], "T2612.CFE")

    def test_blank_required_amount_is_reported(self):
        path = make_report(self.root, "2026-11-19", [
            (DESK, "2026-01-05", "159629.SZ", "1000ETF", "CNY", 1, None, 2, 3),
        ])
        with self.assertRaisesRegex(ReportError, "第 3 行.*已实现利率收益"):
            summarize(path)

    def test_local_and_company_sync_use_newest_readable_day_at_or_before_target(self):
        paths = DataPaths.for_repo(self.root)
        as_of = date(2026, 11, 20)
        share = self.root / "for_jrcx"
        source = share / "OTC-Quant" / "pybct" / "LH" / "D1策略台日报" / "report"
        prior = make_report(source, "2026-11-18", [])
        make_report(source, "2026-11-20", [])
        latest = source / "D1策略台日报_2026-11-19.xlsx"
        with patch.dict(os.environ, {"SCRIPT_MAKING_SOURCE": str(share), "SCRIPT_MAKING_DATA": str(paths.reports)}):
            for directory in (source, None):
                path, _, summary = latest_report(paths, as_of, directory)
                self.assertEqual(path.read_bytes(), prior.read_bytes())
                self.assertEqual(summary["requested_date"], "2026-11-19")
                self.assertEqual(summary["report_date"], "2026-11-18")
            latest.write_bytes(b"corrupt")
            for directory in (source, None):
                _, _, summary = latest_report(paths, as_of, directory)
                self.assertEqual(summary["report_date"], "2026-11-18")
                self.assertTrue(any(day == "2026-11-19" for day, _ in summary["source_checks"]))
            current = make_report(source, "2026-11-19", [])
            self.assertEqual(latest_report(paths, as_of, source)[:2], (current, "local_directory"))
            archived, mode, summary = latest_report(paths, as_of)
            self.assertEqual(mode, "company_archive")
            self.assertEqual(archived.read_bytes(), current.read_bytes())
            self.assertEqual(summary["report_date"], "2026-11-19")
            self.assertEqual(latest_report(paths, as_of)[:2], (archived, "company_archive"))

    def test_overdue_report_in_verified_local_archive_remains_readable_when_sync_fails(self):
        paths = DataPaths.for_repo(self.root)
        archive = paths.reports / "downloads" / "strategy"
        file = make_report(archive / "2026-11-18", "2026-11-18", [])
        as_of = date(2026, 11, 20)
        with patch.dict(os.environ, {"SCRIPT_MAKING_DATA": str(paths.reports)}), \
                patch("account_daily_pnl.strategy_pnl.sync_download", side_effect=ReportError("公盘不可访问")):
            path, _, report = latest_report(paths, as_of)
        self.assertEqual(path, file)
        self.assertEqual(report["report_date"], "2026-11-18")
        self.assertIn("公盘不可访问", report["source_checks"][0][1])

    def test_reconciliation_uses_trading_day_and_year_end_anchors(self):
        from .strategy_pnl import FUTURES, INDEX_ETF, OTHER_ETF, STOCK

        def snapshot(futures, index, other, stock):
            return {"unclassified": 0, "rollover": {"present": [], "settled": []},
                    "totals": {group: {"realized": str(value), "unrealized": "5"}
                               for group, value in zip((FUTURES, INDEX_ETF, OTHER_ETF, STOCK),
                                                       (futures, index, other, stock))}}

        snapshots = {
            "2025-12-29": snapshot(100, 20, 50, 30),
            "2025-12-30": snapshot(110, 22, 51, 28),
            "2025-12-31": snapshot(130, 30, 48, 33),
            "2026-01-05": snapshot(100, 38, 50, 39),
            "2026-01-07": snapshot(150, 44, 47, 48),
        }
        accounts = {"2025-12-31": {"net_pnl": "25", "ytd_net_pnl": "32", "since_baseline_net_pnl": "32"},
                    "2026-01-05": {"net_pnl": "-20", "ytd_net_pnl": "-20", "since_baseline_net_pnl": "12"},
                    "2026-01-07": {"net_pnl": "10", "ytd_net_pnl": "17", "since_baseline_net_pnl": "49"}}
        days = ["2025-12-30", "2025-12-31", "2026-01-05", "2026-01-06", "2026-01-07"]
        _, last_year, first_day, missing, after_gap = reconcile(days, snapshots, accounts)
        self.assertEqual(last_year["annual"]["difference"], 2)
        self.assertEqual(first_day["daily"], first_day["annual"])
        first = first_day["daily"]
        self.assertEqual((first["index_etf"], first["other_etf"], first["etf"]), (8, 2, 10))
        self.assertEqual((first["difference"], first["excel_total"], first["replacement"]), (10, -14, -4))
        self.assertEqual(missing["notes"][0], "缺有效日报 2026-01-06")
        self.assertIsNone(after_gap["daily"]["excel_futures"])
        self.assertEqual(after_gap["daily"]["actual_futures"], 10)
        self.assertEqual(after_gap["annual"]["excel_futures"], 20)
        self.assertEqual(after_gap["annual"]["difference"], -3)
        self.assertEqual(after_gap["annual"]["replacement"], 45)
        self.assertEqual(after_gap["history"]["replacement"], 88)

    def test_cross_year_replay_keeps_settled_history_and_bridges_only_verified_exits(self):
        def write_report(day, positions):
            rows = [(DESK, BASE_DAY, code, "沪深300ETF", "CNY", realized, 0, unrealized, 0)
                    for code, _, realized, unrealized, _ in positions]
            path = make_report(source, day, rows)
            book = load_workbook(path)
            sheet = book["合约信息"]
            exposure_fields = [field for field in SETTLED_FIELDS if field not in FIELDS]
            for index, field in enumerate(exposure_fields, len(FIELDS) + 2):
                sheet.cell(2, index, field)
            for index, (_, contract, _, _, position) in enumerate(positions, 3):
                sheet.cell(index, len(FIELDS) + 1, contract)
                for col in range(len(FIELDS) + 2, len(FIELDS) + 2 + len(exposure_fields)):
                    sheet.cell(index, col, position)
            book.save(path)
            book.close()
            return path

        source = self.root / "source"
        outputs = self.root / "output"
        root = self.root / "data"
        days = ["2025-12-30", "2025-12-31", "2026-01-05", "2026-01-06"]
        old = [("510300.SH", "active", 100, 10, 1), ("510500.SH", "closed", -1200, 0, 0),
               ("510500.SH", "still-reported", 50, 0, 0),
               ("510310.SH", "closed-between", -10, 5, 1)]
        new = [("510300.SH", "active", 105, 14, 1), ("510500.SH", "still-reported", 50, 0, 0)]
        write_report(BASE_DAY, old)
        write_report(days[0], old)
        year_end = write_report(days[1], old)
        write_report(days[2], new)
        write_report(days[3], [("510300.SH", "active", 105, 17, 1), new[1]])
        previous_cache = summarize(year_end)
        atomic_json(root / "strategy_contract_cache.json", {
            "version": previous_cache["schema_version"],
            "days": {days[1]: {"source_sha256": previous_cache["source_sha256"],
                              "totals": previous_cache["totals"], "unclassified": 0}},
        })
        account_amounts = [(0, 0, 0), (4, 4, 4), (7, 7, 11), (3, 10, 14)]
        atomic_json(outputs / SERIES_FILENAME, {"schema_version": 1, "baseline_date": BASE_DAY, "currency": "CNY",
                    "through": days[-1], "rows": [
                        {"trading_date": day, "account_id": account, "net_pnl": str(daily),
                         "ytd_net_pnl": str(annual), "since_baseline_net_pnl": str(history)}
                        for day, (daily, annual, history) in zip(days, account_amounts)
                        for account in (*ACCOUNTS, "total")
                    ]})
        def position(day, account, code, pnl):
            fields = {"交易日": day, "账户": account, "标的": code, "单日盈亏": pnl}
            return [fields.get(label) for label in POSITIONS]

        detail = {
            days[1]: [position(days[1], "5526", "IF2601.CFE", 12)],
            days[2]: [position(days[2], "5526", "IF2601.CFE", -5),
                      position(days[2], "5524", "IF2601.CFE", 100),
                      position(days[2], "5526", "IF2603.CFE", 200)],
        }
        atomic_json(root / CACHE_FILENAME, {"version": CACHE_VERSION, "days": {
            day: {"valuation": {"detail": detail.get(day, [])}} for day in days
        }})
        with patch("account_daily_pnl.charts.write_strategy_chart") as render:
            self.assertEqual(publish_strategy(self.root, root, outputs, days, source_dir=source,
                                              exclude_contract="IF2601.CFE"), days[-1])
        official, scenario = render.call_args_list
        self.assertEqual(official.args[0].name, CHART_NAME)
        self.assertEqual(scenario.args[0].name, "策略台PnL试算_剔除5526_IF2601.CFE.png")
        self.assertEqual(scenario.kwargs["excluded_contract"], "IF2601.CFE")
        self.assertEqual(official.args[1][0]["daily_total"], 21)
        self.assertEqual(scenario.args[1][0]["daily_total"], 26)
        self.assertEqual(scenario.kwargs["latest"]["daily"], official.kwargs["latest"]["daily"])
        self.assertEqual(scenario.kwargs["latest"]["annual"]["replacement"], 32)
        self.assertEqual(scenario.kwargs["latest"]["annual"]["excel_total"],
                         official.kwargs["latest"]["annual"]["excel_total"])
        with (outputs / BOOK_NAME).open("rb") as file:
            book = load_workbook(file, read_only=True, data_only=True)
            try:
                self.assertEqual(book["每日PnL"]["J4"].value, 21)
                self.assertEqual(book["年内累计"]["J5"].value, 27)
                self.assertEqual(book["历史累计"]["J5"].value, 31)
                row = list(book["ETF跨年核对"].values)[1]
                self.assertEqual(row[11:15], (1214, 1, -1200, 14))
            finally:
                book.close()

        year_end.unlink()
        self.assertEqual(publish_strategy(self.root, root, outputs, days, source_dir=source), days[-1])
        with (outputs / BOOK_NAME).open("rb") as file:
            book = load_workbook(file, read_only=True, data_only=True)
            try:
                self.assertEqual(book["年内累计"]["G5"].value, 10)
                self.assertIsNone(book["年内累计"]["J5"].value)
                self.assertIsNone(book["历史累计"]["J5"].value)
                self.assertIn("2025-12-31", list(book["ETF跨年核对"].values)[1][-1])
            finally:
                book.close()

    def test_backfill_checks_only_requested_older_dates(self):
        paths = DataPaths.for_repo(self.root)
        share = self.root / "for_jrcx"
        source = share / "OTC-Quant" / "pybct" / "LH" / "D1策略台日报" / "report"
        for day in ("2025-12-31", "2026-01-05", "2026-11-19"):
            make_report(source, day, [])
        with patch.dict(os.environ, {"SCRIPT_MAKING_SOURCE": str(share), "SCRIPT_MAKING_DATA": str(paths.reports)}):
            archived, notes = source_reports(paths.repo_root, ["2025-12-31", "2026-11-19"], None, False)
            self.assertEqual(set(archived), {"2025-12-31", "2026-11-19"})
            self.assertEqual(notes, [])
