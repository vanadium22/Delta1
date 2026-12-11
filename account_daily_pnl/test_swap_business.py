from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shared_data.io import sha256

from .swap_business import CHARTS, EXCLUDED_COUNTERPARTIES, daily_changes, publish_swap_business
from .swap_report import EARNINGS_COLUMNS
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
