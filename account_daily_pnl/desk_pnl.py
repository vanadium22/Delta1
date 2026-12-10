"""Read the two desks from the D1 scheduled report's local linear archive."""

from datetime import date
import json
from pathlib import Path

from openpyxl import load_workbook

from script_making.downloads import archive_path, local_files, report_day
from script_making.query import HEADER_ROWS
from script_making.statistics import decimal_value
from script_making.storage import ReportError, Settings
from shared_data.io import atomic_json

from .daily_cache import decode, encode
from .ledger import ZERO, rounded, total
from .reporting import chart_days
from .strategy_pnl import WORKBOOK_ERRORS


DESKS = ("境内指数互换台", "境内期权对冲台")
SHEET = "累积盈亏统计"
COLUMNS = ("报表日", "日收益（元）", "日利息成本（元）", "累计利息成本（元）",
           "日净利润（元）", "累计净利润（元）", "原表行号", "来源", "状态")
FIELDS = {
    "income_daily": ("当日收入", "每日收入", "当日收益", "日收益", "当日交易收入", "当日交易收益"),
    "income_total": ("累计收入", "累积收入", "累计收益", "累积收益", "总收入", "收入", "交易收入"),
    "interest_daily": ("当日利息成本", "每日利息成本", "当日资金成本", "日利息成本", "当日利息费用", "当日利息支出"),
    "interest_total": ("累计利息成本", "累积利息成本", "利息成本", "累计资金成本", "资金成本", "利息费用", "利息支出"),
    "net_daily": ("当日净利润", "每日净利润", "日净利润"),
    "net_total": ("净利润", "累计净利润", "累积净利润"),
}


def summary_rows(path, day):
    with path.open("rb") as stream:
        book = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
        try:
            sheet = book[SHEET]
            sheet.reset_dimensions()
            if report_day(sheet["B3"].value) != date.fromisoformat(day):
                raise ReportError("累积盈亏统计 B3 与报表日不一致。")
            first = HEADER_ROWS[SHEET]
            rows = sheet.iter_rows(min_row=first, values_only=True)
            header = tuple(str(cell or "").strip() for cell in next(rows, ()))
            if header.count("交易台") != 1:
                raise ReportError("累积盈亏统计缺少唯一的交易台列。")
            desk_col = header.index("交易台")
            fields = {field: next((header.index(name) for name in names if header.count(name) == 1), None)
                      for field, names in FIELDS.items()}
            found = {}
            for number, row in enumerate(rows, first + 1):
                name = str(row[desk_col] or "").strip() if desk_col < len(row) else ""
                if name not in DESKS:
                    continue
                if name in found:
                    found[name] = ({}, None, "交易台行重复。")
                    continue
                metrics = {}
                for field, i in fields.items():
                    if i is not None and i < len(row) and row[i] is not None:
                        try:
                            metrics[field] = decimal_value(row[i], header[i])
                        except ReportError:
                            pass
                found[name] = (metrics, number, "")
            return found
        finally:
            book.close()


def cached_summary(path, day, cache_root):
    if cache_root is None:
        return summary_rows(path, day)
    stat = path.stat()
    identity = [str(path), stat.st_size, stat.st_mtime_ns]
    target = cache_root / f"{day}.json"
    try:
        cached = json.loads(target.read_text(encoding="utf-8"), object_hook=decode)
        if cached["version"] == 1 and cached["identity"] == identity:
            return cached["desks"]
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
        pass
    desks = summary_rows(path, day)
    after = path.stat()
    if (stat.st_size, stat.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ReportError("读取期间盈亏统计日报发生变化。")
    atomic_json(target, encode({"version": 1, "identity": identity, "desks": desks}))
    return desks


def desk_tables(repo, calendar, start, *, cache_root=None):
    calendar = sorted(set(calendar))
    days = chart_days(calendar, start)
    if not days:
        return [(name, COLUMNS, []) for name in DESKS]

    settings = Settings(repo / "script_making")
    base = archive_path(settings, "pnl")
    files = {item["date"]: item for item in local_files(base, "pnl")}
    anchor = next((day for day in reversed(calendar) if day < days[0]), None)
    snapshots, errors = {}, {}
    for day in ([anchor] if anchor else []) + days:
        if day not in files:
            continue
        try:
            snapshots[day] = cached_summary(Path(files[day]["path"]), day, cache_root)
        except WORKBOOK_ERRORS as exc:
            errors[day] = str(exc)
    tables = []
    for desk in DESKS:
        previous_day = anchor
        previous, _, _ = snapshots.get(anchor, {}).get(desk, ({}, None, ""))
        basis = {metric: previous.get(metric + "_total") for metric in ("interest", "net")}
        carry = dict.fromkeys(basis, ZERO)
        cumulative = carry.copy()
        rows = []
        for day in days:
            current, number, note = snapshots.get(day, {}).get(desk, ({}, None, "交易台待补。"))
            same_year = previous_day is not None and previous_day[:4] == day[:4]
            if previous_day and not same_year:
                carry = cumulative.copy()
                basis = dict.fromkeys(basis, ZERO)
            daily = {}
            for metric in ("income", "interest", "net"):
                day_value = current.get(metric + "_daily")
                close, prior = current.get(metric + "_total"), previous.get(metric + "_total")
                if day_value is None and close is not None and previous_day is not None:
                    day_value = (close - prior if same_year and prior is not None else
                                 close if not same_year and prior is not None else None)
                daily[metric] = day_value
                if metric != "income":
                    opening = basis[metric]
                    if close is not None and opening is not None:
                        cumulative[metric] = total([carry[metric], close - opening])
                    else:
                        cumulative[metric] = total([cumulative[metric], day_value])
            status = errors.get(day) or ("盈亏统计日报未归档。" if day not in files else note)
            if not status:
                missing = [label for label, value in zip(COLUMNS[1:6], (
                    daily["income"], daily["interest"], cumulative["interest"], daily["net"], cumulative["net"]))
                           if value is None]
                if missing:
                    status = "待补：" + "、".join(missing)
            rows.append((date.fromisoformat(day), rounded(daily["income"]), rounded(daily["interest"]),
                         rounded(cumulative["interest"]) if number is not None else None, rounded(daily["net"]),
                         rounded(cumulative["net"]) if number is not None else None, number,
                         files.get(day, {}).get("name"), status))
            previous_day, previous = day, current
        tables.append((desk, COLUMNS, rows))
    return tables
