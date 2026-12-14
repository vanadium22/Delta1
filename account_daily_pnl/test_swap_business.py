from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shared_data.io import sha256

from .swap_business import CHARTS, EXCLUDED_COUNTERPARTIES, daily_changes, publish_swap_business
from .swap_report import EARNINGS_COLUMNS, VALUATION_COLUMNS
from .contract_audit import ContractAudit
from .swap_business import exposure_review
from .test_index_enhancement import row
from .test_swap_report import make_swap


class SwapBusinessTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cache = self.root / "cache"

    def source(self, day, rows):
        path = make_swap(self.root, day, rows=rows)
        return {"date": day, "path": str(path), "sha256": sha256(path)}

    def detailed(self, day, rows):
        columns = (*VALUATION_COLUMNS, "计息费率", "起始日", "交易确认书编号", "标的估值价格")
        path = make_swap(self.root, day, rows=rows, columns=columns)
        return {"date": day, "path": str(path), "sha256": sha256(path)}

    def test_strategy_prefix_and_internal_split_order_across_days(self):
        prior, day = days = ["2026-12-09", "2026-12-10"]
        legs = [{**row(k, "510500.SH", direction, "支付", quantity=q, name="指数ETF"),
                 "计息费率": 0, "起始日": prior, "标的估值价格": 6}
                for k, direction, q in [("A", "空头", 100), ("B", "多头", 65), ("C", "多头", 35)]]
        desk = [{**row(k, "688347.SH", "多头", "支付", desk="策略部交易台"), "交易确认书编号": k}
                for k in ("CLB1", "DOB2", "OTHER")]
        before = [legs[0], *desk]
        after = [{**legs[0], EARNINGS_COLUMNS[0]: 8}, *legs[1:], *desk]
        sources = {prior: self.detailed(prior, before), day: self.detailed(day, after)}
        audit = ContractAudit(days, day)
        audit.select(sources)
        amounts, trace = daily_changes(days, day, sources, self.cache, contract_audit=audit)
        self.assertEqual(trace[day]["rows"], {"lending": 0, "client_position": 4})
        self.assertEqual(trace[day]["exposure"]["510500.SH"]["units"], {"lending": "0", "client_position": "0"})
        self.assertEqual(amounts["client_position"][day], 13)
        self.assertEqual(amounts["lending"][day], 0)
        tables = {name: rows for name, _, rows in audit.tables(sources, self.cache / "raw")}
        self.assertEqual({r[7] for r in tables["客户建仓合约原表"]}, {"A", "B", "C", "CLB1"})
        self.assertFalse(tables["融券合约原表"])
        line = next(r for r in tables["客户建仓合约计算"] if r[3] == "A")
        self.assertEqual(line[9], 7)
        self.assertIn("零费率", line[-2])
        self.assertEqual(daily_changes(days, day, sources, self.cache), (amounts, trace))

    def test_closed_zero_rate_pair_keeps_last_settlement_in_client_group(self):
        prior, day = days = ["2026-12-09", "2026-12-10"]
        opened = [{**row(k, "600001.SH", side, "支付", values=(10, 0, 0, 0)),
                   "计息费率": "0%", "起始日": prior} for k, side in [("A", "空头"), ("B", "多头")]]
        closed = [{**r, "标的名义数量": 0, "标的名义本金额": 0, EARNINGS_COLUMNS[0]: 12} for r in opened]
        sources = {prior: self.detailed(prior, opened), day: self.detailed(day, closed)}
        amounts, trace = daily_changes(days, day, sources, self.cache)
        self.assertEqual(trace[day]["rows"], {"lending": 0, "client_position": 2})
        self.assertEqual(amounts["client_position"][day], 4)
        self.assertEqual(amounts["lending"][day], 0)

    def test_keep_normal_hedges_and_unconfirmed_zero_rates(self):
        day = "2026-12-10"
        rows = []
        for n, (rate, opened, size) in enumerate([(None, day, 10), (0, None, 10), (0, day, 9),
                                                  (0, "2026-12-09", 10), (0, day, 10)]):
            code = f"60000{n}.SH"
            rows.extend([{**row("A", code), "计息费率": 0, "起始日": day},
                         {**row("B", code, "多头", "支付", quantity=size), "计息费率": rate, "起始日": opened}])
            if n == 4:
                rows.append({**row("C", code, "多头", "收取"), "计息费率": 0.03})
        _, trace = daily_changes([day], day, {day: self.detailed(day, rows)}, self.cache)
        self.assertEqual(trace[day]["rows"], {"lending": 6, "client_position": 5})

    def test_review_cutoff_missing_quotes_and_late_day(self):
        from datetime import date
        day = date(2026, 12, 10)
        cols = ("交易日", "业务", "标的", "期末场外净数量", "2602期末数量", "期末净敞口", "收盘")
        rows = [(day, "融券收益", code, q + 2, -2, q, price)
                for code, q, price in [("A", 50000, 10), ("B", -50001, 10), ("C", 49999, 10), ("D", 1, None)]]
        tables = [("业务敞口明细", cols, rows)]
        review = exposure_review(tables, "融券收益", day.isoformat())
        self.assertEqual([r[0] for r in review[2]], ["B", "A", "D"])
        self.assertEqual(review[2][0][-1], -500010)
        self.assertFalse(exposure_review(tables, "客户建仓收益", "2026-12-11")[1])

    def test_four_direction_pairs_and_exclusions_with_index_etf(self):
        prior, day = "2026-11-30", "2026-12-01"
        raw = [
            row("A", "600001.SH", "多头", "收取", values=(1, 2, 3, 4)),
            row("B", "510300.SH", "空头", "支付", name="沪深300ETF", values=(1, 0, 2, 1)),
            row("C", "600002.SH", "空头", "收取", values=(1, -1, 2, 0)),
            row("D", "600003.SH", "多头", "支付", values=(2, -2, 3, 2)),
        ]
        updated_values = [(4, -1, 9, 6), (2, -1, 4, 4), (-2, 0, -3, -1), (3, -1, 5, 3)]
        current = [{**r, **dict(zip(EARNINGS_COLUMNS, v))} for r, v in zip(raw, updated_values)]
        removed = [row(f"I-{code}", code) for code in ("000852.SH", "921446.CSI", "IF2612.CFE")]
        removed += [row(f"CP-{i}", "600004.SH", desk=name) for i, name in enumerate(
            sorted(EXCLUDED_COUNTERPARTIES) + ["量化策略交易台 ２", "量化交易台3"])]
        removed = [{**r, EARNINGS_COLUMNS[0]: 100000} for r in removed]
        sources = {prior: self.source(prior, raw), day: self.source(day, [*current, current[0], *removed])}
        amounts, trace = daily_changes([prior, day], day, sources, self.cache)
        self.assertEqual(amounts["lending"][day], Decimal("13"))
        self.assertEqual(amounts["client_position"][day], Decimal("-3"))
        self.assertEqual(trace[day]["rows"], {"lending": 2, "client_position": 2})

        with patch("account_daily_pnl.swap_business.read_business_snapshot", side_effect=AssertionError("cached")):
            self.assertEqual(daily_changes([prior, day], day, sources, self.cache), (amounts, trace))
        current[0][EARNINGS_COLUMNS[3]] = 8
        sources[day] = self.source(day, current)
        revised, _ = daily_changes([prior, day], day, sources, self.cache)
        self.assertEqual(revised["lending"][day], Decimal("15"))

    def test_gaps_and_missing_fields_are_not_zero(self):
        prior, first, gap, after, latest, pending = (
            "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07")
        loan = row("A", "600001.SH", "多头", "收取")
        client = row("B", "600002.SH", "空头", "收取")
        sources = {d: self.source(d, [loan, client]) for d in (prior, first, after)}
        sources[latest] = self.source(latest, [loan, {**client, EARNINGS_COLUMNS[3]: None}])
        with patch("account_daily_pnl.business_charts.write_swap_business_chart",
                   side_effect=lambda path, *a, **k: path.write_bytes(b"PNG")):
            calendar = [prior, first, gap, after, latest, pending]
            report = publish_swap_business(self.root, calendar, first, sources, self.cache,
                                           accounts=dict.fromkeys(calendar, {}), tables=[])
        rows = report["groups"]["lending"]["history"]["rows"]
        self.assertEqual([row["daily"] for row in rows], ["0", None, None, "0", None])
        self.assertIsNone(rows[3]["cumulative"])
        self.assertIsNone(report["groups"]["client_position"]["history"]["rows"][3]["daily"])
        self.assertEqual(report["groups"]["lending"]["history"]["latest"], latest)
        self.assertEqual(report["trace"][gap]["notes"]["lending"], "估值日报未归档。")
        self.assertEqual(set(report["charts"]), {file for pair in CHARTS.values() for file in pair.values()})

    def test_settled_exit_and_reappearance_and_new_year(self):
        from .contract_audit import ContractAudit

        days = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"]
        excluded_row = row("UNUSED", "000852.SH")
        settled = row("S", "600001.SH", values=(10, 4, 0, 0), quantity=0)
        sources = {day: self.source(day, [excluded_row, *extras]) for day, extras in zip(
            days, ([settled], [], [settled], []))}
        audit = ContractAudit(days, days[1])
        audit.select(sources)
        amounts, trace = daily_changes(days, days[1], sources, self.cache, contract_audit=audit)
        self.assertEqual(amounts["lending"], dict.fromkeys(days[1:], Decimal(0)))
        self.assertIn("跨年", trace[days[-1]]["notes"]["lending"])
        tables = {name: rows for name, _, rows in audit.tables(sources, self.cache / "audit")}
        rows = tables["融券合约计算"]
        self.assertEqual([(r[0].isoformat(), r[3], r[9], r[10:14]) for r in rows],
                         [(days[-1], "S", 0, (0, 0, 0, 0))])
        self.assertEqual([r[16:18] for r in rows], [(None, 4)])
        with patch("account_daily_pnl.business_charts.write_swap_business_chart",
                   side_effect=lambda path, *a, **k: path.write_bytes(b"PNG")):
            report = publish_swap_business(self.root, days, days[1], sources, self.cache,
                                           accounts=dict.fromkeys(days, {}), tables=[])
        self.assertEqual(report["groups"]["lending"]["annual"]["start"], "2027-01-01")
        self.assertEqual(len(report["groups"]["lending"]["annual"]["rows"]), 1)
        self.assertEqual(len(report["groups"]["lending"]["history"]["rows"]), 3)
