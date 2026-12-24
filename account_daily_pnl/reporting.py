"""The trading-day window used in daily business report charts."""

from decimal import Decimal

from .ledger import ZERO, total


REPORTING_START = "2026-12-14"


def report_target(completed, requested=None):
    """The verified exchange calendar excludes the Shanghai run date."""
    if len(completed) < 2:
        raise ValueError("基准日之后尚无足够的交易日计算 T-2。")
    cutoff = completed[-2]
    if requested and (requested not in completed or requested > cutoff):
        raise ValueError(f"{requested} 必须为基准日之后且不晚于 T-2（{cutoff}）的交易日。")
    return requested or cutoff


def aligned_accounts(rows, dates):
    lookup = {(r["day"], r["account"]): r["pnl"] for r in rows}
    result = []
    for day, pair in dates.items():
        values = {account: lookup.get((pair[key], account))
                  for account, key in (("2602", "swap"), ("5524", "swap"), ("5526", "strategy"))}
        values["合计"] = total(list(values.values()))
        result.extend({"day": day, "account": account, "pnl": value, "dates": pair}
                      for account, value in values.items())
    return result


def account_chart_rows(rows, start):
    """Rebase the plot without changing archival account totals or series."""
    result, sums = [], {}
    for row in rows:
        if row["day"] < start:
            continue
        key = row["account"]
        sums[key] = total([sums.get(key, ZERO), row["pnl"]])
        result.append({**row, "interval_pnl": sums[key]})
    return result


def review_items(report):
    """Only explicit gaps in computed rows qualify. A stale or absent report never does."""
    business = report.get("swap_business", {})
    result = {}
    year = max(report.get("actual_dates", {}), default="")[:4]
    for group, title in (("lending", "融券"), ("client_position", "多头业务")):
        history = business.get("groups", {}).get(group, {}).get("history", {})
        for row in history.get("rows", []):
            day = row["day"]
            if day[:4] != year:
                continue
            actual = report.get("actual_dates", {}).get(day, {}).get("swap")
            if actual and actual == row.get("actual_day") and row.get("daily", False) is None:
                reason = business.get("trace", {}).get(actual, {}).get("missing", {}).get(group)
                if reason:
                    result[day, title] = f"{day} {title}（实际日 {actual}）{reason}"
    return result


def incomplete_reports(target, strategy_day, report):
    reporting = report["reporting"]
    latest = {"策略台": strategy_day, "指增收益": reporting["profit"]["annual"]["latest"],
              "指数敞口": reporting["exposure"]["latest"], **report["desk_days"]}
    latest.update(reporting.get("sources_through", {}))
    for group, title in (("lending", "融券"), ("client_position", "多头业务")):
        annual = report["swap_business"]["groups"][group]["annual"]
        rows = annual.get("rows", [])
        if (rows and rows[-1]["day"] == target and rows[-1]["daily"] is None
                and (target, title) in review_items(report)):
            continue
        latest[title] = annual["latest"]
    return [f"{title}（{day or '无数据'}）" for title, day in latest.items() if day != target] + report.get("date_issues", [])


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


def profit_views(calendar, start, amounts, differences=None, *, actual_dates=None, business="swap"):
    if actual_dates:
        values = {day: pair[business] for day, pair in actual_dates.items()}
        views = profit_views(values, min(values), {d: amounts.get(a) for d, a in values.items()},
                             {d: differences.get(a) for d, a in values.items()} if differences is not None else None)
        _, annual = views["annual"]
        if annual:
            views["annual"] = (annual[0]["day"], annual)
        for _, rows in views.values():
            for row in rows:
                row["actual_day"] = values[row["day"]]
        return views
    calendar = tuple(calendar)
    year = max(calendar, default=start)[:4]
    annual_start = max(start, f"{year}-01-01")
    return {scope: (anchor, profit_rows(chart_days(calendar, anchor), amounts, differences))
            for scope, anchor in (("annual", annual_start), ("history", start))}


def latest_row(rows, *keys):
    return next((row for row in reversed(rows) if all(row[key] is not None for key in keys)), None)


def stored_rows(rows):
    return [{key: str(value) if isinstance(value, Decimal) else value for key, value in row.items()} for row in rows]
