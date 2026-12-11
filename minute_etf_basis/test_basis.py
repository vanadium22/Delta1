from datetime import date
import unittest

import pandas as pd

from .basis import PRODUCTS, align, calculate, minute_labels


class BasisTests(unittest.TestCase):
    def test_opening_record_and_missing_minute_are_not_shifted(self):
        labels = minute_labels(date(2026, 12, 10))
        source = pd.DataFrame({
            "timestamp": ["2026-12-10 09:30", "2026-12-10 09:32", "2026-12-10 13:01"],
            "close": [99, 101, 102], "volume": [1, 2, 3],
        })
        result, audit = align(source, labels, {"source_rows": 3})
        self.assertEqual(len(result), 240)
        self.assertEqual(audit["excluded_labels"], ["2026-12-10T09:30:00+08:00"])
        self.assertTrue(pd.isna(result.close.iloc[0]))
        self.assertEqual(result.close.iloc[1], 101)
        self.assertEqual(len(audit["missing_labels"]), 238)

    def test_two_spot_legs_remain_independent_and_expiry_has_no_annualized_value(self):
        day = date(2026, 12, 18)
        labels = minute_labels(day)[:2]
        aligned, contracts, anchors = {}, {}, {}
        for product, (index, etf) in PRODUCTS.items():
            aligned[index] = pd.DataFrame({"close": [4000.0, 4000.0]}, index=labels)
            aligned[etf] = pd.DataFrame({"close": [4.01, None], "volume": [100, 0]}, index=labels)
            anchors[product] = dict(anchor_date="2026-12-17", index_anchor_close=4000.0,
                                    etf_unit_nav=4.0, etf_scale=1000.0)
            contracts[product] = [(product + "2612.CFE", day), (product + "2701.CFE", date(2027, 1, 15))]
            for contract, _ in contracts[product]:
                aligned[contract] = pd.DataFrame({"close": [3990.0, 3990.0]}, index=labels)
        result = calculate(day, aligned, contracts, anchors).loc[lambda d: d["product"].eq("IF")]
        self.assertEqual(result.index_basis_points.to_list(), [-10.0] * 4)
        self.assertAlmostEqual(result.etf_basis_points.iloc[0], -20.0)
        self.assertTrue(pd.isna(result.etf_basis_points.iloc[1]))
        self.assertTrue(result.iloc[:2].index_annualized_pct.isna().all())
        self.assertAlmostEqual(result.iloc[2].etf_annualized_pct, -20 / 4010 * 365 / 28 * 100)
