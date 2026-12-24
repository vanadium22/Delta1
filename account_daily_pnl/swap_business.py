"""Daily P&L from the residual business in the swap valuation archive."""

from collections import defaultdict
from datetime import date, datetime
import json
from pathlib import Path

from openpyxl import load_workbook

from shared_data.io import atomic_json, sha256

from .business_size import gross, scale
from .index_enhancement import QUANT_DESK, decimal_value, label, otc_changes
from .index_positions import index_code
from .ledger import CASH_SECURITY, ZERO
from .reporting import chart_days, latest_row, profit_views, stored_rows
from .strategy_pnl import DESK, WORKBOOK_ERRORS
from .swap_report import EARNINGS_COLUMNS, POSITION_COLUMNS, VALUATION_SHEET, ReportError, settlement_currency, valuation_columns


METRICS = {"lending": "融券收益", "client_position": "多头业务收益"}
SIDES = {("多头", "收取"): "lending", ("空头", "支付"): "lending",
         ("空头", "收取"): "client_position", ("多头", "支付"): "client_position"}
FOF = "财通证券资管智选FOF3号单一资产管理计划"
EXCLUDED_COUNTERPARTIES = {DESK, FOF}
CHARTS = {key: {"annual": name + "_年内.png", "history": name + "_历史.png"} for key, name in METRICS.items()}
CACHE_VERSION = 6


def excluded(row, code):
    name = label(row["标的物名称"]).upper()
    counterparty = label(row["交易对手名称"])
    return bool((index_code(code) and "ETF" not in name)
                or QUANT_DESK.fullmatch(counterparty)
                or (counterparty in EXCLUDED_COUNTERPARTIES and not (
                    counterparty == DESK and label(row.get("交易确认书编号")).upper().startswith("CLB"))))


def opening_day(row):
    value = row.get("开仓日期") or row.get("开仓日") or row.get("起始日")
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(label(value).split(" ")[0].replace("/", "-"))
    except ValueError:
        return None


def internal_openings(candidates, exposure):
    """Reserve hedges in their original group. Only match whole residual contracts."""
    pools = defaultdict(lambda: defaultdict(list))
    residuals = {}
    for (code, group), legs in candidates.items():
        residual = exposure[code]["units"][group]
        if not residual:
            continue
        residuals[code, group] = abs(residual)
        for key, day, units in sorted(legs):
            if units * residual > 0:
                pools[code, day][group].append((key, units))
    moved = set()
    for (code, _), pool in sorted(pools.items()):
        loans, clients = pool["lending"], pool["client_position"]
        if not loans or not clients or loans[0][1] * clients[0][1] >= 0:
            continue
        limit = min(residuals[code, group] for group in METRICS)
        # Match a split order as a whole, or exact opposite lots in an unbalanced pool.
        volume = abs(sum(q for _, q in loans))
        if volume <= limit and sum(q for _, q in loans + clients) == ZERO:
            moved.update(key for key, _ in loans)
        else:
            available = defaultdict(int)
            for _, q in clients:
                available[-q] += 1
            volume = ZERO
            for key, q in sorted(loans, key=lambda pair: -abs(pair[1])):
                if available[q] and volume + abs(q) <= limit:
                    moved.add(key)
                    volume += abs(q)
                    available[q] -= 1
        for group in METRICS:
            residuals[code, group] -= volume
    return moved


def read_business_snapshot(path, expected_sha):
    if sha256(path) != expected_sha:
        raise ReportError("互换日报在归档核验后发生变化。")
    records, signatures, issues, exposure, principals = {}, {}, {}, {}, {}
    valid_exposure = True
    counts = dict.fromkeys(METRICS, 0)
    candidates = defaultdict(list)
    legs = []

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
        for field in ("标的乘数", "标的估值价格", "交易确认书编号", "计息费率", "开仓日期", "开仓日", "起始日"):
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
                        mark((group,), f"第 {number} 行 {contract} / {code} 四项收益或结算货币待核。")
                    settled = all(decimal_value(row[field]) == ZERO for field in POSITION_COLUMNS) and not any(
                        value != ZERO for value in earnings[2:])
            if not code or not contract:
                continue
            key = contract, code
            record = group, settled, earnings
            quantity = decimal_value(row["标的名义数量"])
            factor = decimal_value(row.get("标的乘数", 1 if CASH_SECURITY.fullmatch(code) else None))
            price = decimal_value(row.get("标的估值价格"))
            zero_rate = decimal_value(label(row.get("计息费率")).removesuffix("%")) == ZERO
            opened = opening_day(row)
            fof = (counterparty == FOF and direction in SIDES and label(row["交易货币"]).upper() == "CNY"
                   and settlement_currency(row) == "CNY" and not (
                       index_code(code) and "ETF" not in label(row["标的物名称"]).upper()))
            if fof:
                earnings = tuple(decimal_value(row[field]) for field in EARNINGS_COLUMNS)
                settled = all(decimal_value(row[field]) == ZERO for field in POSITION_COLUMNS) and not any(earnings[2:])
                record = None, settled, earnings
            elif (not group and counterparty == DESK and CASH_SECURITY.fullmatch(code)
                  and settlement_currency(row) == "CNY"):
                # Keep excluded mirror balances for the bridge only, never as an owned position.
                record = None, False, tuple(decimal_value(row[field]) for field in EARNINGS_COLUMNS)
            signature = record, direction, counterparty, settlement_currency(row), quantity, factor, price, zero_rate, opened
            if group or fof:
                principal = decimal_value(row["标的名义本金额"])
                if (label(row["交易货币"]).upper() != "CNY"
                        or (key in principals and decimal_value(principals[key]) != principal)):
                    principal = None
                principals[key] = str(principal) if principal is not None else None
            if key in records:
                if signatures[key] != signature:
                    distinct = {bucket for bucket in (group, records[key][0]) if bucket}
                    mark(distinct, f"第 {number} 行同合约标的重复且内容不同。")
                    if distinct:
                        valid_exposure = False
                continue
            records[key] = record
            signatures[key] = signature
            if (group or fof) and factor and factor > 0 and quantity is not None and label(row["交易货币"]).upper() == "CNY":
                signed = abs(quantity) * factor * (1 if direction[0] == "多头" else -1)
                if signed or fof:
                    legs.append((contract, code, opened.isoformat() if opened else None, str(signed), fof))
            if group:
                counts[group] += 1
                item = exposure.setdefault(code, {"units": {}, "price": None, "prices": set(), "active": set()})
                units = item["units"].get(group, ZERO)
                if quantity == ZERO:
                    pass
                elif units is None or quantity is None or factor is None or factor <= 0:
                    units = None
                else:
                    signed = abs(quantity) * factor * (1 if direction[0] == "多头" else -1)
                    units += signed
                    if zero_rate and opened and label(row["交易货币"]).upper() == "CNY":
                        candidates[code, group].append((key, opened, signed))
                item["units"][group] = units
                if price is not None and price > 0 and label(row["交易货币"]).upper() == "CNY":
                    item["prices"].add(price)
                    if quantity:
                        item["active"].add(price)
        if not has_rows:
            raise ReportError("存续合约估值没有数据行。")
    finally:
        book.close()
    if sha256(path) != expected_sha:
        raise ReportError("读取期间互换日报发生变化。")
    moved = internal_openings(candidates, exposure)
    for (code, group), positions in candidates.items():
        for key, _, signed in positions:
            if key in moved:
                _, settled, earnings = records[key]
                records[key] = ("client_position", settled, earnings)
                counts[group] -= 1
                counts["client_position"] += 1
                exposure[code]["units"][group] -= signed
                exposure[code]["units"]["client_position"] += signed
    for item in exposure.values():
        prices = item.pop("prices")
        prices = item.pop("active") or prices
        item["price"] = str(next(iter(prices))) if len(prices) == 1 else None
        item["units"] = {key: str(qty) if qty is not None else None for key, qty in item["units"].items()}
    return records, issues, counts, exposure if valid_exposure else None, moved, legs, principals


def cached_snapshot(source, target):
    path, checksum = Path(source["path"]), source["sha256"]
    try:
        cached = json.loads(target.read_text(encoding="utf-8"))
        if cached["version"] == CACHE_VERSION and cached["sha256"] == checksum:
            records, principals = {}, {}
            for contract, code, group, settled, earnings, principal in cached["records"]:
                records[contract, code] = group, settled, tuple(map(decimal_value, earnings))
                principals[contract, code] = principal
            return (records, cached["issues"], cached["counts"], cached["exposure"],
                    set(map(tuple, cached["moved"])), cached["legs"], principals)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    records, issues, counts, exposure, moved, legs, principals = read_business_snapshot(path, checksum)
    rows = [[*key, group, settled, [str(v) if v is not None else None for v in values], principals.get(key)]
            for key, (group, settled, values) in records.items()]
    atomic_json(target, {"version": CACHE_VERSION, "sha256": checksum, "issues": issues, "counts": counts,
                         "exposure": exposure, "moved": sorted(moved), "legs": legs, "records": rows})
    return records, issues, counts, exposure, moved, legs, principals


def historical_cover(otc, active, legacy):
    """Signed stock cover, limited by both the OTC side and the remaining net gap."""
    gap = otc + active
    if legacy * otc >= ZERO or legacy * gap >= ZERO:
        return ZERO
    size = min(abs(legacy), abs(otc), abs(gap))
    return size if legacy > ZERO else -size


def restore_fof(records, legs, exposure, counts, cash, side, prior, prior_legs=()):
    """Match whole contracts without changing the archived exposure or the 2602 ledger."""
    matched, pending = {}, []
    by_code = defaultdict(list)
    opposite = defaultdict(list)

    def include(key, group, qty, reason):
        _, settled, values = records[key]
        records[key] = group, settled, values
        counts[group] += 1
        matched[key] = reason
        if qty:
            units = exposure[key[1]]["units"]
            units[group] = str(decimal_value(units[group]) + qty)

    prior_blocks = defaultdict(set)
    for contract, code, opened, qty, fof in prior_legs:
        if fof and decimal_value(qty):
            prior_blocks[code].add((contract, opened, decimal_value(qty)))
    for contract, code, opened, qty, fof in legs:
        key = contract, code
        units = decimal_value(qty)
        if fof and not units:
            if records[key][1] and key in prior and prior[key][0]:
                include(key, prior[key][0], ZERO, "财通结清承接")
        elif fof:
            by_code[code].append((key, opened, units))
        elif opened:
            opposite[code, opened, records[key][0]].append(units)

    for code, contracts in by_code.items():
        if not exposure or code not in exposure:
            pending.append(code)
            continue
        positions = exposure[code]["units"]
        if None in positions.values():
            pending.append(code)
            continue
        # For each opening date accept a unique opposite business only.
        pools = defaultdict(list)
        for key, opened, qty in contracts:
            pools[opened, qty > 0].append((key, qty))
        remaining = []
        for (opened, positive), pool in pools.items():
            qty = sum(q for _, q in pool)
            owners = []
            for group in METRICS:
                available = [n for n in opposite[code, opened, group] if n * qty < 0]
                if -qty in available or sum(available, ZERO) == -qty:
                    owners.append(group)
            if len(owners) == 1:
                for key, units in pool:
                    include(key, owners[0], units, "财通同日反向等量")
            else:
                remaining.extend(pool)
        if not remaining:
            continue
        # Across dates require the entire unmatched block to cancel the account-inclusive gap.
        account = cash.get(code, {}) if cash is not None else {}
        hedge = decimal_value(account.get(side, ZERO))
        net_otc = sum(map(decimal_value, positions.values()), ZERO)
        if hedge is not None:
            hedge += historical_cover(net_otc, hedge, account.get("legacy_" + side, ZERO))
        qty = sum(n for _, n in remaining)
        owners = [g for g, n in positions.items() if decimal_value(n) * qty < 0]
        reason = None
        if (cash is not None and not account.get("issue") and hedge is not None and len(owners) == 1
                and all(n * qty > 0 for _, n in remaining)):
            gap = net_otc + hedge
            residual = gap + qty
            if not residual:
                reason = "财通跨日整笔补足含2602净缺口"
            # Carry only an unchanged, previously assigned block that still reduces the gap.
            # Never resize the actual position or manufacture a balancing trade.
            elif (len(remaining) == len(contracts) and abs(residual) < min(abs(gap), abs(qty))
                  and {(k[0], opened, n) for k, opened, n in contracts} == prior_blocks[code]
                  and all(prior.get(k, (None,))[0] == owners[0] for k, _ in remaining)):
                reason = f"财通延续上日配对，含2602剩余净数量 {residual:+f}"
        if not reason:
            pending.append(code)
            continue
        for key, units in remaining:
            include(key, owners[0], units, reason)
    return matched, sorted(pending)


def daily_changes(calendar, start, sources, cache_root, *, contract_audit=None, accounts=None, controls=None):
    days = chart_days(calendar, start)
    amounts = {group: {} for group in METRICS}
    trace = {}
    if not days:
        return amounts, trace
    anchor = max((day for day in calendar if day < days[0]), default=None)
    previous = None
    prior_legs = ()
    needed = ([anchor] if anchor else []) + days
    for prev_session, day in zip([None, *needed], needed):
        source = sources.get(day)
        detail = trace[day] = {"notes": {}}
        if source is None:
            detail["notes"] = dict.fromkeys(METRICS, "估值日报未归档。")
            continue
        detail["source"] = source
        try:
            current, issues, counts, exposure, moved, legs, principals = cached_snapshot(source, cache_root / f"{day}.json")
        except WORKBOOK_ERRORS as exc:
            detail["notes"] = dict.fromkeys(METRICS, str(exc))
            continue
        cash_day, side = (days[0], "open") if day == anchor else (day, "close")
        cash = accounts.get(cash_day) if accounts is not None else None
        adjacent = previous and previous[0] == prev_session
        matched, pending = restore_fof(current, legs, exposure, counts, cash, side,
                                       previous[1] if adjacent else {}, prior_legs if adjacent else ())
        prior_legs = legs
        for (contract, code), reason in matched.items():
            if reason.startswith("财通延续"):
                group = current[contract, code][0]
                note = f"{contract} / {code} {reason}"
                detail.setdefault("fof_carried", {}).setdefault(group, []).append(note)
                print(f"{day} {METRICS[group]} {note}", flush=True)
        if pending:
            detail["fof_pending"] = pending
        if contract_audit is not None and contract_audit.day == day:
            contract_audit.fof_notes = matched
        detail["otc_gross"] = {}
        for owner in METRICS:
            value = gross(decimal_value(principals.get(key)) for key, record in current.items()
                          if record[0] == owner)
            if value is not None and owner not in issues and exposure is not None:
                detail["otc_gross"][owner] = str(value)
        detail["rows"] = counts
        if exposure is not None:
            detail["exposure"] = exposure
        detail["notes"] = dict.fromkeys(METRICS, "缺相邻前一交易日报。") | issues
        reported = current
        baseline = None
        prior_reported = None
        rollover = False
        if previous is not None:
            old_day, opening, old_issues, old_reported, old_moved = previous
            rollover = old_day[:4] != day[:4]
            # A closed leg has no quantity left to pair. Retain its last confirmed owner.
            for key in old_moved & current.keys():
                group, settled, values = current[key]
                if settled and group == "lending":
                    current[key] = ("client_position", settled, values)
                    moved.add(key)
                    counts[group] -= 1
                    counts["client_position"] += 1
            if not rollover:
                moved.update(key for key in old_moved - current.keys() if opening[key][1]
                             and opening[key][0] not in old_issues)
                current = current | {key: row for key, row in opening.items() if key not in current
                                     and row[0] and row[0] not in old_issues and row[1]}
            if old_day == prev_session:
                # Only a pairing change may rebase the comparison, never a source direction change.
                opening = opening.copy()
                for key in (moved ^ old_moved) & opening.keys() & current.keys():
                    if {opening[key][0], current[key][0]} == set(METRICS):
                        opening[key] = (current[key][0], *opening[key][1:])
                # A newly matched FOF leg contributes the daily difference, never its full balance.
                for key in matched.keys() & opening.keys():
                    if len(opening[key][2]) == 4:
                        opening[key] = (current[key][0], *opening[key][1:])
                if controls is not None:
                    from .income_audit import checked_risk, excluded_fof
                    risk, issue = checked_risk(source, day, cache_root / "risk" / f"{day}.json", current, opening)
                    if contract_audit is not None and contract_audit.day == day:
                        contract_audit.loan_interest = {code: v[1] for code, v in risk.items() if v[1]}
                    excluded, notes_fof = excluded_fof(legs, current, opening, day) if not rollover else ({}, {})
                    controls[day] = (risk, issue, excluded, notes_fof)
                    detail["loan"] = str(sum((v[1] for v in risk.values()), ZERO))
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
        previous = day, current, issues, reported, moved
    return amounts, trace


def exposure_review(tables, title, day):
    """Use the same signed end-of-day balances as the workbook, before rounding."""
    _, cols, rows = next(t for t in tables if t[0] == "业务敞口明细")
    selected = []
    available = False
    for values in rows:
        if values[0].isoformat()[:10] != day:
            continue
        available = True
        row = dict(zip(cols, values))
        if row["业务"] != title or not row["对冲后剩余敞口数量"]:
            continue
        close = row["收盘"]
        value = row["对冲后剩余敞口市值"]
        if value is None or abs(value) >= 500000:
            selected.append((row["标的"], row["期末原始净敞口"], row["业务间对冲数量"] + row["剩余敞口划转数量"],
                             row["对冲后剩余敞口数量"], close, value))
    selected.sort(key=lambda r: (-abs(r[-1] or ZERO), r[0]))
    return day, available, selected


def supplement_prices(calendar, trace, accounts, root, config, no_wind):
    """Batch only missing valuation dates, including exits with no current OTC position."""
    from .prices import resolve

    missing = set()
    for prev, day in zip(calendar, calendar[1:]):
        if day not in accounts:
            continue
        old = trace.get(prev, {}).get("exposure")
        current = trace.get(day, {}).get("exposure")
        if old is None or current is None:
            continue
        for code in old.keys() | current.keys():
            if not CASH_SECURITY.fullmatch(code):
                continue
            cash = accounts[day].get(code, {})
            before = old.get(code, {})
            after = current.get(code, {})
            carried = any(decimal_value(v) for v in before.get("units", {}).values()) or cash.get("open")
            active = any(decimal_value(v) for v in after.get("units", {}).values()) or cash.get("close")
            if carried and not (cash.get("prior") or decimal_value(before.get("price"))):
                missing.add((prev, code))
            if (carried or active) and not (cash.get("price") or decimal_value(after.get("price"))):
                missing.add((day, code))
    if not missing:
        return
    marks, errors = resolve(missing, root, config, no_wind=no_wind, session_days=calendar)
    for (day, code), (price, source) in marks.items():
        item = trace[day]["exposure"].setdefault(code, {"units": {}})
        item.update(price=str(price), price_source=source)
    for message in errors:
        print(f"业务敞口补价 {message}", flush=True)


def publish_swap_business(outputs, calendar, start, sources, cache_root, *, accounts, tables, contract_audit=None,
                          data_root=None, config=None, no_wind=True, actual_dates=None, facts=None):
    from .business_charts import write_swap_business_chart
    from .hedge_attribution import attribute

    controls = {}
    otc, trace = daily_changes(calendar, start, sources, cache_root, contract_audit=contract_audit,
                               accounts=accounts, controls=controls)
    if data_root is not None:
        supplement_prices(calendar, trace, accounts, data_root, config or {}, no_wind)
    detail_days = {contract_audit.day} if contract_audit is not None else None
    amounts, audit = attribute(calendar, start, trace, otc, accounts, cache_root / "attribution",
                               detail_days=detail_days, controls=controls, facts=facts)
    tables.extend(audit)
    for row in audit[0][2]:
        stamp, title, _, _, actual, _, _, status = row[:8]
        if title in METRICS.values() and actual is None:
            group = next(g for g, name in METRICS.items() if name == title)
            trace[stamp.isoformat()].setdefault("missing", {})[group] = status or "收益组成项不完整"
    if contract_audit is not None:
        contract_audit.add_cash_hedges(audit)
    review_day = contract_audit.day if contract_audit else max((d for d in trace if d in sources and d >= start), default=None)
    groups, charts = {}, {}
    for group, title in METRICS.items():
        groups[group] = {}
        review = exposure_review(audit, title, review_day)
        for scope, (first, rows) in profit_views(calendar, start, amounts[group], actual_dates=actual_dates).items():
            for row in rows:
                state = trace.get(row.get("actual_day", row["day"]), {})
                row["size"] = scale(decimal_value(state.get("otc_gross", {}).get(group)),
                                    decimal_value(state.get("exchange_gross", {}).get(group)))
            name = CHARTS[group][scope]
            path = outputs / name
            incomplete = [row[0].isoformat() for row in audit[0][2]
                          if row[1] == title and row[0].isoformat() >= first and "缺价未调整" in row[7]]
            write_swap_business_chart(path, rows, title=title, start=first, scope=scope, review=review,
                                      incomplete=incomplete)
            latest = latest_row(rows, "daily")
            groups[group][scope] = {"start": first, "latest": latest["day"] if latest else None, "rows": stored_rows(rows)}
            charts[name] = sha256(path)
        day = groups[group]["history"]["latest"] or "待补"
        print(f"{title}图：{outputs / CHARTS[group]['annual']}、{outputs / CHARTS[group]['history']}。报表日 {day}。", flush=True)
    return {"groups": groups, "trace": trace, "charts": charts}
