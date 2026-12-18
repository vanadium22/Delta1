"""Export the daily swap source and the contract legs used in business P&L."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from pathlib import Path

from openpyxl import load_workbook

from shared_data.io import atomic_json, sha256

from .index_enhancement import label, otc_changes, swap_direction
from .ledger import ZERO
from .swap_business import SIDES, FOF
from .strategy_pnl import DESK
from .swap_report import EARNINGS_COLUMNS, VALUATION_SHEET, WORKBOOK_ERRORS, ReportError, settlement_currency, valuation_columns


BUSINESSES = {
    "指增": {"customer": "客户指增", "otc_hedge": "场外对冲"},
    "融券": {"lending": "场外融券"},
    "多头业务": {"client_position": "场外多头业务"},
}
RAW_COLUMNS = ("交易日", "业务", "分项", "源文件", "源工作表", "原表行号", "核查用途")
CALC_COLUMNS = (
    "交易日", "业务", "分项", "合约编号", "标的代码", "标的名称", "我方资产方向", "我方利率方向",
    "标的名义数量", "当日收益（元）", *(f"当日变动·{field}" for field in EARNINGS_COLUMNS),
    "前一交易日", "前日名义数量", "当日原表行号", "前日原表行号", "方向更正依据日",
    "状态", "业务核查",
)
CELL_TYPES = {"datetime": datetime, "date": date, "time": time}


def typed_cell(value):
    if isinstance(value, (datetime, date, time)):
        return {type(value).__name__: value.isoformat()}
    if isinstance(value, timedelta):
        return {"duration": [value.days, value.seconds, value.microseconds]}
    return value


def restore_cell(value):
    if isinstance(value, dict):
        kind, content = next(iter(value.items()))
        return timedelta(*content) if kind == "duration" else CELL_TYPES[kind].fromisoformat(content)
    return value


def source_rows(source, cache):
    path = Path(source["path"])
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved["version"] == 1 and saved["sha256"] == source["sha256"]:
            return saved["header"], [(n, [restore_cell(v) for v in cells]) for n, cells in saved["rows"]]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    if sha256(path) != source["sha256"]:
        raise ReportError("估值日报已变化，请重新运行。")
    entries = []
    with path.open("rb") as stream:
        workbook = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
        try:
            sheet = workbook[VALUATION_SHEET]
            sheet.reset_dimensions()
            rows = sheet.iter_rows(min_row=2, values_only=True)
            header = [str(value) if value is not None else "" for value in next(rows, ())]
            columns = valuation_columns(iter((header,)))
            for number, cells in enumerate(rows, 3):
                contract = columns["合约编号"]
                code = columns["标的物代码"]
                if any(i < len(cells) and label(cells[i]) for i in (contract, code)):
                    entries.append((number, cells))
            width = max((len(cells) for _, cells in entries), default=len(header))
            header.extend([""] * (width - len(header)))
        finally:
            workbook.close()
    if sha256(path) != source["sha256"]:
        raise ReportError("读取原表期间估值日报已变化，请重新运行。")
    atomic_json(cache, {"version": 1, "sha256": source["sha256"], "header": header,
                        "rows": [[n, [typed_cell(v) for v in cells]] for n, cells in entries]})
    return header, entries


@dataclass
class ContractLine:
    key: tuple[str, str]
    group: str
    amounts: tuple[Decimal | None, ...]
    pnl: Decimal | None
    status: str


def line_items(key, current, opening, rollover):
    groups = {records[key][0] for records in (current, opening or {}) if key in records} - {None}
    today = {key: current[key]} if key in current else {}
    yesterday = {key: opening[key]} if opening is not None and key in opening else {}
    for group in sorted(groups):
        if opening is None:
            yield ContractLine(key, group, (None,) * 4, None, "缺前一交易日估值日报")
            continue
        pnl, _, notes = otc_changes(today, yesterday, rollover_positions=today if rollover else None,
                                    metrics={group: "本合约"})
        old = yesterday[key][2] if key in yesterday and yesterday[key][0] == group else (ZERO,) * 4
        new = today[key][2] if key in today and today[key][0] == group else (ZERO,) * 4
        if pnl[group] is None or len(old) != 4 or len(new) != 4:
            yield ContractLine(key, group, (None,) * 4, None, notes.get(group, "四项结算货币收益待核"))
            continue
        changes = tuple(b - a for a, b in zip(old, new))
        if not today and rollover and yesterday[key][1]:
            changes = (changes[0] + old[0], changes[1] + old[1], *changes[2:])
        status = ("前日未纳入，基准余额按零" if not yesterday else
                  notes.get(group, "已结清退出" if not today else ""))
        yield ContractLine(key, group, changes, pnl[group], status)


def column_keys(header):
    occurrences = Counter()
    keys = []
    for column, cell in enumerate(header, 1):
        name = cell or f"原表空标题（第{column}列）"
        occurrences[name] += 1
        keys.append((name, occurrences[name]))
    return keys


class ContractAudit:
    def __init__(self, calendar, start):
        dates = sorted(set(calendar))
        self.days = {day: prior for prior, day in zip([None, *dates], dates) if day >= start}
        self.day = None
        self.lines = {}
        self.revisions = {}
        self.notes = {}
        self.index_hedge = {}
        self.business_groups = {}
        self.fof_notes = {}
        self.transfers = defaultdict(list)
        self.cash_hedges = defaultdict(list)
        self.loan_interest = {}

    def select(self, sources):
        self.day = max(self.days.keys() & sources.keys(), default=None)

    def capture(self, day, groups, current, opening, *, rollover, notes=None, reported=None, prior_reported=None):
        if day != self.day:
            return
        groups = tuple(groups)
        reported = current if reported is None else reported
        active = {key for key, record in reported.items() if record[0] in groups}
        prior_reported = (opening or {}) if prior_reported is None else prior_reported
        self.business_groups.update({key: reported[key][0] for key in active})
        previous_active = {key for key, record in prior_reported.items() if record[0] in groups}
        if notes is None and opening is not None:
            _, _, notes = otc_changes(current, opening, rollover_positions=current if rollover else None,
                                      metrics=dict.fromkeys(groups, "本业务"))
        today = {group: [] for group in groups}
        for key in sorted(active | ((opening or {}).keys() & previous_active)):
            for entry in line_items(key, current, opening, rollover):
                if entry.group in today:
                    today[entry.group].append(entry)
        for group, lines in today.items():
            self.lines[day, group] = lines
            self.notes[day, group] = (notes or {}).get(group)

    def add_cash_hedges(self, tables):
        groups = {"融券收益": "lending", "多头业务收益": "client_position"}
        _, columns, rows = next(table for table in tables if table[0] == "业务敞口明细")
        indexes = [columns.index(field) for field in ("交易日", "标的", "业务", "2602期初数量", "2602期末数量",
                                                     "实际净现金流", "2602归属收益")]
        for row in rows:
            day, code, name, opening, closing, cash, pnl = (row[i] for i in indexes)
            if day.isoformat() == self.day and name in groups:
                for field in ("业务间对冲补回", "剩余敞口损益划转"):
                    amount = row[columns.index(field)]
                    if amount != ZERO:
                        self.transfers[groups[name]].append((code, field, amount))
            if day.isoformat() == self.day and name in groups and (opening or closing or cash or pnl):
                self.cash_hedges[day.isoformat(), groups[name]].append((code, closing, pnl))

    def tables(self, sources, cache_root):
        raw = defaultdict(list)
        meta = {}
        source_columns = {}
        failures = {}
        source_keys, owners = defaultdict(list), defaultdict(list)
        for (stamp, group), lines in self.lines.items():
            if stamp == self.day:
                for line in lines:
                    owners[line.key].append((group, line.pnl))
        traced = {(day, line.key) for (day, _), lines in self.lines.items() for line in lines}
        traced.update((self.days[day], key) for day, key in tuple(traced))
        needed = {self.day, self.days.get(self.day)} & sources.keys()
        for day in sorted(needed):
            source = sources[day]
            try:
                header, entries = source_rows(source, cache_root / f"{day}.json")
            except WORKBOOK_ERRORS as exc:
                failures[day] = str(exc)
                continue
            cols = valuation_columns(iter((header,)))
            keys = column_keys(header)
            if day == self.day:
                source_columns.update(dict.fromkeys(keys))
            filename = Path(source["path"]).name
            for n, cells in entries:
                row = {field: cells[index] if index < len(cells) else None for field, index in cols.items()}
                code = label(row["标的物代码"]).upper()
                key = label(row["合约编号"]), code
                group = self.business_groups.get(key)
                revision = self.revisions.get(day, {}).get(key)
                if (day, key) in traced:
                    meta.setdefault((day, key), (n, row))
                if day == self.day:
                    source_keys[key].append((n, label(row["交易对手名称"])))
                    for bucket in dict.fromkeys((group, revision["to_group"] if revision else None)):
                        if bucket:
                            raw[bucket].append((date.fromisoformat(day), filename, n, dict(zip(keys, cells))))

        tables = []
        for business, groups in BUSINESSES.items():
            source_table, computed = [], []
            for group, part in groups.items():
                for day, filename, n, cells in raw[group]:
                    source_table.append((day, business, part, filename, VALUATION_SHEET, n, "当日估值",
                                         *(cells.get(k) for k in source_columns)))
            if self.day:
                day = self.day
                prior = self.days[day]
                date_cell = date.fromisoformat(day)
                previous_day = date.fromisoformat(prior) if prior else None
                for group, part in groups.items():
                    lines = self.lines.get((day, group))
                    note = failures.get(day) or self.notes.get((day, group))
                    if not lines:
                        status = note or ("估值日报待补" if lines is None else "当日无纳入核算的场外合约")
                        computed.append((date_cell, business, part, *(None,) * 11, previous_day, *(None,) * 4, status, note))
                    else:
                        for line in lines:
                            computed.append(self.contract_row(date_cell, previous_day, business, part, line, meta, note))
                    if group == "lending" and day == self.day:
                        for code, interest in self.loan_interest.items():
                            computed.append((date_cell, business, "借贷合约利息", None, code, *(None,) * 4,
                                             interest, *(None,) * 9, "风险盈亏统计的独立当日借贷合约利息", None))
                    for code, quantity, pnl in self.cash_hedges[day, group]:
                        computed.append((date_cell, business, "2602场内对冲", None, code, None, None, None, quantity,
                                         pnl, *(None,) * 9, "含历史对冲仓，见业务敞口明细及2602逐笔归属", None))
                    for code, field, amount in self.transfers[group]:
                        computed.append((date_cell, business, field, None, code, *(None,) * 4, amount,
                                         *(None,) * 9, "缺价待核" if amount is None else "见业务敞口明细", None))
                if business == "指增" and day in self.index_hedge:
                    pnl, status = self.index_hedge[day]
                    computed.append((date_cell, business, "5524场内对冲", *(None,) * 6, pnl,
                                     *(None,) * 9, status or "5524日净盈亏待补", None))
            source_table.sort(key=lambda row: (row[0], row[5]))
            tables.extend([(f"{business}合约原表", (*RAW_COLUMNS, *(name for name, _ in source_columns)), source_table),
                           (f"{business}合约计算", CALC_COLUMNS, computed)])
        if self.day:
            checks = []
            names = {key: part for groups in BUSINESSES.values() for key, part in groups.items()}
            for key in sorted(source_keys.keys() | owners.keys()):
                entries, booked = source_keys[key], owners[key]
                party = entries[0][1] if entries else ""
                if len(booked) > 1:
                    status = "重复归属待核"
                elif booked:
                    status = "缺收益待核" if booked[0][1] is None else "已计入"
                    if not entries:
                        status += "，前日合约退出"
                elif party == DESK:
                    status = "策略台镜像排除"
                elif party == FOF:
                    status = "财通未纳入，见场内外配对核查"
                else:
                    status = "未纳入，复核业务范围"
                if len(entries) > 1:
                    status += "，原表重复行"
                checks.append((date.fromisoformat(self.day), *key, "、".join(str(i) for i, _ in entries),
                               "、".join(names[g] for g, _ in booked), len(booked),
                               booked[0][1] if len(booked) == 1 else None, status))
            tables.append(("合约纳入核查", ("交易日", "合约编号", "标的代码", "当日原表行号", "计入分项",
                                      "计入次数", "合约日收益（元）", "业务核查"), checks))
        return tables

    def contract_row(self, day, prior, business, part, line, meta, note):
        stamp = day.isoformat()
        number, row = meta.get((stamp, line.key), (None, {}))
        old_number, old = meta.get((prior.isoformat(), line.key), (None, {})) if prior else (None, {})
        revision_day = stamp if row or not prior else prior.isoformat()
        revision = self.revisions.get(revision_day, {}).get(line.key)
        raw = row or old
        status = line.status
        if not row and not status:
            status = "已结清，沿用结算余额"
        if revision:
            status = " ".join(filter(None, (status, "方向已回修")))
        direction = revision["corrected_direction"] if revision else swap_direction(raw) if raw else (None, None)
        if line.key in self.fof_notes:
            status = " ".join(filter(None, (status, self.fof_notes[line.key])))
        elif line.group == "client_position" and SIDES.get(tuple(direction)) == "lending":
            status = " ".join(filter(None, (status, "零费率同日反向配对")))
        quantity = row.get("标的名义数量")
        if not row and line.pnl is not None:
            quantity = ZERO
        non_cny = any(item and settlement_currency(item) != "CNY" for item in (row, old))
        return (day, business, part, *line.key, raw.get("标的物名称"), *direction,
                quantity, None if non_cny else line.pnl, *((None,) * 4 if non_cny else line.amounts), prior,
                old.get("标的名义数量"), number, old_number,
                date.fromisoformat(revision["correction_date"]) if revision else None,
                "结算货币待核" if non_cny else status, note)
