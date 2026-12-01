"""Read OTC index-enhancement balances and match the 5524 account by trading day."""

from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from unicodedata import normalize

from openpyxl import load_workbook

from shared_data.io import atomic_json, sha256

from .ledger import ZERO, rounded, total
from .series import SERIES_FILENAME, load_series
from .strategy_pnl import WORKBOOK_ERRORS
from .swap_report import (EARNINGS_COLUMNS, POSITION_COLUMNS, VALUATION_SHEET, ReportError, check_swap_history,
                          validate_swap, valuation_columns)


CHART_NAME = "指数增强收益.png"
REPORT_NAME = "index_enhancement_pnl.json"
ACCOUNT_ID = "5524"
CUSTOMER_INDEXES = {"000852.SH": "中证1000", "000905.SH": "中证500", "000300.SH": "沪深300"}
QUANT_DESK = re.compile(r"量化(?:策略)?交易台\s*[0-9]+")
GROUPS = ("customer", "otc_hedge")
PNL_METRICS = {"customer": "指增空头", "otc_hedge": "场外对冲", "on_exchange_hedge": "5524 场内对冲",
               "all_hedges": "所有对冲", "business_total": "指数增强合计"}
KEY_FIELDS = ("业务日", "合约编号", "标的物代码")


def decimal_value(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def amount_text(value):
    return format(rounded(value), "f") if value is not None else None


def label(value):
    return normalize("NFKC", str(value)).strip() if value is not None else ""


def row_group(row, code, quant_desk):
    direction = label(row["我方资产方向"]), label(row["我方利率方向"])
    if direction == ("空头", "支付") and code in CUSTOMER_INDEXES and "ETF" not in label(row["标的物名称"]).upper():
        return "customer"
    if direction == ("多头", "收取") and quant_desk:
        return "otc_hedge"
    return None


def read_snapshot(report):
    path = Path(report["path"])
    fingerprint = sha256(path)
    if fingerprint != report["sha256"]:
        raise ReportError("估值文件在校验后发生变化，请重新运行。")
    records = {}
    issues = []
    duplicates = 0
    internal_shorts = 0
    hedge_outside_indexes = 0
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book[VALUATION_SHEET]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(min_row=2, values_only=True)
        columns = valuation_columns(rows)
        has_rows = False
        for number, cells in enumerate(rows, 3):
            if not any(cell is not None for cell in cells):
                continue
            has_rows = True
            row = {name: cells[index] if index < len(cells) else None for name, index in columns.items()}
            code = label(row["标的物代码"]).upper()
            counterparty = label(row["交易对手名称"])
            quant_desk = bool(QUANT_DESK.fullmatch(counterparty))
            group = row_group(row, code, quant_desk)
            amounts = tuple(decimal_value(row[field]) for field in EARNINGS_COLUMNS) if group else ()
            currency = label(row["交易货币"]).upper()
            contract = label(row["合约编号"])
            if group and not (contract and code):
                raise ReportError(f"「{VALUATION_SHEET}」第 {number} 行缺少合约编号或标的物代码。")
            if not (contract and code):
                continue
            key = (contract, code)
            # Compare amounts and attribution before ignoring a repeated contract/underlying.
            position = tuple(decimal_value(row[field]) for field in POSITION_COLUMNS) if group else ()
            record = (group, counterparty, currency, row["我方资产方向"], row["我方利率方向"], amounts, position)
            if key in records:
                previous, previous_number = records[key]
                if group or previous[0]:
                    if record != previous:
                        raise ReportError(f"「{VALUATION_SHEET}」第 {previous_number}、{number} 行的合约标的重复且内容不同。")
                    duplicates += 1
                continue
            records[key] = (record, number)
            internal_shorts += group == "customer" and quant_desk
            hedge_outside_indexes += group == "otc_hedge" and code not in CUSTOMER_INDEXES
        if not has_rows:
            raise ReportError(f"「{VALUATION_SHEET}」没有数据行。")
    finally:
        book.close()
    if sha256(path) != fingerprint:
        raise ReportError("统计期间估值文件发生变化，请重新运行。")

    groups = {group: [] for group in GROUPS}
    positions = {}
    for key, ((group, _, currency, _, _, amounts, position), number) in records.items():
        if group and currency != "CNY":
            issues.append(f"第 {number} 行交易货币需核验，四项收益留空。")
            amounts = (None,) * len(EARNINGS_COLUMNS)
        elif group:
            for field, amount in zip(EARNINGS_COLUMNS, amounts):
                if amount is None:
                    issues.append(f"第 {number} 行「{field}」缺值。")
        positions[key] = (group, all(value == ZERO for value in (*position, *amounts[2:])), amounts)
        if group:
            groups[group].append(amounts)

    subtotals = {group: tuple(total(list(values)) for values in zip(*rows)) if rows else (ZERO,) * len(EARNINGS_COLUMNS)
                 for group, rows in groups.items()}
    subtotals["otc_total"] = tuple(total(list(values)) for values in zip(*subtotals.values()))
    snapshot = {"date": report["date"], "path": str(path.resolve()), "sheet": VALUATION_SHEET, "sha256": fingerprint,
                "rows": {group: len(rows) for group, rows in groups.items()}, "duplicates": duplicates,
                "internal_customer_rows": internal_shorts, "hedge_outside_indexes": hedge_outside_indexes,
                "amounts": {group: [amount_text(value) for value in values] for group, values in subtotals.items()},
                "totals": {group: amount_text(total(list(values))) for group, values in subtotals.items()}, "issues": issues}
    return snapshot, positions


def period_comparison(current, anchor, current_positions, anchor_positions, *, rollover_positions, account_value):
    changes = {group: None for group in GROUPS}
    notes = []
    adjustments = {group: ZERO for group in GROUPS}
    if current and anchor:
        blocked = set()
        retired = dict.fromkeys(GROUPS, 0)
        for key, (group, settled, values) in anchor_positions.items():
            if key in current_positions:
                close_group = current_positions[key][0]
                if close_group != group:
                    blocked.update((group, close_group))
            elif rollover_positions is not None and key not in rollover_positions and group and settled:
                realized = total(list(values[:2]))
                if realized is not None:
                    adjustments[group] += realized
                    retired[group] += 1
                else:
                    blocked.add(group)
            elif group and not (settled and all(value == ZERO for value in values)):
                blocked.add(group)
        for group in GROUPS:
            start = total([total(list(values)) for leg, _, values in anchor_positions.values() if leg == group])
            end = total([total(list(values)) for leg, _, values in current_positions.values() if leg == group])
            if group in blocked:
                notes.append(f"{PNL_METRICS[group]}有退出或改归属的合约待核。")
            elif start is None or end is None:
                notes.append(f"{PNL_METRICS[group]}在期间端点缺少收益字段。")
            else:
                changes[group] = end - start + adjustments[group]
                if retired[group]:
                    notes.append(f"{PNL_METRICS[group]}衔接跨年已结清退出的 {retired[group]} 个合约标的。")
    changes["on_exchange_hedge"] = decimal_value(account_value)
    changes["all_hedges"] = total([changes["otc_hedge"], changes["on_exchange_hedge"]])
    changes["business_total"] = total([changes["customer"], changes["all_hedges"]])
    return {"pnl": {key: amount_text(value) for key, value in changes.items()},
            "rollover_adjustments": {group: amount_text(adjustments[group]) for group in GROUPS}, "notes": notes}


def read_archived_snapshot(path, day, cache_root, *, expected_sha=None):
    path = Path(path).resolve()
    stat = path.stat()
    identity = [str(path), stat.st_size, stat.st_mtime_ns]
    cached_file = cache_root / f"{day}.json" if cache_root is not None else None
    if cached_file and cached_file.is_file():
        try:
            saved = json.loads(cached_file.read_text(encoding="utf-8"))
            snapshot = saved["snapshot"]
            if (saved["version"] == 1 and saved["identity"] == identity and snapshot["date"] == day
                    and (expected_sha is None or expected_sha == snapshot["sha256"])):
                positions = {tuple(key): (None, False, ()) for key in saved["other_keys"]}
                positions.update({(contract, code): (group, settled, tuple(map(decimal_value, values)))
                                  for contract, code, group, settled, values in saved["positions"]})
                return snapshot, positions
        except (OSError, KeyError, TypeError, ValueError):
            pass

    digest = expected_sha or sha256(path)
    print(f"指数增强历史估值：解析 {day} 的本地日报。", flush=True)
    if expected_sha is None:
        validate_swap(path, day)
    snapshot, positions = read_snapshot({"path": path, "date": day, "sha256": digest})
    if cached_file:
        selected = [[*key, group, settled, [str(value) if value is not None else None for value in values]]
                    for key, (group, settled, values) in positions.items() if group]
        atomic_json(cached_file, {"version": 1, "identity": identity, "snapshot": snapshot,
                                  "positions": selected, "other_keys": [list(k) for k, v in positions.items() if not v[0]]})
    return snapshot, positions


def publish_index_enhancement(repo, outputs, swap, *, calendar_days=(), cache_root=None, local_only=False):
    from .charts import write_index_enhancement_chart

    path = outputs / SERIES_FILENAME
    fingerprint = sha256(path)
    series = load_series(path)
    if sha256(path) != fingerprint:
        raise ReportError("读取期间账户收益文件发生变化，请重新运行。")
    rows = {r["trading_date"]: r for r in series["rows"] if r["account_id"] == ACCOUNT_ID}
    through = series["through"]
    usable = {day: row for day, row in rows.items() if decimal_value(row["net_pnl"]) is not None}
    notes = list(swap["notes"])
    cutoff = min(through, swap["date"]) if swap["date"] else through
    year = cutoff[:4]
    days = sorted(day for day in set(calendar_days) if day[:4] == year and day <= cutoff)
    year_anchor = max((day for day in calendar_days if day[:4] < year), default=None)
    needed = [day for day in (year_anchor, *days[:1], *reversed(days[1:])) if day]
    try:
        last_report = json.loads((outputs / REPORT_NAME).read_text(encoding="utf-8"))
        retry_days = last_report.get("coverage", {}).get("unreadable_reports", [])
    except (OSError, ValueError):
        retry_days = []
    try:
        sources, source_notes = check_swap_history(repo, needed, local_only=local_only, retry_days=retry_days)
        notes.extend(source_notes)
    except (OSError, ValueError) as exc:
        sources = {}
        notes.append(f"历史日报归档读取待补：{exc}")
    verified = {}
    unreadable = set()

    def read_day(day):
        if not day:
            return None, {}
        latest_day = day == swap["date"]
        path = swap["path"] if latest_day else sources.get(day)
        if path is None:
            return None, {}
        try:
            snapshot, positions = read_archived_snapshot(path, day, cache_root,
                                                         expected_sha=swap["sha256"] if latest_day else None)
        except WORKBOOK_ERRORS as exc:
            unreadable.add(day)
            notes.append(f"{day} 指数增强估值检查失败：{exc}")
            return None, {}
        verified[day] = {key: snapshot[key] for key in ("path", "date", "sheet", "sha256")}
        notes.extend(f"{day} {issue}" for issue in snapshot["issues"][:3])
        return snapshot, positions

    latest, latest_positions = read_day(swap["date"])
    end_of_year = read_day(year_anchor)
    first_of_year = read_day(days[0]) if days and days[0] != swap["date"] else (latest, latest_positions)
    previous_day, previous = year_anchor, end_of_year
    comparison = common_otc = None
    timeline = []
    for index, day in enumerate(days):
        current = (latest, latest_positions) if day == swap["date"] else first_of_year if not index else read_day(day)
        snapshot, positions = current
        account = rows.get(day, {})
        daily_roll = first_of_year[1] if not index and first_of_year[0] else None
        daily = period_comparison(snapshot, previous[0], positions, previous[1], rollover_positions=daily_roll,
                                  account_value=account.get("net_pnl"))
        annual = period_comparison(snapshot, end_of_year[0] if first_of_year[0] else None, positions, end_of_year[1],
                                   rollover_positions=first_of_year[1] if first_of_year[0] else None,
                                   account_value=account.get("ytd_net_pnl"))
        for label, section, anchor_day, anchor, rollover in (
            ("当日", daily, previous_day, previous[0], first_of_year[0] if not index else None),
            ("年内累计", annual, year_anchor, end_of_year[0], first_of_year[0]),
        ):
            section.update(anchor_date=anchor_day, anchor=anchor, rollover=rollover)
            if anchor is None:
                section["notes"].append(f"{label}缺场外基准日报 {anchor_day}。" if anchor_day else f"{label}场外基准日待核。")
            if section["pnl"]["on_exchange_hedge"] is None:
                section["notes"].append(f"{day} 5524 的{label}净盈亏缺项。")
        if not first_of_year[0] and days:
            annual["notes"].append(f"年内累计缺开年首个交易日估值日报 {days[0]}。")
        timeline.append({"date": day, "daily": daily["pnl"], "ytd": annual["pnl"],
                         "daily_notes": daily["notes"], "ytd_notes": annual["notes"]})
        if snapshot and snapshot["totals"]["otc_hedge"] is not None and any(
            decimal_value(account.get(key)) is not None for key in ("net_pnl", "ytd_net_pnl")
        ):
            comparison = {"date": day, "daily": daily, "ytd": annual}
            common_otc = snapshot
        previous_day, previous = day, current

    def account_values(day):
        return {"date": day, **{field: rows[day][field] for field in ("net_pnl", "ytd_net_pnl", "pnl_source", "status")}}

    common = comparison["date"] if comparison else None
    if comparison:
        notes.extend(comparison["daily"]["notes"] + comparison["ytd"]["notes"])
    coverage = {"year": year, "year_anchor": year_anchor, "first_trading_date": days[0] if days else None,
                "missing_reports": sorted(set(needed) - verified.keys()), "unreadable_reports": sorted(unreadable),
                "daily_total_days": sum(row["daily"]["business_total"] is not None for row in timeline),
                "ytd_total_days": sum(row["ytd"]["business_total"] is not None for row in timeline)}
    report = {"schema_version": 3, "requested_date": swap.get("requested_date"),
              "valuation_date": swap["date"], "source_date": swap.get("source_date"), "currency": "CNY",
              "source": None if not swap["date"] else {"path": swap["path"], "sheet": VALUATION_SHEET,
                                                        "date": swap["date"], "sha256": swap["sha256"]},
              "earnings_columns": EARNINGS_COLUMNS, "deduplication_key": KEY_FIELDS,
              "customer_indexes": CUSTOMER_INDEXES, "otc": latest, "common_otc": common_otc,
              "comparison": comparison, "timeline": timeline, "history_sources": verified, "coverage": coverage,
              "account": {"id": ACCOUNT_ID, "file": str(path.resolve()), "sha256": fingerprint, "through": through,
                          "latest": account_values(through), "last_available_date": max(usable, default=None),
                          "same_day": account_values(common) if common else None}, "notes": notes}
    chart = outputs / CHART_NAME
    write_index_enhancement_chart(chart, report)
    report["chart_sha256"] = sha256(chart)
    atomic_json(outputs / REPORT_NAME, report)
    for note in notes[len(swap["notes"]):][-3:]:
        print(f"指数增强数据检查：{note}", flush=True)
    print(f"指数增强历史日报缺 {len(coverage['missing_reports'])} 日；"
          f"总收益可画当日 {coverage['daily_total_days']} 日、年内累计 {coverage['ytd_total_days']} 日。", flush=True)
    print(f"指数增强收益图：{chart}，估值日 {swap['date'] or '待补'}，共同交易日 {common or '待补'}。", flush=True)
    return report
