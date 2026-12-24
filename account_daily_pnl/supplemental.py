"""Supplemental daily P&L tables used by full account runs."""

from datetime import date
import json
import re
import shutil

from dashboard.marketdata.overview_windpy import executable as wind_executable
from index_futures_basis.wind import WindProvider
from shared_data.io import atomic_json, sha256

from .daily_cache import digest
from .ledger import STRATEGY_ACCOUNT, rounded, total
from .reporting import REPORTING_START, chart_days, profit_rows
from .sources import write_book


BOOK_NAME = "补充业务收益.xlsx"
ETF_CANDIDATE = re.compile(r"(?:5\d{5}\.SH|1[56]\d{4}\.SZ)")
ACCOUNT_COLUMNS = ("交易日", "日净收益（元）", "累计净收益（元）", "排除的指数ETF", "状态")


def index_etf(name, tracking):
    text = str(name or "").strip().upper()
    if not text:
        return None
    if "ETF联接" in text or ("ETF" not in text and "交易型开放式" not in text):
        return False
    if "主动" in text:
        return False
    if "交易型开放式指数" in text or (tracking and str(tracking).strip().upper() not in {"--", "N/A", "NONE", "0"}):
        return True
    return None


def classifications(root, candidates, config, no_wind):
    cache = root / "inputs" / "index_etf_classifications.json"
    configured = config.get("index_etf_classification", {})
    if (not isinstance(configured, dict)
            or any(not ETF_CANDIDATE.fullmatch(code) or type(value) is not bool for code, value in configured.items())):
        raise ValueError("index_etf_classification 应按完整基金代码配置 true（指数ETF）或 false（其他）。")
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        stored = saved["classifications"] if saved["version"] == 1 else {}
        if not isinstance(stored, dict):
            stored = {}
    except (OSError, ValueError, KeyError, TypeError):
        stored = {}
    result = {code: value for code, value in stored.items() if type(value) is bool}
    result.update(configured)
    missing = sorted(candidates - result.keys())
    executable = shutil.which(wind_executable(config, root)) if missing and not no_wind else None
    if not executable:
        return result
    provider = WindProvider({"wind_python": executable, "wind_timeout_seconds": config.get("wind_timeout_seconds", 30)})
    try:
        lookup = provider.request("security_fields", codes=missing, fields=["sec_name", "fund_trackindexcode"])
        updates = {}
        for code in missing:
            fields = lookup.get(code, {})
            classification = index_etf(fields.get("sec_name"), fields.get("fund_trackindexcode"))
            if classification is not None:
                updates[code] = classification
        if updates:
            result.update(updates)
            atomic_json(cache, {"version": 1, "classifications": {**stored, **updates}})
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"2602 指数 ETF 分类未完全取得：{exc}", flush=True)
    finally:
        provider.close()
    return result


def strategy_account_table(root, facts, calendar, start, config, no_wind):
    days = chart_days(calendar, start)
    figures = {day: next((row.get("strategy_pnl") for row in facts[day]["rows"]
                         if row["account"] == STRATEGY_ACCOUNT), None) for day in days if day in facts}
    candidates = {code for values in figures.values() if values for code in values if ETF_CANDIDATE.fullmatch(code)}
    classification = classifications(root, candidates, config, no_wind)
    rows = []
    amounts, statuses, excluded = {}, {}, {}
    for day in days:
        values = figures.get(day)
        if values is None:
            statuses[day] = "场内流水、归属或估值待补。"
            continue
        skipped = sorted(code for code in values if classification.get(code))
        excluded[day] = "、".join(skipped)
        unknown = sorted(code for code in values if code in candidates and code not in classification)
        if unknown:
            statuses[day] = "基金类型待核：" + "、".join(unknown)
            continue
        amounts[day] = total([value for code, value in values.items() if code not in skipped])
        if amounts[day] is None:
            statuses[day] = "纳入统计的标的缺价。"
    for row in profit_rows(days, amounts):
        day = row["day"]
        rows.append((date.fromisoformat(day), rounded(row["daily"]), rounded(row["cumulative"]),
                     excluded.get(day), statuses.get(day, "")))
    return "2602每日收益", ACCOUNT_COLUMNS, rows


def annual_desk_rows(series):
    year = series[-1]["day"][:4]
    first = next(i for i, r in enumerate(series) if r["day"].startswith(year))
    if not first:
        return series
    baseline = series[first - 1]
    rows = series[first:]
    for row in rows:
        for key in ("cumulative", "interest"):
            row[key] = (row[key] - baseline[key]
                        if row[key] is not None and baseline[key] is not None else None)
    return rows


def publish_supplemental(repo, root, outputs, calendar, facts, config, no_wind, report_state, *,
                         allocation_tables=(), contract_tables=(), start=REPORTING_START, latest_days=None, actual_dates=None, date_issues=None, local_only=True):
    from .business_charts import write_desk_profit_chart
    from .contract_audit import typed_cell
    from .desk_pnl import desk_tables

    desks = desk_tables(repo, calendar, start, cache_root=root / "desk_pnl_cache")
    if actual_dates:
        facts = {d: facts[pair["swap"]] for d, pair in actual_dates.items() if pair["swap"] in facts}
    account = strategy_account_table(root, facts, calendar, start, config, no_wind)
    tables = [account, *desks, *allocation_tables, *contract_tables]
    if actual_dates:
        from .business_check import mapping_table
        reports = {pair["swap"]: date.fromisoformat(d) for d, pair in actual_dates.items()}
        for i, (name, columns, rows) in enumerate(tables):
            if 0 < i <= len(desks):
                continue
            if i == 0:
                aligned = [(*r, actual_dates[r[0].isoformat()]["swap"]) for r in rows]
            else:
                aligned = [(reports[r[0].isoformat()], *r[1:], r[0].isoformat()) for r in rows
                           if r[0].isoformat() in reports]
            tables[i] = (name, ("报表日", *columns[1:], "互换及场内实际日"), aligned)
        tables.append(mapping_table(actual_dates))
    if latest_days is not None:
        for name, _, rows in tables[:1 + len(desks)]:
            metric = 1 if name == "2602每日收益" else 4
            latest_days[name] = next((r[0].isoformat() for r in reversed(rows)
                                      if r[metric] is not None and (metric == 1 or None not in r[1:6])), None)
            if metric == 4 and date_issues is not None:
                for row in rows:
                    if row[8]:
                        date_issues.append(f"{name}（{row[0]} {row[8]}）")
    formats = {field: "#,##0.00" for _, columns, _ in tables for field in columns if "（元）" in field}
    for _, columns, _ in allocation_tables:
        for field in columns:
            if any(word in field for word in ("收益", "现金流", "损益", "补回", "市值")):
                formats[field] = "#,##0.00"
            elif any(word in field for word in ("数量", "敞口", "价格", "昨收", "收盘", "成交价", "尚需对冲")):
                formats[field] = "#,##0.####"
    formats.update({"折算数量（指数单位）": "#,##0.######", "指数收盘点位": "#,##0.0000", "5524手数": "#,##0"})
    path = outputs / BOOK_NAME
    fingerprint = digest([(name, columns, [tuple(typed_cell(value) for value in row) for row in rows])
                          for name, columns, rows in tables])
    if report_state.get("_supplemental") != fingerprint or not path.is_file():
        write_book(path, tables, number_formats=formats, filter_sheets={title for title, _, _ in tables},
                   column_widths={"源文件": 41, "业务核查": 58, "对冲核查": 42, "对冲后剩余敞口市值": 24,
                                  "标的净收益前三（万元）": 68, "对冲补回前三（万元）": 68})
        report_state["_supplemental"] = fingerprint
    print(f"补充业务收益：{path}", flush=True)
    from .business_size import desk_scales
    charts = {}
    stamp = max(calendar)
    sizes = desk_scales(repo, stamp, local_only=local_only)
    for title, columns, rows in desks:
        daily, cumulative, interest = (columns.index(name) for name in
                                       ("日收益（元）", "累计净利润（元）", "累计利息成本（元）"))
        series = [{"day": row[0].isoformat(), "daily": row[daily],
                   "cumulative": row[cumulative], "interest": row[interest]} for row in rows]
        if series:
            series[-1]["size"] = sizes[title]
            series = annual_desk_rows(series)
        plot = outputs / f"{title}收益.png"
        write_desk_profit_chart(plot, series, title=title, start=series[0]["day"] if series else start)
        charts[plot.name] = sha256(plot)
        print(f"{title}收益图：{plot}", flush=True)
    return charts
