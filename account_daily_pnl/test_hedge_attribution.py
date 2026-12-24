from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from .daily_cache import pack_day
from .hedge_attribution import PENDING, attribute, attribution_day, cash_days, eligible_events
from .ledger import Ledger, report
from .sources import write_source
from .test_account_daily_pnl import record


CODE = "600000.SH"
LEND, CLIENT = "lending", "client_position"


def snap(long_qty, other_qty, price):
    return {CODE: {"units": {LEND: str(long_qty), CLIENT: str(other_qty)}, "price": str(price)}}


def fill(identifier, qty, price, fee=0):
    return {"id": identifier, "time": "11:00", "kind": "TRADE", "quantity": D(qty),
            "cash": D(-qty * price - fee), "price": price}


def cash(opening, closing, previous, close, events):
    return {CODE: {"open": D(opening), "close": D(closing), "prior": D(previous), "price": D(close),
                   "pnl": D(closing * close - opening * previous) + sum(e["cash"] for e in events),
                   "events": events}}


class HedgeAttributionTests(unittest.TestCase):
    def test_legacy_coverage_before_transfers_and_account_control(self):
        prev, day = days = ["2026-11-30", "2026-12-01"]
        account = cash(0, 0, 10, 12, [])
        account[CODE].update(legacy_open=D(50), legacy_close=D(50))
        trace = {d: {"exposure": snap(-130, 100, price), "notes": {},
                     "asset_pnl": {CODE: {LEND: "-260", CLIENT: "200"}}}
                 for d, price in zip(days, [10, 12])}
        amounts = {LEND: {day: D(-257)}, CLIENT: {day: D(205)}}
        with TemporaryDirectory() as temp:
            args = (days, day, trace, amounts, {day: account}, Path(temp))
            combined, tables = attribute(*args)
            self.assertEqual([combined[g][day] for g in (LEND, CLIENT)], [3, 5])
            daily = tables[0][2]
            self.assertEqual(sum(r[3] - r[16] for r in daily), daily[-1][6])
            self.assertEqual(daily[0][16], 60)
            self.assertEqual(trace[day]["exchange_gross"], {LEND: "360", CLIENT: "0"})
            _, cols, rows = tables[1]
            self.assertEqual([r[cols.index("对冲后剩余敞口数量")] for r in rows], [0, 0])
            self.assertEqual(rows[0][cols.index("期末未匹配底仓（标的）")], 20)
            account[CODE].update(legacy_open=D(20), legacy_close=D(20))
            revised, _ = attribute(*args)
            self.assertEqual(revised[CLIENT][day], -15)

    def test_legacy_match_changes_at_close_and_carries_without_lookahead(self):
        account = cash(0, 0, 10, 12, [])
        account[CODE].update(legacy_open=D(100), legacy_close=D(100))
        a = attribution_day("2026-12-01", snap(40, 0, 10), snap(-60, -20, 12), account, {}, True)
        self.assertEqual(a["historical"][LEND], 0)
        self.assertEqual([r[6] for r in a["symbols"]], [60, 20])
        account[CODE].update(prior=D(12), price=D(13))
        b = attribution_day("2026-12-02", snap(-60, -20, 12), {}, account, a["state"], False)
        self.assertEqual(b["historical"], {LEND: 60, CLIENT: 20, PENDING: 0})
        self.assertTrue(all(r[6] == r[7] == 0 for r in b["symbols"]))

    def test_legacy_partial_sale_bonus_dividend_and_fees(self):
        # Half of the opening lot hedges swaps. Sell 20 at 11, fee 2,
        # receive 8 bonus shares and 10 cash. Re-match 30 at the close.
        account = cash(0, 0, 10, 12, [])
        account[CODE].update(legacy_open=D(100), legacy_close=D(88), legacy_cash=D(228))
        result = attribution_day("2026-12-01", snap(-50, 0, 10), snap(-30, 0, 12), account, {}, True)
        self.assertEqual(result["audit"][CODE][LEND], (88, 88, 58, 50, 30, 14, 114, 142))
        self.assertEqual(result["cash"][LEND], 142)
        self.assertEqual(result["control"], 0)

    def test_existing_holdings_limit_legacy_and_missing_price_is_flagged(self):
        account = cash(30, 30, 10, 12, [])
        account[CODE].update(legacy_open=D(100), legacy_close=D(100))
        result = attribution_day("2026-12-01", snap(-50, 0, 10), snap(-50, 0, 12), account, {}, True)
        self.assertEqual((result["control"], result["historical"][LEND], result["cash"][LEND]), (60, 40, 100))
        self.assertEqual(result["state"][CODE][0], {LEND: 30})
        account[CODE]["price"] = None
        with self.assertRaisesRegex(ValueError, "历史对冲仓缺价"):
            attribution_day("2026-12-01", snap(-50, 0, 10), {}, account, {}, True)

    def test_legacy_only_stock_survives_cash_days_but_not_funds(self):
        prev, day = "2025-12-31", "2026-01-05"
        baseline = {"day": prev, "positions": [{"account": "2602", "code": code, "side": "long",
                    "quantity": 20, "price": 10} for code in (CODE, "510300.SH")], "equity_candidates": {}}
        ledger = Ledger(baseline)
        frame = ledger.advance(day, prev, [])
        funding = {key: {} for key in ("opening", "equity", "movements", "confirmed_through", "weighted")}
        prices = {(day, code): (D(12), "sample") for code in (CODE, "510300.SH")}
        overview, detail, _ = report(frame, ledger, baseline, prices, funding)
        with TemporaryDirectory() as temp:
            data = cash_days(Path(temp), [day], {day: {"rows": overview, "detail": detail}},
                             {day: {"frame": pack_day(frame)}}, {}, True)[day]
        self.assertEqual(set(data), {CODE})
        result = attribution_day(day, snap(-20, 0, 10), snap(-20, 0, 12), data, {}, True)
        self.assertEqual(result["cash"][LEND], 40)
        self.assertEqual(result["control"], 0)

    def test_legacy_short_closed_today_preserves_execution_cash(self):
        account = cash(0, 0, 10, 12, [])
        account[CODE].update(legacy_open=D(-100), legacy_close=D(0), legacy_cash=D(-1102))
        result = attribution_day("2026-12-01", snap(100, 0, 10), {}, account, {}, True)
        self.assertEqual(result["cash"][LEND], -102)
        self.assertEqual(result["symbols"][0][5:9], (-100, 0, 0, 0))
        self.assertEqual(result["symbols"][0][11], -1102)

    def test_opening_buy_does_not_unwind_another_business_short(self):
        before, after = snap(100, 0, 10), snap(0, -100, 12)
        state = {CODE: [{LEND: D(-100)}, {}]}
        for flag, expected in [("OPEN", {LEND: -100, CLIENT: 50}), ("CLOSE", {LEND: -50})]:
            event = dict(fill("buy", 50, 11), open_close=flag)
            result = attribution_day("2026-12-10", before, after, cash(-100, -50, 10, 12, [event]), state, False)
            self.assertEqual(result["state"][CODE][0], expected)
            self.assertEqual(result["symbols"][0][5], -100)
            self.assertEqual(sum(result["cash"].values()), result["control"])

    def test_sell_close_then_buy_allocates_by_inventory_then_remaining_demand(self):
        before, after = snap(70, -300, 10), snap(40, -340, 12)
        state = {CODE: [{LEND: D(-70), CLIENT: D(300)}, {}]}
        events = [dict(fill("sale", -150, 11), open_close="CLOSE"),
                  dict(fill("buy", 110, 12), open_close="OPEN"),
                  dict(fill("buy2", 110, 13), open_close="OPEN")]
        result = attribution_day("2026-12-10", before, after, cash(230, 300, 10, 12, events), state, False)
        self.assertEqual([(r[5], r[6]) for r in result["fills"]],
                         [("多头业务收益", -150), ("融券收益", 15), ("多头业务收益", 95)] +
                         [("融券收益", 15), ("多头业务收益", 95)])
        self.assertEqual(result["state"][CODE][0], {LEND: -40, CLIENT: 340})
        self.assertEqual(sum(result["cash"].values()), result["control"])

    def test_buy_close_never_opens_a_new_long_for_an_owner(self):
        from .hedge_attribution import distribute
        parts = distribute(D(60), {LEND: D(100), CLIENT: D(-40)}, {LEND: D(160)}, open_close="CLOSE")
        self.assertEqual(parts, {CLIENT: 40, PENDING: 20})

    def test_price_adjustments_conserve_income_and_only_transfer_overnight_move(self):
        days = ["2026-12-10", "2026-12-11"]
        day = days[-1]
        for a, b in [(12, -10), (10, -13), (-10, 9), (7, 8)]:
            trace = {d: {"exposure": snap(a, b, price), "notes": {},
                         "asset_pnl": {CODE: {LEND: str(a * 2), CLIENT: str(b * 2)}}}
                     for d, price in zip(days, (10, 12))}
            amounts = {LEND: {day: D(a * 2 + 3)}, CLIENT: {day: D(b * 2 + 5)}}
            with TemporaryDirectory() as temp:
                combined, tables = attribute(days, day, trace, amounts, {day: {}}, Path(temp))
            expected = (a + b) * 2 if a * b < 0 else 0
            self.assertEqual(combined[LEND][day], 3 if a * b < 0 else 3 + a * 2)
            self.assertEqual(combined[CLIENT][day], 5 + (expected if a * b < 0 else b * 2))
            self.assertEqual(tables[0][2][1][13], expected)
            for index in (11, 12):
                self.assertEqual(sum(r[index] for r in tables[0][2]), 0)

    def test_end_of_day_offsets_use_close_not_open_or_pending(self):
        from .hedge_attribution import closing_exposures, closing_detail
        for loan, client, expected in [(12, -10, (0, 2)), (-10, 13, (0, 3)), (4, -4, (0, 0)),
                                       (8, 3, (8, 3)), (-7, 0, (-7, 0))]:
            result = attribution_day("2026-12-11", snap(1, 1, 5), snap(loan, client, 7), {}, {}, True)
            rows = result["symbols"]
            offsets = closing_exposures(rows)
            details = [closing_detail(row, offsets, False) for row in rows]
            self.assertEqual(tuple(d[2] for d in details), expected)
            self.assertEqual(sum(d[3] for d in details), (loan + client) * 7)
            self.assertEqual(sum(d[0] for d in details), 0)
            self.assertEqual(sum(d[1] for d in details), 0)
            self.assertEqual([r[8] for r in rows], [loan, client])

    def test_missing_price_keeps_known_pnl_and_other_transfers(self):
        prior, day = days = ["2026-12-09", "2026-12-10"]
        missing = "600001.SH"
        trace = {}
        for stamp, price in zip(days, [10, 12]):
            data = snap(5, -5, price)
            data[missing] = snap(4, -6, price if stamp == prior else None)[CODE]
            trace[stamp] = {"exposure": data, "notes": {}, "asset_pnl": {
                CODE: {LEND: "10", CLIENT: "-10"}, missing: {LEND: "3", CLIENT: "-4"}}}
        amounts = {LEND: {day: D(14)}, CLIENT: {day: D(-12)}}
        with TemporaryDirectory() as temp:
            combined, tables = attribute(days, day, trace, amounts, {day: {}}, Path(temp))
        self.assertEqual((combined[LEND][day], combined[CLIENT][day]), (4, -2))
        self.assertIn("缺价未调整 " + missing, tables[0][2][0][7])
        self.assertIn(missing, tables[0][2][0][14])
        detail = tables[1][2][-1]
        self.assertEqual(detail[16], -4)
        self.assertEqual(detail[17:20], (None, None, None))
        self.assertIsNone(detail[-2])
        self.assertIn("缺价", detail[-1])

    def test_only_pair_missing_price_leaves_adjustment_blank_but_keeps_total(self):
        prior, day = days = ["2026-12-09", "2026-12-10"]
        trace = {stamp: {"exposure": snap(5, -5, price), "notes": {}, "asset_pnl": {}}
                 for stamp, price in zip(days, (None, 12))}
        amounts = {LEND: {day: D(2)}, CLIENT: {day: D(-1)}}
        with TemporaryDirectory() as temp:
            combined, tables = attribute(days, day, trace, amounts, {day: {}}, Path(temp))
        self.assertEqual(combined, amounts)
        self.assertEqual(tables[0][2][0][11:14], (None, None, None))
        self.assertIn(CODE, tables[0][2][0][7])

    def test_short_hedge_partial_overfill_and_close_at_actual_fill_prices(self):
        old, current = snap(0, 0, 10), snap(600, 400, 12)
        a = attribution_day("2026-12-01", old, current,
                            cash(0, -500, 10, 12, [fill("a", -300, 11, 3), fill("b", -200, 13, 2)]), {}, True)
        self.assertEqual(a["state"][CODE][0], {LEND: -300, CLIENT: -200})
        self.assertEqual(a["cash"], {LEND: -63, CLIENT: -42, PENDING: 0})
        self.assertEqual([r[8] for r in a["symbols"]], [300, 200])
        self.assertEqual(sum(r[8] for r in a["fills"]), 5895)
        self.assertEqual([r[7] for r in a["fills"]], [11, 11, 13, 13])
        b = attribution_day("2026-12-02", current, snap(600, 400, 13),
                            cash(-500, -1200, 12, 13, [fill("c", -700, 13)]), a["state"], False)
        self.assertEqual(b["state"][CODE][0], {LEND: -720, CLIENT: -480})
        self.assertEqual(b["exposure_pnl"], {LEND: 300, CLIENT: 200, PENDING: 0})
        self.assertEqual(b["cash"], {LEND: -300, CLIENT: -200, PENDING: 0})
        c = attribution_day("2026-12-03", snap(600, 400, 13), snap(0, 400, 12),
                            cash(-1200, -480, 13, 12, [fill("d", 720, 12)]), b["state"], False)
        # Both groups have shorts to unwind, including the client's previous 80-share overfill.
        self.assertEqual(sum(c["state"][CODE][0].values()), -480)
        self.assertEqual(sum(c["cash"].values()), c["control"])

    def test_estimated_opening_expires_and_an_unmatched_symbol_stays_visible(self):
        old, new = snap(-6, -4, 10), snap(0, -4, 12)
        day = attribution_day("2026-12-01", old, new, cash(10, 4, 10, 12, [fill("close", -6, 11)]), {}, True)
        self.assertEqual(day["cash"], {LEND: 6, CLIENT: 8, PENDING: 0})
        self.assertEqual(day["state"][CODE], [{CLIENT: 4}, {CLIENT: 4}])
        end = attribution_day("2026-12-02", new, snap(0, 0, 11),
                              cash(4, 0, 12, 11, [fill("exit", -4, 11)]), day["state"], False)
        self.assertFalse(end["state"])
        unmatched = attribution_day("2026-12-01", {}, {}, cash(2, 4, 10, 12, [fill("x", 2, 8)]), {}, True)
        self.assertEqual(unmatched["cash"], {LEND: 0, CLIENT: 0, PENDING: 12})
        self.assertEqual(unmatched["state"][CODE], [{PENDING: 4}, {PENDING: 2}])

    def test_ledger_events_exclude_bottom_index_etf_and_allocate_corporate_actions(self):
        old, day = "2025-12-31", "2026-12-01"
        baseline = {"day": old, "positions": [{"account": "2602", "code": CODE, "side": "long",
                                               "quantity": 20, "price": 10}], "equity_candidates": {}}
        rows = [record(day, "1", "BUYER", 20, 10, fee=2), record(day, "2", "SELLER", 24, 11, flag="CLOSE", fee=6),
                {**record(day, "3", "BUYER", 2, 0, fee=0), "type": "BONUS"},
                {**record(day, "4", "BUYER", 0, 0, fee=0), "type": "DIVIDEND", "dealBalance": 9, "dealBalanceWithFee": 9},
                record(day, "5", "BUYER", 10, 1, fee=1, code="510300.SH")]
        ledger = Ledger(baseline)
        frame = ledger.advance(day, old, rows)
        prices = {(day, CODE): (D(12), "sample"), (day, "510300.SH"): (D(1), "sample")}
        funding = {key: {} for key in ("opening", "equity", "movements", "confirmed_through", "weighted")}
        overview, detail, _ = report(frame, ledger, baseline, prices, funding)
        facts = {day: {"rows": overview, "detail": detail}}
        entries = {day: {"frame": pack_day(frame)}}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            write_source(root / "flows" / f"{day}.xlsx", "flow", day, rows)
            kwargs = (root, [day], facts, entries, {"index_etf_classification": {"510300.SH": True}}, True)
            days = cash_days(*kwargs)
            with patch("account_daily_pnl.hedge_attribution.read_source", side_effect=AssertionError("cached")):
                self.assertEqual(days, cash_days(*kwargs))
            next_day = "2026-12-02"
            bonus = [{**rows[2], "id": "bonus-only", "tradingDate": next_day, "dealDate": next_day}]
            frame = ledger.advance(next_day, day, bonus)
            write_source(root / "flows" / f"{next_day}.xlsx", "flow", next_day, bonus)
            events = eligible_events(root, {"frame": pack_day(frame)}, next_day)
            self.assertEqual(events[CODE][0]["quantity"], 2)
        self.assertEqual(set(days[day]), {CODE})
        values = days[day][CODE]
        self.assertEqual([r["quantity"] for r in values["events"]], [20, -4, 2, 0])
        self.assertEqual(values["events"][1]["cash"], 43)
        result = attribution_day(day, {}, snap(-9, -9, 12), days[day], {}, True)
        self.assertEqual(result["cash"], {LEND: 33, CLIENT: 33, PENDING: 0})

    def test_daily_control_revision_cache_and_gap(self):
        dates = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"]
        prior, one, two, gap = dates
        trace = {day: {"exposure": snapshot, "notes": {}, "asset_pnl": {CODE: {LEND: "6", CLIENT: "4"}}}
                 for day, snapshot in zip(dates, [snap(0, 0, 10), snap(6, 4, 10), snap(6, 4, 11)])}
        trace[gap] = {"notes": {}}
        amounts = {k: {one: D(3), two: D(1)} for k in (LEND, CLIENT)}
        accounts = {one: cash(0, -5, 10, 10, [fill("original", -5, 10)]), two: cash(-5, -5, 10, 11, [])}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            combined, tables = attribute(dates, one, trace, amounts, accounts, root)
            self.assertEqual(combined[LEND], {one: 3, two: -2, gap: None})
            with patch("account_daily_pnl.hedge_attribution.attribution_day", side_effect=AssertionError("cached")):
                self.assertEqual(attribute(dates, one, trace, amounts, accounts, root), (combined, tables))
            trace[one]["exposure"] = snap(2, 8, 10)
            revised, _ = attribute(dates, one, trace, amounts, accounts, root)
            self.assertEqual(revised[LEND][two], 0)
            accounts[one] = cash(0, -5, 10, 10, [fill("revised-price", -5, 11)])
            corrected, audit = attribute(dates, one, trace, amounts, accounts, root)
            self.assertEqual(corrected[LEND][one], 4)
            self.assertEqual(corrected[CLIENT][one], 7)
            self.assertEqual(audit[2][2][0][2], "revised-price")
            accounts[two][CODE]["pnl"] = D(7)
            blocked, checks = attribute(dates, one, trace, amounts, accounts, root)
            self.assertIsNone(blocked[LEND][two])
            self.assertIn("与账户核算不符", checks[0][2][3][7])

    def test_gap_with_trades_waits_for_repair_and_keeps_old_owners(self):
        days = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
        prior, first, gap, next_day, last = days
        trace = {d: {"exposure": snap(-1, -3, 10), "asset_pnl": {}, "notes": {}} for d in days}
        saved = trace[gap].pop("exposure")
        amounts = {g: dict.fromkeys(days, D(0)) for g in (LEND, CLIENT)}
        accounts = {first: cash(0, 4, 10, 10, [fill("new", 4, 10)]),
                    gap: cash(4, 6, 10, 10, [fill("add", 2, 10)]),
                    next_day: cash(6, 6, 10, 10, []), last: cash(6, 6, 10, 11, [])}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            broken, tables = attribute(days, first, trace, amounts, accounts, root)
            self.assertIsNone(broken[LEND][last])
            self.assertIn("此前", tables[0][2][-2][7])
            trace[gap]["exposure"] = saved
            repaired, _ = attribute(days, first, trace, amounts, accounts, root)
            self.assertEqual(repaired[LEND][last], D("1.5"))
            self.assertEqual(repaired[CLIENT][last], D("4.5"))
