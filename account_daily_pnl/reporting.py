"""The trading-day window used in daily business report charts."""

from decimal import Decimal

from .ledger import ZERO, total


REPORTING_START = "2026-12-01"


def chart_days(calendar, start):
    return sorted({day for day in calendar if day >= start})


def profit_rows(days, amounts, differences=None):
    """A missing trading day blocks the cumulative figure until the day is repaired."""
    cumulative = ZERO
    cumulative_difference = ZERO
    rows = []
    for day in days:
        daily = amounts.get(day)
        cumulative = total([cumulative, daily])
        row = {"day": day, "daily": daily, "cumulative": cumulative}
        if differences is not None:
            difference = differences.get(day)
            cumulative_difference = total([cumulative_difference, difference])
            row.update(difference=difference, cumulative_difference=cumulative_difference)
        rows.append(row)
    return rows


def profit_views(calendar, start, amounts, differences=None):
    calendar = tuple(calendar)
    year = max(calendar, default=start)[:4]
    annual_start = max(start, f"{year}-01-01")
    return {scope: (anchor, profit_rows(chart_days(calendar, anchor), amounts, differences))
            for scope, anchor in (("annual", annual_start), ("history", start))}


def latest_row(rows, *keys):
    return next((row for row in reversed(rows) if all(row[key] is not None for key in keys)), None)


def stored_rows(rows):
    return [{key: str(value) if isinstance(value, Decimal) else value for key, value in row.items()} for row in rows]
