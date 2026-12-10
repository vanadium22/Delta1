"""Check and locate the latest usable revenue swap daily report."""

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from dashboard.marketdata.trading_calendar import trading_days
from script_making.downloads import discover_dated, report_day
from script_making.storage import ReportError, Settings, filename, save_files, sha256, today, validate_workbook
from shared_data.io import atomic_json


REPO = Path(__file__).resolve().parents[1]
VALUATION_SHEET = "存续合约估值"
EARNINGS_COLUMNS = ("已实现资产收益_结算货币", "已实现利率收益_结算货币",
                    "待实现资产收益_结算货币", "待实现利率收益_结算货币")
SETTLEMENT_CURRENCY = "结算货币"
POSITION_COLUMNS = ("标的名义数量", "标的名义本金额")
VALUATION_COLUMNS = ("合约编号", "标的物代码", "标的物名称", "交易对手名称", "我方资产方向",
                     "我方利率方向", "交易货币", *EARNINGS_COLUMNS, *POSITION_COLUMNS)
SWAP_NAME = re.compile(r"收益互换日报[（(](\d{4}-\d{2}-\d{2})[）)]-D1\.xlsx", re.IGNORECASE)
HISTORY_SCAN_TIMEOUT = 30
HISTORY_FILE_TIMEOUT = 40
HISTORY_RUN_BUDGET = 180
HISTORY_STATUS = "_index_enhancement_sync.json"
WORKBOOK_ERRORS = (OSError, ValueError, BadZipFile, InvalidFileException, KeyError, ParseError)


def valuation_columns(rows):
    header = tuple(cell.strip() if isinstance(cell, str) else cell for cell in next(rows, ()))
    invalid = [name for name in VALUATION_COLUMNS if header.count(name) != 1]
    if header.count(SETTLEMENT_CURRENCY) > 1:
        invalid.append(SETTLEMENT_CURRENCY)
    if invalid:
        raise ReportError(f"「{VALUATION_SHEET}」第 2 行缺少或重复字段：{'、'.join(invalid)}。")
    return {name: header.index(name) for name in (*VALUATION_COLUMNS, SETTLEMENT_CURRENCY)
            if header.count(name) == 1}


def settlement_currency(row):
    value = str(row.get(SETTLEMENT_CURRENCY, row.get("交易货币")) or "").strip().upper()
    return "CNY" if value in {"CNY", "RMB", "人民币"} else value


def validate_swap(path, day):
    validate_workbook(path, "swap")
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        if "收益总览" in book.sheetnames:
            overview, cell = "收益总览", "K5"
        elif "总表" in book.sheetnames:
            overview, cell = "总表", "J5"
        else:
            raise ReportError("收益互换日报缺少可核验业务日期的总览工作表。")
        if report_day(book[overview][cell].value) != date.fromisoformat(day):
            raise ReportError(f"{overview} {cell} 与文件名日期 {day} 不一致。")
        sheet = book[VALUATION_SHEET]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(min_row=2, values_only=True)
        try:
            valuation_columns(rows)
            if not any(any(cell is not None for cell in row) for row in rows):
                raise ReportError(f"「{VALUATION_SHEET}」尚无估值数据行。")
        finally:
            rows.close()
    finally:
        book.close()


def report_files(base, target, eligible_days=None):
    for folder in sorted(base.iterdir(), reverse=True):
        day = folder.name
        if day > target or (eligible_days is not None and day not in eligible_days):
            continue
        try:
            if date.fromisoformat(day).isoformat() != day:
                continue
        except ValueError:
            continue
        path = folder / filename("swap", day)
        if path.is_file():
            yield day, path


def save_swap(archive, day, path):
    def check_staged(staged, _kind):
        validate_swap(staged, day)

    return save_files(archive, {"swap": path}, day, "共享目录下载", replace_existing=True, validator=check_staged)


def swap_file_day(name):
    match = SWAP_NAME.fullmatch(name)
    if match:
        try:
            return date.fromisoformat(match[1])
        except ValueError:
            pass
    return None


def discover_swap_sources(settings, target, eligible_days):
    source = settings.get().get("source_root")
    if not source:
        raise ReportError("日报共享来源尚未配置。")
    root = Path(source)
    if re.fullmatch(r"20\d{2}", root.name):
        root = root.parent
    days = None if eligible_days is None else {date.fromisoformat(day) for day in eligible_days}
    if days is not None and not days:
        return {}, []
    start = min(days) if days else date.min
    found, notes = discover_dated(root, start, date.fromisoformat(target) + timedelta(days=1),
                                  swap_file_day, required_dates=days)
    return {day.isoformat(): [str(path) for path in paths] for day, paths in found.items()}, notes


def save_swap_candidates(archive, day, paths):
    versions = [(path.stat().st_mtime_ns, path) for path in map(Path, paths)]
    newest = max(stamp for stamp, _ in versions)
    latest = [path for stamp, path in versions if stamp == newest]
    if len(latest) > 1 and len({sha256(path) for path in latest}) != 1:
        raise ReportError("公盘同日最新版本并列且内容不同，待确认。")
    return save_swap(archive, day, latest[0])


def sync_swap(settings, target, *, eligible_days=None):
    archive = settings.data_path()
    cutoff = date.fromisoformat(target)
    if eligible_days is None:
        recent = {(cutoff - timedelta(days=offset)).isoformat() for offset in range(7)}
        windows = ((target, recent), ((cutoff - timedelta(days=7)).isoformat(), None))
    else:
        eligible_days = {day for day in eligible_days if day <= target}
        recent = set(sorted(eligible_days, reverse=True)[:5])
        windows = ((target, recent), (target, eligible_days - recent))
    notes = []
    for until, days in windows:
        candidates, scanned_notes = discover_swap_sources(settings, until, days)
        notes.extend(scanned_notes)
        for day in sorted(candidates, reverse=True):
            try:
                result = save_swap_candidates(archive, day, candidates[day])
            except WORKBOOK_ERRORS as exc:
                notes.append(f"{day} 来源日报不可读：{exc}")
                continue
            result["warnings"] = notes
            return result
    raise ReportError(f"共享目录截至 {target} 尚无可读收益互换日报。{'；'.join(notes[:3])}")


def history_worker(repo, args, payload, timeout):
    command = [sys.executable, "-X", "utf8", "-m", "account_daily_pnl.swap_report", *args]
    result = subprocess.run(command, cwd=repo, input=json.dumps(payload), capture_output=True, text=True,
                            encoding="utf-8", timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not result.stdout.strip():
        raise ReportError(f"同步子进程退出码 {result.returncode}，未返回校验结果。")
    reply = json.loads(result.stdout)
    if result.returncode or not reply.get("ok"):
        raise ReportError(reply.get("error", "同步失败"))
    return reply


def fetch_swap_history(repo, base, pending):
    deadline = monotonic() + HISTORY_RUN_BUDGET
    print(f"指数增强历史：检查 {len(pending)} 个待补或待复核的交易日，正在列出共享目录。", flush=True)
    try:
        scanned = history_worker(repo, ["--history-scan"], pending, HISTORY_SCAN_TIMEOUT)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        reason = "列目录超时" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        return [f"指数增强历史无法列出共享来源（{reason}），使用本地归档。"]

    candidates = scanned["candidates"]
    not_found = [day for day in pending if day not in candidates]
    earliest = min(candidates, default=None)
    print(f"指数增强历史：待补范围内来源最早 {earliest or '无'}，找到 {len(candidates)} 日，"
          f"未发现 {len(not_found)} 日。", flush=True)
    status_path = base / HISTORY_STATUS
    try:
        deferred = set(json.loads(status_path.read_text(encoding="utf-8")).get("timed_out", []))
    except (OSError, ValueError, AttributeError, TypeError):
        deferred = set()
    queue = sorted((day for day in pending if day in candidates), key=lambda day: day in deferred)
    notes = list(scanned["warnings"])
    saved, failed = [], []
    for index, day in enumerate(queue, 1):
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        print(f"指数增强历史 [{index}/{len(queue)}] {day} 复制并核验。", flush=True)
        payload = {"archive": str(base), "paths": candidates[day]}
        try:
            history_worker(repo, ["--history-copy", "--date", day], payload, min(HISTORY_FILE_TIMEOUT, remaining))
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            reason = "单日文件读取超时" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
            if isinstance(exc, subprocess.TimeoutExpired):
                deferred.add(day)
            failed.append(day)
            notes.append(f"{day} 历史日报待复核：{reason.rstrip('。')}。")
            print(f"指数增强历史：{notes[-1]}", flush=True)
        else:
            deferred.discard(day)
            saved.append(day)

    remaining_days = [day for day in queue if day not in saved and day not in failed]
    print(f"指数增强历史：本次归档 {len(saved)} 日，待复核 {len(failed)} 日，"
          f"留待续跑 {len(remaining_days)} 日。", flush=True)
    try:
        atomic_json(status_path, {"earliest_source_date": earliest, "source_unlisted": not_found,
                                 "saved": saved, "failed": failed, "remaining": remaining_days,
                                 "timed_out": sorted(deferred.intersection(pending)), "warnings": notes})
    except OSError as exc:
        notes.append(f"历史同步进度文件尚未保存：{exc}")
    if not_found:
        notes.append(f"待补范围内共享源未发现 {len(not_found)} 个交易日的合规文件。"
                     f"共享源最早 {earliest or '无'}。")
    if remaining_days:
        notes.append(f"本轮历史抓取时间到达上限，仍有 {len(remaining_days)} 个来源日期留待续跑。")
    return notes


def check_swap_history(repo, days, *, local_only=False, retry_days=()):
    if not days:
        return {}, []
    repo = Path(repo)
    notes = []
    base = Settings(repo / "script_making").data_path()
    paths = dict(report_files(base, max(days), set(days))) if base.is_dir() else {}
    pending = [day for day in days if day not in paths or day in retry_days]
    if pending and not local_only:
        notes.extend(fetch_swap_history(repo, base, pending))
        if base.is_dir():
            paths.update(report_files(base, max(pending), set(pending)))
    return paths, notes


def check_swap(repo, target, *, local_only=False, eligible_days=None):
    repo = Path(repo)
    settings = Settings(repo / "script_making")
    base = settings.data_path()
    notes = []
    source_date = None
    eligible_days = None if eligible_days is None else frozenset(eligible_days)
    if not local_only:
        command = [sys.executable, "-X", "utf8", "-m", "account_daily_pnl.swap_report",
                   "--sync-only", "--date", target]
        options = {}
        if eligible_days is not None:
            command.append("--eligible-days")
            options["input"] = json.dumps(sorted(eligible_days))
        try:
            result = subprocess.run(command, cwd=repo, capture_output=True, text=True, encoding="utf-8",
                                    timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options)
            response = json.loads(result.stdout)
            if result.returncode or not response.get("ok"):
                notes.append("共享目录同步未完成：" + str(response.get("error", "同步失败")))
            else:
                source_date = response.get("date")
                notes.extend(response.get("warnings", []))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            notes.append("共享目录同步失败或超时，检查本地归档。")

    if base.is_dir():
        for day, path in report_files(base, target, eligible_days):
            try:
                fingerprint = sha256(path)
                validate_swap(path, day)
                if sha256(path) != fingerprint:
                    raise ReportError("读取期间文件发生变化。")
                if day < target:
                    notes.append(f"目标 {target} 的日报未就绪，使用 {day}。")
                return {"requested_date": target, "date": day, "path": str(path.resolve()),
                        "sha256": fingerprint, "size": path.stat().st_size, "source_date": source_date,
                        "notes": notes}
            except WORKBOOK_ERRORS as exc:
                notes.append(f"{day} 日报不可读：{exc}")
    return {"requested_date": target, "date": None, "path": None, "source_date": source_date, "notes": notes}


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查收益互换日报更新")
    parser.add_argument("--date", help="截止交易日，默认前一交易日")
    parser.add_argument("--local-only", action="store_true", help="仅检查已有归档")
    parser.add_argument("--sync-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--history-scan", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--history-copy", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--eligible-days", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.history_scan:
            days = {date.fromisoformat(day).isoformat() for day in json.load(sys.stdin)}
            candidates, notes = discover_swap_sources(Settings(REPO / "script_making"), max(days), days)
            print(json.dumps({"ok": True, "candidates": candidates, "warnings": notes}, ensure_ascii=False))
            return 0
        if args.history_copy:
            day = date.fromisoformat(args.date).isoformat()
            request = json.load(sys.stdin)
            save_swap_candidates(Path(request["archive"]), day, request["paths"])
            print(json.dumps({"ok": True}, ensure_ascii=False))
            return 0
        if args.date:
            target = date.fromisoformat(args.date).isoformat()
        else:
            _, target = trading_days("2025-12-30", today(), REPO / "data" / "account_daily_pnl" / "calendar")
        if args.sync_only:
            eligible_days = frozenset(json.load(sys.stdin)) if args.eligible_days else None
            result = sync_swap(Settings(REPO / "script_making"), target, eligible_days=eligible_days)
            print(json.dumps({"ok": True, "date": result["date"], "warnings": result["warnings"]},
                             ensure_ascii=False))
            return 0
        result = check_swap(REPO, target, local_only=args.local_only)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["date"] else 2
    except WORKBOOK_ERRORS as exc:
        if args.sync_only or args.history_scan or args.history_copy:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(f"收益互换日报检查失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
