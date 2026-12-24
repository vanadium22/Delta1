from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shared_data.io import sha256

from .swap_business import CHARTS, EXCLUDED_COUNTERPARTIES, daily_changes, publish_swap_business
from .swap_report import EARNINGS_COLUMNS, VALUATION_COLUMNS
from .contract_audit import ContractAudit
from .swap_business import FOF, exposure_review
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
        self.assertEqual({r[7] for r in tables["多头业务合约原表"]}, {"A", "B", "C", "CLB1"})
        self.assertFalse(tables["融券合约原表"])
        line = next(r for r in tables["多头业务合约计算"] if r[3] == "A")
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

    def test_fof_same_date_and_cross_date_whole_block_uses_current_account(self):
        prior, day = days = ["2026-12-09", "2026-12-10"]
        rows = [{**row("short", "600001.SH", "空头", "收取"), "起始日": prior},
                {**row("F1", "600001.SH", "多头", "支付", desk=FOF), "起始日": prior},
                {**row("loan", "600002.SH", quantity=15), "起始日": prior},
                {**row("F2", "600002.SH", "多头", "支付", quantity=3, desk=FOF), "起始日": "2026-11-01"},
                {**row("F3", "600002.SH", "多头", "支付", quantity=7, desk=FOF), "起始日": "2026-11-02"}]
        updated = [{**r, EARNINGS_COLUMNS[0]: 4} for r in rows]
        sources = {prior: self.detailed(prior, rows), day: self.detailed(day, updated)}
        audit = ContractAudit(days, day)
        audit.select(sources)
        accounts = {day: {"600002.SH": {"open": 4, "close": 5}}}
        values, trace = daily_changes(days, day, sources, self.cache, accounts=accounts, contract_audit=audit)
        self.assertEqual(values["lending"][day], 9)
        self.assertEqual(values["client_position"][day], 6)
        self.assertEqual(trace[day]["exposure"]["600002.SH"]["units"], {"lending": "-5"})
        self.assertEqual(trace[prior]["fof_pending"], ["600002.SH"])
        tables = {name: rows for name, _, rows in audit.tables(sources, self.cache / "audit")}
        self.assertEqual({r[7] for r in tables["融券合约原表"]}, {"F2", "F3", "loan"})
        self.assertIn("财通跨日", next(r for r in tables["融券合约计算"] if r[3] == "F2")[-2])
        accounts[day]["600002.SH"]["close"] = 4
        values, trace = daily_changes(days, day, sources, self.cache, accounts=accounts)
        self.assertEqual(values["lending"][day], 3)
        self.assertEqual(trace[day]["fof_pending"], ["600002.SH"])
        accounts[day]["600002.SH"]["legacy_close"] = Decimal(1)
        _, trace = daily_changes(days, day, sources, self.cache, accounts=accounts)
        self.assertEqual(trace[day]["exposure"]["600002.SH"]["units"], {"lending": "-5"})
        accounts[day]["600002.SH"]["legacy_close"] = Decimal(11)
        _, trace = daily_changes(days, day, sources, self.cache, accounts=accounts)
        self.assertEqual(trace[day]["fof_pending"], ["600002.SH"])

    def test_continuing_fof_preserves_small_residual_and_actual_balance_change(self):
        prior, day, next_day = days = ["2026-12-17", "2026-12-18", "2026-12-21"]
        code = "600002.SH"
        def snapshot(stamp, qty, income, block=1000):
            return self.detailed(stamp, [
                {**row("L", code, quantity=qty), "起始日": prior},
                {**row("F", code, "多头", "收取", quantity=block, desk=FOF,
                       values=(income, 0, 0, 0)), "起始日": "2026-11-01"}])
        sources = {prior: snapshot(prior, 1000, 100), day: snapshot(day, 999, 103),
                   next_day: snapshot(next_day, 1002, 101)}
        accounts = {day: {}, next_day: {}}
        amounts, trace = daily_changes(days, day, sources, self.cache, accounts=accounts)
        self.assertEqual(amounts["lending"], {day: 3, next_day: -2})
        for stamp, residual in [(day, "1"), (next_day, "-2")]:
            self.assertEqual(trace[stamp]["exposure"][code]["units"]["lending"], residual)
            self.assertIn("财通延续", trace[stamp]["fof_carried"]["lending"][0])
        for qty, block in [(400, 1000), (2000, 1000), (999, 1001)]:
            sources[day] = snapshot(day, qty, 103, block)
            amounts, trace = daily_changes(days[:2], day, sources, self.cache, accounts=accounts)
            self.assertIsNone(amounts["lending"][day])
            self.assertIn("F / " + code, trace[day]["notes"]["lending"])

    def test_fof_does_not_guess_between_two_equal_opposite_candidates(self):
        day = "2026-12-10"
        rows = [{**r, "起始日": day} for r in [row("L", "600001.SH"),
                row("C", "600001.SH", "空头", "收取"), row("F", "600001.SH", "多头", "支付", desk=FOF)]]
        _, trace = daily_changes([day], day, {day: self.detailed(day, rows)}, self.cache, accounts={day: {}})
        self.assertEqual(trace[day]["fof_pending"], ["600001.SH"])
        self.assertEqual(trace[day]["rows"], {"lending": 1, "client_position": 1})

    def test_cross_business_price_transfer_ties_to_chart_daily_and_contract_rows(self):
        prior, day = days = ["2026-12-09", "2026-12-10"]
        rows = [{**row("L", "600001.SH", "多头", "收取", quantity=12), "标的估值价格": 10},
                {**row("C", "600001.SH", "空头", "收取", quantity=10), "标的估值价格": 10}]
        updated = [{**r, "标的估值价格": 12, EARNINGS_COLUMNS[0]: v} for r, v in zip(rows, (25, -19))]
        sources = {prior: self.detailed(prior, rows), day: self.detailed(day, updated)}
        audit = ContractAudit(days, day)
        audit.select(sources)
        tables = []
        with patch("account_daily_pnl.business_charts.write_swap_business_chart",
                   side_effect=lambda path, *a, **k: path.write_bytes(b"PNG")):
            result = publish_swap_business(self.root, days, day, sources, self.cache,
                                           accounts={day: {}}, tables=tables, contract_audit=audit)
        self.assertEqual(tables[0][2][0][11:14], (-20, -4, 0))
        self.assertEqual([result["groups"][key]["annual"]["rows"][0]["size"]
                          for key in ("lending", "client_position")], ["600", "500"])
        self.assertEqual(tables[0][2][1][11:14], (20, 4, 4))
        calc = {name: rows for name, _, rows in audit.tables(sources, self.cache / "audit")}
        for i, (key, title, expected) in enumerate([("lending", "融券", 0), ("client_position", "多头业务", 4)]):
            self.assertEqual(Decimal(result["groups"][key]["annual"]["rows"][0]["daily"]), expected)
            self.assertEqual(tables[0][2][i][4], expected)
            self.assertEqual(tables[1][2][i][16], expected)
            self.assertEqual(sum(r[9] for r in calc[title + "合约计算"]), expected)
            self.assertTrue(all(len(r) == 21 for r in calc[title + "合约计算"]))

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
        cols = ("交易日", "业务", "标的", "期末原始净敞口", "业务间对冲数量", "剩余敞口划转数量",
                "对冲后剩余敞口数量", "收盘", "对冲后剩余敞口市值")
        rows = [(day, "融券收益", code, q + 2, -2, 0, q, price, q * price if price else None)
                for code, q, price in [("A", 50000, 10), ("B", -50001, 10), ("C", 49999, 10), ("D", 1, None)]]
        tables = [("业务敞口明细", cols, rows)]
        review = exposure_review(tables, "融券收益", day.isoformat())
        self.assertEqual([r[0] for r in review[2]], ["B", "A", "D"])
        self.assertEqual(review[2][0][-1], -500010)
        self.assertFalse(exposure_review(tables, "多头业务收益", "2026-12-11")[1])

    def test_missing_marks_use_exact_dates_including_flat_exit(self):
        from .swap_business import supplement_prices
        prior, day = days = ["2026-12-09", "2026-12-10"]
        code = "600001.SH"
        trace = {prior: {"exposure": {code: {"units": {"lending": "5"}, "price": None}}},
                 day: {"exposure": {}}}
        with patch("account_daily_pnl.prices.resolve", return_value=(
                {(day, code): (Decimal(7), "Wind:close")}, [])) as lookup:
            supplement_prices(days, trace, {day: {}}, self.root, {}, True)
        self.assertEqual(lookup.call_args.args[0], {(prior, code), (day, code)})
        self.assertTrue(lookup.call_args.kwargs["no_wind"])
        self.assertIsNone(trace[prior]["exposure"][code]["price"])
        self.assertEqual(trace[day]["exposure"][code]["price"], "7")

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
