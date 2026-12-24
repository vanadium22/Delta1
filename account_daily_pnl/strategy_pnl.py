"""Summarize the strategy desk's contract rows from one dated report."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from dashboard.marketdata.trading_calendar import trading_days
from script_making.downloads import archive_path, discover, file_date, local_files, validate_report
from script_making.storage import ReportError, Settings, today
from shared_data.io import atomic_json, sha256
from shared_data.paths import DataPaths

from .baseline import BASE_DAY
from .index_positions import decimal_value
from .ledger import ZERO, money, multiplier, total
from .series import SERIES_FILENAME, load_series
from .swap_report import EARNINGS_COLUMNS, SETTLEMENT_CURRENCY, settlement_currency


REPO = Path(__file__).resolve().parents[1]
DESK = "策略部交易台"
SHEET = "合约信息"
CONFIRMATION_FIELD = "交易确认书编号"
CONFIRMATION_PREFIX = "DOB"
FUTURES, ETF, STOCK, INDEX_ETF, OTHER_ETF = GROUPS = (
    "股指期货", "全部ETF", "个股", "50/300/500/1000指数ETF", "其他ETF",
)
SNAPSHOT_VERSION = 4
INDEXES = {"50": "上证50", "300": "沪深300", "500": "中证500", "1000": "中证1000"}
REALIZED = EARNINGS_COLUMNS[:2]
UNREALIZED = EARNINGS_COLUMNS[2:]
FIELDS = ("交易对手名称", "起始日", "标的物代码", "标的物名称", "交易货币", *REALIZED, *UNREALIZED)
SETTLED_FIELDS = ("标的名义数量", "标的名义本金额", "标的市值", "Delta（我方方向）",
                  "Delta金额（我方方向）", "待实现预付金返息", *UNREALIZED)
FUTURES_POSITION_FIELDS = ("我方资产方向", "标的名义数量", "标的乘数", "标的市值")
FUTURES_PRICE, SIGNED_DELTA = "标的估值价格", "Delta（我方方向）"
POSITION_VERSION = 2
WORKBOOK_ERRORS = (OSError, ValueError, BadZipFile, InvalidFileException, SyntaxError, KeyError)


@dataclass
class Totals:
    rows: int = 0
    realized: Decimal = Decimal(0)
    unrealized: Decimal = Decimal(0)

    def add(self, realized, unrealized):
        self.rows += 1
        self.realized += realized
        self.unrealized += unrealized

    def as_dict(self):
        return {"rows": self.rows, "realized": format(self.realized, "f"),
                "unrealized": format(self.unrealized, "f")}


def classify(code, name):
    if re.fullmatch(r"(?:IF|IH|IC|IM)\d{4}\.CFE", code):
        return FUTURES, None
    if re.fullmatch(r"(?:5\d{5}\.SH|1[56]\d{4}\.SZ|\d{4,5}\.HK)", code):
        normalized = re.sub(r"\s+", "", unicodedata.normalize("NFKC", name).upper())
        if "联接" not in normalized and ("ETF" in normalized or "交易型开放式指数" in normalized):
            shorthand = re.match(r"^(50|300|500|1000)(?:指数)?ETF", normalized)
            index = INDEXES[shorthand[1]] if shorthand else next(
                (label for label in INDEXES.values() if re.search(
                    rf"{label}(?:指数)?(?:增强)?(?:ETF|交易型开放式指数)", normalized)), None)
            return ETF, index
    if re.fullmatch(r"(?:(?:60|68|90)\d{4}\.SH|(?:00|20|30)\d{4}\.SZ|\d{6}\.BJ)", code):
        return STOCK, None
    return None, None


def amount(row, fields, row_number):
    result = Decimal(0)
    for field in fields:
        value = row[field]
        number = Decimal(str(value)) if type(value) in (int, float) else None
        if number is None or not number.is_finite():
            raise ReportError(f"{SHEET}第 {row_number} 行「{field}」缺少有效数值。")
        result += number
    return result


def futures_position(code, values, columns):
    def raw(field):
        index = columns.get(field)
        return values[index] if index is not None and index < len(values) else None

    def number(raw):
        try:
            return money(raw)
        except ValueError:
            return None

    side, *fields = FUTURES_POSITION_FIELDS
    quantity, factor, value, price, delta = (number(raw(field)) for field in (*fields, FUTURES_PRICE, SIGNED_DELTA))
    sign = {"多头": 1, "空头": -1}.get(str(raw(side)).strip())
    if sign is None and delta:
        sign = 1 if delta > ZERO else -1
    quantity = abs(quantity) if quantity is not None else None
    value = abs(value) if value is not None else None
    contract_factor = multiplier(code)
    if not factor and quantity and value is not None and price and price > ZERO:
        factor = next((candidate for candidate in (1, contract_factor)
                       if abs(quantity * price * candidate - value) <= Decimal("0.05")), None)
    units = (quantity * factor if quantity is not None and factor and factor > ZERO else None)
    lots = ZERO if quantity == ZERO else (sign * units / contract_factor if sign and units is not None else None)
    if value is None and units is not None and price and price > ZERO:
        value = units * price
    if value is None and quantity == ZERO:
        value = ZERO
    exposure = ZERO if value == ZERO else (sign * value if sign and value is not None else None)
    return lots, exposure


def summarize(path, *, include_rollover=False, include_positions=False):
    day = file_date(path.name, "strategy")
    if day is None:
        raise ReportError("日报文件须使用原始文件名 D1策略台日报_YYYY-MM-DD.xlsx。")
    fingerprint = sha256(path)
    validate_report(path, "strategy", day)
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    totals = {group: Totals() for group in GROUPS}
    indexes = {index: Totals() for index in INDEXES.values()}
    daily = defaultdict(lambda: defaultdict(Totals))
    etfs = defaultdict(Totals)
    contracts, open_keys = set(), set()
    settled = defaultdict(lambda: defaultdict(Totals))
    unclassified = []
    positions = defaultdict(list)
    position_columns = {}
    notionals = {}
    try:
        if SHEET not in book.sheetnames:
            raise ReportError(f"日报缺少「{SHEET}」工作表。")
        sheet = book[SHEET]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(min_row=2, values_only=True)
        header = tuple(str(value or "").strip() for value in next(rows, ()))
        required_fields = (*FIELDS, CONFIRMATION_FIELD)
        for field in required_fields:
            if header.count(field) != 1:
                raise ReportError(f"{SHEET}第 2 行须有唯一的「{field}」列。")
        columns = {field: header.index(field) for field in required_fields}
        if header.count(SETTLEMENT_CURRENCY) > 1:
            raise ReportError(f"{SHEET}第 2 行须有唯一的「{SETTLEMENT_CURRENCY}」列。")
        if SETTLEMENT_CURRENCY in header:
            columns[SETTLEMENT_CURRENCY] = header.index(SETTLEMENT_CURRENCY)
        size_fields = ("合约编号", "标的名义本金额")
        size_columns = {field: header.index(field) for field in size_fields if header.count(field) == 1}
        size_valid = len(size_columns) == len(size_fields)
        rollover_fields = ("合约编号", *SETTLED_FIELDS)
        rollover_columns = ({field: header.index(field) for field in rollover_fields}
                            if include_rollover and all(header.count(field) == 1 for field in rollover_fields)
                            else {})
        if include_positions:
            position_columns = {field: header.index(field) for field in (*FUTURES_POSITION_FIELDS, FUTURES_PRICE, SIGNED_DELTA)
                                if header.count(field) == 1}
        rollover_identifiers_complete = True
        for row_number, values in enumerate(rows, 3):
            row = {field: values[i] if i < len(values) else None for field, i in columns.items()}
            confirmation = str(row[CONFIRMATION_FIELD] or "").strip()
            if str(row["交易对手名称"] or "").strip() != DESK or not confirmation.startswith(CONFIRMATION_PREFIX):
                continue
            code = str(row["标的物代码"] or "").strip().upper()
            name = str(row["标的物名称"] or "").strip()
            contract_key = None
            if rollover_columns:
                contract_values = {field: values[i] if i < len(values) else None for field, i in rollover_columns.items()}
                identifier = str(contract_values["合约编号"] or "").strip()
                if identifier and code:
                    contract_key = (identifier, code)
                    contracts.add(contract_key)
            group, index = classify(code, name)
            if group is None:
                unclassified.append({"row": row_number, "code": code, "name": name})
                if contract_key is not None:
                    open_keys.add(contract_key)
                continue
            start = row["起始日"]
            try:
                start = start.date() if isinstance(start, datetime) else date.fromisoformat(str(start).strip())
            except ValueError as exc:
                raise ReportError(f"{SHEET}第 {row_number} 行「起始日」无效。") from exc
            if settlement_currency(row) != "CNY":
                raise ReportError(f"{SHEET}第 {row_number} 行的结算货币需要核对后再汇总。")
            if group != FUTURES and size_valid:
                ident, principal = (values[size_columns[f]] if size_columns[f] < len(values) else None
                                    for f in size_fields)
                key = str(ident or "").strip(), code
                value = decimal_value(principal)
                if (not key[0] or not code or value is None or str(row["交易货币"]).strip().upper() != "CNY"
                        or notionals.setdefault(key, value) != value):
                    size_valid = False
            if group == FUTURES and position_columns:
                positions[code].append(futures_position(code, values, position_columns))
            earnings = amount(row, REALIZED, row_number), amount(row, UNREALIZED, row_number)
            categories = (ETF, INDEX_ETF if index else OTHER_ETF) if group == ETF else (group,)
            for category in categories:
                totals[category].add(*earnings)
                daily[start][category].add(*earnings)
            if index:
                indexes[index].add(*earnings)
            if include_rollover and group == ETF:
                etfs[code].add(*earnings)
            if rollover_columns:
                if contract_key is None:
                    rollover_identifiers_complete = False
                elif all(type(contract_values[field]) in (float, int) and contract_values[field] == 0
                         for field in SETTLED_FIELDS):
                    for category in categories:
                        settled[contract_key][category].add(*earnings)
                else:
                    open_keys.add(contract_key)
    finally:
        book.close()
    if sha256(path) != fingerprint:
        raise ReportError("统计期间日报已更新，请重新运行。")
    summary = {"schema_version": SNAPSHOT_VERSION, "report_date": day.isoformat(), "source_sha256": fingerprint,
               "currency": "CNY", "counterparty": DESK, "confirmation_prefix": CONFIRMATION_PREFIX,
               "desk_rows": sum(totals[group].rows for group in (FUTURES, ETF, STOCK)) + len(unclassified),
               "totals": {group: totals[group].as_dict() for group in GROUPS},
               "index_etfs": {index: totals.as_dict() for index, totals in indexes.items()},
               "by_start_date": {start.isoformat(): {group: sums.as_dict() for group, sums in groups.items()}
                                 for start, groups in sorted(daily.items())},
               "unclassified": unclassified}
    if include_positions:
        summary["otc_gross"] = (str(sum(map(abs, notionals.values()), ZERO))
                                if size_valid and not unclassified else None)
        summary["futures_positions"] = ({code: [str(value) if value is not None else None
                                               for value in map(total, zip(*rows))]
                                         for code, rows in positions.items()}
                                        if position_columns or not totals[FUTURES].rows else None)
    if include_rollover:
        summary["etf_by_instrument"] = {code: sums.as_dict() for code, sums in etfs.items()}
        summary["rollover"] = None
        if rollover_columns and rollover_identifiers_complete:
            summary["rollover"] = {
                "present": [list(key) for key in sorted(contracts)],
                "settled": [{"key": list(key), "groups": {group: sums.as_dict() for group, sums in groups.items()}}
                            for key, groups in sorted(settled.items()) if key not in open_keys],
            }
    return summary


def check_strategy_download(root, cutoff, days):
    command = [sys.executable, "-X", "utf8", "-m", "script_making.sync_worker", "--root", str(root),
               "--kind", "strategy", "--as-of", cutoff.isoformat(), "--report-dates"]
    try:
        result = subprocess.run(command, cwd=REPO, input=json.dumps(days), stdout=subprocess.PIPE, text=True,
                                encoding="utf-8", timeout=120,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise ReportError("策略台公盘检查超过 120 秒，本次复用已经归档的日报。") from exc
    response = json.loads(result.stdout)
    if result.returncode or not response.get("ok"):
        raise ReportError(response.get("error", "策略台同步子进程未完成。"))
    return response["result"]


def source_reports(repo, days, source_dir, local_only, *, backfill=True):
    target = days[-1]
    cutoff = date.fromisoformat(target) + timedelta(days=1)
    notes = []
    if source_dir is not None:
        found, errors = discover(source_dir, "strategy", date.fromisoformat(days[0]), cutoff)
        reports = {day.isoformat(): files[0] for day, files in found.items() if len(files) == 1}
        notes.extend((day.isoformat(), "日报来源有多份同日文件") for day, files in found.items() if len(files) > 1)
        notes.extend((target, error) for error in errors)
        return reports, notes

    settings = Settings(repo / "script_making")
    archive = archive_path(settings, "strategy")
    if not local_only:
        try:
            status = check_strategy_download(settings.root, cutoff, days if backfill else ())
            confirmed = status["saved"] + status["reused"] + status["updated"]
            notes.extend((target, error) for error in status["errors"])
            if target not in confirmed:
                observed = status["source_latest"] or "无"
                notes.append((target, f"公盘本次未确认 {target} 日报，来源最新日期为 {observed}。"))
        except (OSError, ValueError) as exc:
            notes.append((target, f"日报同步失败。{exc}"))
    reports = {record["date"]: archive / record["date"] / record["name"]
               for record in local_files(archive, "strategy") if record["date"] <= target}
    return reports, notes


def latest_report(paths, as_of, source_dir=None):
    first_day = date.fromisoformat(BASE_DAY) + timedelta(days=1)
    days, _ = trading_days(first_day, as_of, paths.root / "account_daily_pnl" / "calendar")
    if not days:
        raise ReportError("尚无可用于策略台统计的已完成交易日。")
    reports, notes = source_reports(paths.repo_root, days, source_dir, False, backfill=False)
    for day in reversed(days):
        if day in reports:
            try:
                result = summarize(reports[day])
            except WORKBOOK_ERRORS as exc:
                notes.append((day, f"日报读取失败。{exc}"))
                continue
            result["requested_date"] = days[-1]
            result["source_checks"] = notes
            return reports[day], "local_directory" if source_dir else "company_archive", result
    detail = "；".join(f"{day} {note}" for day, note in notes[-3:])
    raise ReportError(f"截至 {days[-1]} 未找到可读的策略台日报。{detail}")


def account_coverage(path, report_date):
    if not path.is_file():
        return None
    series = load_series(path)
    return {"through": series["through"],
            "has_report_date": any(row["trading_date"] == report_date for row in series["rows"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description="统计策略部交易台合约收益")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--source-dir", type=Path, help="检查手动下载目录是否有最新交易日的日报")
    source.add_argument("--workbook", type=Path, help="复查指定历史日报，仅核对文件名与表内日期")
    parser.add_argument("--output", type=Path, help="指定统计 JSON 路径")
    args = parser.parse_args(argv)
    try:
        paths = DataPaths.for_repo(REPO)
        if args.workbook:
            workbook, freshness = args.workbook, "historical_replay"
            result = summarize(workbook)
        else:
            workbook, freshness, result = latest_report(paths, today(), args.source_dir)
            if result["report_date"] != result["requested_date"]:
                print(f"目标日报 {result['requested_date']} 尚不可读，使用 {result['report_date']}。")
        result["source_file"] = workbook.name
        result["freshness"] = freshness
        output_root = paths.export("account_daily_pnl")
        result["account_series"] = account_coverage(output_root / SERIES_FILENAME, result["report_date"])
        output = args.output
        if output is None and not args.workbook:
            output = output_root / f"strategy_contract_pnl_{result['report_date']}.json"
        if output is not None:
            if output.suffix.lower() != ".json" or output.resolve() == (output_root / SERIES_FILENAME).resolve():
                raise ReportError("策略台统计需使用独立的 JSON 输出路径。")
            atomic_json(output, result)
            print(f"统计已保存：{output.resolve()}")
        print(f"日报日期 {result['report_date']}，{DESK} {CONFIRMATION_PREFIX} {result['desk_rows']} 行，"
              f"未分类 {len(result['unclassified'])} 行。")
        for group, metric in result["totals"].items():
            print(f"{group} {metric['rows']} 行，已实现 {Decimal(metric['realized']):,.2f} 元，"
                  f"待实现 {Decimal(metric['unrealized']):,.2f} 元")
        return 0
    except WORKBOOK_ERRORS as exc:
        print(f"统计失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
