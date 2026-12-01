"""Check and locate the latest usable revenue swap daily report."""

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import subprocess
import sys

from openpyxl import load_workbook

from dashboard.marketdata.trading_calendar import trading_days
from script_making.storage import ReportError, Settings, filename, save_files, sha256, today, validate_workbook


REPO = Path(__file__).resolve().parents[1]
VALUATION_SHEET = "存续合约估值"
EARNINGS_COLUMNS = ("已实现资产收益_结算货币", "已实现利率收益_结算货币",
                    "待实现资产收益_结算货币", "待实现利率收益_结算货币")
POSITION_COLUMNS = ("标的名义数量", "标的名义本金额")
VALUATION_COLUMNS = ("合约编号", "标的物代码", "标的物名称", "交易对手名称", "我方资产方向",
                     "我方利率方向", "交易货币", *EARNINGS_COLUMNS, *POSITION_COLUMNS)


def valuation_columns(rows):
    header = tuple(cell.strip() if isinstance(cell, str) else cell for cell in next(rows, ()))
    invalid = [name for name in VALUATION_COLUMNS if header.count(name) != 1]
    if invalid:
        raise ReportError(f"「{VALUATION_SHEET}」第 2 行缺少或重复字段：{'、'.join(invalid)}。")
    return {name: header.index(name) for name in VALUATION_COLUMNS}


def validate_swap(path, day):
    validate_workbook(path, "swap")
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        if "收益总览" not in book.sheetnames:
            raise ReportError("收益互换日报缺少「收益总览」。")
        stamp = book["收益总览"]["K5"].value
        if isinstance(stamp, datetime):
            stamp = stamp.date()
        if isinstance(stamp, str):
            try:
                stamp = date.fromisoformat(stamp.strip())
            except ValueError:
                stamp = None
        if stamp != date.fromisoformat(day):
            raise ReportError(f"收益总览 K5 与文件名日期 {day} 不一致。")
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


def sync_swap(settings, target, *, eligible_days=None):
    source = settings.get().get("source_root")
    if not source:
        raise ReportError("日报共享来源尚未配置。")
    archive = settings.data_path()
    notes = []
    for day, path in report_files(Path(source), target, eligible_days):
        try:
            result = save_swap(archive, day, path)
        except (OSError, ValueError) as exc:
            notes.append(f"{day} 来源日报不可读：{exc}")
            continue
        result["warnings"] = notes
        return result
    raise ReportError(f"共享目录截至 {target} 尚无可读收益互换日报。{'；'.join(notes[:3])}")


def sync_swap_history(settings, days):
    source = settings.get().get("source_root")
    if not source:
        raise ReportError("日报共享来源尚未配置。")
    archive = settings.data_path()
    candidates = dict(report_files(Path(source), max(days), set(days)))
    notes = []
    for day in days:
        path = candidates.get(day)
        if path is None:
            continue
        try:
            save_swap(archive, day, path)
        except (OSError, ValueError) as exc:
            notes.append(f"{day} 历史日报同步待补：{exc}")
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
        print(f"指数增强历史：检查 {len(pending)} 个待补或待复核的交易日。", flush=True)
        command = [sys.executable, "-X", "utf8", "-m", "account_daily_pnl.swap_report", "--sync-history"]
        try:
            result = subprocess.run(command, cwd=repo, input=json.dumps(pending), capture_output=True, text=True,
                                    encoding="utf-8", timeout=1200,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            response = json.loads(result.stdout)
            if result.returncode or not response.get("ok"):
                notes.append("历史日报共享检查未完成：" + str(response.get("error", "同步失败")))
            else:
                notes.extend(response["warnings"])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            notes.append("历史日报共享同步失败或超时，本次使用已完成的本地归档。")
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
            except (OSError, ValueError) as exc:
                notes.append(f"{day} 日报不可读：{exc}")
    return {"requested_date": target, "date": None, "path": None, "source_date": source_date, "notes": notes}


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查收益互换日报更新")
    parser.add_argument("--date", help="截止交易日，默认前一交易日")
    parser.add_argument("--local-only", action="store_true", help="仅检查已有归档")
    parser.add_argument("--sync-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--sync-history", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--eligible-days", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.sync_history:
            days = list(dict.fromkeys(date.fromisoformat(day).isoformat() for day in json.load(sys.stdin)))
            notes = sync_swap_history(Settings(REPO / "script_making"), days) if days else []
            print(json.dumps({"ok": True, "warnings": notes}, ensure_ascii=False))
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
    except (OSError, ValueError) as exc:
        if args.sync_only or args.sync_history:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(f"收益互换日报检查失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
