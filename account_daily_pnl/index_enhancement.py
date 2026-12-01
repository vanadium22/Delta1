"""Read OTC index-enhancement balances and match the 5524 account by trading day."""

from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
from unicodedata import normalize

from openpyxl import load_workbook

from shared_data.io import atomic_json, sha256

from .ledger import ZERO, rounded, total
from .series import SERIES_FILENAME, load_series
from .strategy_pnl import WORKBOOK_ERRORS
from .swap_report import EARNINGS_COLUMNS, POSITION_COLUMNS, VALUATION_SHEET, ReportError, check_swap, valuation_columns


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
            amounts = tuple(decimal_value(row[field]) for field in EARNINGS_COLUMNS)
            currency = label(row["交易货币"]).upper()
            contract = label(row["合约编号"])
            if group and not (contract and code):
                raise ReportError(f"「{VALUATION_SHEET}」第 {number} 行缺少合约编号或标的物代码。")
            if not (contract and code):
                continue
            key = (contract, code)
            # Compare amounts and attribution before ignoring a repeated contract/underlying.
            position = tuple(decimal_value(row[field]) for field in POSITION_COLUMNS)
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


def publish_index_enhancement(repo, outputs, swap, *, calendar_days=(), local_only=False):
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
    snapshots = {}
    positions = {}

    def read_checked(checked):
        if not checked["date"]:
            return None
        try:
            snapshot, evidence = read_snapshot(checked)
        except WORKBOOK_ERRORS as exc:
            notes.append(f"{checked['date']} 指数增强估值检查失败：{exc}")
            return None
        notes.extend(f"{snapshot['date']} {note}" for note in snapshot["issues"][:3])
        snapshots[snapshot["date"]] = snapshot
        positions[snapshot["date"]] = evidence
        return snapshot

    latest = read_checked(swap)
    common = None
    if swap["date"]:
        eligible_days = {day for day in usable if day <= swap["date"]}
        while eligible_days:
            if latest and max(eligible_days) == latest["date"]:
                candidate = latest
                eligible_days.remove(candidate["date"])
            else:
                checked = check_swap(repo, max(eligible_days), local_only=local_only, eligible_days=eligible_days)
                if not checked["date"]:
                    notes.extend(checked["notes"])
                    break
                eligible_days = {day for day in eligible_days if day < checked["date"]}
                candidate = read_checked(checked)
            if candidate and candidate["totals"]["otc_hedge"] is not None:
                common = candidate["date"]
                break

    def account_values(day):
        row = rows[day]
        return {"date": day, **{field: row[field] for field in ("net_pnl", "ytd_net_pnl", "pnl_source", "status")}}

    def anchor_snapshot(day):
        if day is None:
            return None
        if day not in snapshots:
            try:
                source = check_swap(repo, day, local_only=local_only, eligible_days={day})
            except (OSError, ValueError) as exc:
                notes.append(f"{day} 对账基准日报检查失败：{exc}")
                snapshots[day] = None
            else:
                snapshots[day] = read_checked(source)
                if snapshots[day] is None:
                    notes.extend(source["notes"])
        return snapshots[day]

    comparison = None
    if common:
        day_order = [day for day in calendar_days if day <= common]
        prior = max((day for day in day_order if day < common), default=None)
        year_start = min((day for day in day_order if day[:4] == common[:4]), default=common)
        year_anchor = max((day for day in day_order if day < year_start), default=None)
        comparison = {"date": common}
        for period, anchor_day, account_field in (("daily", prior, "net_pnl"), ("ytd", year_anchor, "ytd_net_pnl")):
            anchor = anchor_snapshot(anchor_day)
            crossing = anchor_day and anchor_day[:4] != common[:4]
            new_year = anchor_snapshot(year_start) if anchor and crossing else None
            usable_anchor = anchor if not crossing or new_year else None
            section = period_comparison(snapshots[common], usable_anchor, positions[common],
                                        positions.get(anchor_day, {}),
                                        rollover_positions=positions.get(year_start) if crossing else None,
                                        account_value=rows[common][account_field])
            if usable_anchor is None:
                missing = year_start if anchor and crossing else anchor_day
                section["notes"].append(f"缺可用的场外基准日报 {missing or '或基准交易日'}。")
            section.update(anchor_date=anchor_day, anchor=anchor, rollover=new_year)
            comparison[period] = section
            notes.extend(section["notes"])

    report = {"schema_version": 2, "requested_date": swap.get("requested_date"),
              "valuation_date": swap["date"], "source_date": swap.get("source_date"), "currency": "CNY",
              "source": None if not swap["date"] else {"path": swap["path"], "sheet": VALUATION_SHEET,
                                                        "date": swap["date"], "sha256": swap["sha256"]},
              "earnings_columns": EARNINGS_COLUMNS, "deduplication_key": KEY_FIELDS,
              "customer_indexes": CUSTOMER_INDEXES, "otc": latest, "common_otc": snapshots.get(common),
              "comparison": comparison,
              "account": {"id": ACCOUNT_ID, "file": str(path.resolve()), "sha256": fingerprint, "through": through,
                          "latest": account_values(through), "last_available_date": max(usable, default=None),
                          "same_day": account_values(common) if common else None}, "notes": notes}
    chart = outputs / CHART_NAME
    write_index_enhancement_chart(chart, report)
    report["chart_sha256"] = sha256(chart)
    atomic_json(outputs / REPORT_NAME, report)
    for note in notes[len(swap["notes"]):][-3:]:
        print(f"指数增强数据检查：{note}", flush=True)
    print(f"指数增强收益图：{chart}，估值日 {swap['date'] or '待补'}，共同交易日 {common or '待补'}。", flush=True)
    return report
