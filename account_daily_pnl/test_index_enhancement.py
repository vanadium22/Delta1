from decimal import Decimal
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from shared_data.io import atomic_json, sha256

from .baseline import BASE_DAY
from .index_enhancement import (
    CHART_NAME, HISTORY_CHART_NAME, REVISION_COLUMNS,
    period_comparison, publish_index_enhancement, read_archived_snapshot, read_snapshot,
)
from .index_positions import INDEX_QUOTE_FIELDS, MARKET, POSITION_FIELDS, daily_index_exposure, snapshot_positions
from .position_reconciliation import AccountPosition
from .reporting import profit_views
from .series import SERIES_FILENAME
from .swap_report import EARNINGS_COLUMNS, SETTLEMENT_CURRENCY, VALUATION_COLUMNS, ReportError
from .test_swap_report import make_swap


def row(contract, code, side="空头", rate="支付", *, name="指数", desk="客户", values=(1, -2, 5, -1),
        ccy="CNY", quantity=10):
    return {"合约编号": contract, "标的物代码": code, "标的物名称": name, "交易对手名称": desk,
            "我方资产方向": side, "我方利率方向": rate, "交易货币": ccy, "标的名义数量": quantity,
            "标的名义本金额": quantity * 100, **dict(zip(EARNINGS_COLUMNS, values))}


class IndexEnhancementTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def report(self, day, rows, *, columns=VALUATION_COLUMNS):
        path = make_swap(self.root, day, rows=rows, columns=columns)
        return {"date": day, "requested_date": day, "source_date": day, "path": str(path),
                "sha256": sha256(path), "notes": []}

    def test_filter_signs_duplicates_and_incomplete_fields(self):
        short = row("A", "000852.SH", desk="量化策略交易台1")
        hedge = row("H", "921446.CSI", "多头", "收取", desk="量化策略交易台２", values=(2, 3, -4, 5))
        future = row("IF", "IF2609.CFE", "多头", "收取", desk="量化策略交易台２", values=(10, 20, 30, 40))
        partial = row("P", "000905.SH", values=(4, None, 11, -2))
        rows = [short, short, hedge, future, partial, row("E", "510500.SH", name="中证500ETF"),
                row("F", "000300.SH", "多头", "收取", desk="量化交易台1组合"),
                row("G", "000300.SH", "多头", "支付", desk="量化交易台1")]
        result, positions = read_snapshot(self.report("2026-11-24", rows))
        self.assertEqual(result["rows"], {"customer": 2, "otc_hedge": 2})
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["internal_customer_rows"], 1)
        self.assertEqual(result["hedge_outside_indexes"], 2)
        self.assertEqual(result["amounts"]["customer"], ["5.00", None, "16.00", "-3.00"])
        self.assertEqual(result["amounts"]["otc_hedge"], ["12.00", "23.00", "26.00", "45.00"])
        self.assertEqual(result["amounts"]["otc_total"], ["17.00", None, "42.00", "42.00"])
        self.assertEqual(positions["IF", "IF2609.CFE"][0], "otc_hedge")
        self.assertIn(("IF", "IF2609.CFE"), snapshot_positions(result, {}))
        self.assertIsNone(result["totals"]["otc_total"])
        self.assertIn("已实现利率收益", result["issues"][0])
        rows.append({**short, EARNINGS_COLUMNS[0]: 100})
        with self.assertRaisesRegex(ReportError, "重复且内容不同"):
            read_snapshot(self.report("2026-11-24", rows))

    def test_all_four_settlement_fields_and_separate_settlement_currency(self):
        position = {**row("A", "000852.SH", ccy="USD", values=(14, -4, -2, 7)), SETTLEMENT_CURRENCY: "CNY"}
        columns = (*VALUATION_COLUMNS, SETTLEMENT_CURRENCY, "待实现预付金返息")
        value, _ = read_snapshot(self.report("2026-11-24", [{**position, "待实现预付金返息": 999}], columns=columns))
        self.assertEqual(value["amounts"]["customer"], ["14.00", "-4.00", "-2.00", "7.00"])
        self.assertEqual(value["totals"]["customer"], "15.00")
        invalid = {**position, SETTLEMENT_CURRENCY: "USD"}
        value, _ = read_snapshot(self.report("2026-11-24", [invalid], columns=columns))
        self.assertIsNone(value["totals"]["customer"])

    def test_rebuild_pre_hedge_cache_and_deduplicate_futures(self):
        day = "2026-11-24"
        future = row("F", "IM2612.CFE", "空头", "收取")
        strategy = row("DOB", "IM2612.CFE", "多头", "支付", desk="策略部交易台")
        source = self.report(day, [future, future, strategy, row("S", "921446.CSI"),
                                   row("U", "399001.SZ"),
                                   row("L", "921446.CSI", "多头", "收取", desk="量化交易台1")])
        path = Path(source["path"])
        cache = self.root / "cache"
        cached = cache / f"{day}.json"
        read_archived_snapshot(path, day, cache)
        saved = json.loads(cached.read_text(encoding="utf-8"))
        saved["version"] = 6
        saved["positions"] = []
        atomic_json(cached, saved)
        updated, records = read_archived_snapshot(path, day, cache)
        self.assertEqual(updated["rows"], {"customer": 1, "otc_hedge": 2})
        self.assertEqual(updated["duplicates"], 1)
        self.assertEqual(records["F", "IM2612.CFE"][0], "otc_hedge")
        self.assertEqual(records["S", "921446.CSI"][0], "customer")
        self.assertIsNone(records["U", "399001.SZ"][0])
        self.assertIsNone(records["DOB", "IM2612.CFE"][0])
        self.assertNotIn(("DOB", "IM2612.CFE"), snapshot_positions(updated, {}))
        self.assertEqual(snapshot_positions(updated, {})["F", "IM2612.CFE"][1], "空头")
        with patch("account_daily_pnl.index_enhancement.read_snapshot", side_effect=AssertionError):
            self.assertEqual(read_archived_snapshot(path, day, cache)[0], updated)

    def test_offset_notional_keeps_actual_spread_once(self):
        code = "IF2703.CFE"
        columns = (*VALUATION_COLUMNS, *POSITION_FIELDS)
        def future(key, side, balance, desk="客户"):
            return {**row(key, code, side, "收取", quantity=1, values=(0, 0, balance, 0), desk=desk),
                    "标的乘数": 300, MARKET: 900000}
        before = read_snapshot(self.report("2026-12-14", [future("H", "空头", 115)], columns=columns))
        hedge = future("H", "空头", 25)
        after = read_snapshot(self.report("2026-12-15", [
            hedge, hedge, future("DOB", "多头", 700, "策略部交易台")], columns=columns))
        daily = period_comparison(after[0], before[0], after[1], before[1], rollover_positions=None, account_value=94)
        self.assertEqual(daily["pnl"]["otc_hedge"], "-90.00")
        self.assertEqual(daily["pnl"]["business_total"], "4.00")

    def test_uses_most_recent_common_day_with_complete_otc_and_real_account_zero(self):
        sample = row("A", "000852.SH")
        hedge = row("H", "000852.SH", "多头", "收取", desk="量化交易台1", values=(0, 0, 50, -10))
        earlier = {**hedge, EARNINGS_COLUMNS[2]: 40}
        latest = self.report("2027-11-23", [sample, hedge])
        incomplete = self.report("2027-11-22", [sample, {**hedge, EARNINGS_COLUMNS[2]: None}])
        common = self.report("2027-11-19", [sample, hedge])
        previous = self.report("2027-11-18", [sample, earlier])
        year_end = self.report("2026-12-31", [sample, {**earlier, EARNINGS_COLUMNS[2]: 30}])
        first = self.report("2027-01-04", [sample, earlier])
        rows = []
        for day in (common["date"], incomplete["date"], latest["date"]):
            for account in ("2602", "5526", "5524", "total"):
                net = None if day == latest["date"] else "0.00"
                rows.append({"trading_date": day, "account_id": account, "net_pnl": net,
                             "ytd_net_pnl": "-3.00" if net is not None else None,
                             "status": "缺少价格" if net is None else "", "pnl_source": "成交估值" if net else None})
        series = {"schema_version": 1, "baseline_date": BASE_DAY, "currency": "CNY", "through": latest["date"], "rows": rows}
        atomic_json(self.root / SERIES_FILENAME, series)
        paths = {source["date"]: Path(source["path"]) for source in (incomplete, common, previous, year_end, first, latest)}
        days = sorted(paths)
        cache = self.root / "cache"
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])) as checked:
            report = publish_index_enhancement(self.root, self.root, latest, calendar_days=days, cache_root=cache)
        self.assertEqual(checked.call_args.args[1][:2], [year_end["date"], first["date"]])
        self.assertEqual(report["otc"]["date"], latest["date"])
        self.assertEqual(report["common_otc"]["date"], common["date"])
        self.assertIsNone(report["interval_baseline"])
        self.assertEqual(report["account"]["same_day"]["net_pnl"], "0.00")
        self.assertIsNone(report["account"]["latest"]["net_pnl"])
        daily = report["comparison"]["daily"]
        self.assertEqual(daily["pnl"]["all_hedges"], "10.00")
        self.assertEqual(daily["anchor"]["sha256"], previous["sha256"])
        annual = report["comparison"]["ytd"]
        self.assertEqual(annual["pnl"]["otc_hedge"], "20.00")
        self.assertEqual(annual["pnl"]["on_exchange_hedge"], "-3.00")
        self.assertEqual(annual["pnl"]["all_hedges"], "17.00")
        self.assertEqual([entry["daily"]["business_total"] for entry in report["timeline"]],
                         [None, None, "10.00", None, None])
        self.assertEqual(report["history_sources"][previous["date"]]["sha256"], previous["sha256"])
        self.assertEqual((self.root / CHART_NAME).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

        rows[-2]["ytd_net_pnl"] = "-2.00"
        atomic_json(self.root / SERIES_FILENAME, series)
        with (patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])),
              patch("account_daily_pnl.index_enhancement.read_snapshot") as parse):
            new = publish_index_enhancement(self.root, self.root, latest, calendar_days=days, cache_root=cache)
        parse.assert_not_called()
        self.assertEqual(new["comparison"]["date"], latest["date"])
        self.assertIsNone(new["comparison"]["daily"]["pnl"]["business_total"])
        self.assertEqual(new["comparison"]["ytd"]["pnl"]["business_total"], "18.00")

    def test_december_fourteenth_charts_run_from_prior_close_and_keep_lagging_dates(self):
        days = ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17",
                "2026-12-18", "2026-12-21"]
        columns = (*VALUATION_COLUMNS, *POSITION_FIELDS, *INDEX_QUOTE_FIELDS)
        reports = []
        for i, day in enumerate(days[:5]):
            quote = {"行情获取日期": day, "标的估值价格": 6000, "标的乘数": 1}
            short = {**row("S", "000905.SH", values=(0, 0, 50 + 10 * i, 0)), **quote, MARKET: 600000}
            long = {**row("L", "000905.SH", "多头", "收取", desk="量化交易台1", values=(0, 0, 10 + 4 * i, 0)),
                    **quote, MARKET: 500000}
            reports.append(self.report(day, [short, long], columns=columns))
        latest = reports[-1]
        paths = {report["date"]: Path(report["path"]) for report in reports}
        older = self.report("2026-11-27", [])
        paths[older["date"]] = Path(older["path"])
        through = days[-2]
        atomic_json(self.root / SERIES_FILENAME, {
            "schema_version": 1, "baseline_date": BASE_DAY, "currency": "CNY", "through": through,
            "rows": [{"trading_date": day, "account_id": account, "net_pnl": "6"}
                     for day in days[:-1] for account in ("2602", "5526", "5524", "total")],
        })
        exchange = {"IC2612.CFE": AccountPosition(1, 0, 75000, 0, 200, 6, 0)}
        positions = {day: {"5524": exchange} for day in days[:-1]}
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])) as check:
            report = publish_index_enhancement(self.root, self.root, latest, calendar_days=[older["date"], *days],
                                               account_positions=positions)
        self.assertEqual(set(check.call_args.args[1]), set(days[:5]))
        self.assertNotIn(older["date"], report["history_sources"])
        self.assertEqual(report["coverage"]["opening_date"], days[0])
        self.assertEqual(report["timeline"][0]["daily"]["business_total"], "20.00")
        self.assertEqual(report["timeline"][0]["interval"]["business_total"], "20.00")
        reporting = report["reporting"]
        self.assertEqual(reporting["sources_through"], {"account": through, "swap": latest["date"]})
        self.assertEqual(reporting["start"], "2026-12-14")
        for scope in ("annual", "history"):
            view = reporting["profit"][scope]
            self.assertEqual(view["latest"], "2026-12-17")
            self.assertEqual([row["day"] for row in view["rows"]], days[1:])
            self.assertEqual([row["daily"] for row in view["rows"]], ["20.00"] * 4 + [None, None])
            self.assertEqual([row["cumulative"] for row in view["rows"]],
                             ["20.00", "40.00", "60.00", "80.00", None, None])
        ratio_chart = reporting["exposure"]
        self.assertEqual(ratio_chart["latest"], "2026-12-17")
        self.assertEqual(ratio_chart["rows"][3], {"day": "2026-12-17", "net": "-25000", "index_mark": "1200000",
                                                 "single_side": "600000", "size": "587500",
                                                 "ratio": str(Decimal(-25000) / Decimal(600000))})
        self.assertTrue(all(row["ratio"] is None for row in ratio_chart["rows"][-2:]))
        annual_image = (self.root / CHART_NAME).read_bytes()
        history_image = (self.root / HISTORY_CHART_NAME).read_bytes()
        for image in (annual_image, history_image):
            self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(int.from_bytes(annual_image[20:24], "big"), int.from_bytes(history_image[20:24], "big"))
        self.assertFalse((self.root / "5524敞口占比.png").exists())

    def test_exposure_chart_draws_market_bars_and_one_ratio_line(self):
        from .business_charts import EXPOSURE_BAR, draw_index_exposure, y_axis

        rows = [
            {"day": "2026-12-01", "net": 25000, "index_mark": 200000, "single_side": 100000, "ratio": Decimal("0.25")},
            {"day": "2026-12-02", "net": -50000, "index_mark": 80000, "single_side": 500000, "ratio": Decimal("-0.1")},
            {"day": "2026-12-03", "net": 50000, "index_mark": 20000, "single_side": 0, "ratio": None},
            {"day": "2026-12-04", "net": None, "index_mark": 20000, "single_side": None, "ratio": None},
        ]
        canvas = Mock()
        with (patch("account_daily_pnl.business_charts.y_axis", wraps=y_axis) as axes,
              patch("account_daily_pnl.business_charts.curve") as line):
            draw_index_exposure(canvas, rows)
        self.assertEqual(axes.call_args.args[1], [2.5, -5, 5, None])
        self.assertEqual(axes.call_args.kwargs, {"secondary": [25, -10, None, None], "secondary_suffix": "%"})
        line.assert_called_once()
        self.assertEqual(line.call_args.args[2], [25, -10, None, None])
        self.assertEqual(sum(call.args[-1] == EXPOSURE_BAR for call in canvas.fill.call_args_list), 4)
        self.assertTrue(any(call.args[2] == "2026-12-03 日终" for call in canvas.text.call_args_list))

    def test_annual_profit_restarts_at_year_boundary_and_history_keeps_unfilled_gap(self):
        days = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-31", "2027-01-04"]
        views = profit_views(days, "2026-12-01", {days[0]: 400, days[1]: 10, days[3]: -12, days[4]: 3},
                             {days[1]: 4, days[2]: 0, days[3]: -1, days[4]: -2})
        annual_start, annual = views["annual"]
        history_start, history = views["history"]
        self.assertEqual((annual_start, history_start), ("2027-01-01", "2026-12-01"))
        self.assertEqual([(row["daily"], row["cumulative"], row["cumulative_difference"]) for row in annual],
                         [(3, 3, -2)])
        self.assertEqual([(row["daily"], row["cumulative"], row["cumulative_difference"]) for row in history],
                         [(10, 10, 4), (None, None, 4), (-12, None, 3), (3, None, 1)])

    def test_custom_history_keeps_missing_opening_and_daily_dates_blank(self):
        days = ["2025-12-31", "2026-01-05", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06",
                "2026-03-09", "2026-03-10"]

        def workbook(day, customer, hedge):
            return self.report(day, [row("A", "000852.SH", values=(0, 0, customer, 0)),
                                     row("H", "000852.SH", "多头", "收取", desk="量化交易台1", values=(hedge, 0, 0, 0))])

        older = workbook(days[1], -1000, 0)
        base = workbook(days[3], 100, -20)
        first_gain = workbook(days[4], 130, -25)
        after_gap = workbook(days[6], 170, -35)
        latest = workbook(days[7], 200, -40)
        paths = {source["date"]: Path(source["path"]) for source in (older, base, first_gain, after_gap, latest)}
        account_days = zip(days[3:], (3, 12, None, 13, 1), (100, 112, None, 140, 141),
                           ("成交估值", "成交估值", None, "成交估值", "结算权益差"))
        rows = [{"trading_date": day, "account_id": account, "net_pnl": str(daily) if daily is not None else None,
                 "ytd_net_pnl": str(ytd) if ytd is not None else None, "ytd_pnl_source": source, "pnl_source": source,
                 "status": ""} for day, daily, ytd, source in account_days for account in ("2602", "5526", "5524", "total")]
        atomic_json(self.root / SERIES_FILENAME, {"schema_version": 1, "baseline_date": BASE_DAY,
                                                 "currency": "CNY", "through": latest["date"], "rows": rows})
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])) as checked:
            report = publish_index_enhancement(self.root, self.root, latest, calendar_days=days, chart_start=days[3])
        self.assertEqual(set(checked.call_args.args[1]), set(days[2:]))
        self.assertEqual(report["interval_baseline"]["sha256"], base["sha256"])
        self.assertNotIn(older["date"], report["history_sources"])
        self.assertEqual(report["coverage"]["missing_reports"], [days[2], days[5]])
        timeline = report["timeline"]
        self.assertEqual([entry["date"] for entry in timeline], days[3:])
        self.assertIsNone(timeline[0]["daily"]["business_total"])
        self.assertEqual([entry["daily"]["business_total"] for entry in timeline], [None, "37.00", None, None, "26.00"])
        self.assertEqual([entry["interval"]["business_total"] for entry in timeline], ["0.00", "37.00", None, "95.00", None])
        self.assertTrue(all(entry["ytd"]["business_total"] is None for entry in timeline))
        self.assertIsNone(report["comparison"]["interval"]["pnl"]["on_exchange_hedge"])

    def test_all_hedges_requires_valid_period_and_handles_year_end_exit(self):
        old = row("R", "000852.SH", "多头", "收取", desk="量化交易台1", values=(90, -5, 0, 0), quantity=0)
        carry = row("A", "000852.SH", "多头", "收取", desk="量化交易台1", values=(10, 0, 20, 0))
        close, old_positions = read_snapshot(self.report("2025-12-31", [old, carry]))
        open_year, new_positions = read_snapshot(self.report("2026-01-05", [{**carry, EARNINGS_COLUMNS[2]: 15}]))
        result = period_comparison(open_year, close, new_positions, old_positions,
                                   rollover_positions=new_positions, account_value="-3.50")
        self.assertEqual(result["pnl"]["otc_hedge"], "-5.00")
        self.assertEqual(result["pnl"]["all_hedges"], "-8.50")
        self.assertEqual(result["pnl"]["business_total"], "-8.50")
        self.assertEqual(result["rollover_adjustments"]["otc_hedge"], "85.00")
        bad = period_comparison(open_year, close, new_positions, old_positions,
                                rollover_positions=None, account_value="-3.50")
        self.assertIsNone(bad["pnl"]["all_hedges"])
        partial = period_comparison(open_year, close, new_positions, old_positions,
                                    rollover_positions=new_positions, account_value=None)
        self.assertIsNone(partial["pnl"]["all_hedges"])

    def test_interval_rolls_past_settled_exit_and_preserves_unverified_gap(self):
        dates = ["2026-03-04", "2026-04-07", "2026-04-08", "2026-04-09", "2026-04-10"]
        desk = "量化策略交易台1"
        first_hedge = row("H", "000852.SH", "多头", "收取", desk=desk, values=(0, 0, 50, 0))
        closed = row("H", "000852.SH", "多头", "收取", desk=desk, values=(29, 0, 0, 0), quantity=0)
        base = self.report(dates[0], [row("C", "000852.SH", values=(0, 0, 100, 0)), first_hedge,
                                      row("R", "000852.SH", "多头", "收取", desk=desk, values=(0, 0, 20, 0))])
        eod = self.report(dates[1], [row("C", "000852.SH", values=(0, 0, 110, 0)), closed,
                                     row("R", "000852.SH", "多头", "收取", desk=desk, values=(0, 0, 22, 0))])
        after_close = self.report(dates[2], [row("C", "000852.SH", values=(0, 0, 120, 0)),
                                             row("R", "000852.SH", "多头", "收取", desk=desk, values=(0, 0, 25, 0))])
        reappearing = self.report(dates[3], [row("C", "000852.SH", values=(0, 0, 130, 0)), closed,
                                             row("R", "000852.SH", "多头", "收取", desk=desk, values=(0, 0, 26, 0))])
        unresolved = self.report(dates[4], [row("C", "000852.SH", values=(0, 0, 140, 0))])
        paths = {source["date"]: Path(source["path"]) for source in (base, eod, after_close, reappearing, unresolved)}
        net_values = (0, 5, 3, 2, 1)
        rows = [{"trading_date": day, "account_id": account, "net_pnl": str(net), "ytd_net_pnl": None,
                 "pnl_source": "成交估值", "status": ""} for day, net in zip(dates, net_values)
                for account in ("2602", "5526", "5524", "total")]
        atomic_json(self.root / SERIES_FILENAME, {"schema_version": 1, "baseline_date": BASE_DAY,
                                                 "currency": "CNY", "through": dates[-1], "rows": rows})
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])):
            report = publish_index_enhancement(self.root, self.root, unresolved, calendar_days=dates, chart_start=dates[0])

        after = report["timeline"][2]
        self.assertEqual(after["interval_otc_anchor_dates"]["otc_hedge"], dates[1])
        self.assertEqual(after["daily"]["business_total"], "16.00")
        self.assertEqual(after["interval"]["otc_hedge"], "-16.00")
        self.assertEqual(after["interval"]["business_total"], "12.00")
        self.assertEqual(report["timeline"][3]["daily"]["business_total"], "13.00")
        self.assertEqual(report["timeline"][3]["interval"]["business_total"], "25.00")
        self.assertEqual(report["comparison"]["interval"]["pnl"]["customer"], "40.00")
        self.assertIsNone(report["comparison"]["interval"]["pnl"]["business_total"])
        self.assertIn("合约待核", report["comparison"]["interval"]["notes"][0])

    def direction_history(self, *, changes=None, account_through=None):
        days = ["2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26"]
        columns = tuple(dict.fromkeys((*VALUATION_COLUMNS, *REVISION_COLUMNS, MARKET)))
        base = row("BASE", "000905.SH", values=(0, 0, 100, 0))
        sources = [self.report(days[0], [base], columns=columns)]
        for day, side, rate, price, coupon, accrual in (
            (days[1], "多头", "收取", 100.1, 10, 10),
            (days[2], "多头", "收取", 101, 10, 20),
            (days[3], "空头", "支付", 99, -10, -30),
            (days[4], "空头", "支付", 98, -10, -40),
        ):
            asset = round((price - 100) * (10 if side == "多头" else -10), 2)
            trade = row("RESTATED", "000852.SH", side, rate, values=(0, 0, asset, accrual))
            trade.update({"交易确认书编号": "CONFIRM-1", "交易簿": "BOOK", "交易达成日": days[1], "起始日": days[1],
                          "期末观察日": "2027-11-23", "期初名义数量": 10, "期初名义本金额": 1000, "标的乘数": 1,
                          "标的期初价格": 100, "标的估值价格": price, "当日平仓/结算数量": 0,
                          "当日平仓名义本金额": 0, "当日利率收益": coupon, MARKET: price * 10})
            trade.update((changes or {}).get(day, {}))
            sources.append(self.report(day, [base, trade], columns=columns))
        through = account_through or days[-1]
        rows = [{"trading_date": day, "account_id": account, "net_pnl": "5.00", "ytd_net_pnl": None,
                 "pnl_source": "成交估值", "status": ""} for day in days if day <= through
                for account in ("2602", "5526", "5524", "total")]
        atomic_json(self.root / SERIES_FILENAME, {"schema_version": 1, "baseline_date": BASE_DAY,
                                                 "currency": "CNY", "through": through, "rows": rows})
        paths = {day: Path(source["path"]) for day, source in zip(days, sources)}
        return days, sources, paths

    def test_direction_correction_restates_each_historical_day_and_reuses_cached_evidence(self):
        from .contract_audit import ContractAudit

        days, sources, paths = self.direction_history()
        cache = self.root / "cache"
        audit = ContractAudit(days[:3], days[2])
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])):
            report = publish_index_enhancement(self.root, self.root, sources[-1], calendar_days=days, cache_root=cache,
                                               chart_start=days[1], contract_audit=audit)
            with patch("account_daily_pnl.index_enhancement.read_revision_rows") as read:
                rerun = publish_index_enhancement(self.root, self.root, sources[-1], calendar_days=days, cache_root=cache,
                                                  chart_start=days[1])
            read.assert_not_called()
        self.assertEqual([entry["daily"]["customer"] for entry in report["timeline"]],
                         ["-11.00", "-19.00", "10.00", "0.00"])
        self.assertEqual([entry["interval"]["business_total"] for entry in report["timeline"]],
                         ["-6.00", "-20.00", "-5.00", "0.00"])
        self.assertEqual(rerun["direction_revisions"], report["direction_revisions"])
        self.assertEqual(rerun["exposure_by_day"], report["exposure_by_day"])
        short = report["exposure_by_day"][days[1]]["000852.SH"]["空头"]
        self.assertEqual([float(value) for value in short], [10, 1000, 1001, -11])
        self.assertEqual(rerun["comparison"], report["comparison"])
        self.assertEqual([(item["date"], item["correction_date"], item["row"], item["correction_row"])
                          for item in report["direction_revisions"]], [(day, days[3], 4, 4) for day in days[1:3]])
        self.assertEqual(report["history_sources"][days[1]]["sha256"], sha256(paths[days[1]]))
        tables = {name: (columns, rows) for name, columns, rows in audit.tables(report["history_sources"], cache / "audit")}
        cols, raw = tables["指增合约原表"]
        source = next(r for r in raw if r[0].isoformat() == days[2] and r[cols.index("合约编号")] == "RESTATED")
        self.assertEqual(source[cols.index("我方资产方向")], "多头")
        self.assertEqual({r[0].isoformat() for r in raw}, {days[2]})
        _, calculated = tables["指增合约计算"]
        revised = next(r for r in calculated if r[0].isoformat() == days[2] and r[3] == "RESTATED")
        self.assertEqual((revised[6:10], revised[10:14], revised[18]),
                         (("空头", "支付", 10, -19), (0, 0, -9, -10), date.fromisoformat(days[3])))
        self.assertEqual(revised[16:18], (4, 4))

    def test_all_indexes_require_matching_asset_and_rate_directions(self):
        columns = (*VALUATION_COLUMNS, *POSITION_FIELDS)
        short = {**row("S", "921446.CSI", values=(0, 0, -30, -4)), "标的乘数": 1, MARKET: 1100}
        long = {**row("L", "921446.CSI", "多头", "收取", values=(0, 0, 25, -5)), "标的乘数": 1, MARKET: 1100}
        wrong_side = [
            {**long, "合约编号": "WRONG-LONG", "我方利率方向": "支付"},
            {**short, "合约编号": "WRONG-SHORT", "我方利率方向": "收取"},
            {**short, "合约编号": "MISSING-RATE", "我方利率方向": None},
        ]
        stock = {**row("STOCK", "000001.SZ"), "标的乘数": 1, MARKET: 1100}
        future = {**row("F", "IM2612.CFE"), "标的乘数": 200, MARKET: 11000000, "起始日": "2026-11-24"}
        prior = self.report("2026-11-23", [short, long, stock, *wrong_side], columns=columns)
        changed_wrong_side = [{**entry, EARNINGS_COLUMNS[2]: 500} for entry in wrong_side]
        after = self.report("2026-11-24", [short, {**long, EARNINGS_COLUMNS[2]: 65}, stock, future, *changed_wrong_side],
                            columns=columns)
        before, _ = read_snapshot(prior)
        current, _ = read_snapshot(after)
        result = daily_index_exposure(snapshot_positions(current, {}), snapshot_positions(before, {}), after["date"])
        self.assertEqual(set(result), {"921446.CSI", "000852.SH"})
        self.assertEqual(result["921446.CSI"]["空头"], ["10", "1000", "1100", "0"])
        self.assertEqual(result["921446.CSI"]["多头"], ["10", "1000", "1100", "40"])
        self.assertEqual(result["000852.SH"]["空头"], ["2000", "1000", "11000000", "3"])
        missing = daily_index_exposure(snapshot_positions(current, {}), None, after["date"])
        self.assertIsNone(missing["921446.CSI"]["多头"][3])

    def test_index_size_nets_only_futures_per_index_and_preserves_exposure(self):
        from .index_exposure import exposure_summary

        day = "2026-12-18"
        def legs(long, short):
            return {"name": "指数", "多头": [0, 9999, long, 0], "空头": [0, 8888, short, 0]}

        components = {day: {"index": {"000852.SH": legs(60, 100)},
                            "otc_futures": {"000852.SH": legs(900, 910)}}}
        im = AccountPosition(2, 1, 70, 20, 200, 0, 0)
        ic = AccountPosition(0, 1, 0, 30, 200, 0, 0)
        holdings = {day: {"5524": {"IM2703.CFE": im, "IC2706.CFE": ic}}}
        def summary():
            return exposure_summary([day], day, components, holdings)[1][0]

        before = summary()
        # IM futures net +40, IC net -30. Their contributions to size must not cancel.
        self.assertEqual((before["size"], before["net"], before["single_side"], before["ratio"]),
                         (115, -30, 100, Decimal("-0.3")))
        components[day]["otc_futures"]["000852.SH"] = legs(0, 10)
        self.assertEqual(summary(), before)
        components[day]["otc_futures"]["000852.SH"] = legs(None, 10)
        self.assertIsNone(summary()["size"])
        self.assertIsNone(summary()["net"])

    def test_index_sheet_includes_otc_futures_and_both_exposure_measures_match_chart(self):
        from .index_exposure import exposure_summary
        from .index_positions import split_index_exposure

        prior, day, no_price, no_market, pending = ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14")
        columns = (*VALUATION_COLUMNS, *POSITION_FIELDS, *INDEX_QUOTE_FIELDS)
        code = "000852.SH"

        def positions(stamp, offset):
            fields = {"行情获取日期": stamp, "标的估值价格": 6000, "标的乘数": 1}
            return [
                {**row("L", code, "多头", "收取", name="中证1000", quantity=70000, values=(0, 0, 10 + offset, 0)),
                 **fields, MARKET: 420000000},
                {**row("S", code, name="中证1000", quantity=120000, values=(0, 0, 20 + offset * 2, 0)),
                 **fields, MARKET: 720000000},
                {**row("F", "IM2612.CFE", "多头", "收取", quantity=3, values=(0, 0, 5 + offset * 3, 0)),
                 "标的乘数": 200, MARKET: 3612000},
                {**row("ETF", "000510.SH", name="某指数ETF"), **fields, MARKET: 99},
            ]

        old, new = [read_snapshot(self.report(stamp, positions(stamp, offset), columns=columns))[0]
                    for stamp, offset in ((prior, 0), (day, 1))]
        self.assertEqual(new["index_closes"], {code: "6000"})
        split = split_index_exposure(snapshot_positions(new, {}), snapshot_positions(old, {}), day)
        components = {day: {**split, "index_closes": new["index_closes"], "has_prior": True},
                      no_price: {**split, "has_prior": True},
                      no_market: {**split, "index_closes": new["index_closes"], "has_prior": True}}
        short_missing_market = split["index"][code]["空头"].copy()
        short_missing_market[2] = None
        components[no_market]["index"] = {code: {**split["index"][code], "空头": short_missing_market}}
        exchange = {"IM2612.CFE": AccountPosition(244, 0, Decimal(296704000), 0, 200, 12, 0)}
        accounts = {stamp: {"5524": exchange} for stamp in (day, no_price, no_market, pending)}
        with patch("account_daily_pnl.index_exposure.resolve", return_value=({}, [])) as lookup:
            (_, _, rows), chart = exposure_summary([prior, day, no_price, no_market, pending], day,
                                                  components, accounts, self.root, {}, True)
        lookup.assert_called_once()
        self.assertEqual(lookup.call_args.args[0], {(no_price, code), (pending, code)})
        by_source = {(r[0].isoformat(), r[3], r[4]): r for r in rows}
        self.assertEqual(set(r[1] for r in rows), {code})
        self.assertEqual(by_source[day, "指数本身", "多头"][6:12],
                         (70000, 6000, "互换日报同日指数估值价", 420000000, 420000000, 1))
        self.assertEqual(by_source[day, "指数本身", "空头"][6:12],
                         (-120000, 6000, "互换日报同日指数估值价", -720000000, -720000000, 2))
        self.assertEqual({r[3] for r in rows}, {"指数本身", "场外股指期货", "场内5524", "合计"})
        self.assertEqual(by_source[day, "场内5524", "多头"][5:12],
                         (244, 48800, 6000, "互换日报同日指数估值价", 292800000, 296704000, 12))
        self.assertEqual(by_source[day, "合计", "净额"][6:12],
                         (-600, 6000, "互换日报同日指数估值价", -3600000, 316000, 18))
        self.assertEqual([(r["index_mark"], r["net"]) for r in chart],
                         [(-3600000, 316000), (None, 316000), (-3600000, None), (None, None)])
        for chart_row in chart:
            self.assertEqual((chart_row["index_mark"], chart_row["net"]), by_source[chart_row["day"], "合计", "净额"][9:11])
        self.assertIsNone(by_source[pending, "场内5524", "多头"][9])
        self.assertEqual(by_source[pending, "场内5524", "多头"][10], 296704000)
        self.assertIsNone(by_source[pending, "合计", "净额"][10])

    def test_multiple_direction_corrections_use_the_latest_confirmed_direction(self):
        final = {"我方资产方向": "多头", "我方利率方向": "收取", "当日利率收益": 10,
                 EARNINGS_COLUMNS[2]: -20, EARNINGS_COLUMNS[3]: 40}
        days, sources, paths = self.direction_history(changes={"2026-11-26": final})
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])):
            report = publish_index_enhancement(self.root, self.root, sources[-1], calendar_days=days, chart_start=days[0])
        self.assertEqual([entry["daily"]["customer"] for entry in report["timeline"]],
                         [None, "0.00", "0.00", "0.00", "0.00"])
        self.assertEqual([(item["date"], item["correction_date"], item["to_group"])
                          for item in report["direction_revisions"]], [(days[3], days[4], None)])

    def test_futures_direction_correction_is_used_by_exposure_and_profit(self):
        adjustment = {"标的物代码": "IM2612.CFE", "交易对手名称": "量化策略交易台1"}
        changes = dict.fromkeys(("2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26"), adjustment)
        days, sources, paths = self.direction_history(changes=changes)
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])):
            report = publish_index_enhancement(self.root, self.root, sources[-1], calendar_days=days, chart_start=days[1])
        self.assertEqual([row["daily"]["otc_hedge"] for row in report["timeline"]], ["-11.00", "-19.00", "10.00", "0.00"])
        self.assertEqual([item["to_group"] for item in report["direction_revisions"]], ["otc_hedge"] * 2)
        futures = report["exposure_components"][days[2]]["otc_futures"]["000852.SH"]
        self.assertEqual(futures["多头"][0], "0")
        self.assertEqual(futures["空头"][0], "10")

    def test_newer_swap_can_restate_history_when_account_has_lagged(self):
        days, sources, paths = self.direction_history(account_through="2026-11-24")
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])):
            report = publish_index_enhancement(self.root, self.root, sources[-1], calendar_days=days, chart_start=days[0])
        self.assertEqual(report["comparison"]["date"], days[2])
        self.assertEqual(report["comparison"]["daily"]["pnl"]["customer"], "-19.00")
        self.assertEqual(report["timeline"][-1]["date"], days[2])
        self.assertEqual([item["correction_date"] for item in report["direction_revisions"]], [days[3], days[3]])

    def test_direction_correction_stays_pending_when_economic_terms_changed_in_history(self):
        days, sources, paths = self.direction_history(changes={"2026-11-23": {"当日平仓/结算数量": 1}})
        with patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])):
            report = publish_index_enhancement(self.root, self.root, sources[-1], calendar_days=days, chart_start=days[0])
        self.assertEqual(report["direction_revisions"], [])
        self.assertIsNone(report["timeline"][3]["daily"]["customer"])
        self.assertIsNone(report["comparison"]["interval"]["pnl"]["customer"])
        self.assertTrue(any("RESTATED / 000852.SH 的历史方向更正待核" in note for note in report["notes"]))
