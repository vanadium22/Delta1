"""Read-only latest-day comparison. No control amount feeds business PnL."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from script_making.downloads import report_day
from . import desk_pnl
from .index_positions import decimal_value
from .ledger import rounded, total
from .position_reconciliation import difference
from .strategy_pnl import WORKBOOK_ERRORS

GROUP = "境内权益互换台"
SWAP, STRATEGY, FUND = "互换日报", "策略合约", "财通专户"


def overview(path, day, strategy):
    if not path:
        return None
    try:
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            sheet, stamp, label, amount, expected = (
                ("总表", "J5", "C12", "D12", "总计") if strategy else
                ("收益总览", "K5", "B31", "C31", "当日累计总盈亏"))
            ws = book[sheet]
            if report_day(ws[stamp].value) == date.fromisoformat(day) and str(
                    ws[label].value).strip().rstrip("：:") == expected:
                return decimal_value(ws[amount].value)
        finally:
            book.close()
    except WORKBOOK_ERRORS:
        return None


def linear_control(files, day):
    if day not in files:
        return {}
    try:
        rows = desk_pnl.summary_rows(Path(files[day]), day, (*desk_pnl.DESKS, GROUP, SWAP, STRATEGY, FUND))
        return {name: metrics for name, (metrics, _, _) in rows.items()}
    except WORKBOOK_ERRORS:
        return {}


def resolve_dates(calendar, start, linear_files, swaps, strategies):
    """Match the two independent linear rows before reading account history."""
    result, issues, cache = {}, [], {}
    prior = dict(zip(calendar[1:], calendar))
    for i, day in enumerate(calendar):
        if day < start:
            continue
        controls = linear_control(linear_files, day)
        dates = {}
        for key, name, paths in (("swap", SWAP, swaps), ("strategy", STRATEGY, strategies)):
            value = controls.get(name, {}).get("income_daily")
            if value is None:
                issues.append(f"盈亏统计（{day} 缺少{name}当日收入或报表日无效）")
                continue
            hits = []
            for stamp in calendar[max(0, i - 1):i + 1]:
                if (key, stamp) not in cache:
                    cache[key, stamp] = overview(paths.get(stamp), stamp, key == "strategy")
                amount = cache[key, stamp]
                if amount is not None and abs(amount - value) <= Decimal("0.05"):
                    hits.append(stamp)
            if len(hits) != 1:
                source = "收益互换" if key == "swap" else "策略台"
                issues.append(f"{source}（{day} {name}收入 {value:,.2f} 与当日及前一交易日无法唯一匹配）")
                continue
            previous = result.get(prior.get(day), {}).get(key)
            if previous and prior.get(hits[0]) != previous:
                issues.append(f"盈亏统计（{day} {name}实际日重复或跳日，{previous} 至 {hits[0]}）")
            dates[key] = hits[0]
        result[day] = dates
    return result, issues


def mapping_table(dates):
    rows = [(date.fromisoformat(day), pair["swap"], pair["strategy"], day)
            for day, pair in dates.items()]
    return "报表日与实际日", ("报表日", "互换实际日（含2602、5524）", "策略实际日（含5526）", "指数台和期权台源报表日"), rows


def comparison_table(repo, day, prior, report, paths, replacement):
    groups = report["swap_business"]["groups"]

    def amount(group):
        return next((decimal_value(r["daily"]) for r in groups[group]["history"]["rows"] if r["day"] == day), None)

    dates = report["actual_dates"][day]
    swap_day, strategy_day = dates["swap"], dates["strategy"]
    swap = overview(report["history_sources"][swap_day]["path"], swap_day, False)
    strategy = overview(paths[strategy_day], strategy_day, True)
    index = decimal_value(report["business_daily"].get(swap_day, {}).get("pnl", {}).get("business_total"))
    parts = (index, amount("lending"), amount("client_position"), replacement)
    combined = total(parts)
    reference = total([swap, strategy])
    settings = desk_pnl.Settings(repo / "script_making")
    archive = desk_pnl.archive_path(settings, "pnl")
    files = {item["date"]: item["path"] for item in desk_pnl.local_files(archive, "pnl")}
    linear, previous = (linear_control(files, stamp) for stamp in (day, prior))

    def income(name):
        return linear.get(name, {}).get("income_daily")

    def net(rows):
        return rows.get(GROUP, {}).get("net_total")

    gross = difference(income(GROUP), total([income(name) for name in desk_pnl.DESKS]))
    items = [
        ("指增", index, "含非策略台场外股指期货和一次 5524 净盈亏"),
        ("融券", parts[1], "含已归属场内对冲"),
        ("多头", parts[2], "含已归属场内对冲"),
        ("策略台", replacement, "5526 净盈亏替换策略台原股指期货"),
        ("四业务合计", combined, "以上四项合计，未分配项另核"),
        ("互换日报", swap, f"实际日 {swap_day}，收益总览 C31"),
        ("策略日报", strategy, f"实际日 {strategy_day}，总表 D12"),
        ("对应两报合计", reference, "原报对照，未另加账户收益"),
        ("四业务减对应两报", difference(combined, reference), "仅供核对，差异不入账"),
        ("组内互换日报", income(SWAP), f"对应互换实际日 {swap_day}"),
        ("组内策略合约", income(STRATEGY), f"对应策略实际日 {strategy_day}"),
        ("组内财通专户", income(FUND), "原表参考，实际日期及与四业务重叠范围待核"),
        ("组内扣两台后收入", gross, "组内当日收入减指数及期权台收入，含财通"),
        ("四业务减组内互换及策略", difference(combined, total([income(SWAP), income(STRATEGY)])), "剔除两台和财通，仅核对，不入账"),
        ("pnl1 组内净利润变动", difference(net(linear), net(previous)), "原报表日参考，含两台，实际收益日待核"),
    ]
    rows = [(date.fromisoformat(day), name, rounded(value), note if value is not None else "待补或格式不符。" + note)
            for name, value, note in items]
    return "四业务核对", ("报表日", "核对项目", "金额（元）", "检查说明"), rows
