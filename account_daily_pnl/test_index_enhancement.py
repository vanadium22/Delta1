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
        latest = self.report("2026-11-24", [sample, hedge])
        incomplete = self.report("2026-11-23", [sample, {**hedge, EARNINGS_COLUMNS[2]: None}])
        common = self.report("2026-11-20", [sample, hedge])
        previous = self.report("2026-11-19", [sample, earlier])
        year_end = self.report("2025-12-31", [sample, {**earlier, EARNINGS_COLUMNS[2]: 30}])
        first = self.report("2026-01-05", [sample, earlier])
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
        self.assertEqual(checked.call_args.args[1][:2], ["2025-12-31", "2026-01-05"])
        self.assertEqual(report["otc"]["date"], "2026-11-24")
        self.assertEqual(report["common_otc"]["date"], "2026-11-20")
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
        self.assertEqual(report["history_sources"]["2026-11-19"]["sha256"], previous["sha256"])
        self.assertEqual((self.root / CHART_NAME).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

        rows[-2]["ytd_net_pnl"] = "-2.00"
        atomic_json(self.root / SERIES_FILENAME, series)
        with (patch("account_daily_pnl.index_enhancement.check_swap_history", return_value=(paths, [])),
              patch("account_daily_pnl.index_enhancement.read_snapshot") as parse):
            new = publish_index_enhancement(self.root, self.root, latest, calendar_days=days, cache_root=cache)
        parse.assert_not_called()
        self.assertEqual(new["comparison"]["date"], "2026-11-24")
        self.assertIsNone(new["comparison"]["daily"]["pnl"]["business_total"])
        self.assertEqual(new["comparison"]["ytd"]["pnl"]["business_total"], "18.00")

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
