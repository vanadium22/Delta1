"""Independent controls. Never use a control residual as business income."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from openpyxl import load_workbook
from script_making.downloads import report_day

from .index_positions import decimal_value, index_code
from .ledger import POSITIONS, ZERO, total
from .strategy_pnl import WORKBOOK_ERRORS

CENT = Decimal("0.01")
CHART = "四业务收益差额.png"
REASONS = ("场内费用", "2602费前与原报差", "底仓及待归属", "指数ETF场内剔除", "未纳入财通及策略镜像净影响",
           "互换原报差额", "策略原报差额", "待核差额")


def risk_rows(path, day):
    """Read the independent loan column only when its identity and contribution are verified."""
    try:
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            if report_day(book["收益总览"]["K5"].value) != date.fromisoformat(day):
                return {}, "互换表内日期待核"
            rows = book["风险盈亏统计"].iter_rows(min_row=6, values_only=True)
            header = next(rows, ())
            fields = ("标的代码", "当日盈亏", "当日场内盈亏", "当日资产收益", "当日利率收益",
                      "当日预付金返息", "当日借贷合约利息", "合约Delta敞口", "场内Delta敞口")
            if any(header.count(k) != 1 for k in fields):
                return {}, "风险表列待核"
            cols = [header.index(k) for k in fields]
            result, problems, seen = {}, [], set()
            for row in rows:
                code, *values = (row[i] if i < len(row) else None for i in cols)
                if not code or "." not in str(code):
                    continue
                code = str(code).strip().upper()
                if code in seen:
                    result.pop(code, None)
                    problems.append(code + "重复")
                    continue
                seen.add(code)
                numbers = [decimal_value(v) if v is not None else ZERO for v in values]
                if None in numbers or values[0] is None:
                    problems.append(code + "缺金额")
                    continue
                daily, cash, asset, rate, rebate, loan, otc_qty, listed_qty = numbers
                if loan and (abs(daily - cash - asset - rate - rebate - loan) > CENT * 2 or index_code(code)):
                    problems.append(code + "借贷利息待核")
                    loan = ZERO
                if any(numbers):
                    result[code] = (cash, loan, otc_qty, listed_qty, daily - cash)
            return result, "、".join(problems)
        finally:
            book.close()
    except WORKBOOK_ERRORS as exc:
        return {}, "风险表待补 " + type(exc).__name__


def checked_risk(source, day, cache, current, opening):
    """Cache only the raw control. Rerun attribution checks when either close changes."""
    import json
    from shared_data.io import atomic_json
    from .daily_cache import encode, decode

    try:
        saved = json.loads(cache.read_text(encoding="utf8"), object_hook=decode)
        if saved["source"] != source["sha256"] or saved.get("version") != 1:
            raise ValueError
        risk, issue = saved["rows"], saved["issue"]
    except (OSError, ValueError, TypeError, KeyError):
        risk, issue = risk_rows(source["path"], day)
        if risk:
            atomic_json(cache, encode(dict(source=source["sha256"], version=1, rows=risk, issue=issue)))
    # An independent control amount must not already be present in the four contract fields.
    for code, (raw, loan, q, listed, otc) in list(risk.items()):
        if not loan:
            continue
        def included(records):
            return total([total(list(values)) for (_, c), (group, _, values) in records.items()
                          if c == code and group])
        now, then = included(current), included(opening)
        if now is None or then is None or abs(now - then - (otc - loan)) > CENT * 2:
            risk[code] = (raw, ZERO, q, listed, otc)
            issue += f" {code}借贷利息与四项差分不能独立核实，未另加"
    return risk, issue.strip()


def excluded_fof(legs, current, opening, day):
    """Track both excluded and restored contracts, using balances only for comparable legs."""
    excluded, notes = defaultdict(Decimal), defaultdict(set)
    fof_keys = {(contract, code) for contract, code, _, _, fof in legs if fof}
    for contract, code, opened, qty, fof in legs:
        if not fof:
            continue
        key = contract, code
        group, settled, values = current[key]
        before = opening.get(key)
        if group:
            if Decimal(qty) or (before and before[0]):
                notes[code].add("财通已纳入" + ("融券" if group == "lending" else "多头"))
            continue
        if (before and (before[0] or len(before[2]) != 4)) or (not before and (not opened or opened != day)):
            notes[code].add("财通归属变化待核")
            continue
        old = before[2] if before else (ZERO,) * 4
        if None in values or None in old:
            notes[code].add("财通金额待核")
            continue
        change = sum(values) - sum(old)
        if change or Decimal(qty):
            excluded[code] += change
            notes[code].add("财通未纳入")
    mirrors = defaultdict(Decimal)
    for key in current.keys() | opening.keys():
        code = key[1]
        if key in fof_keys or code not in excluded:
            continue
        after, before = current.get(key), opening.get(key)
        if not after or after[0] or len(after[2]) != 4:
            continue
        if before and (before[0] or len(before[2]) != 4):
            notes[code].add("策略镜像期初待核")
            continue
        old = before[2] if before else (ZERO,) * 4
        if None in after[2] or None in old:
            notes[code].add("策略镜像金额待核")
            continue
        mirrors[code] += sum(after[2]) - sum(old)
    for code, offset in mirrors.items():
        if offset:
            notes[code].add(f"财通 {excluded[code]:+,.2f}，策略镜像 {offset:+,.2f}")
            excluded[code] += offset
    return dict(excluded), {k: "、".join(sorted(v)) for k, v in notes.items()}


def audit_day(day, fact, cash, detail, result, risk, issue, excluded, fof_notes):
    """Partition the 2602 net-to-gross bridge once, including inactive legacy and ETF lots."""
    from .supplemental import ETF_CANDIDATE
    from .hedge_attribution import NAMES, PENDING
    from .swap_business import METRICS
    listed, assigned, covered, ledger_qty = {}, defaultdict(Decimal), defaultdict(Decimal), {}
    for row in fact.get("detail", ()):
        r = dict(zip(POSITIONS, row))
        if str(r["账户"]) == "2602":
            listed[r["标的"]] = r
    if result:
        for row in result["symbols"]:
            if row[2] != NAMES[PENDING]:
                assigned[row[1]] += row[12]
        for code, groups in result["audit"].items():
            covered[code] = sum(g[7] for g in groups.values())
            ledger_qty[code] = [sum(g[j] for g in groups.values()) for j in (3, 4)]
    rows, fees, etfs, others, gross_gap = [], ZERO, ZERO, ZERO, ZERO
    codes = set(listed) | set(assigned) | set(fof_notes) | set(excluded)
    codes.update(c for c, v in risk.items() if not index_code(c) and (v[0] or v[1] or v[3]))
    codes.update(c for c, v in detail.get("asset_pnl", {}).items() if any(decimal_value(x) for x in v.values()))
    complete = result is not None and "detail" in fact
    for code in sorted(codes):
        r = listed.get(code, {})
        net, fee = r.get("单日盈亏", ZERO), r.get("费用", ZERO)
        if net is None or fee is None:
            complete = False
            continue
        raw, loan, qty, raw_qty, _ = risk.get(code, (ZERO,) * 5)
        used = assigned[code]
        change = used - net
        fees -= fee
        gross_gap += net + fee - raw
        notes = [fof_notes.get(code, "")]
        position = cash.get(code, {})
        legacy = position.get("legacy_close", ZERO)
        start, end = ledger_qty.get(code, (ZERO, ZERO))
        if start or end:
            notes.append("历史仓仅按期初匹配量计损益")
        if legacy != end:
            notes.append("剩余底仓排除")
        etf = bool(r and code not in cash and ETF_CANDIDATE.fullmatch(code))
        if etf:
            etfs += change
            notes.append("指数ETF场内排除")
        else:
            others += change
        physical = (r.get("期末多仓", ZERO) - r.get("期末空仓", ZERO)) * r.get("乘数", 1)
        outstanding = physical + qty
        asset = total([decimal_value(detail.get("asset_pnl", {}).get(code, {}).get(g, ZERO)) for g in METRICS])
        if start and abs(start) > abs(position.get("legacy_open", ZERO)):
            notes.append("期初历史仓超过底仓待核")
        if end and (abs(end) > abs(legacy) or end * legacy < 0):
            notes.append("期末历史仓超过底仓待核")
        if risk and qty * physical < 0 and legacy and not end:
            notes.append("反向底仓未计收益，核对业务范围")
        if etf and asset:
            notes.append("场外仍有资产收益，单边待核")
        if risk and physical != raw_qty:
            notes.append("场内数量与原报不同")
        if etf and not qty and risk:
            notes.append("场外无期末反向仓，核对日内变化")
        if etf and qty * physical < 0:
            notes.append("反向有余量" if outstanding else "反向等量")
        if loan:
            notes.append("借贷利息单列入融券")
        if not risk:
            notes.append("风险表待补")
        rows.append((date.fromisoformat(day), code, physical, qty if risk else None,
                     outstanding if risk else None, legacy, start, end, covered[code], net, used, fee,
                     raw if risk else None, asset, excluded.get(code, ZERO), loan if risk else None,
                     "；".join(filter(None, notes))))
    if result and abs(sum(assigned.values()) - sum(result["cash"][g] for g in METRICS)) >= CENT:
        issue += " 2602归属合计待核"
        complete = False
    bridge = [fees, gross_gap if risk and not issue else None, others, etfs, -sum(excluded.values(), ZERO)]
    detail["bridge"] = [str(x) if complete and x is not None else None for x in bridge]
    detail["risk_note"] = issue
    return rows


PAIR_COLUMNS = ("交易日", "标的", "2602实际数量", "原报场外数量", "实际净数量", "期末底仓数量",
                "期初对冲底仓数量", "期末对冲底仓数量", "对冲底仓收益", "2602净收益", "两业务已计场内收益",
                "场内费用（元）", "原报场内收益", "已计场外资产收益", "未纳入财通及策略镜像净收益", "借贷利息（元）", "核查说明")
