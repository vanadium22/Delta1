"""Daily, catch-up and single-day company acceptance commands."""

import argparse
from contextlib import ExitStack
import shutil
from tempfile import TemporaryDirectory
from collections import defaultdict
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

from dashboard.marketdata.trading_calendar import trading_days
from shared_data.io import atomic_json, file_lock, sha256
from shared_data.paths import DataPaths

from .baseline import ACCOUNTS, BASE_DAY, import_baseline
from .daily_cache import digest, funding_inputs, price_inputs, resume, save, unpack_day
from .ledger import POSITIONS, SUMMARY, ZERO, money, report, snapshot_checks
from .performance import PERIOD_COLUMNS, Performance, period_summary, sheet_rows
from .prices import resolve
from .reporting import REPORTING_START, account_chart_rows, incomplete_reports, report_target
from .seed import ARCHIVE_NAME, install_seed, make_seed
from .series import EXPORT_REVISION, SERIES_FILENAME, write_series
from .sources import ArchiveUnavailable, archive_missing, bct_credential_path, read_source, write_book


REPO = Path(__file__).resolve().parents[1]
STATE_VERSION = 1
FLOW_REVIEW_DAYS = 10
DETAIL_STATUS = ("交易日", "账户", "检查说明")


def read_json(path, default=None):
    if default is not None and not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def date_text(value):
    day = date.fromisoformat(value).isoformat()
    if day != value:
        raise ValueError(f"日期必须使用 YYYY-MM-DD：{value}")
    return day


def flow_review_plan(args, config, days):
    dates = set(getattr(args, "refresh_flow_date", ()) or ())
    ranges = getattr(args, "refresh_flow_range", ()) or ()
    if (dates or ranges) and (args.no_download or args.only_day or args.prepare or args.make_seed):
        raise ValueError("指定回查历史流水需要联网运行完整收益任务。")
    invalid = dates - set(days)
    if invalid:
        raise ValueError(f"历史流水回查日必须是当前报告范围内的交易日：{'、'.join(sorted(invalid))}。")
    for start, end in ranges:
        selected = {day for day in days if start <= day <= end}
        if start <= BASE_DAY or end > days[-1] or not selected:
            raise ValueError(f"历史流水回查范围 {start} 至 {end} 无效或超出当前报告范围。")
        dates.update(selected)
    if args.no_download or args.only_day or args.prepare or args.make_seed:
        return dates, set()
    limit = getattr(args, "flow_review_days", None)
    if limit is None:
        limit = config.get("flow_review_days", FLOW_REVIEW_DAYS)
    if type(limit) is not int or limit < 0:
        raise ValueError("flow_review_days 必须是非负整数。")
    recent = set(days[-limit:]) if limit else set()
    return dates, dates | recent


def settlement_equities(path):
    if not path.is_file():
        return {}
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        sheet = workbook.active
        sheet.reset_dimensions()
        rows = sheet.values
        header = next(rows, ())
        try:
            columns = tuple(header.index(name) for name in ("交易日", "账户", "总权益"))
        except ValueError as exc:
            raise ValueError(f"{path} 需要交易日、账户、总权益三列。") from exc
        values = {}
        for number, row in enumerate(rows, 2):
            if not any(value is not None for value in row):
                continue
            stamp, account, amount = (row[index] if index < len(row) else None for index in columns)
            day = date_text(str(stamp)[:10] if isinstance(stamp, (date, datetime)) else str(stamp))
            account = str(account).strip()
            key = day, account
            if day < BASE_DAY or account not in ACCOUNTS or key in values:
                raise ValueError(f"{path} 第 {number} 行的账户、日期或重复键有误。")
            values[key] = money(amount)
        return values
    finally:
        workbook.close()


def funding_config(config, settlement_file):
    opening = {}
    complete = {}
    movements = defaultdict(lambda: ZERO)
    weighted = defaultdict(lambda: ZERO)
    for account, values in config.get("accounts", {}).items():
        if account not in ACCOUNTS:
            raise ValueError(f"未知资金账户 {account}。")
        if values.get("opening_equity") is not None:
            opening[account] = money(values["opening_equity"])
        if values.get("cash_flows_confirmed_through") is not None:
            complete[account] = date_text(values["cash_flows_confirmed_through"])
    for entry in config.get("cash_movements", []):
        account = entry["account"]
        if account not in ACCOUNTS:
            raise ValueError(f"未知资金账户 {account}。")
        stamp = date_text(entry["date"])
        if stamp <= BASE_DAY:
            raise ValueError("入出金业务日必须在基准日之后。")
        amount = money(entry["net_deposit"])
        key = stamp, account
        movements[key] += amount
        weight = entry.get("weight")
        if weight is not None:
            weight = money(weight)
            if not ZERO <= weight <= 1:
                raise ValueError("资金流权重必须在 0 至 1 之间。")
        if amount and (weight is None or weighted[key] is None):
            weighted[key] = None
        elif weighted[key] is not None:
            weighted[key] += (weight or ZERO) * amount
    equity = settlement_equities(settlement_file)
    if any((BASE_DAY, account) in equity and equity[BASE_DAY, account] != amount for account, amount in opening.items()):
        raise ValueError("基准日结算单总权益与本机 opening_equity 不一致，请核对。")
    return {"opening": opening, "confirmed_through": complete, "movements": movements,
            "equity": equity, "weighted": weighted}


def snapshot_plan(days, target, previous_download):
    month_ends = {}
    for day in days:
        if day[:7] < target[:7]:
            month_ends[day[:7]] = day
    keep = set(month_ends.values())
    keep.add(target)
    if previous_download:
        keep.update(day for day in days if previous_download < day <= target)
    return keep


def value_days(root, days, selected, targets, baseline, config, funding, no_wind, ledger, entries, log_detail):
    source_days = sorted({BASE_DAY, *days})
    market = price_inputs(root, source_days, config)
    funds = funding_inputs(days, funding)
    candidates = {}
    cached = {}
    exposure = set()

    def signature(day, previous):
        return digest((market[day], market[previous], funds[day]))

    for day in sorted(targets):
        entry = entries[day]
        current = entry.get("valuation")
        previous = entry["frame"]["previous_date"]
        changed = not current or current["inputs"] != signature(day, previous)
        retry_missing = not no_wind and current and current["pending"] and day in selected
        if not changed:
            cached[day] = current
        if changed or retry_missing:
            frame = unpack_day(entry["frame"])
            keys = (frame.valuation_keys() if day in selected else {(day, code) for _, code in frame.after})
            keys = {key for key in keys if key[0] != BASE_DAY}
            exposure.update(keys)
            candidates[day] = frame, keys, changed

    if not candidates:
        print(f"本次沿用 {len(cached)} 个交易日已有盈亏。", flush=True)
        print(f"Wind 缓存目录：{root / 'wind'}", flush=True)
        print("Wind 新下载并保存：0 项（直接沿用已有盈亏）。", flush=True)
        return cached
    prices, source_errors = resolve(exposure, root, config, no_wind=no_wind, session_days=days, log_detail=log_detail)
    for message in source_errors:
        print(message, flush=True)
    market.update(price_inputs(root, sorted({day for day, _ in exposure}), config))
    valued = 0
    for day, (frame, keys, changed) in candidates.items():
        old = cached.get(day)
        if not changed and not any(tuple(key) in prices for key in old["pending"]):
            continue
        overview, detail, checks = report(frame, ledger, baseline, prices, funding)
        if day in selected:
            snapshot = root / "snapshots" / f"{day}.xlsx"
            if snapshot.is_file():
                checks.extend(snapshot_checks(frame, read_source(snapshot, "snapshot", day)))
            if any(row["status"] for row in overview):
                checks.extend((day, "行情", error) for error in source_errors[:10])
        data = {"rows": overview, "detail": detail, "checks": checks, "pending": sorted(keys - prices.keys()),
                "inputs": signature(day, frame.previous_date)}
        cached[day] = data
        if day in selected:
            entries[day]["valuation"] = data
            valued += 1
    print(f"本次计算或更新 {valued} 个交易日的盈亏。", flush=True)
    return cached


def export_reports(root, outputs, days, selected, baseline, config, no_wind, *,
                   only_day=False, log_detail=False, allow_fallback=False, include_positions=True,
                   chart_start=REPORTING_START, daily_folder=None, actual_dates=None):
    funding = funding_config(config, root / "inputs" / "账户总权益.xlsx")
    trading_dates = set(days) | {BASE_DAY}
    dated_inputs = funding["movements"].keys() | funding["equity"].keys()
    if any(stamp <= days[-1] and stamp not in trading_dates for stamp, _ in dated_inputs):
        raise ValueError("入出金和结算权益请填写其实际归属的交易日。")
    full_history = not only_day
    targets = set(selected)
    if not full_history:
        anchor = next((day for day in reversed(days) if day[:4] < days[-1][:4]), None)
        if anchor:
            targets.add(anchor)
    ledger, cache = resume(root, days, baseline)
    facts = value_days(root, days, selected, targets, baseline, config, funding, no_wind, ledger, cache["days"], log_detail)
    if allow_fallback:
        for day in reversed(days):
            missing = [row["account"] for row in facts[day]["rows"] if row["pnl"] is None]
            if not missing:
                if day != days[-1]:
                    print(f"账户盈亏使用最近可算交易日 {day}。", flush=True)
                    days = [stamp for stamp in days if stamp <= day]
                    selected = selected.intersection(days)
                    targets.intersection_update(days)
                break
            print(f"账户数据待补：{day} 缺少 {', '.join(missing)} 的日净盈亏。", flush=True)
    report_state_path = (outputs if daily_folder else root) / "reports.json"
    report_state = read_json(report_state_path, {})
    all_summaries = []
    account_positions = {}
    business = {}
    if full_history and include_positions:
        from .position_reconciliation import account_close, exchange_trade_cash

    performance = Performance(funding, compound=full_history)
    for day in sorted(targets):
        data = facts[day]
        overview = performance.apply([row.copy() for row in data["rows"]])
        if day not in selected:
            continue
        if full_history and include_positions:
            entry = cache["days"][day]
            frame = entry["frame"]
            if "5524_trade_cash" not in entry:
                has_5524_trades = any(account == "5524" for account, _, _ in frame["movements"])
                entry["5524_trade_cash"] = (exchange_trade_cash(read_source(root / "flows" / f"{day}.xlsx", "flow", day))
                                           if has_5524_trades else {})
            previous_5524 = account_positions.get(frame["previous_date"], {}).get("5524")
            account_positions[day] = account_close(data["detail"], frame, entry["5524_trade_cash"], previous_5524)
        output_path = (daily_folder or outputs) / f"场内账户_{day}.xlsx"
        tables = [("账户统计", SUMMARY, list(sheet_rows(overview))),
                  ("持仓明细", POSITIONS, data["detail"]), ("数据检查", DETAIL_STATUS, data["checks"])]
        fingerprint = hashlib.sha256(json.dumps(tables, ensure_ascii=False, default=str).encode()).hexdigest()
        if report_state.get(day) != fingerprint or not output_path.is_file():
            write_book(output_path, tables)
            report_state[day] = fingerprint
        all_summaries.extend(overview)
    if full_history:
        from .charts import CHART_VERSION, write_charts

        history_path = outputs / "逐交易日统计.xlsx"
        series_path = outputs / SERIES_FILENAME
        periods, annual = period_summary(all_summaries)
        fingerprint = hashlib.sha256(json.dumps((CHART_VERSION, chart_start, all_summaries),
                                                ensure_ascii=False, default=str).encode()).hexdigest()
        chart_end = max(actual_dates) if actual_dates else days[-1]
        images = [outputs / "历史至今_账户收益.png", outputs / f"{chart_end[:4]}年_账户收益.png"]
        if actual_dates:
            from .reporting import aligned_accounts
            mapped = aligned_accounts(all_summaries, actual_dates)
        changed = report_state.get("_performance") != fingerprint
        if changed or not history_path.is_file() or not all(p.is_file() for p in images):
            write_book(history_path, [("收益概览", PERIOD_COLUMNS, periods),
                                      ("逐交易日统计", SUMMARY, sheet_rows(all_summaries)),
                                      ("今年逐日", SUMMARY, sheet_rows(annual))])
            start = min(chart_start, days[-1])
            if actual_dates:
                write_charts(images, account_chart_rows(mapped, min(actual_dates)),
                             account_chart_rows(mapped, chart_end[:4] + "-01-01"))
            else:
                write_charts(images, account_chart_rows(all_summaries, start), account_chart_rows(annual, start))
            report_state["_performance"] = fingerprint
        series_export = [str(series_path), EXPORT_REVISION]
        if changed or report_state.get("_series_export") != series_export or not series_path.is_file():
            write_series(series_path, all_summaries)
            report_state["_series_export"] = series_export
        print(f"历史统计：{history_path}", flush=True)
        print(f"账户收益数据：{series_path}", flush=True)
        for path in images:
            print(f"收益图：{path}", flush=True)
        if include_positions:
            from .hedge_attribution import cash_days

            business["account_charts"] = {p.name: sha256(p) for p in images}
            business["facts"] = {day: facts[day] for day in days if day >= chart_start}
            business["cash_days"] = cash_days(root, [day for day in days if day >= chart_start],
                                               facts, cache["days"], config, no_wind)
    save(root, cache)
    atomic_json(report_state_path, report_state)
    print(f"账户报表：{(daily_folder or outputs) / ('场内账户_' + days[-1] + '.xlsx')}", flush=True)
    if actual_dates:
        pnl_ready = sum(r["pnl"] is not None for r in mapped if r["day"] == chart_end and r["account"] != "合计")
    else:
        pnl_ready = sum(row["pnl"] is not None for row in overview[:-1])
    print(f"账户截止日 {days[-1]} 有盈亏数值的账户：{pnl_ready}/{len(ACCOUNTS)}；"
          f"有已核实输入的总权益：{sum(row['equity'] is not None for row in overview[:-1])}/{len(ACCOUNTS)}", flush=True)
    return (days[-1] if pnl_ready == len(ACCOUNTS) else None), account_positions, business


def run(args, root, outputs, now):
    with ExitStack() as stack:
        return _generate(args, root, outputs, now, stack)


def _record_failure(args, outputs, target):
    if getattr(args, "missing_reports", None):
        from .daily_mail import mark_pending
        mark_pending(outputs, target, args.missing_reports)


def _generate(args, root, outputs, now, stack):
    if getattr(args, "register_only", False):
        from .setup_daily import configure_daily

        configure_daily(REPO, root, outputs, args)
        return 0
    implicit_seed = Path(__file__).with_name(ARCHIVE_NAME)
    seed_path = args.seed
    company_run = getattr(args, "company_run", False)
    if seed_path is None and not (root / "download_state.json").is_file():
        if implicit_seed.is_file():
            seed_path = implicit_seed
        elif company_run and not (root / "inputs" / "baseline.json").is_file():
            from .setup_daily import input_directories

            seed_path = next((folder / ARCHIVE_NAME for folder in input_directories(root)
                              if (folder / ARCHIVE_NAME).is_file()), None)
    if seed_path:
        install_seed(root, seed_path)
    if args.import_archive:
        import_baseline(root, args.import_archive)
    baseline_path = root / "inputs" / "baseline.json"
    if not baseline_path.is_file():
        raise FileNotFoundError(f"缺少基准持仓。请把 {ARCHIVE_NAME} 放到启动文件旁，或用 --seed 指定历史包。")
    baseline = read_json(baseline_path)
    if baseline["day"] != BASE_DAY:
        raise ValueError("基准日与项目设置不一致。")
    calendar_root = root / "calendar"
    calendar_root.mkdir(parents=True, exist_ok=True)
    days, _ = trading_days("2025-12-30", now.date(), calendar_root)
    target = report_target(days, date_text(args.date) if args.date else getattr(args, "report_cutoff", None))
    unified = target >= REPORTING_START and not (args.only_day or args.prepare or args.skip_strategy)
    actual_dates = {}
    if unified:
        from .daily_mail import mark_pending
        mark_pending(outputs, target, ["本次报表尚未完整生成"])
        stack.callback(_record_failure, args, outputs, target)
    days = [day for day in days if day <= target]
    report_calendar = [BASE_DAY, *days]
    automatic = not (args.date or args.only_day or args.prepare or args.make_seed)
    print(f"本次检查截至 {target}，自基准日共 {len(days)} 个交易日。", flush=True)

    config_file = args.config or root / "inputs" / "config.local.json"
    config = read_json(config_file, {})
    review_pending = set()
    chart_start = getattr(args, "chart_start", None) or REPORTING_START
    if chart_start > target and getattr(args, "chart_start", None):
        raise ValueError("指定起算日不能晚于报表截止日。")
    if getattr(args, "setup_daily", False):
        from .setup_daily import configure_credentials, configure_daily

        configure_credentials(root, config, args.bct_script)
        configure_daily(REPO, root, outputs, args)
        print("开始试跑报表。试跑文件可在输出目录查看。", flush=True)
    if not (args.only_day or args.prepare):
        from .swap_report import check_swap

        try:
            swap = check_swap(REPO, target, local_only=args.no_download,
                              eligible_days=days[max(0, sum(d < chart_start for d in days) - 1):])
        except (OSError, ValueError) as exc:
            swap = {"requested_date": target, "date": None, "path": None, "notes": [str(exc)]}
        atomic_json(root / "swap_report_status.json", swap)
        if swap["date"]:
            print(f"收益互换日报：{swap['date']}，{swap['path']}", flush=True)
        else:
            print(f"收益互换日报：截至 {target} 暂无可读本地归档。", flush=True)
        for note in swap["notes"][-3:]:
            print(f"收益互换日报检查：{note}", flush=True)
        if not args.skip_strategy:
            from .strategy_reconciliation import check_strategy_sources

            print(f"策略台日报：检查更新至 {target}。", flush=True)
            strategy_source = check_strategy_sources(REPO, days, source_dir=args.strategy_source_dir,
                                                      local_only=args.no_download)
    if unified:
        from . import desk_pnl
        from .business_check import resolve_dates
        from .index_enhancement import check_swap_history
        from .swap_report import validate_swap

        base = desk_pnl.archive_path(desk_pnl.Settings(REPO / "script_making"), "pnl")
        linear = {item["date"]: item["path"] for item in desk_pnl.local_files(base, "pnl")}
        first = next(i for i, d in enumerate(report_calendar) if d >= chart_start)
        needed = report_calendar[max(0, first - 2):]
        sources, notes = check_swap_history(REPO, needed, local_only=args.no_download)
        sources = dict(sources)
        if swap["date"] and swap.get("path"):
            sources[swap["date"]] = Path(swap["path"])
        date_evidence = {}
        actual_dates, issues = resolve_dates(report_calendar, chart_start, linear, sources, strategy_source[0],
                                             evidence=date_evidence)
        if issues:
            args.missing_reports = issues
            print("盈亏统计归属待核，暂缓发布：" + "；".join(issues), flush=True)
            return 2
        swap_day = actual_dates[target]["swap"]
        strategy_day = actual_dates[target]["strategy"]
        path = sources[swap_day]
        validate_swap(path, swap_day)
        swap.update(date=swap_day, requested_date=target, path=str(path), sha256=sha256(path))
        swap["notes"].extend(notes)
        atomic_json(root / "swap_report_status.json", swap)
        print(f"盈亏统计报表日 {target}，互换、2602、5524 实际日 {swap_day}，策略、5526 实际日 {strategy_day}", flush=True)
        days = [day for day in days if day <= max(swap_day, strategy_day)]
    ledger_end = days[-1]
    swap_calendar = [d for d in report_calendar if d <= swap_day] if unified else report_calendar
    swap_start = next(iter(actual_dates.values()))["swap"] if actual_dates else chart_start
    manual_review, review_days = flow_review_plan(args, config, days)
    state_path = root / "download_state.json"
    state = read_json(state_path, {"version": STATE_VERSION})
    if state.get("version") != STATE_VERSION:
        raise ValueError("下载状态版本无法识别。")
    previous = state.get("latest_live_snapshot")
    snapshots = snapshot_plan(days, ledger_end, previous)
    if not args.no_download:
        credentials = bct_credential_path(root, config, args.bct_script)
        client = None
        if company_run or getattr(args, "scheduled", False):
            from functools import partial
            from .setup_daily import configure_credentials

            client = partial(configure_credentials, root, config, args.bct_script,
                             allow_picker=company_run)
        try:
            review_pending = archive_missing(root, days, snapshots, credentials, client_factory=client, review_days=review_days)
        except ArchiveUnavailable as exc:
            review_pending = exc.review_pending
            if not automatic and not manual_review:
                raise
            print(f"BCT 补数待完成，检查已有归档。{exc}", flush=True)
        else:
            if not previous or ledger_end > previous:
                atomic_json(state_path, {"version": STATE_VERSION, "latest_live_snapshot": ledger_end})
    if manual_review:
        review_pending.update(day for day in manual_review if not (root / "flows" / f"{day}.xlsx").is_file())
    if args.make_seed:
        make_seed(root, args.make_seed.resolve(), days, snapshots, target)
    if args.prepare:
        print(f"历史 Excel 和基准输入目录：{root}", flush=True)
        return
    if automatic:
        first_missing = next((index for index, day in enumerate(days)
                              if not (root / "flows" / f"{day}.xlsx").is_file()), len(days))
        if first_missing < len(days):
            print(f"账户数据待补：自 {days[first_missing]} 起流水归档不连续。", flush=True)
            if target >= REPORTING_START:
                args.missing_reports = [f"flows/{days[first_missing]}.xlsx"]
                return 2
            days = days[:first_missing]
        if not days:
            print(f"截至 {target} 暂无可用于账户收益的连续流水。", flush=True)
            return 2
    destination = outputs
    if unified:
        from .supplemental import BOOK_NAME as supplement
        from .index_enhancement import REPORT_NAME as index_name
        outputs = Path(stack.enter_context(TemporaryDirectory(dir=destination, prefix=".building-")))
        for source in (root / "reports.json", destination / supplement, destination / index_name):
            if source.is_file():
                shutil.copy2(source, outputs / source.name)
    account_day, positions, business = export_reports(
        root, outputs, days, {target} if args.only_day else set(days), baseline, config, args.no_wind,
        only_day=args.only_day, allow_fallback=automatic and target < REPORTING_START, log_detail=getattr(args, "wind_log_detail", False),
        include_positions=not args.skip_strategy, daily_folder=destination if unified else None,
        chart_start=swap_start, actual_dates=actual_dates,
    )
    if not (args.only_day or args.skip_strategy):
        from .contract_audit import ContractAudit
        from .index_enhancement import REPORT_NAME, publish_index_enhancement

        contract_audit = ContractAudit(swap_calendar, swap_start)
        exposure_tables = []
        index_report = publish_index_enhancement(REPO, outputs, swap, calendar_days=swap_calendar,
                                                 actual_dates=actual_dates,
                                                 cache_root=root / "index_enhancement_cache",
                                                 local_only=args.no_download or not swap.get("source_date"),
                                                 chart_start=swap_start, account_positions=positions,
                                                 contract_audit=contract_audit, exposure_tables=exposure_tables,
                                                 data_root=root, config=config, no_wind=args.no_wind)
        tables = []
        charts = {}
        publish_swap_tables = contract_audit.days and (contract_audit.day is not None or target >= REPORTING_START)
        if publish_swap_tables:
            from .swap_business import publish_swap_business

            other = publish_swap_business(outputs, swap_calendar, swap_start, index_report["history_sources"],
                                          root / "swap_business_cache", accounts=business["cash_days"], tables=tables, facts=business["facts"],
                                          contract_audit=contract_audit, data_root=root, config=config, actual_dates=actual_dates,
                                          no_wind=args.no_wind)
            index_report["swap_business"] = other
            charts.update(other["charts"])
        if tables or any(day >= REPORTING_START for day in report_calendar):
            from .index_exposure import index_profit_table
            from .supplemental import BOOK_NAME as SUPPLEMENTAL_BOOK, publish_supplemental

            state_path = (outputs if unified else root) / "reports.json"
            report_state = read_json(state_path, {})
            contract_tables = (contract_audit.tables(index_report["history_sources"], root / "swap_contract_audit_cache")
                               if publish_swap_tables else [])
            if publish_swap_tables:
                tables.extend([
                    index_profit_table(swap_calendar, swap_start, index_report["business_daily"]),
                    *exposure_tables,
                ])
            index_report["desk_days"] = {}
            index_report["date_issues"] = []
            index_report["actual_dates"] = actual_dates
            index_report["date_evidence"] = date_evidence if unified else {}
            charts.update(publish_supplemental(REPO, root, outputs, report_calendar, business["facts"], config,
                                              args.no_wind, report_state, allocation_tables=tables,
                                              contract_tables=contract_tables, start=chart_start,
                                              latest_days=index_report["desk_days"], actual_dates=actual_dates,
                                              date_issues=index_report["date_issues"], local_only=args.no_download))
            atomic_json(state_path, report_state)
            index_report["supplemental_content"] = report_state["_supplemental"]
            index_report["supplemental_sha256"] = sha256(outputs / SUPPLEMENTAL_BOOK)
        if unified:
            index_report["account"]["file"] = str(destination / SERIES_FILENAME)
        index_report["account_charts"] = business["account_charts"]
        index_report["additional_charts"] = charts
        atomic_json(outputs / REPORT_NAME, index_report)
    if not account_day and (automatic or company_run or getattr(args, "scheduled", False)
                            or getattr(args, "setup_daily", False)):
        args.missing_reports = ["场内账户"]
        print("账户日报已保存，所需交易日的盈亏仍有缺项。", flush=True)
        return 2
    strategy_day = None
    if not args.only_day and not args.skip_strategy:
        from .strategy_reconciliation import publish_strategy

        account_days = [day for day in days if account_day is None or day <= account_day]
        if unified:
            account_days = [d for d in account_days if d <= actual_dates[target]["strategy"]]
        strategy_day = publish_strategy(REPO, root, outputs, account_days, source=strategy_source,
                                       account_positions=positions, swap_exposure=index_report["exposure_by_day"],
                                       business_report=index_report,
                                       chart_start=chart_start, chart_calendar=report_calendar)
        if not strategy_day:
            args.missing_reports = ["策略台"]
            print("账户收益已生成，策略台对账数据待补。", flush=True)
            return 2
        if unified:
            atomic_json(outputs / REPORT_NAME, index_report)
            pending = incomplete_reports(target, strategy_day, index_report)
            if pending or account_day != ledger_end:
                args.missing_reports = pending or ["场内账户"]
                print(f"统一截止日 {target} 待补：{'、'.join(args.missing_reports)}。暂缓正式汇总。", flush=True)
                return 2
    manual_pending = manual_review & review_pending
    if manual_pending:
        print(f"已按现有归档刷新可用报表，指定回查仍待核：{'、'.join(sorted(manual_pending))}。", flush=True)
        return 2
    if unified:
        from .daily_mail import publish_report
        from .reporting import review_items
        for item in review_items(index_report).values():
            print(f"部分数据待核 {item}", flush=True)
        publish_report(outputs, destination, root, target)
        print(f"已生成 {target} 汇总，输出目录 {destination}", flush=True)
    if account_day:
        status = f"更新完成：计划检查至 {target}，账户收益截至 {account_day}"
        if strategy_day:
            status += (f"，策略台实际日 {actual_dates[target]['strategy']}" if unified
                       else f"，策略台对账截至 {strategy_day}")
        print(status + "。", flush=True)
    return 0


def manual_rerun(args):
    from .resend import latest_report, show_resend

    root, outputs = args.data.resolve(), args.output.resolve()
    calendar_root = root / "calendar"
    calendar_root.mkdir(parents=True, exist_ok=True)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    calendar, _ = trading_days("2025-12-30", now.date(), calendar_root)
    cutoff = report_target(calendar)
    if cutoff < REPORTING_START:
        raise ValueError("尚无可补跑的完整报表日。")
    print(f"可补跑 {REPORTING_START} 至 {cutoff} 之间的交易日，完成后可选择发送邮件。")
    while True:
        raw = input("请输入盈亏统计报表日（例如 2026-12-15 或 20261215，直接回车取消）：").strip()
        if not raw:
            print("已取消补跑。")
            return 0
        if len(raw) == 8 and raw.isdigit():
            raw = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        try:
            day = date_text(raw)
        except ValueError:
            print("日期格式或日期无效，请重新输入。")
            continue
        if day < REPORTING_START or day > cutoff or day not in calendar:
            print(f"请选择 {REPORTING_START} 至 {cutoff} 之间的交易日。")
            continue
        break

    args.date, args.company_run = day, True
    with file_lock(root / ".writer.lock", timeout=3):
        result = run(args, root, outputs, now)
        if result:
            print(f"{day} 补跑未完成，未发送邮件。")
            return result
        report = latest_report(outputs, current=True)
        if report[0]["day"] != day:
            raise ValueError("归档日期与指定报表日不一致，已停止发送。")
    print(f"{day} 补跑成功，报表保存在 {outputs}。")
    return show_resend(REPO, outputs, args.work_root, root, rerun=report)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "--trade-summary":
        from .trade_summary import main as trade_main

        return trade_main(argv[1:])
    paths = DataPaths.for_repo(REPO)
    parser = argparse.ArgumentParser(description="三账户场内持仓与收益日更")
    parser.add_argument("--date", help="历史复核日，默认上海运行日前第二个交易日（T-2）")
    parser.add_argument("--chart-start", type=date_text, help=f"手工复核起算日，默认 {REPORTING_START}")
    parser.add_argument("--flow-review-days", type=int, help=f"回查最近 N 个交易日的 BCT 流水，默认 {FLOW_REVIEW_DAYS}，0 关闭滚动回查")
    parser.add_argument("--refresh-flow-date", action="append", type=date_text, metavar="YYYY-MM-DD",
                        help="指定历史 BCT 流水交易日，可重复，报表仍更新到计划交易日")
    parser.add_argument("--refresh-flow-range", action="append", type=date_text, nargs=2, metavar=("FROM", "THROUGH"),
                        help="指定历史 BCT 流水日期范围，含起止日之间的交易日，可重复")
    parser.add_argument("--only-day", action="store_true", help="仅导出目标日，优先续用已有日终持仓")
    parser.add_argument("--prepare", action="store_true", help="仅准备输入 Excel")
    parser.add_argument("--no-download", action="store_true", help="仅使用现有 BCT、收益互换和策略台日报文件")
    parser.add_argument("--no-wind", action="store_true", help="仅使用已有行情，不调用 Wind")
    parser.add_argument("--wind-log-detail", action="store_true", help="列出 Wind 行情复用、新下载和仍待补的标的日")
    parser.add_argument("--strategy-source-dir", type=Path, help="读取手动保存的策略台日报目录")
    parser.add_argument("--skip-strategy", action="store_true", help="本次仅生成账户收益")
    parser.add_argument("--data", type=Path, default=paths.root / "account_daily_pnl")
    parser.add_argument("--output", type=Path, default=paths.export("account_daily_pnl"))
    parser.add_argument("--config", type=Path, help="本机行情或资金设置")
    parser.add_argument("--import-archive", type=Path, help="从用户指定 ZIP 读取基准持仓")
    parser.add_argument("--bct-script", type=Path, help="读取本机可信 BCT 脚本或 ZIP 的登录设置")
    parser.add_argument("--seed", type=Path, help="核验并导入本地历史数据包")
    parser.add_argument("--make-seed", type=Path, help="打包基准和目标日以前的历史 Excel")
    parser.add_argument("--setup-daily", action="store_true", help="首次配置 BCT 并登记工作台日更任务")
    parser.add_argument("--register-only", action="store_true", help="配合 --setup-daily，只更新本机工作台任务登记")
    parser.add_argument("--work-root", type=Path, help="显式指定工作自动化工作台目录")
    parser.add_argument("--task-time", default="09:25", help="登记时间，北京时间，默认 09:25")
    parser.add_argument("--wa-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--rerun-ui", action="store_true", help="输入盈亏统计报表日完整补跑，成功后确认发送")
    parser.add_argument("--resend-ui", action="store_true", help="显示最近完整汇总及强制发送按钮")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--company-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-pause", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.register_only and (not args.setup_daily or args.scheduled or args.wa_output):
        parser.error("请用 setup-daily.cmd --register-only 在任务运行之外更新工作台登记。")
    if args.wa_output and (args.only_day or args.prepare or args.skip_strategy or args.make_seed):
        parser.error("邮件任务需要账户、策略台和指数增强收益报表。")
    print(f"Python：{sys.executable}", flush=True)
    try:
        if args.rerun_ui:
            if any((args.date, args.resend_ui, args.scheduled, args.wa_output, args.setup_daily,
                    args.only_day, args.skip_strategy, args.prepare, args.make_seed, args.chart_start)):
                raise ValueError("指定日期补跑请单独运行。")
            return manual_rerun(args)
        if args.resend_ui:
            if args.scheduled or args.wa_output:
                raise ValueError("强制发送仅供人工操作。")
            from .resend import show_resend
            return show_resend(REPO, args.output.resolve(), args.work_root, args.data.resolve())
        with file_lock(args.data / ".writer.lock", timeout=3):
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if args.wa_output and not (args.date or args.setup_daily or args.refresh_flow_date or args.refresh_flow_range):
                from .delivery import WorkQueue, prepare_delivery

                calendar_root = args.data / "calendar"
                calendar_root.mkdir(parents=True, exist_ok=True)
                calendar, _ = trading_days("2025-12-30", now.date(), calendar_root)
                if report_target(calendar) >= REPORTING_START:
                    from_workbench = (args.wa_output.name == "result.json"
                                      and args.wa_output.parent.parent.name == "work_runs")
                    queue = WorkQueue(args.wa_output) if from_workbench else None
                    return prepare_delivery(args, args.data.resolve(), args.output.resolve(), now, calendar, run, queue)
            result = run(args, args.data.resolve(), args.output.resolve(), now) or 0
            manual_report = (args.company_run and not any((args.only_day, args.prepare, args.skip_strategy, args.make_seed,
                             args.register_only, args.date, args.setup_daily, args.chart_start)))
            if result == 0 and (args.wa_output or manual_report):
                from .daily_mail import create_manifest

                manifest = create_manifest(args.output)
                if args.wa_output:
                    atomic_json(args.wa_output, manifest)
                    print("邮件结果已交给工作台，相同内容复用发送记录，不重复入队。", flush=True)
                else:
                    print("已生成汇总，未自动发送。需要重发可打开「收益统计_强制发送.cmd」。", flush=True)
            elif result == 0 and args.scheduled:
                print("工作台未请求邮件结果，本次只更新报表。请在公司电脑运行 "
                      "account_daily_pnl\\setup-daily.cmd --register-only 更新任务登记。", flush=True)
            return result
    except Exception as exc:
        print(f"运行失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
