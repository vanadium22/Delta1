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


def comparison_table(repo, day, prior, report, paths, replacement):
    groups = report["swap_business"]["groups"]

    def amount(group):
        return next((decimal_value(r["daily"]) for r in groups[group]["history"]["rows"] if r["day"] == day), None)

    def controls(stamp):
        swap = report["history_sources"].get(stamp, {}).get("path")
        return overview(swap, stamp, False), overview(paths.get(stamp), stamp, True)

    index = decimal_value(report["business_daily"].get(day, {}).get("pnl", {}).get("business_total"))
    parts = (index, amount("lending"), amount("client_position"), replacement)
    combined = total(parts)
    swap, strategy = controls(day)
    reference = total([swap, strategy])
    settings = desk_pnl.Settings(repo / "script_making")
    archive = desk_pnl.archive_path(settings, "pnl")
    files = {item["date"]: item["path"] for item in desk_pnl.local_files(archive, "pnl")}
    linear, previous = (linear_control(files, stamp) for stamp in (day, prior))

    following = report.get("following_date")
    later = linear_control(files, following)

    def income(name):
        return linear.get(name, {}).get("income_daily")

    def net(rows):
        return rows.get(GROUP, {}).get("net_total")

    gross = difference(income(GROUP), total([income(name) for name in desk_pnl.DESKS]))
    prior_values = controls(prior) if prior else (None, None)

    def aligned(name, today, last):
        candidates = [(stamp, data.get(name, {}).get("income_daily"))
                      for stamp, data in ((day, linear), (following, later))]
        hits = [(stamp, val) for stamp, val in candidates if val is not None and today is not None
                and abs(val - today) <= Decimal("0.05")]
        if len(hits) == 1 and (last is None or abs(hits[0][1] - last) > Decimal("0.05")):
            stamp, value = hits[0]
            return value, f"取 {stamp} 盈亏统计，与 {day} 日报金额相符，仅核对"
        return None, "收益日未唯一确认，未参与四业务合计"

    items = [
        ("指增", index, "含非策略台场外股指期货和一次 5524 净盈亏"),
        ("融券", parts[1], "含已归属场内对冲"),
        ("多头", parts[2], "含已归属场内对冲"),
        ("策略台", replacement, "5526 净盈亏替换策略台原股指期货"),
        ("四业务合计", combined, "以上四项合计，未分配项另核"),
        ("互换日报当日", swap, "收益总览 C31"),
        ("策略日报当日", strategy, "总表 D12"),
        ("同日两报合计", reference, "原报对照，未另加账户收益"),
        ("四业务减同日两报", difference(combined, reference), "仅供核对，差异不入账"),
        ("组内互换日报", *aligned(SWAP, swap, prior_values[0])),
        ("组内策略合约", *aligned(STRATEGY, strategy, prior_values[1])),
        ("组内财通专户", income(FUND), "原表参考，实际日期及与四业务重叠范围待核"),
        ("组内扣两台后收入", gross, "组内当日收入减指数及期权台收入，含财通，可能跨日"),
        ("pnl1 组内净利润变动", difference(net(linear), net(previous)), "原报表日参考，含两台，实际收益日待核"),
    ]
    rows = [(date.fromisoformat(day), name, rounded(value), note if value is not None else "待补或格式不符。" + note)
            for name, value, note in items]
    return "四业务核对", ("交易日", "核对项目", "金额（元）", "检查说明"), rows
