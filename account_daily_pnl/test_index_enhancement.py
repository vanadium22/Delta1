from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shared_data.io import atomic_json, sha256

from .baseline import BASE_DAY
from .index_enhancement import CHART_NAME, period_comparison, publish_index_enhancement, read_snapshot
from .series import SERIES_FILENAME
from .swap_report import EARNINGS_COLUMNS, ReportError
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

    def report(self, day, rows):
        path = make_swap(self.root, day, rows=rows)
        return {"date": day, "requested_date": day, "source_date": day, "path": str(path),
                "sha256": sha256(path), "notes": []}

    def test_filter_signs_duplicates_and_incomplete_fields(self):
        short = row("A", "000852.SH", desk="量化策略交易台1")
        hedge = row("H", "IF2609.CFE", "多头", "收取", desk="量化策略交易台２", values=(2, 3, -4, 5))
        partial = row("P", "000905.SH", values=(4, None, 11, -2))
        rows = [short, short, hedge, partial, row("E", "510500.SH", name="中证500ETF"),
                row("F", "000300.SH", "多头", "收取", desk="量化交易台1组合"),
                row("G", "000300.SH", "多头", "支付", desk="量化交易台1")]
        result, _ = read_snapshot(self.report("2026-11-24", rows))
        self.assertEqual(result["rows"], {"customer": 2, "otc_hedge": 1})
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["internal_customer_rows"], 1)
        self.assertEqual(result["hedge_outside_indexes"], 1)
        self.assertEqual(result["amounts"]["customer"], ["5.00", None, "16.00", "-3.00"])
        self.assertEqual(result["amounts"]["otc_hedge"], ["2.00", "3.00", "-4.00", "5.00"])
        self.assertEqual(result["amounts"]["otc_total"], ["7.00", None, "12.00", "2.00"])
        self.assertIsNone(result["totals"]["otc_total"])
        self.assertIn("已实现利率收益", result["issues"][0])
        rows.append({**short, EARNINGS_COLUMNS[0]: 100})
        with self.assertRaisesRegex(ReportError, "重复且内容不同"):
            read_snapshot(self.report("2026-11-24", rows))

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

    def test_history_starts_march_four_and_interval_keeps_missing_dates_blank(self):
        days = ["2025-12-31", "2026-01-05", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06",
                "2026-03-09", "2026-03-10"]

        def workbook(day, customer, hedge):
            return self.report(day, [row("A", "000852.SH", values=(0, 0, customer, 0)),
                                     row("H", "000852.SH", "多头", "收取", desk="量化交易台1", values=(hedge, 0, 0, 0))])

        older = workbook(days[2], -1000, 0)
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
            report = publish_index_enhancement(self.root, self.root, latest, calendar_days=days)
        self.assertEqual(set(checked.call_args.args[1]), set(days[3:]))
        self.assertEqual(report["interval_baseline"]["sha256"], base["sha256"])
        self.assertNotIn(older["date"], report["history_sources"])
        self.assertEqual(report["coverage"]["missing_reports"], [days[5]])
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
            report = publish_index_enhancement(self.root, self.root, unresolved, calendar_days=dates)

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
