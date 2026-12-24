"""Compare same-day strategy report PnL with account 5526 after account publication."""

from datetime import date
from decimal import Decimal
import json

from script_making.storage import ReportError
from shared_data.io import atomic_json, sha256

from .baseline import BASE_DAY
from .ledger import rounded, total
from .business_size import futures_gross, scale
from .index_positions import decimal_value
from .reporting import REPORTING_START, profit_views
from .series import SERIES_FILENAME, load_series
from .sources import write_book
from .strategy_pnl import (
    CONFIRMATION_FIELD, CONFIRMATION_PREFIX, DESK, ETF, FUTURES, INDEX_ETF, OTHER_ETF, POSITION_VERSION, SNAPSHOT_VERSION, STOCK,
    WORKBOOK_ERRORS, source_reports, summarize,
)


BOOK_NAME = "策略台PnL对账.xlsx"
CHART_NAME = "策略台PnL对账.png"
HISTORY_CHART_NAME = "策略台历史收益.png"
METRICS = (
    ("stocks", "个股"),
    ("etf", "全部ETF"),
    ("index_etf", "　指数ETF（50/300/500/1000）"),
    ("other_etf", "　其他ETF"),
    ("excel_futures", "Excel股指期货"),
    ("actual_futures", "5526实盘净盈亏"),
    ("difference", "股指差额（5526 − Excel）"),
    ("excel_total", "Excel原口径合计"),
    ("replacement", "替换后合计"),
)
RULES = (
    ("策略台日报", f"交易对手为{DESK}，且{CONFIRMATION_FIELD}以 {CONFIRMATION_PREFIX} 开头。"
                  "按日报交易日对齐，起始日用于合约明细汇总。"),
    ("日报日期", "使用最近一个有可读日报且有同日 5526 日净盈亏的交易日。"),
    ("Excel 日 PnL", "相邻交易日报的累计余额差。余额为已实现及待实现的资产和利率收益之和。"),
    ("Excel 年内累计", "本日报余额减上年末可比余额。跨年时按合约编号和标的识别已结清且退出日报的旧记录。"),
    ("跨年结清", "旧记录的数量、名本、估值、敞口和待实现字段均为零，且开年日报无同一合约标的时，基准扣除该历史已实现金额。"),
    ("历史累计", "Excel 从 2025-12-29 收盘日报起算，逐次衔接跨年结清变动。5526 取账户基准以来累计净盈亏。"),
    ("2025年覆盖", "与账户基准一致，自 2025-12-29 收盘起算，仅覆盖基准后的交易日。"),
    ("5526", "每日和年内累计分别沿用账户收益 JSON 的 net_pnl 和 ytd_net_pnl，金额为净盈亏。"),
    ("合计", "原口径为个股＋全部ETF＋Excel股指期货。替换后为个股＋全部ETF＋5526实盘净盈亏。"),
    ("ETF跨年核对", "对比上年末和开年首个交易日的策略台日报「合约信息」，按标的汇总已实现和待实现变动。"),
    ("缺数据", "空白表示缺数。跨年未能核验时，留空受影响的策略台当日、年内和历史累计。"),
)


def _year_boundaries(days):
    return [(previous, day) for previous, day in zip(days, days[1:]) if previous[:4] != day[:4]]


def load_snapshots(paths, days, cache_path, account_days):
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        cached = cache["days"] if cache["version"] == SNAPSHOT_VERSION and isinstance(cache["days"], dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        cached = {}
    snapshots, notes, latest = {}, [], None
    detail_days = {day for pair in _year_boundaries(days) for day in pair}
    for day in reversed(days):
        if day not in paths:
            continue
        try:
            previous = cached.get(day, {})
            is_candidate = latest is None and day in account_days
            needs_detail = day in detail_days
            if (not is_candidate and isinstance(previous, dict)
                    and previous.get("position_version") == POSITION_VERSION
                    and (not needs_detail or "rollover" in previous and "etf_by_instrument" in previous)
                    and previous.get("source_sha256") == sha256(paths[day])):
                snapshots[day] = previous
                continue
            report = summarize(paths[day], include_rollover=needs_detail, include_positions=True)
            snapshots[day] = {"source_sha256": report["source_sha256"], "totals": report["totals"],
                              "unclassified": len(report["unclassified"]), "futures_positions": report["futures_positions"],
                              "position_version": POSITION_VERSION}
            if needs_detail:
                snapshots[day]["etf_by_instrument"] = report["etf_by_instrument"]
                snapshots[day]["rollover"] = report["rollover"]
            if is_candidate:
                latest = report
        except WORKBOOK_ERRORS as exc:
            notes.append((day, f"日报读取失败。{exc}"))
    atomic_json(cache_path, {"version": SNAPSHOT_VERSION, "days": cached | snapshots})
    return snapshots, latest, notes


def comparisons(current, anchor, account_value, adjustment=None):
    def delta(group):
        if current is None or anchor is None:
            return None
        now, then = current["totals"][group], anchor["totals"][group]
        return sum((Decimal(now[key]) - Decimal(then[key]) for key in ("realized", "unrealized")),
                   adjustment.get(group, Decimal(0)) if adjustment else Decimal(0))

    stocks, index, other, futures = (delta(group) for group in (STOCK, INDEX_ETF, OTHER_ETF, FUTURES))
    etf = total([index, other])
    actual = Decimal(account_value) if account_value is not None else None
    difference = actual - futures if actual is not None and futures is not None else None
    return {"stocks": stocks, "etf": etf, "index_etf": index, "other_etf": other,
            "excel_futures": futures, "actual_futures": actual, "difference": difference,
            "excel_total": total([stocks, etf, futures]), "replacement": total([stocks, etf, actual])}


def _retired_closed_positions(before, after):
    old = before.get("rollover") if before else None
    new = after.get("rollover") if after else None
    if old is None or new is None:
        return None
    present = {tuple(key) for key in new["present"]}
    return [row for row in old["settled"] if tuple(row["key"]) not in present]


def _realized_adjustment(records):
    totals = {}
    for row in records:
        for group, balance in row["groups"].items():
            totals[group] = totals.get(group, Decimal(0)) + Decimal(balance["realized"])
    return totals


def reconcile(days, snapshots, accounts):
    results = []
    previous = year_anchor = BASE_DAY
    year_adjustment, history_adjustment = {}, {}
    year_verified = history_verified = True
    for day in days:
        current = snapshots.get(day)
        prior = snapshots.get(previous)
        account = accounts.get(day, {})
        notes = []
        daily_adjustment = None
        crossing = day[:4] != previous[:4]
        if crossing:
            year_anchor = previous
            retired = _retired_closed_positions(prior, current)
            year_verified = retired is not None
            history_verified &= year_verified
            year_adjustment = _realized_adjustment(retired) if year_verified else {}
            daily_adjustment = year_adjustment
            for group, amount in year_adjustment.items():
                history_adjustment[group] = history_adjustment.get(group, Decimal(0)) + amount
            if retired:
                changes = "，".join(f"{group} {year_adjustment.get(group, Decimal(0)):,.2f} 元"
                                    for group in (STOCK, ETF, FUTURES))
                notes.append(f"跨年结清：{len(retired)} 个已结清合约标的退出日报。调整 {changes}。")
        daily_anchor = None if crossing and not year_verified else prior
        annual_anchor = snapshots.get(year_anchor) if year_verified else None
        history_anchor = snapshots.get(BASE_DAY) if history_verified else None
        daily = comparisons(current, daily_anchor, account.get("net_pnl"), daily_adjustment)
        annual = comparisons(current, annual_anchor, account.get("ytd_net_pnl"), year_adjustment)
        history = comparisons(current, history_anchor, account.get("since_baseline_net_pnl"), history_adjustment)
        if current is None:
            notes.append(f"缺有效日报 {day}")
        if previous not in snapshots:
            notes.append(f"缺日度基准 {previous}")
        if year_anchor != previous and year_anchor not in snapshots:
            notes.append(f"缺年内基准 {year_anchor}")
        if not year_verified:
            notes.append("未能核验跨年结清记录，策略台年内累计留空")
        elif not history_verified:
            notes.append("历史跨年结清记录待核，策略台历史累计留空")
        if daily["actual_futures"] is None:
            notes.append("5526日净盈亏缺项")
        if annual["actual_futures"] is None:
            notes.append("5526年内净盈亏缺项")
        if day[:4] == BASE_DAY[:4]:
            notes.append(f"账户基准后累计（{BASE_DAY}收盘起）")
        if current and current["unclassified"]:
            notes.append(f"日报有 {current['unclassified']} 行不在已识别分类")
        results.append({"day": day, "daily": daily, "annual": annual, "history": history, "notes": notes})
        previous = day
    return results


def _etf_year_comparisons(days, snapshots):
    zero = {"rows": 0, "realized": "0", "unrealized": "0"}
    for previous, day in _year_boundaries(days):
        dates = date.fromisoformat(previous), date.fromisoformat(day)
        missing = [stamp for stamp in (previous, day) if stamp not in snapshots]
        if missing:
            yield (*dates, ETF, *((None,) * 12), f"缺有效日报 {'、'.join(missing)}")
            continue
        before, after = snapshots[previous], snapshots[day]
        before_etfs, after_etfs = before["etf_by_instrument"], after["etf_by_instrument"]
        retired = _retired_closed_positions(before, after)
        adjustments, counts = {}, {}
        for row in retired or ():
            balance = row["groups"].get(ETF)
            if balance:
                code = row["key"][1]
                adjustments[code] = adjustments.get(code, Decimal(0)) + Decimal(balance["realized"])
                counts[code] = counts.get(code, 0) + balance["rows"]
        adjustments[ETF] = sum(adjustments.values(), Decimal(0))
        counts[ETF] = sum(counts.values())

        def comparison(code, old, new):
            old_realized, old_unrealized = Decimal(old["realized"]), Decimal(old["unrealized"])
            new_realized, new_unrealized = Decimal(new["realized"]), Decimal(new["unrealized"])
            realized, unrealized = new_realized - old_realized, new_unrealized - old_unrealized
            status = ""
            closed_rows, adjustment, comparable = None, None, None
            if retired is None:
                status = "缺跨年结清核验字段"
            else:
                closed_rows = counts.get(code, 0)
                adjustment = adjustments.get(code, Decimal(0))
                comparable = realized + unrealized + adjustment
            if code != ETF:
                if not old["rows"]:
                    status = f"{status}，仅开年日报有记录" if status else "仅开年日报有记录"
                elif not new["rows"]:
                    status = f"{status}，仅年末日报有记录" if status else "仅年末日报有记录"
            return (*dates, code, old["rows"], new["rows"], old_realized, new_realized,
                    old_unrealized, new_unrealized, realized, unrealized, realized + unrealized,
                    closed_rows, adjustment, comparable, status)

        yield comparison(ETF, before["totals"][ETF], after["totals"][ETF])
        detail = (comparison(code, before_etfs.get(code, zero), after_etfs.get(code, zero))
                  for code in before_etfs.keys() | after_etfs.keys())
        yield from sorted(detail, key=lambda row: (-abs(row[11]), row[2]))


def check_strategy_sources(repo, days, *, source_dir=None, local_only=False):
    try:
        return source_reports(repo, [BASE_DAY, *days], source_dir, local_only)
    except (OSError, ReportError) as exc:
        return {}, [(days[-1], f"日报来源读取失败。{exc}")]


def latest_position_check(days, snapshots, account_positions):
    from .position_reconciliation import net_5526

    for day in reversed(days):
        report = snapshots.get(day, {}).get("futures_positions")
        actual = account_positions.get(day, {}).get("5526")
        if report is None or actual is None:
            continue
        positions = net_5526(actual, report)
        differences = [(code, *values[:3]) for code, values in positions.items() if values[2]]
        differences.sort(key=lambda row: (-abs(row[3]), row[0]))
        return {"day": day, "rows": differences, "unknown": sum(row[2] is None for row in positions.values())}
    return None


def publish_strategy(repo, root, outputs, days, *, source_dir=None, local_only=False, source=None,
                     account_positions=None, swap_exposure=None, chart_calendar=None, chart_start=REPORTING_START,
                     business_report=None):
    target = days[-1]
    dates = (business_report or {}).get("actual_dates", {})
    display_day = max(dates) if dates else target
    series = load_series(outputs / SERIES_FILENAME, required_through=(
        max(dates[display_day].values()) if dates else target))
    accounts = {row["trading_date"]: row for row in series["rows"] if row["account_id"] == "5526"}
    requested = [BASE_DAY, *days]
    paths, source_notes = (source if source is not None else
                           check_strategy_sources(repo, days, source_dir=source_dir, local_only=local_only))
    account_days = {day for day, row in accounts.items() if row["net_pnl"] is not None}
    snapshots, latest, snapshot_notes = load_snapshots(paths, requested, root / "strategy_contract_cache.json", account_days)
    if latest is None:
        print(f"截至 {target} 未找到同时有可读策略台日报及 5526 日净盈亏的交易日。", flush=True)
        for _, note in [*source_notes[-3:], *snapshot_notes[:3]]:
            print(f"策略台数据检查：{note}", flush=True)
        return None
    report_day = latest["report_date"]
    if display_day >= REPORTING_START and report_day != target:
        print(f"策略台 {target} 日报或 5526 收益待补，最近可对账日为 {report_day}。", flush=True)
        return None
    selection = f"账户截止 {target}，对账使用 {report_day} 日报及同日 5526。"
    print(selection, flush=True)
    if report_day < target:
        source_notes.append((target, f"使用最近可对账交易日。{selection}"))
        source_notes.extend((day, "日报可读，同日 5526 日净盈亏待补。")
                            for day in days if day > report_day and day in snapshots and day not in account_days)
    report_days = [day for day in days if day <= report_day]
    timeline = reconcile(report_days, snapshots, accounts)
    current = timeline[-1]
    if display_day >= REPORTING_START and current["daily"]["replacement"] is None:
        print(f"策略台 {target} 当日合计缺少可比数据，暂停发送。", flush=True)
        return None
    display_day = display_day if dates else report_day
    by_actual = {pair["strategy"]: day for day, pair in dates.items()}
    displayed = [row for row in timeline if not dates or row["day"] in by_actual]
    rules = RULES
    if dates:
        # The archived account series retains its original opening date. Rebase the
        # displayed totals on the exact same report days as the chart.
        annual, history, year = {}, {}, None
        for row in displayed:
            stamp = by_actual[row["day"]][:4]
            if stamp != year:
                annual, year = {}, stamp
            for scope, totals in (("annual", annual), ("history", history)):
                for key, _ in METRICS:
                    totals[key] = total([totals.get(key, Decimal(0)), row["daily"][key]])
                row[scope] = totals.copy()
        rules = tuple(r for r in RULES if r[0] not in {"Excel 年内累计", "历史累计", "2025年覆盖", "5526"}) + (
            ("累计口径", f"从报表日 {min(dates)} 累计每日收益，年内累计按报表年份重置。5526 随策略实际日取净收益。"),)
    latest_by_year = {by_actual.get(row["day"], row["day"])[:4]: row for row in displayed}
    summary = [(label, *(rounded(current[period][key]) for period in ("daily", "annual", "history")))
               for key, label in METRICS]

    def table_row(row, period):
        return (date.fromisoformat(by_actual.get(row["day"], row["day"])),
                *(rounded(row[period][key]) for key, _ in METRICS), "；".join(row["notes"]), row["day"])

    metrics_columns = tuple(label.strip() for _, label in METRICS)
    columns = ("报表日" if dates else "交易日", *metrics_columns, "状态", "策略及5526实际日")
    summary_columns = (f"项目 · {display_day}", "当日（元）", "年内累计（元）", "历史累计（元）")
    start_columns = ("起始日", "类别", "明细行数", "已实现余额（元）", "待实现余额（元）")
    etf_columns = ("年末交易日", "开年交易日", "标的代码", "年末行数", "开年行数",
                   "年末已实现（元）", "开年已实现（元）", "年末待实现（元）", "开年待实现（元）",
                   "已实现变化（元）", "待实现变化（元）", "原余额变化（元）", "退出结清行数",
                   "历史已实现调整（元）", "可比变动（元）", "状态")
    source_checks = [(date.fromisoformat(day), note) for day, note in source_notes + snapshot_notes]
    basis_days = {BASE_DAY} | {day for pair in _year_boundaries(report_days) for day in pair}
    for day in sorted(basis_days):
        if day in snapshots:
            fingerprint = snapshots[day]["source_sha256"]
            source_checks.append((date.fromisoformat(day), f"策略台日报来源 {paths[day].name} · 合约信息 · SHA-256 {fingerprint}"))
        elif day == BASE_DAY:
            source_checks.append((date.fromisoformat(day), "缺有效历史累计基准日报"))
    checks = [(date.fromisoformat(row["day"]), note) for row in timeline for note in row["notes"]]
    start_rows = []
    for stamp, groups in latest["by_start_date"].items():
        for group, sums in groups.items():
            start_rows.append((date.fromisoformat(stamp), group, sums["rows"],
                               rounded(Decimal(sums["realized"])), rounded(Decimal(sums["unrealized"]))))
    audit_fields = ()
    tables = [
        ("收益汇总", summary_columns, summary),
        ("每日PnL", columns, (table_row(row, "daily") for row in displayed)),
        ("年内累计", columns, (table_row(row, "annual") for row in displayed)),
        ("历史累计", columns, (table_row(row, "history") for row in displayed)),
        ("年度汇总", ("年度", *columns), ((year, *table_row(row, "annual")) for year, row in latest_by_year.items())),
        ("ETF跨年核对", etf_columns, _etf_year_comparisons(report_days, snapshots)),
        ("合约起始日", start_columns, start_rows),
        ("数据检查", ("交易日", "检查说明"), [*source_checks, *checks]),
        ("计算口径", ("项目", "检查说明"), rules),
    ]
    if dates and "swap_business" in business_report:
        from .business_check import comparison_table, mapping_table, daily_table
        prior = max((day for day in (chart_calendar or days) if day < display_day), default=None)
        tables.append(mapping_table(dates))
        from .business_charts import write_income_gap
        from .income_audit import CHART
        check = daily_table(business_report, timeline)
        audit_fields = check[1][9:16]
        tables.append(check)
        write_income_gap(outputs / CHART, [r for r in check[2] if r[0].year == int(display_day[:4])])
        business_report["additional_charts"][CHART] = sha256(outputs / CHART)
        tables.append(comparison_table(repo, display_day, prior, business_report, paths, current["daily"]["replacement"]))
    workbook = outputs / BOOK_NAME
    from .position_reconciliation import write_position_sheet

    def add_positions(book):
        if not dates:
            return write_position_sheet(book, days, snapshots, account_positions or {}, swap_exposure or {},
                                        plot_from=chart_start)
        holdings = account_positions or {}
        mapped = {day: {account: holdings.get(pair[key], {}).get(account)
                        for account, key in (("5524", "swap"), ("5526", "strategy"))}
                  for day, pair in dates.items()}
        write_position_sheet(book, list(dates), {d: snapshots.get(pair["strategy"]) or {} for d, pair in dates.items()},
                             mapped, {d: (swap_exposure or {}).get(pair["swap"]) for d, pair in dates.items()},
                             plot_from=chart_start, actual_dates=dates)

    write_book(workbook, tables, column_widths={summary_columns[0]: 36, "类别": 32, "检查说明": 80},
               number_formats=dict.fromkeys(("互换原报差额", "策略原报差额", "四业务合计", "盈亏统计可比收入",
                                              "四业务差额", "累计差额", *audit_fields, "金额（元）", *summary_columns[1:], *metrics_columns, *start_columns[-2:],
                                              *etf_columns[5:12], *etf_columns[13:15]), "#,##0.00"),
               add_sheets=add_positions)

    from .business_charts import write_strategy_chart

    views = profit_views(chart_calendar if chart_calendar is not None else days, chart_start,
                         {row["day"]: row["daily"]["replacement"] for row in timeline},
                         {row["day"]: row["daily"]["difference"] for row in timeline}, actual_dates=dates, business="strategy")
    for scope, name in (("annual", CHART_NAME), ("history", HISTORY_CHART_NAME)):
        start, chart_rows = views[scope]
        position_check = latest_position_check([row.get("actual_day", row["day"]) for row in chart_rows], snapshots, account_positions or {})
        if chart_rows and chart_rows[-1].get("actual_day", chart_rows[-1]["day"]) == report_day:
            exchange = futures_gross((account_positions or {}).get(report_day, {}).get("5526"))
            chart_rows[-1]["size"] = scale(decimal_value(latest.get("otc_gross")), exchange)
        write_strategy_chart(outputs / name, chart_rows, start=start, scope=scope, positions=position_check)
    print(f"策略台对账：{workbook}", flush=True)
    print(f"策略台收益图：{outputs / CHART_NAME}、{outputs / HISTORY_CHART_NAME}", flush=True)
    for _, note in [*source_notes[-3:], *snapshot_notes[:3]]:
        print(f"策略台数据检查：{note}", flush=True)
    if current["notes"]:
        print(f"策略台 {report_day}：{'；'.join(current['notes'])}", flush=True)
    return display_day
