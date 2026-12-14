"""Conditional close-to-close scenarios for independent entry dates."""

from bisect import bisect_right
from calendar import monthrange
from datetime import date
from math import fsum

from . import analytics


def add_months(day, months):
    current = date.fromisoformat(day)
    year, month = divmod(current.year * 12 + current.month - 1 + months, 12)
    return date(year, month + 1, min(current.day, monthrange(year, month + 1)[1])).isoformat()


def path_result(values):
    if any(value is None for value in values):
        return None
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        worst = max(worst, 1 - value / peak)
    return {"return": values[-1] / values[0] - 1, "drawdown": worst}


def distribution(values):
    ordered = sorted(values)
    if not ordered:
        return None
    def quantile(p):
        index = (len(ordered) - 1) * p
        low = int(index)
        return ordered[low] + (ordered[min(low + 1, len(ordered) - 1)] - ordered[low]) * (index - low)
    return {key: quantile(p) for key, p in (("min", 0), ("p05", .05), ("median", .5), ("p95", .95), ("max", 1))}


def paths(quotes, benchmark, positions, days):
    indexed = analytics.quote_index(quotes)
    observations, latest = analytics.stock_observations(indexed, days[0])
    index_values, basket_values, carried = [], [], []
    for day in days:
        quote = indexed.get(("index", benchmark, day))
        index_values.append(quote["close"] if quote else None)
        marks, carry, missing, _ = analytics.valuation_marks(observations[day], latest, positions)
        basket_values.append(fsum(positions[code] * price for code, price in marks.items()) if positions and not missing else None)
        carried.append(bool(carry))
        latest.update((code, row["close"]) for code, row in observations[day].items())

    return index_values, basket_values, carried


def study(series, days, entry_end, as_of, threshold, horizons):
    index_values, basket_values, carried = series
    candidates = [i for i, day in enumerate(days) if day <= entry_end and index_values[i] is not None
                  and index_values[i] < threshold]
    results = []
    for months in horizons:
        samples = []
        pending = 0
        for start in candidates:
            target = add_months(days[start], months)
            if target > as_of:
                pending += 1
                continue
            end = bisect_right(days, target) - 1
            index = path_result(index_values[start:end + 1])
            basket = path_result(basket_values[start:end + 1]) if not carried[start] else None
            reasons = []
            if index is None:
                reasons.append("缺指数收盘 " + days[index_values.index(None, start, end + 1)])
            if basket is None:
                reasons.append("建仓日缺实际收盘" if carried[start] else
                               "缺篮子估值 " + days[basket_values.index(None, start, end + 1)])
            samples.append({"reason": "、".join(reasons),"entry": days[start], "close": index_values[start], "exit": days[end], "index": index,
                            "basket": basket, "carried": basket is not None and any(carried[start:end + 1])})
        summaries = {}
        for asset in ("index", "basket"):
            valid = [row[asset] for row in samples if row[asset] is not None]
            summaries[asset] = {"count": len(valid), "missing": len(samples) - len(valid),
                                **{field: distribution([row[field] for row in valid]) for field in ("return", "drawdown")}}
        results.append({"months": months, "pending": pending, "samples": samples, **summaries})
    unknown = sum(day <= entry_end and index_values[i] is None for i, day in enumerate(days))
    return {"entries": len(candidates), "unknown": unknown, "windows": results}
