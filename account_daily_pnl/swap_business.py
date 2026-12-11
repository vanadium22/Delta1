"""Daily P&L from the residual business in the swap valuation archive."""

from collections import defaultdict
import json
from pathlib import Path

from openpyxl import load_workbook

from shared_data.io import atomic_json, sha256

from .index_enhancement import QUANT_DESK, decimal_value, label, otc_changes
from .index_positions import index_code
from .ledger import CASH_SECURITY, ZERO
from .reporting import chart_days, latest_row, profit_views, stored_rows
from .strategy_pnl import DESK, WORKBOOK_ERRORS
from .swap_report import EARNINGS_COLUMNS, POSITION_COLUMNS, VALUATION_SHEET, ReportError, settlement_currency, valuation_columns


METRICS = {"lending": "融券收益", "client_position": "客户建仓收益"}
SIDES = {("多头", "收取"): "lending", ("空头", "支付"): "lending",
         ("空头", "收取"): "client_position", ("多头", "支付"): "client_position"}
EXCLUDED_COUNTERPARTIES = {DESK, "财通证券资管智选FOF3号单一资产管理计划"}
CHARTS = {key: {"annual": name + "_年内.png", "history": name + "_历史.png"} for key, name in METRICS.items()}
CACHE_VERSION = 2


def excluded(row, code):
    name = label(row["标的物名称"]).upper()
    counterparty = label(row["交易对手名称"])
    return bool((index_code(code) and "ETF" not in name)
                or counterparty in EXCLUDED_COUNTERPARTIES or QUANT_DESK.fullmatch(counterparty))


def read_business_snapshot(path, expected_sha):
    if sha256(path) != expected_sha:
        raise ReportError("互换日报在归档核验后发生变化。")
    records, signatures, issues, exposure = {}, {}, {}, {}
    valid_exposure = True
    counts = dict.fromkeys(METRICS, 0)

    def mark(groups, message):
        for group in groups:
            issues.setdefault(group, message)

    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book[VALUATION_SHEET]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(min_row=2, values_only=True)
        header = tuple(label(value) for value in next(rows, ()))
        cols = valuation_columns(iter((header,)))
        for field in ("标的乘数", "标的估值价格"):
            if header.count(field) == 1:
                cols[field] = header.index(field)
        has_rows = False
        for number, values in enumerate(rows, 3):
            if not any(value is not None for value in values):
                continue
            row = {name: values[i] if i < len(values) else None for name, i in cols.items()}
            code = label(row["标的物代码"]).upper()
            contract = label(row["合约编号"])
            counterparty = label(row["交易对手名称"])
            direction = label(row["我方资产方向"]), label(row["我方利率方向"])
            if not code and contract in {"", "合计", "总计"} and not any((counterparty, *direction)):
                continue
            has_rows = True
            group, settled, earnings = None, False, ()
            if not excluded(row, code):
                group = SIDES.get(direction)
                if not group:
                    valid_exposure = False
                    mark(METRICS, f"第 {number} 行资产或利率方向待核。")
                elif not code or not contract or not counterparty:
                    valid_exposure = False
                    mark((group,), f"第 {number} 行缺合约编号、标的代码或交易对手。")
                else:
                    earnings = tuple(decimal_value(row[field]) for field in EARNINGS_COLUMNS)
                    if settlement_currency(row) != "CNY" or any(value is None for value in earnings):
                        mark((group,), f"第 {number} 行四项收益或结算货币待核。")
                    settled = all(decimal_value(row[field]) == ZERO for field in POSITION_COLUMNS) and not any(
                        value != ZERO for value in earnings[2:])
            if not code or not contract:
                continue
            key = contract, code
            record = group, settled, earnings
            quantity = decimal_value(row["标的名义数量"])
            factor = decimal_value(row.get("标的乘数", 1 if CASH_SECURITY.fullmatch(code) else None))
            price = decimal_value(row.get("标的估值价格"))
            signature = record, direction, counterparty, settlement_currency(row), quantity, factor, price
            if key in records:
                if signatures[key] != signature:
                    distinct = {bucket for bucket in (group, records[key][0]) if bucket}
                    mark(distinct, f"第 {number} 行同合约标的重复且内容不同。")
                    if distinct:
                        valid_exposure = False
                continue
            records[key] = record
            signatures[key] = signature
            if group:
                counts[group] += 1
                item = exposure.setdefault(code, {"units": {}, "price": None, "prices": set()})
                units = item["units"].get(group, ZERO)
                if quantity == ZERO:
                    pass
                elif units is None or quantity is None or factor is None or factor <= 0:
                    units = None
                else:
                    units += abs(quantity) * factor * (1 if direction[0] == "多头" else -1)
                item["units"][group] = units
                if price is not None and price > 0 and label(row["交易货币"]).upper() == "CNY":
                    item["prices"].add(price)
        if not has_rows:
            raise ReportError("存续合约估值没有数据行。")
    finally:
        book.close()
    if sha256(path) != expected_sha:
        raise ReportError("读取期间互换日报发生变化。")
    for item in exposure.values():
        prices = item.pop("prices")
        item["price"] = str(next(iter(prices))) if len(prices) == 1 else None
        item["units"] = {key: str(qty) if qty is not None else None for key, qty in item["units"].items()}
    return records, issues, counts, exposure if valid_exposure else None


def cached_snapshot(source, target):
    path, checksum = Path(source["path"]), source["sha256"]
    try:
        cached = json.loads(target.read_text(encoding="utf-8"))
        if cached["version"] == CACHE_VERSION and cached["sha256"] == checksum:
            records = {(contract, code): (group, settled, tuple(map(decimal_value, earnings)))
                       for contract, code, group, settled, earnings in cached["records"]}
            return records, cached["issues"], cached["counts"], cached["exposure"]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    records, issues, counts, exposure = read_business_snapshot(path, checksum)
    atomic_json(target, {"version": CACHE_VERSION, "sha256": checksum, "issues": issues, "counts": counts,
                         "exposure": exposure, "records": [[*key, group, settled, [str(value) if value is not None else None for value in values]]
                                     for key, (group, settled, values) in records.items()]})
    return records, issues, counts, exposure


def daily_changes(calendar, start, sources, cache_root, *, contract_audit=None):
    days = chart_days(calendar, start)
    amounts = {group: {} for group in METRICS}
    trace = {}
    if not days:
        return amounts, trace
    anchor = max((day for day in calendar if day < days[0]), default=None)
    previous = None
    needed = ([anchor] if anchor else []) + days
    for prev_session, day in zip([None, *needed], needed):
        source = sources.get(day)
        detail = trace[day] = {"notes": {}}
        if source is None:
            detail["notes"] = dict.fromkeys(METRICS, "估值日报未归档。")
            continue
        detail["source"] = source
        try:
            current, issues, counts, exposure = cached_snapshot(source, cache_root / f"{day}.json")
        except WORKBOOK_ERRORS as exc:
            detail["notes"] = dict.fromkeys(METRICS, str(exc))
            continue
        detail["rows"] = counts
        if exposure is not None:
            detail["exposure"] = exposure
        detail["notes"] = dict.fromkeys(METRICS, "缺相邻前一交易日报。") | issues
        reported = current
        baseline = None
        prior_reported = None
        rollover = False
        if previous is not None:
            old_day, opening, old_issues, old_reported = previous
            rollover = old_day[:4] != day[:4]
            if not rollover:
                current = current | {key: row for key, row in opening.items() if key not in current
                                     and row[0] and row[0] not in old_issues and row[1]}
            if old_day == prev_session:
                baseline = opening
                prior_reported = old_reported
                changes, _, notes = otc_changes(current, opening, rollover_positions=current if rollover else None,
                                               metrics=METRICS)
                for group in METRICS:
                    if group in issues or group in old_issues:
                        changes[group] = None
                    amounts[group][day] = changes[group]
                # Separate the signed asset-leg change from interest using the same settlement rules.
                sides = []
                for records in (opening, current):
                    assets = defaultdict(dict)
                    for key, (group, settled, values) in records.items():
                        if group:
                            asset_pair = (values[0], values[2]) if len(values) == 4 else (None, None)
                            assets[key[1]][key] = (group, settled, (asset_pair[0], ZERO, asset_pair[1], ZERO))
                        else:
                            assets[key[1]][key] = (None, False, ())
                    sides.append(assets)
                old, new = sides
                detail["asset_pnl"] = {}
                for code in sorted(old.keys() | new.keys()):
                    asset_changes, _, _ = otc_changes(new[code], old[code], metrics=METRICS,
                                                      rollover_positions=new[code] if rollover else None)
                    detail["asset_pnl"][code] = {g: str(v) if v is not None and changes[g] is not None else None
                                                 for g, v in asset_changes.items()}
                detail["notes"] = notes | old_issues | issues
        if contract_audit is not None and day >= start:
            contract_audit.capture(day, METRICS, current, baseline, rollover=rollover,
                                   notes=detail["notes"], reported=reported, prior_reported=prior_reported)
        previous = day, current, issues, reported
    return amounts, trace


def publish_swap_business(outputs, calendar, start, sources, cache_root, *, accounts, tables, contract_audit=None):
    from .business_charts import write_swap_business_chart
    from .hedge_attribution import attribute

    otc, trace = daily_changes(calendar, start, sources, cache_root, contract_audit=contract_audit)
    detail_days = {contract_audit.day} if contract_audit is not None else None
    amounts, audit = attribute(calendar, start, trace, otc, accounts, cache_root / "attribution",
                               detail_days=detail_days)
    tables.extend(audit)
    if contract_audit is not None:
        contract_audit.add_cash_hedges(audit)
    groups, charts = {}, {}
    for group, title in METRICS.items():
        groups[group] = {}
        for scope, (first, rows) in profit_views(calendar, start, amounts[group]).items():
            name = CHARTS[group][scope]
            path = outputs / name
            write_swap_business_chart(path, rows, title=title, start=first, scope=scope)
            latest = latest_row(rows, "daily")
            groups[group][scope] = {"start": first, "latest": latest["day"] if latest else None, "rows": stored_rows(rows)}
            charts[name] = sha256(path)
        day = groups[group]["history"]["latest"] or "待补"
        print(f"{title}图：{outputs / CHARTS[group]['annual']}、{outputs / CHARTS[group]['history']}。实际数据日 {day}。", flush=True)
    return {"groups": groups, "trace": trace, "charts": charts}
