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
from .position_reconciliation import AccountPosition, DIFFERENCE_SHEET, INDEX_5524_SHEET, INDEX_5526_SHEET, SHEET_NAME
from .series import SERIES_FILENAME
from .strategy_pnl import (
    CONFIRMATION_FIELD, DESK, ETF, FIELDS, FUTURES_POSITION_FIELDS, FUTURES_PRICE, GROUPS, SETTLED_FIELDS, SNAPSHOT_VERSION,
    futures_position,
    latest_report, source_reports, summarize,
)
from .strategy_reconciliation import BOOK_NAME, publish_strategy, reconcile


def make_report(folder, day, rows, *, confirmations=None):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"D1策略台日报_{day}.xlsx"
    book = Workbook()
    book.active.title = "总表"
    book.active["J5"] = date.fromisoformat(day)
    sheet = book.create_sheet("合约信息")
    sheet.append(["合约估值", None])
    sheet.append([*FIELDS, "合约编号", CONFIRMATION_FIELD])
    for i, row in enumerate(rows):
        confirmation = confirmations[i] if confirmations is not None else "DOB-test"
        sheet.append([*row, "test-contract", confirmation])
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
        excluded = (DESK, "2026-01-06", "159629.SZ", "1000ETF", "CNY", 500, 0, 100, 0)
        confirmations = ["DOB-test"] * len(rows) + ["CLB-test", "OTHER-DOB", None]
        result = summarize(make_report(self.root, "2026-11-19", [*rows, excluded, excluded, excluded],
                                       confirmations=confirmations))
        self.assertEqual(result["confirmation_prefix"], "DOB")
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
                patch("account_daily_pnl.strategy_pnl.check_strategy_download", side_effect=ReportError("公盘不可访问")):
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
            confirmations = ["CLB-test" if name == "clb" else "DOB-test" for _, name, _, _, _ in positions]
            path = make_report(source, day, rows, confirmations=confirmations)
            book = load_workbook(path)
            sheet = book["合约信息"]
            exposure_fields = [field for field in SETTLED_FIELDS if field not in FIELDS]
            for index, field in enumerate(exposure_fields, len(FIELDS) + 3):
                sheet.cell(2, index, field)
            for index, (_, contract, _, _, position) in enumerate(positions, 3):
                sheet.cell(index, len(FIELDS) + 1, contract)
                for col in range(len(FIELDS) + 3, len(FIELDS) + 3 + len(exposure_fields)):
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
               ("510310.SH", "closed-between", -10, 5, 1),
               ("510500.SH", "clb", 5000, 0, 0)]
        new = [("510300.SH", "active", 105, 14, 1), ("510500.SH", "still-reported", 50, 0, 0)]
        write_report(BASE_DAY, old)
        old_day = write_report(days[0], old)
        year_end = write_report(days[1], old)
        write_report(days[2], new)
        write_report(days[3], [("510300.SH", "active", 105, 17, 1), new[1]])
        previous_cache = summarize(old_day)
        totals = previous_cache["totals"]
        totals[ETF]["realized"] = str(Decimal(totals[ETF]["realized"]) + 5000)
        atomic_json(root / "strategy_contract_cache.json", {
            "version": SNAPSHOT_VERSION - 1,
            "days": {days[0]: {"source_sha256": previous_cache["source_sha256"],
                              "totals": totals, "unclassified": 0}},
        })
        account_amounts = [(0, 0, 0), (4, 4, 4), (7, 7, 11), (3, 10, 14)]
        atomic_json(outputs / SERIES_FILENAME, {"schema_version": 1, "baseline_date": BASE_DAY, "currency": "CNY",
                    "through": days[-1], "rows": [
                        {"trading_date": day, "account_id": account, "net_pnl": str(daily),
                         "ytd_net_pnl": str(annual), "since_baseline_net_pnl": str(history)}
                        for day, (daily, annual, history) in zip(days, account_amounts)
                        for account in (*ACCOUNTS, "total")
                    ]})
        self.assertEqual(publish_strategy(self.root, root, outputs, days, source_dir=source), days[-1])
        with (outputs / BOOK_NAME).open("rb") as file:
            book = load_workbook(file, read_only=True, data_only=True)
            try:
                self.assertEqual(book["每日PnL"]["J2"].value, 0)
                self.assertEqual(book["每日PnL"]["J4"].value, 21)
                self.assertEqual(book["年内累计"]["J5"].value, 27)
                self.assertEqual(book["历史累计"]["J5"].value, 31)
                row = list(book["ETF跨年核对"].values)[1]
                self.assertEqual(row[11:15], (1214, 1, -1200, 14))
                self.assertIn("DOB", book["计算口径"]["B2"].value)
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

    def test_daily_positions_sheet_compares_contracts_and_groups_exposure(self):
        days = ["2026-11-18", "2026-11-19", "2026-11-20"]
        source, outputs = self.root / "source", self.root / "outputs"
        for day in (days[0], days[2]):
            source_row = (DESK, day, "IF2612.CFE", "沪深300股指期货", "CNY", 0, 0, 0, 0)
            path = make_report(source, day, [source_row, source_row, source_row],
                               confirmations=["DOB-1", "DOB-2", "CLB-1"])
            with path.open("rb") as file:
                book = load_workbook(file)
            sheet = book["合约信息"]
            for col, field in enumerate(FUTURES_POSITION_FIELDS, len(FIELDS) + 3):
                sheet.cell(2, col, field)
            for number, values in enumerate((("空头", 1, 300, 1200000), ("空头", 300, 1, 1200000),
                                            ("多头", 20, 300, 24000000)), 3):
                for col, value in enumerate(values, len(FIELDS) + 3):
                    sheet.cell(number, col, value)
            book.save(path)
            book.close()
        atomic_json(outputs / SERIES_FILENAME, {
            "schema_version": 1, "baseline_date": BASE_DAY, "currency": "CNY", "through": days[-1],
            "rows": [{"trading_date": day, "account_id": account, "net_pnl": "0", "ytd_net_pnl": "0"}
                     for day in days for account in (*ACCOUNTS, "total")],
        })
        positions = {day: {"5526": {"IF2612.CFE": AccountPosition(0, 3, 0, 3600000, 300, None, None),
                                    "IC2612.CFE": AccountPosition(1, 0, 1000000, 0, 200, None, None)},
                           "5524": {"IF2612.CFE": AccountPosition(1, 1, 1200000, 1200000, 300, -100, 80)}}
                     for day in days}
        swap = {day: {"000300.SH": {"name": "沪深300", "空头": ["600", "2500000", "2300000", "-400"],
                                   "多头": ["500", "2000000", "2100000", "200"]},
                      "921446.CSI": {"name": "专用标的", "空头": ["25", "250000", "300000", "-5"],
                                     "多头": ["50", "500000", "600000", "60"]}} for day in days[:2]}
        self.assertEqual(publish_strategy(self.root, self.root, outputs, days, source_dir=source,
                                          account_positions=positions, swap_exposure=swap, chart_start=days[1]), days[-1])
        book = load_workbook(outputs / BOOK_NAME)
        try:
            sheet = book[SHEET_NAME]
            self.assertEqual(len(sheet._charts), 12)
            chart_dates = {r[0].date().isoformat() for r in sheet.values if hasattr(r[0], "date")}
            self.assertEqual(chart_dates, set(days[1:]))
            self.assertTrue(all(chart.display_blanks == "gap" for chart in sheet._charts))
            contracts = [row for row in book[DIFFERENCE_SHEET].values if row[1] == "IF2612.CFE"]
            self.assertEqual(contracts[0][3:9], (-2, -3, -1, -2400000, -3600000, -1200000))
            self.assertEqual(contracts[1][3:9], (None, -3, None, None, -3600000, None))
            totals = [row for row in book[INDEX_5526_SHEET].values if row[1] == "合计"]
            self.assertEqual(totals[0][2:5], (-2400000, -2600000, -200000))
            self.assertEqual(totals[1][2:5], (None, -2600000, None))
            data = list(book[INDEX_5524_SHEET].values)
            short = [row for row in data if row[1] == "000300.SH" and row[3] == "空头"]
            self.assertEqual(short[1][4:15], (-600, -1, -300, -900, -2500000, -2300000, -1200000,
                                            -3500000, -400, 80, -320))
            self.assertIsNone(short[2][11])
            sums = [row for row in data if row[1:4] == ("汇总", "全部指数", "净额")]
            self.assertEqual(sums[1][11:15], (100000, -145, -20, -165))
            self.assertIsNone(sums[0][14])
            self.assertTrue(all(value is None for value in sums[1][4:8]))
            rows = list(sheet.values)
            chart_data = next(i for i, row in enumerate(rows) if row[0] == "5526 · 沪深300净名本")
            self.assertEqual(rows[chart_data + 2][1:4], (None, -360, None))
            self.assertEqual(rows[chart_data + 3][1:4], (-240, -360, -120))
        finally:
            book.close()

    def test_strategy_position_quantity_and_mark_can_be_read_independently(self):
        fields = (*FUTURES_POSITION_FIELDS, FUTURES_PRICE)
        columns = dict(zip(fields, range(len(fields))))
        self.assertEqual(futures_position("IF2612.CFE", ("空头", 3, 300, None, 4000), columns),
                         (-3, -3600000))
        self.assertEqual(futures_position("IF2612.CFE", ("空头", None, None, 3600000, None), columns),
                         (None, -3600000))
        self.assertEqual(futures_position("IF2612.CFE", ("多头", 3, 300, None, None), columns), (3, None))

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
