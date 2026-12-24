"""Read OTC index-enhancement balances and match the 5524 account by trading day."""

from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from unicodedata import normalize

from openpyxl import load_workbook

from script_making.downloads import report_day
from shared_data.io import atomic_json, sha256

from .index_positions import (
    INDEX_QUOTE_FIELDS, LONG, SHORT, SWAP_SIDES, POSITION_FIELDS, daily_index_exposure, index_code, index_position,
    is_direct_index, is_index_future, snapshot_positions, split_index_exposure,
)
from .ledger import ZERO, rounded, total
from .reporting import REPORTING_START, chart_days, latest_row, profit_views, stored_rows
from .series import SERIES_FILENAME, load_series
from .strategy_pnl import DESK, WORKBOOK_ERRORS
from .swap_report import (EARNINGS_COLUMNS, POSITION_COLUMNS, SETTLEMENT_CURRENCY, VALUATION_SHEET, ReportError,
                          check_swap_history, settlement_currency, validate_swap, valuation_columns)


CHART_NAME = "指数增强收益.png"
HISTORY_CHART_NAME = "指数增强历史收益.png"
REPORT_NAME = "index_enhancement_pnl.json"
ACCOUNT_ID = "5524"
CUSTOMER_INDEXES = {"000852.SH": "中证1000", "000905.SH": "中证500", "000300.SH": "沪深300"}
QUANT_DESK = re.compile(r"量化(?:策略)?交易台\s*[0-9]+")
GROUPS = ("customer", "otc_hedge")
SNAPSHOT_CACHE_VERSION = 7
PNL_METRICS = {"customer": "指增空头", "otc_hedge": "场外对冲", "on_exchange_hedge": "5524 场内对冲",
               "all_hedges": "所有对冲", "business_total": "指数增强合计"}
KEY_FIELDS = ("业务日", "合约编号", "标的物代码")
REVISION_IDENTITY = ("交易确认书编号", "交易对手名称", "交易簿", "交易货币")
REVISION_TERMS = (*POSITION_COLUMNS, "期初名义数量", "期初名义本金额", "标的乘数", "标的期初价格")
REVISION_ZERO = (*EARNINGS_COLUMNS[:2], "当日平仓/结算数量", "当日平仓名义本金额")
REVISION_COLUMNS = ("合约编号", "标的物代码", *REVISION_IDENTITY, *REVISION_TERMS, *REVISION_ZERO,
                    "交易达成日", "起始日", "期末观察日", "我方资产方向", "我方利率方向", "标的估值价格",
                    "当日利率收益", *EARNINGS_COLUMNS[2:])


def decimal_value(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def amount_text(value):
    return format(rounded(value), "f") if value is not None else None


def interval_account_pnl(anchor, current, daily_sum):
    source = anchor.get("ytd_pnl_source")
    start, end = (decimal_value(row.get("ytd_net_pnl")) for row in (anchor, current))
    if source in {"结算权益差", "成交估值"} and source == current.get("ytd_pnl_source") and start is not None and end is not None:
        return end - start, source
    return daily_sum, "单日净盈亏累计" if daily_sum is not None else None


def label(value):
    return normalize("NFKC", str(value)).strip() if value is not None else ""


def row_group(row, code, quant_desk):
    if is_index_future(code):
        # The strategy desk's mirrored futures are already replaced with 5526.
        return None if label(row["交易对手名称"]) == DESK else "otc_hedge"
    side = SWAP_SIDES.get(swap_direction(row))
    if side == SHORT and is_direct_index(code, row["标的物名称"]):
        return "customer"
    if side == LONG and quant_desk:
        return "otc_hedge"
    return None


def read_snapshot(report):
    path = Path(report["path"])
    fingerprint = sha256(path)
    if fingerprint != report["sha256"]:
        raise ReportError("估值文件在校验后发生变化，请重新运行。")
    records = {}
    index_positions = {}
    index_quotes = {}
    hedge_indexes = set(CUSTOMER_INDEXES)
    futures_hedge_keys = set()
    issues = []
    duplicates = 0
    internal_shorts = 0
    hedge_outside_indexes = 0
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book[VALUATION_SHEET]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(min_row=2, values_only=True)
        header = next(rows, ())
        columns = valuation_columns(iter((header,)))
        normalized = tuple(label(value) for value in header)
        columns.update({field: normalized.index(field) for field in (*POSITION_FIELDS, *INDEX_QUOTE_FIELDS)
                        if normalized.count(field) == 1})
        has_rows = False
        for number, cells in enumerate(rows, 3):
            if not any(cell is not None for cell in cells):
                continue
            has_rows = True
            row = {name: cells[index] if index < len(cells) else None for name, index in columns.items()}
            code = label(row["标的物代码"]).upper()
            if is_direct_index(code, row["标的物名称"]) and label(row["交易货币"]).upper() in {"CNY", "人民币", "RMB"}:
                quote_day = report_day(row.get("行情获取日期"))
                quote = decimal_value(row.get("标的估值价格"))
                if quote_day and quote_day.isoformat() == report["date"] and quote is not None and quote > ZERO:
                    index_quotes.setdefault(code, set()).add(quote)
            counterparty = label(row["交易对手名称"])
            quant_desk = bool(QUANT_DESK.fullmatch(counterparty))
            group = row_group(row, code, quant_desk)
            if group == "otc_hedge" and is_direct_index(code, row["标的物名称"]):
                hedge_indexes.add(code)
            amounts = tuple(decimal_value(row[field]) for field in EARNINGS_COLUMNS) if group else ()
            currency = settlement_currency(row)
            contract = label(row["合约编号"])
            swap_side = SWAP_SIDES.get(swap_direction(row))
            if contract and quant_desk and swap_side == LONG and is_index_future(code):
                futures_hedge_keys.add((contract, code))
            if is_index_future(code):
                asset = swap_direction(row)[0]
                if group and asset not in (LONG, SHORT):
                    raise ReportError(f"第 {number} 行股指期货 {code} 缺有效资产方向。")
                swap_side = asset if group else None
            if swap_side and index_code(code):
                key = (contract or f"缺合约编号@{number}", code)
                index_amounts = amounts if group else tuple(decimal_value(row[field]) for field in EARNINGS_COLUMNS)
                position_row = index_position(row, index_amounts, swap_side)
                if not contract or (key in index_positions and index_positions[key] != position_row):
                    side = position_row[1] if key not in index_positions or index_positions[key][1] == position_row[1] else None
                    position_row = (position_row[0], side, None, False, None, None, None, None)
                    issues.append(f"第 {number} 行指数合约 {code} 缺编号或重复内容冲突。")
                index_positions[key] = position_row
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
            hedge_outside_indexes += group == "otc_hedge" and code not in CUSTOMER_INDEXES
        if not has_rows:
            raise ReportError(f"「{VALUATION_SHEET}」没有数据行。")
    finally:
        book.close()
    if sha256(path) != fingerprint:
        raise ReportError("统计期间估值文件发生变化，请重新运行。")

    groups = {group: [] for group in GROUPS}
    positions = {}
    for key, ((group, desk, currency, _, _, amounts, position), number) in records.items():
        # Scan both sides before assigning additional indices, regardless of row order.
        if group == "customer" and key[1] not in hedge_indexes:
            group, amounts, position = None, (), ()
        if group == "customer" and QUANT_DESK.fullmatch(desk):
            internal_shorts += 1
        if group and currency != "CNY":
            issues.append(f"第 {number} 行结算货币需核验，四项收益留空。")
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
                "totals": {group: amount_text(total(list(values))) for group, values in subtotals.items()}, "issues": issues,
                "index_positions": [[*key, *fields] for key, fields in index_positions.items()],
                "futures_hedge_keys": [list(key) for key in sorted(futures_hedge_keys)],
                "index_closes": {code: str(next(iter(values))) for code, values in index_quotes.items() if len(values) == 1}}
    return snapshot, positions


def read_revision_rows(snapshot, keys):
    path = Path(snapshot["path"])
    if sha256(path) != snapshot["sha256"]:
        raise ReportError("方向更正核对期间日报发生变化。")
    matches = {}
    repeated = set()
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book[VALUATION_SHEET]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(min_row=2, values_only=True)
        header = tuple(label(value) for value in next(rows, ()))
        if any(header.count(field) != 1 for field in REVISION_COLUMNS):
            rows.close()
            return {}
        columns = {field: header.index(field) for field in REVISION_COLUMNS}
        if header.count(SETTLEMENT_CURRENCY) == 1:
            columns[SETTLEMENT_CURRENCY] = header.index(SETTLEMENT_CURRENCY)
        contract_col, code_col = (columns[field] for field in ("合约编号", "标的物代码"))
        for number, row in enumerate(rows, 3):
            if len(row) <= max(contract_col, code_col):
                continue
            key = label(row[contract_col]), label(row[code_col]).upper()
            if key in keys:
                if key in matches:
                    repeated.add(key)
                else:
                    values = {field: row[i] if i < len(row) else None for field, i in columns.items()}
                    matches[key] = (number, {field: report_day(value).isoformat() if isinstance(value, date) else value
                                             for field, value in values.items()})
    finally:
        book.close()
    if sha256(path) != snapshot["sha256"]:
        raise ReportError("方向更正核对期间日报发生变化。")
    return {key: value for key, value in matches.items() if key not in repeated}


def revision_rows(snapshot, keys, cache_root):
    cache = cache_root / "direction_evidence" / f"{snapshot['date']}.json" if cache_root else None
    checked, matches = set(), {}
    if cache and cache.is_file():
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            if saved["version"] == 3 and saved["sha256"] == snapshot["sha256"]:
                checked = {tuple(key) for key in saved["checked"]}
                matches = {(contract, code): (number, row) for contract, code, number, row in saved["rows"]}
        except (OSError, KeyError, TypeError, ValueError):
            checked, matches = set(), {}
    missing = keys - checked
    if missing:
        matches.update(read_revision_rows(snapshot, missing))
        if cache:
            try:
                atomic_json(cache, {"version": 3, "sha256": snapshot["sha256"], "checked": sorted(checked | missing),
                                    "rows": [[*key, *matches[key]] for key in sorted(matches)]})
            except OSError:
                pass
    return {key: matches[key] for key in keys if key in matches}


def swap_direction(row):
    return label(row["我方资产方向"]), label(row["我方利率方向"])


def comparable_revision_row(row, reference):
    if settlement_currency(row) != "CNY" or settlement_currency(reference) != "CNY" or any(
        not label(row[field]) or label(row[field]) != label(reference[field]) for field in REVISION_IDENTITY
    ):
        return False
    start = report_day(reference["起始日"])
    expiry = report_day(reference["期末观察日"])
    if not start or not expiry or expiry <= start or report_day(row["起始日"]) != start:
        return False
    if report_day(row["交易达成日"]) != report_day(reference["交易达成日"]) or report_day(row["期末观察日"]) != expiry:
        return False
    if any(decimal_value(row[field]) != ZERO for field in REVISION_ZERO):
        return False
    terms = {field: decimal_value(row[field]) for field in REVISION_TERMS}
    if any(value is None or value <= ZERO or value != decimal_value(reference[field]) for field, value in terms.items()):
        return False
    price = decimal_value(row["标的估值价格"])
    asset, rate = (decimal_value(row[field]) for field in EARNINGS_COLUMNS[2:])
    if price is None or price <= ZERO or asset is None or rate is None:
        return False
    sign = 1 if swap_direction(row)[0] == "多头" else -1
    modeled_asset = (price - terms["标的期初价格"]) * terms["标的名义数量"] * terms["标的乘数"] * sign
    return abs(asset - modeled_asset) <= Decimal("0.01")


def direction_correction_start(day, earlier, later):
    if {swap_direction(earlier), swap_direction(later)} != {("多头", "收取"), ("空头", "支付")}:
        return None
    if not comparable_revision_row(earlier, later) or not comparable_revision_row(later, later):
        return None
    start = report_day(later["起始日"])
    if report_day(later["交易达成日"]) is None or start > date.fromisoformat(day):
        return None
    old_rate, new_rate = (decimal_value(row[EARNINGS_COLUMNS[3]]) for row in (earlier, later))
    old_coupon, new_coupon = (decimal_value(row["当日利率收益"]) for row in (earlier, later))
    if old_rate == ZERO or old_coupon is None or new_coupon is None:
        return None
    cent = Decimal("0.01")
    if start.isoformat() == day and abs(old_rate - old_coupon) > cent:
        return None
    # The new balance must carry the previous balance with its sign reversed.
    return start.isoformat() if abs(new_rate - (new_coupon - old_rate)) <= cent else None


def direction_corrections(current, following, cache_root):
    snapshot, positions = current
    next_snapshot, next_positions = following
    if snapshot is None or next_snapshot is None:
        return {}
    candidates = {key for key, (group, _, _) in positions.items()
                  if key in next_positions and group != next_positions[key][0]}
    # Both futures directions belong to the same group, so check side changes separately.
    old_futures = set(map(tuple, snapshot.get("futures_hedge_keys", ())))
    new_futures = set(map(tuple, next_snapshot.get("futures_hedge_keys", ())))
    candidates |= (old_futures ^ new_futures) & positions.keys() & next_positions.keys()
    if not candidates:
        return {}
    earlier = revision_rows(snapshot, candidates, cache_root)
    later = revision_rows(next_snapshot, candidates, cache_root)
    corrections = {}
    for key in sorted(earlier.keys() & later.keys()):
        _, old = earlier[key]
        new_row, new = later[key]
        start = direction_correction_start(snapshot["date"], old, new)
        if start:
            corrections[key] = (start, next_snapshot["date"], new_row, next_positions[key][0], new)
    return corrections


def revision_plan(sources, rules, notes, cache_root):
    plan = {}
    for key, (start, corrected, correction_row, group, reference) in rules.items():
        pending = []
        try:
            for day, source in sorted(sources.items()):
                if not start <= day < corrected:
                    continue
                evidence = revision_rows(source, {key}, cache_root).get(key)
                if not evidence or not comparable_revision_row(evidence[1], reference):
                    raise ReportError(f"{day} 的估值记录缺失或经济条款不一致。")
                number, row = evidence
                side = swap_direction(row)
                if side == swap_direction(reference):
                    continue
                if {side, swap_direction(reference)} != {("多头", "收取"), ("空头", "支付")}:
                    raise ReportError(f"{day} 的历史方向待核。")
                amounts = tuple(-decimal_value(row[field]) for field in EARNINGS_COLUMNS)
                audit = {"date": day, "correction_date": corrected, "contract": key[0], "instrument": key[1],
                         "row": number, "correction_row": correction_row, "to_group": group,
                         "source_direction": side, "corrected_direction": swap_direction(reference),
                         "corrected_amounts": [str(value) for value in amounts]}
                pending.append((day, ((group, False, amounts if group else ()), audit)))
        except WORKBOOK_ERRORS as exc:
            notes.append(f"合约 {key[0]} / {key[1]} 的历史方向更正待核：{exc}")
        else:
            # Apply a contract's restatement only after every available historical row is verified.
            for day, entry in pending:
                plan.setdefault(day, {})[key] = entry
    return plan


def otc_changes(current_positions, anchor_positions, *, rollover_positions=None, metrics=None):
    metrics = metrics if metrics is not None else {group: PNL_METRICS[group] for group in GROUPS}
    changes = dict.fromkeys(metrics)
    notes = {}
    adjustments = dict.fromkeys(metrics, ZERO)
    blocked = {group: [] for group in metrics}
    retired = dict.fromkeys(metrics, 0)
    for key, (group, settled, values) in anchor_positions.items():
        if key in current_positions:
            close_group = current_positions[key][0]
            if close_group != group:
                for changed_group in (group, close_group):
                    if changed_group:
                        blocked[changed_group].append(key)
        elif rollover_positions is not None and key not in rollover_positions and group and settled:
            realized = total(list(values[:2]))
            if realized is not None:
                adjustments[group] += realized
                retired[group] += 1
            else:
                blocked[group].append(key)
        elif group and not (settled and all(value == ZERO for value in values)):
            blocked[group].append(key)
    for group, label in metrics.items():
        start = total([total(list(values)) for leg, _, values in anchor_positions.values() if leg == group])
        end = total([total(list(values)) for leg, _, values in current_positions.values() if leg == group])
        if blocked[group]:
            sample = "、".join(f"{contract} / {code}" for contract, code in blocked[group][:3])
            notes[group] = f"{label}有 {len(blocked[group])} 个退出或改归属的合约待核（{sample}）。"
        elif start is None or end is None:
            notes[group] = f"{label}在期间端点缺少收益字段。"
        else:
            changes[group] = end - start + adjustments[group]
            if retired[group]:
                notes[group] = f"{label}衔接跨年已结清退出的 {retired[group]} 个合约标的。"
    return changes, adjustments, notes


def period_pnl(otc, account_value):
    changes = dict(otc)
    changes["on_exchange_hedge"] = decimal_value(account_value)
    changes["all_hedges"] = total([changes["otc_hedge"], changes["on_exchange_hedge"]])
    changes["business_total"] = total([changes["customer"], changes["all_hedges"]])
    return {key: amount_text(value) for key, value in changes.items()}


def period_comparison(current, anchor, current_positions, anchor_positions, *, rollover_positions, account_value,
                      verified_steps=None):
    changes, adjustments, notes = dict.fromkeys(GROUPS), dict.fromkeys(GROUPS, ZERO), {}
    if current and anchor and len(verified_steps or {}) < len(GROUPS):
        changes, adjustments, notes = otc_changes(current_positions, anchor_positions, rollover_positions=rollover_positions)
    for group, value in (verified_steps or {}).items():
        changes[group] = value
        notes.pop(group, None)
    return {"pnl": period_pnl(changes, account_value),
            "rollover_adjustments": {group: amount_text(adjustments[group]) for group in GROUPS},
            "notes": list(notes.values())}


def roll_interval(snapshot, positions, anchors):
    """Carry each leg from its last comparable closing balance without rounding each step."""
    cumulative = dict.fromkeys(GROUPS)
    starts = {group: anchor[0] for group, anchor in anchors.items()}
    notes = []
    steps = {}
    compared = {}
    if snapshot:
        for group, (day, opening, total_pnl) in anchors.items():
            # Retained settlements keep previously recognized balances after a row leaves the sheet.
            retained = {key: record for key, record in opening.items()
                        if record[0] == group and record[1] and key not in positions
                        and all(value is not None for value in record[2]) and any(record[2])}
            ending = positions | retained if retained else positions
            if retained:
                changes, _, issues = otc_changes(ending, opening)
            else:
                key = (day, id(opening))
                if key not in compared:
                    compared[key] = otc_changes(ending, opening)
                changes, _, issues = compared[key]
            delta = changes[group]
            if delta is None:
                notes.append(f"{day} 至 {snapshot['date']}，{issues[group]}")
                continue
            cumulative[group] = total_pnl + delta
            steps[group] = delta
            anchors[group] = (snapshot["date"], ending, cumulative[group])
            if retained:
                notes.append(f"{PNL_METRICS[group]}延续 {len(retained)} 条已结清退出记录的已实现余额。")
    return cumulative, starts, notes, steps


def read_archived_snapshot(path, day, cache_root, *, expected_sha=None, include_index_closes=False):
    path = Path(path).resolve()
    stat = path.stat()
    identity = [str(path), stat.st_size, stat.st_mtime_ns]
    cached_file = cache_root / f"{day}.json" if cache_root is not None else None
    if cached_file and cached_file.is_file():
        try:
            saved = json.loads(cached_file.read_text(encoding="utf-8"))
            snapshot = saved["snapshot"]
            version_matches = saved["version"] == SNAPSHOT_CACHE_VERSION
            if (version_matches and saved["identity"] == identity and snapshot["date"] == day
                    and (not include_index_closes or "index_closes" in snapshot)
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
        atomic_json(cached_file, {"version": SNAPSHOT_CACHE_VERSION, "identity": identity, "snapshot": snapshot,
                                  "positions": selected, "other_keys": [list(k) for k, v in positions.items() if not v[0]]})
    return snapshot, positions


def publish_index_enhancement(repo, outputs, swap, *, calendar_days=(), cache_root=None, local_only=False,
                              chart_start=REPORTING_START, account_positions=None, contract_audit=None,
                              exposure_tables=None, data_root=None, config=None, no_wind=False, actual_dates=None):
    from .business_charts import write_index_enhancement_chart
    from .index_exposure import exposure_summary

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
    last_valuation_day = swap["date"] or through
    valuation_days = [day for day in chart_days(calendar_days, chart_start) if day <= last_valuation_day]
    opening_day = max((day for day in calendar_days if day < chart_start), default=None) if valuation_days else None
    history_days = set(valuation_days)
    if opening_day:
        history_days.add(opening_day)
    days = [day for day in valuation_days if day[:4] == year and day <= cutoff]
    later_swap_days = [day for day in valuation_days if day > cutoff]
    first_trading_day = min((day for day in calendar_days if day[:4] == year and day <= cutoff), default=None)
    year_anchor = max((day for day in calendar_days if day[:4] < year), default=None)
    prior_days = sorted(history_days - set(days) - set(later_swap_days))
    priority_days = (year_anchor, opening_day, *days[:1], *reversed(days[1:] + later_swap_days), *reversed(prior_days))
    needed = list(dict.fromkeys(day for day in priority_days if day in history_days))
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
        if day not in history_days or day in unreadable:
            return None, {}
        latest_day = day == swap["date"]
        path = swap["path"] if latest_day else sources.get(day)
        if path is None:
            return None, {}
        expected = swap["sha256"] if latest_day else verified.get(day, {}).get("sha256")
        try:
            snapshot, positions = read_archived_snapshot(path, day, cache_root, expected_sha=expected,
                                                          include_index_closes=day >= chart_start)
        except WORKBOOK_ERRORS as exc:
            unreadable.add(day)
            verified.pop(day, None)
            notes.append(f"{day} 指数增强估值检查失败：{exc}")
            return None, {}
        if day not in verified:
            notes.extend(f"{day} {issue}" for issue in snapshot["issues"][:3])
        verified[day] = {key: snapshot[key] for key in ("path", "date", "sheet", "sha256")}
        return snapshot, positions

    latest, latest_positions = read_day(swap["date"])
    end_of_year = read_day(year_anchor) if year_anchor in history_days else (None, {})
    first_of_year = None, {}
    if first_trading_day in history_days:
        first_of_year = (latest, latest_positions) if first_trading_day == swap["date"] else read_day(first_trading_day)

    def timeline_day(day):
        if day == swap["date"]:
            return latest, latest_positions
        if day == first_trading_day:
            return first_of_year
        if day == year_anchor:
            return end_of_year
        return read_day(day)

    rules = {}
    previous_raw = None, {}
    for day in prior_days + days + later_swap_days:
        raw = timeline_day(day)
        try:
            rules.update(direction_corrections(previous_raw, raw, cache_root))
        except WORKBOOK_ERRORS as exc:
            notes.append(f"{day} 方向更正证据读取待核：{exc}")
        previous_raw = raw
    plan = revision_plan(verified, rules, notes, cache_root)
    if contract_audit is not None:
        contract_audit.select(verified)
        contract_audit.revisions = {day: {key: entry[1] for key, entry in revisions.items()}
                                    for day, revisions in plan.items()}
    if year_anchor in plan:
        snapshot, positions = end_of_year
        end_of_year = snapshot, positions | {key: entry[0] for key, entry in plan[year_anchor].items()}

    use_interval = not (end_of_year[0] and end_of_year[0]["totals"]["otc_total"] is not None and first_of_year[0])
    interval_baseline = None
    interval_anchors = {}
    interval_account = {}
    daily_sum = ZERO
    previous_day = max((day for day in calendar_days if days and day < days[0]), default=None)
    comparison = common_otc = None
    timeline = []
    exposure_by_day = {}
    exposure_components = {}
    prior_index_positions = None
    chart_daily = {}
    daily_business_pnl = {}
    previous_close = None, {}

    def capture_day(day, snapshot, positions, revisions):
        nonlocal prior_index_positions, previous_close
        index_positions = snapshot_positions(snapshot, revisions)
        exposure_by_day[day] = daily_index_exposure(index_positions, prior_index_positions, day)
        if day >= chart_start:
            exposure_components[day] = {
                **split_index_exposure(index_positions, prior_index_positions, day),
                "index_closes": snapshot.get("index_closes", {}) if snapshot else {},
                "has_prior": prior_index_positions is not None,
            }
        prior_index_positions = index_positions
        if revisions:
            positions = positions | {key: entry[0] for key, entry in revisions.items()}
        if day >= chart_start:
            daily = period_comparison(snapshot, previous_close[0], positions, previous_close[1],
                                      rollover_positions=positions, account_value=rows.get(day, {}).get("net_pnl"))
            chart_daily[day] = decimal_value(daily["pnl"]["business_total"])
            daily_business_pnl[day] = daily
            if contract_audit is not None and snapshot and day == contract_audit.day:
                contract_audit.capture(day, GROUPS, positions, previous_close[1] if previous_close[0] else None,
                                       rollover=True)
                contract_audit.index_hedge[day] = (
                    decimal_value(daily["pnl"]["on_exchange_hedge"]), rows.get(day, {}).get("pnl_source"))
        previous_close = snapshot, positions
        return positions

    for day in prior_days:
        snapshot, positions = timeline_day(day)
        capture_day(day, snapshot, positions, plan.get(day, {}))
    previous = previous_close
    if (use_interval and previous_day == opening_day and previous[0]
            and previous[0]["totals"]["otc_total"] is not None):
        interval_baseline = previous[0]
        interval_anchors = {group: (opening_day, previous[1], ZERO) for group in GROUPS}
        if opening_day[:4] == year:
            interval_account = rows.get(opening_day, {})
    direction_revisions = [entry[1] for day in prior_days for entry in plan.get(day, {}).values()]
    for day in days:
        snapshot, positions = timeline_day(day)
        revisions = plan.get(day, {}) if snapshot else {}
        positions = capture_day(day, snapshot, positions, revisions)
        if revisions:
            direction_revisions.extend(entry[1] for entry in revisions.values())
        current = snapshot, positions
        account = rows.get(day, {})
        account_ready = any(decimal_value(account.get(key)) is not None for key in ("net_pnl", "ytd_net_pnl"))
        interval = None
        verified_steps = {}
        if use_interval:
            if interval_baseline is not None:
                daily_sum = total([daily_sum, decimal_value(account.get("net_pnl"))])
            elif snapshot and snapshot["totals"]["otc_total"] is not None and account_ready:
                interval_baseline = snapshot
                interval_anchors = {group: (day, positions, ZERO) for group in GROUPS}
                interval_account = account
            if interval_baseline:
                account_pnl, account_source = interval_account_pnl(interval_account, account, daily_sum)
                cumulative, starts, interval_notes, steps = roll_interval(snapshot, positions, interval_anchors)
                verified_steps = {group: value for group, value in steps.items() if starts[group] == previous_day}
                if account_pnl is None:
                    interval_notes.append("5524 区间净盈亏缺可比端点或完整逐日数据。")
                interval = {"pnl": period_pnl(cumulative, account_pnl), "notes": interval_notes,
                            "anchor_date": interval_baseline["date"], "otc_anchor_dates": starts,
                            "account_pnl_source": account_source}
        daily_roll = first_of_year[1] if day == first_trading_day and first_of_year[0] else None
        daily = period_comparison(snapshot, previous[0], positions, previous[1], rollover_positions=daily_roll,
                                  account_value=account.get("net_pnl"), verified_steps=verified_steps)
        if revisions:
            correction_days = "、".join(sorted({entry[1]["correction_date"] for entry in revisions.values()}))
            daily["notes"].append(f"按 {correction_days} 日报回修 {len(revisions)} 条历史方向记录。")
        annual = period_comparison(snapshot, end_of_year[0] if first_of_year[0] else None, positions, end_of_year[1],
                                   rollover_positions=first_of_year[1] if first_of_year[0] else None,
                                   account_value=account.get("ytd_net_pnl"))
        for label, section, anchor_day, anchor, rollover in (
            ("当日", daily, previous_day, previous[0], first_of_year[0] if daily_roll is not None else None),
            ("年内累计", annual, year_anchor, end_of_year[0], first_of_year[0]),
        ):
            section.update(anchor_date=anchor_day, anchor=anchor, rollover=rollover)
            if anchor is None:
                section["notes"].append(f"{label}缺场外基准日报 {anchor_day}。" if anchor_day else f"{label}场外基准日待核。")
            if section["pnl"]["on_exchange_hedge"] is None:
                section["notes"].append(f"{day} 5524 的{label}净盈亏缺项。")
        if not first_of_year[0] and first_trading_day:
            if first_trading_day not in history_days:
                annual["notes"].append(f"开年首个交易日 {first_trading_day} 不在本次估值范围。")
            else:
                annual["notes"].append(f"年内累计缺开年首个交易日估值日报 {first_trading_day}。")
        timeline.append({"date": day, "daily": daily["pnl"], "ytd": annual["pnl"],
                         "interval": interval["pnl"] if interval else None,
                         "daily_notes": daily["notes"], "ytd_notes": annual["notes"],
                         "interval_notes": interval["notes"] if interval else [],
                         "interval_otc_anchor_dates": interval["otc_anchor_dates"] if interval else {}})
        if snapshot and snapshot["totals"]["otc_hedge"] is not None and account_ready:
            comparison = {"date": day, "daily": daily, "ytd": annual, "interval": interval}
            common_otc = snapshot
        previous_day, previous = day, current

    def account_values(day):
        return {"date": day, **{field: rows[day].get(field) for field in ("net_pnl", "ytd_net_pnl", "pnl_source",
                                                                         "ytd_pnl_source", "status")}}

    common = comparison["date"] if comparison else None
    if comparison:
        notes.extend(comparison["daily"]["notes"] + comparison["ytd"]["notes"])
        if comparison["interval"]:
            notes.extend(comparison["interval"]["notes"])
    coverage = {"year": year, "year_anchor": year_anchor, "first_trading_date": first_trading_day,
                "missing_reports": sorted(set(needed) - verified.keys()), "unreadable_reports": sorted(unreadable),
                "daily_total_days": sum(row["daily"]["business_total"] is not None for row in timeline),
                "ytd_total_days": sum(row["ytd"]["business_total"] is not None for row in timeline),
                "interval_total_days": sum(row["interval"] is not None and row["interval"]["business_total"] is not None
                                           for row in timeline), "history_start": chart_start, "opening_date": opening_day}
    report = {"schema_version": 6, "requested_date": swap.get("requested_date"),
              "valuation_date": swap["date"], "source_date": swap.get("source_date"), "currency": "CNY",
              "source": None if not swap["date"] else {"path": swap["path"], "sheet": VALUATION_SHEET,
                                                        "date": swap["date"], "sha256": swap["sha256"]},
              "earnings_columns": EARNINGS_COLUMNS, "deduplication_key": KEY_FIELDS,
              "customer_indexes": CUSTOMER_INDEXES, "otc": latest, "common_otc": common_otc,
              "comparison": comparison, "interval_baseline": interval_baseline,
              "timeline": timeline, "exposure_by_day": exposure_by_day,
              "exposure_components": exposure_components, "business_daily": daily_business_pnl,
              "history_sources": verified, "direction_revisions": direction_revisions,
              "coverage": coverage,
              "account": {"id": ACCOUNT_ID, "file": str(path.resolve()), "sha256": fingerprint, "through": through,
                          "latest": account_values(through), "last_available_date": max(usable, default=None),
                          "same_day": account_values(common) if common else None}, "notes": notes}
    views = profit_views(calendar_days, chart_start, chart_daily, actual_dates=actual_dates)
    exposure_sheet, exposure_rows = exposure_summary(calendar_days, chart_start, exposure_components,
                                                     account_positions or {}, data_root, config, no_wind)
    if exposure_tables is not None:
        exposure_tables.append(exposure_sheet)
    sources_through = {"account": through,
                       "swap": max((day for day, values in exposure_by_day.items() if values is not None), default=None)}
    if actual_dates:
        by_actual = {pair["swap"]: day for day, pair in actual_dates.items()}
        exposure_rows = [r for r in exposure_rows if r["day"] in by_actual]
        for row in exposure_rows:
            row["actual_day"] = row["day"]
            row["day"] = by_actual[row["actual_day"]]
        chart_start = min(actual_dates)
        sources_through = {"account": max(actual_dates) if through >= swap["date"] else None,
                           "swap": by_actual.get(sources_through["swap"])}
    sizes = {row["day"]: row["size"] for row in exposure_rows}
    annual_exposure = [row for row in exposure_rows if row["day"] >= views["annual"][0]]
    chart_info = {"start": chart_start, "sources_through": sources_through, "profit": {}}
    for scope, name in (("annual", CHART_NAME), ("history", HISTORY_CHART_NAME)):
        start, chart_rows = views[scope]
        for row in chart_rows:
            row["size"] = sizes.get(row["day"])
        write_index_enhancement_chart(outputs / name, chart_rows, start=start, scope=scope, sources=sources_through,
                                      exposure_rows=annual_exposure if scope == "annual" else None)
        latest_profit = latest_row(chart_rows, "daily")
        chart_info["profit"][scope] = {"start": start, "latest": latest_profit["day"] if latest_profit else None,
                                      "rows": stored_rows(chart_rows), "sha256": sha256(outputs / name)}
    exposure_close = latest_row(annual_exposure, "net")
    chart_info["exposure"] = {"latest": exposure_close["day"] if exposure_close else None,
                              "rows": stored_rows(exposure_rows)}
    report["reporting"] = chart_info
    report["chart_sha256"] = chart_info["profit"]["annual"]["sha256"]
    atomic_json(outputs / REPORT_NAME, report)
    if direction_revisions:
        print(f"指数增强按最新有效方向回修 {len(direction_revisions)} 条历史估值记录，详见本机 JSON。", flush=True)
    for note in notes[len(swap["notes"]):][-3:]:
        print(f"指数增强数据检查：{note}", flush=True)
    print(f"指数增强历史日报缺 {len(coverage['missing_reports'])} 日；"
          f"总收益可画当日 {coverage['daily_total_days']} 日、年内累计 {coverage['ytd_total_days']} 日、"
          f"区间累计 {coverage['interval_total_days']} 日。", flush=True)
    print(f"指数增强收益图：{outputs / CHART_NAME}、{outputs / HISTORY_CHART_NAME}。", flush=True)
    print(f"指数增强敞口共同交易日 {chart_info['exposure']['latest'] or '待补'}。", flush=True)
    return report
