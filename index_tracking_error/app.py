"""Local browser application and repeatable DDB refresh entry point."""

import argparse
from datetime import date, time, timedelta
from functools import lru_cache, partial
from io import BytesIO
from pathlib import Path, PurePosixPath
import secrets
import sqlite3
import sys
import threading
import webbrowser
from zipfile import BadZipFile

from flask import Flask, Response, abort, jsonify, render_template, request, send_file
from openpyxl.utils.exceptions import InvalidFileException

from . import analytics, connection_settings, drawdown, market, store, workbooks
from .browser_lifecycle import BrowserLifecycle
from .ddb_sync import DDBDownload, DDBJob, DDBJobs, date_ranges


MODULE = Path(__file__).resolve().parent
DEFAULT_DB = MODULE / "runtime/portfolio.sqlite3"
DEFAULT_BENCHMARK = "000300.SH"
API_VERSION = "20261214.4"
DEFAULT_LOOKBACK = 365
MAX_LOOKBACK = 1095
MAX_FILE = 12 * 1024 * 1024


# SSE announcements c_20201224_5286949 and c_20211220_5662606.
EARLY_CLOSURES = {
    2021: [(101, 103), (211, 217), (403, 405), (501, 505), (612, 614), (919, 921), (1001, 1007)],
    2022: [(101, 103), (131, 206), (403, 405), (430, 504), (603, 605), (910, 912), (1001, 1007)],
}


def calendar_days(start, end):
    from dashboard.backtest.calendar import verified_days
    try:
        day, last = date.fromisoformat(str(start)), date.fromisoformat(str(end))
        earlier = []
        while day <= last and day.year in EARLY_CLOSURES:
            key = day.month * 100 + day.day
            if day.weekday() < 5 and not any(a <= key <= b for a, b in EARLY_CLOSURES[day.year]):
                earlier.append(day.isoformat())
            day += timedelta(days=1)
        return earlier + (verified_days(day, last) if day <= last else [])
    except ValueError:
        raise ValueError("所选区间有尚未核验的交易日历年份") from None


class CalendarNeeded(ValueError):
    pass


def historical_sessions(shared, start, end):
    """Use verified local years and previously fetched exchange calendars only."""
    result, missing = [], []
    for year in range(int(start[:4]), int(end[:4]) + 1):
        first, last = max(start, f"{year:04}-01-01"), min(end, f"{year:04}-12-31")
        try:
            result.extend(calendar_days(first, last))
        except ValueError:
            saved = store.get_preference(shared, f"calendar:XSHG:{year}")
            sessions = saved.split(",") if saved else []
            if not sessions or (sessions[0][5:7] != "01" and sessions[0] > first) or sessions[-1][:7] < last[:7]:
                missing.append(year)
            else:
                result.extend(day for day in sessions if first <= day <= last)
    return result, missing


def sync_history(config, database, index, stocks, start, cutoff, wind, *, job):
    shared = config["DDB_CACHE"]
    days, years = historical_sessions(shared, start, cutoff)
    if years:
        job.progress(current=f"正在读取 {years[0]} 至 {years[-1]} 年沪市交易日历")
        bounds = [f"{years[0]:04}-01-01", min(f"{years[-1]:04}-12-31", (market.china_now().date() - timedelta(days=1)).isoformat())]
        if wind:
            dates = config["MARKET_RUNNER"](connection_settings.wind_python(config), "calendar",
                                            {"benchmark": index, "stocks": [], "days": bounds}, timeout=45)
        else:
            args = ddb_arguments(config, index, [], bounds, True)
            dates = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb", dict(args, calendar_only=True))
        if job.cancel.is_set():
            return
        if not dates or dates != sorted(set(dates)):
            raise ValueError("交易日历为空或有重复、乱序日期，请检查行情源")
        grouped = {year: [] for year in years}
        for raw in dates:
            day = date.fromisoformat(raw)
            if not bounds[0] <= raw <= bounds[1] or day.weekday() >= 5:
                raise ValueError("交易日历含范围外或周末日期，请核对行情源")
            if day.year in grouped:
                grouped[day.year].append(raw)
        for year, sessions in grouped.items():
            if not sessions:
                raise ValueError(f"行情源未覆盖 {year} 年沪市日历，请调整回看起日或切换行情源")
            # A source may begin midyear. Do not treat unreported months as exchange holidays.
            required_end = min(bounds[1], f"{year:04}-12-31")
            if (sessions[0][5:7] != "01" and sessions[0] > start) or sessions[-1][:7] != required_end[:7]:
                raise ValueError(f"{year} 年日历未完整覆盖，请核对行情源或手动用 Wind 补充")
            store.set_preference(shared, f"calendar:XSHG:{year}", ",".join(sessions))
            days.extend(day for day in sessions if start <= day <= cutoff)
        days.sort()
    if not days:
        raise ValueError("补数区间没有已完成交易日")
    if wind:
        sync_wind(config, database, index, stocks, days, job=job)
    else:
        sync_ddb(config, index, [], days, force=False, allow_vpn=True, database=database, job=job)


def enabled_sources(config):
    profile, _, _ = connection_settings.active_ddb(config)
    return {"ddb_configured": profile.is_file(), "today": market.china_now().date().isoformat()}


def request_day(value):
    today = market.china_now().date().isoformat()
    result = workbooks.iso_day(value) if value else today
    if result > today:
        raise ValueError("估值日期不能晚于今天")
    return result


def requested_lookback(value):
    days = workbooks.number(value, "历史回看天数", integer=True)
    if not 2 <= days <= MAX_LOOKBACK:
        raise ValueError(f"历史回看天数须为 2 至 {MAX_LOOKBACK} 个自然日")
    return days


def window_days(end, lookback):
    end = date.fromisoformat(end)
    start = (end - timedelta(days=lookback - 1)).isoformat()
    eligible = calendar_days(date.fromisoformat(start) - timedelta(days=21), end)
    prior = [day for day in eligible if day < start]
    if not prior:
        raise ValueError("历史窗口前缺少基准交易日")
    return start, [prior[-1], *(day for day in eligible if day >= start)]


def basket_scope(config, identifier):
    identifier = identifier or ""
    if not isinstance(identifier, str) or len(identifier) > 32:
        raise ValueError("所选篮子不存在")
    base = config["DATABASE"]
    basket = store.basket_info(base, identifier)
    return basket, market.local_path(store.basket_database(base, basket["id"]))


def saved_lookback(database):
    return requested_lookback(store.get_preference(database, "lookback") or DEFAULT_LOOKBACK)


def stock_codes(data):
    result = {row["symbol"] for row in (data["weights"] or {"rows": []})["rows"]}
    result.update(row["symbol"] for anchor in data["snapshots"] for row in anchor["rows"] if row["quantity"])
    result.update(row["symbol"] for row in data["trades"])
    if data.get("opening"):
        result.update(row["symbol"] for row in data["opening"]["excluded"])
    return sorted(result)


def ddb_arguments(config, index, stocks, days, allow_vpn):
    profile, own_endpoint, _ = connection_settings.active_ddb(config)
    arguments = {"benchmark": index, "stocks": stocks, "days": days,
                 "profile": str(profile), "profile_endpoint": own_endpoint}
    if allow_vpn:
        arguments["vpn_profile"] = str(connection_settings.profile_path(config, "vpn"))
    return arguments


def cached_closes(config, database, index, stocks, days):
    rows = store.market_quotes(config["DDB_CACHE"], index, stocks, days[-1], start=days[0], ddb=True)
    rows.extend(store.market_quotes(database, index, stocks, days[-1], start=days[0], ddb=False))
    return [row for row in rows if row["source"] != "Wind 实时"]


def prepare_download(shared, index, stocks, days, cached):
    listings = store.listing_dates(shared)
    download = DDBDownload(index, stocks, days, cached)
    download.exclude_unlisted(listings)
    unknown = [code for (asset, code), dates in download.pending.items()
               if asset == "stock" and code not in listings and days[0] in dates
               and market.instrument_type(code) == "stock"]
    return download, unknown


def sync_wind(config, database, index, stocks, days, *, job):
    cached = cached_closes(config, database, index, stocks, days)
    download, unknown = prepare_download(config["DDB_CACHE"], index, stocks, days, cached)
    job.prepared(download)
    requests = []
    for (asset, code), missing in download.pending.items():
        ranges = date_ranges(sorted(missing), download.positions)
        for start, end in ranges:
            requests.append({"asset": asset, "symbol": code, "last": end == ranges[-1][1],
                             "days": days[download.positions[start]:download.positions[end]+1]})
    if not requests or job.cancel.is_set():
        return
    job.progress(current="正在启动 Wind 并登录", total=len(download.pending))

    def receive(message):
        if message.get("listings"):
            store.save_listings(config["DDB_CACHE"], message["listings"])
            download.exclude_unlisted(message["listings"])
            return True
        if message.get("rows"):
            download.save_batch(message["rows"], partial(store.store_quotes, database))
        job.progress(current=message["current"], completed=message.get("last", False), error=message.get("error"))
        return True

    args = {"benchmark": index, "stocks": stocks, "days": days, "requests": requests, "lookup": unknown}
    rows = config["MARKET_RUNNER"](connection_settings.wind_python(config), "history", args,
                                   on_batch=receive, cancel=job.cancel)
    if rows:
        download.save_batch(rows, partial(store.store_quotes, database))


def sync_ddb(config, index, stocks, days, *, force, allow_vpn, job, database=None):
    shared = config["DDB_CACHE"]
    cached = [] if force else store.market_quotes(shared, index, stocks, days[-1], start=days[0], ddb=True)
    if database is not None:
        cached.extend(row for row in store.market_quotes(database, index, stocks, days[-1], start=days[0], ddb=False)
                      if row["source"] != "Wind 实时")
    download, unknown = prepare_download(shared, index, stocks, days, cached)
    if job is not None:
        job.prepared(download)
    plan = download.requests()
    if plan:
        def save(rows):
            if isinstance(rows, dict) and "listings" in rows:
                store.save_listings(shared, rows["listings"])
                download.exclude_unlisted(rows["listings"])
                return True
            return download.save_batch(rows, partial(store.store_quotes, shared))

        arguments = ddb_arguments(config, index, stocks, days, allow_vpn)
        arguments["requests"] = plan
        arguments["lookup"] = unknown
        rows = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb", arguments, on_batch=save)
        if rows:
            save(rows)
    return download.snapshot()


def refresh(config, index, as_of, source, *, since="", smoke=False, recent=False, database=None, lookback=None,
            allow_vpn=False, job=None):
    database = database or config["DATABASE"]
    today = market.china_now()
    today_text = today.date().isoformat()
    snapshot = store.state(database, index, as_of, include_quotes=False)
    yesterday = (today.date() - timedelta(days=1)).isoformat()
    cutoff = min(as_of, yesterday) if source == "ddb" else as_of
    if source == "wind-close" and as_of == today_text and today.time() < time(15, 15):
        raise ValueError("请在 15:15 后使用当日 Wind 收盘补齐")
    if source == "wind-live":
        if as_of != today_text or not time(9, 30) <= today.time() <= time(15, 0):
            raise ValueError("Wind 实时仅在当天 09:30–15:00 可手动请求")
    if source == "wind-history" and cutoff == today_text:
        cutoff = yesterday
    if smoke:
        cutoff = min(as_of, yesterday)
    end = date.fromisoformat(cutoff)
    if since:
        start = workbooks.iso_day(since)
    elif source in ("wind-live", "wind-close"):
        start = cutoff if source == "wind-live" else (end - timedelta(days=20)).isoformat()
    elif smoke or recent:
        start = (end - timedelta(days=8)).isoformat()
    elif source == "ddb":
        recent_sessions = calendar_days(end - timedelta(days=21), end)
        if not recent_sessions:
            raise ValueError("无法确定最近的沪深交易日")
        _, historical_days = window_days(recent_sessions[-1], lookback or saved_lookback(database))
        start = historical_days[0]
        if snapshot["snapshots"]:
            start = min(start, max(snapshot["snapshots"][0]["day"], (end - timedelta(days=365)).isoformat()))
    elif not snapshot["snapshots"]:
        start = (end - timedelta(days=8)).isoformat()
    else:
        start = max(snapshot["snapshots"][0]["day"], (end - timedelta(days=365)).isoformat())
    if source == "wind-history" and not smoke:
        stocks = stock_codes(snapshot)
        if start > cutoff or len(stocks) > 1500:
            raise ValueError("请核对 Wind 补数起日及证券范围")
        with config["DDB_JOBS"].exclusive():
            history = DDBJob("历史补齐", index, "Wind")
            sync_history(config, database, index, stocks, start, cutoff, True, job=history)
            history.finish("finished", "")
            return history.snapshot()
    allowed = MAX_LOOKBACK + 21 if source == "ddb" else 366
    if (end - date.fromisoformat(start)).days > allowed or start > cutoff:
        raise ValueError("行情同步区间超出可用范围，请核对日期")
    days = calendar_days(start, cutoff)
    if not days:
        raise ValueError("该区间没有已核验交易日")
    if source in ("wind-live", "wind-close"):
        days = days[-1:]
    if source == "wind-live" and days[-1] != today_text:
        raise ValueError("今天不是已核验的沪深交易日")
    stocks = ["600519.SH"] if smoke else stock_codes(snapshot)
    if len(stocks) > 1500:
        raise ValueError("当前篮子超过 1,500 个证券，请核对导入范围")
    if source == "ddb" and not smoke:
        if job is not None:
            return sync_ddb(config, index, stocks, days, force=bool(since), allow_vpn=allow_vpn, job=job)
        with config["DDB_JOBS"].exclusive():
            return sync_ddb(config, index, stocks, days, force=bool(since), allow_vpn=allow_vpn, job=None)
    if smoke:
        args = ddb_arguments(config, index, stocks, days, allow_vpn)
        rows = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb", args)
    else:
        mode = source.removeprefix("wind-")
        rows = config["MARKET_RUNNER"](connection_settings.wind_python(config), mode,
                                       {"benchmark": index, "stocks": stocks, "days": days})
    if not rows:
        raise ValueError("行情源未返回有效开收盘。已保留既有行情。")
    if not smoke:
        store.store_quotes(database, rows)
    sources = sorted({row["source"] for row in rows})
    index_rows = sum(row["asset"] == "index" for row in rows)
    if smoke and index_rows in (0, len(rows)):
        raise ValueError(f"DDB 已连接，指数日线 {index_rows} 条，股票日线 {len(rows) - index_rows} 条。请核对缺项源表。")
    covered = {(row["asset"], row["symbol"], row["day"]) for row in rows}
    expected = len(days) * (len(stocks) + 1)
    saved_index_days = set()
    if source != "wind-live":
        existing = store.market_quotes(database, index, [], days[-1], start=days[0], ddb=False)
        existing.extend(store.market_quotes(config["DDB_CACHE"], index, [], days[-1], start=days[0], ddb=True))
        saved_index_days = {row["day"] for row in existing if row["source"] != "Wind 实时"}
        saved_index_days.update(day for asset, code, day in covered if asset == "index" and code == index)
    index_missing = [day for day in days if day not in saved_index_days] if source != "wind-live" else []
    return {"count": len(rows), "index_rows": index_rows, "stock_rows": len(rows) - index_rows,
            "through": max(row["day"] for row in rows), "expected": expected, "covered": len(covered),
            "sources": sources, "index_missing": index_missing, "checked": smoke, "sample": rows if smoke else []}


def opening_audit(state, end):
    audit = state["opening"]
    if not audit:
        return None
    quotes = state["indexed_quotes"]
    details = []
    for item in audit["excluded"]:
        code = item["symbol"]
        day = audit["day"]
        row = quotes.get(("stock", code, day))
        if not row:
            day = end
            row = quotes.get(("stock", code, end))
        price = row["close"] if row else None
        details.append({**item, "price_day": day if row else None, "close": price,
                        "value": price * item["quantity"] if row else None})
    return {**{key: value for key, value in audit.items() if key != "rows"}, "excluded": details}


def report(config, index, as_of, coverage, notional, rounded, *, database=None, lookback=DEFAULT_LOOKBACK):
    result, inputs = tracking_report(config, index, as_of, coverage, database, lookback)
    return {**result, "basket": analytics.size_basket(notional, rounded, **inputs)}


def tracking_report(config, index, as_of, coverage, database, lookback):
    database = database or config["DATABASE"]
    state = store.state(database, index, as_of, include_quotes=False)
    stocks = stock_codes(state)
    earliest = (date.fromisoformat(as_of) - timedelta(days=lookback + 42)).isoformat()
    if state["snapshots"]:
        earliest = min(earliest, state["snapshots"][0]["day"])
    state["quotes"] = store.market_quotes(database, index, stocks, as_of, start=earliest, ddb=False, prior=True)
    state["quotes"].extend(store.market_quotes(config["DDB_CACHE"], index, stocks, as_of,
                                               start=earliest, ddb=True, prior=True))
    state["indexed_quotes"] = analytics.quote_index(state["quotes"])
    market_end = as_of
    today = market.china_now().date()
    if as_of == today.isoformat() and ("index", index, as_of) not in state["indexed_quotes"]:
        market_end = (today - timedelta(days=1)).isoformat()
    cutoff = date.fromisoformat(market_end)
    if state["snapshots"]:
        start = state["snapshots"][0]["day"]
        days = calendar_days(start, market_end) if start <= market_end else []
        daily = analytics.simulation(state, index, days, coverage)
    else:
        daily = []
    weights = state["weights"]
    blacklist = state["blacklist"]
    anchors = state["snapshots"]
    valued = next((row for row in reversed(daily) if row["equity"] is not None and row["index_close"]), None)
    metrics_end = next((i + 1 for i in range(len(daily) - 1, -1, -1) if daily[i]["active"] is not None), 0)
    inputs = analytics.basket_inputs(state, as_of)
    start, history_days, calendar_issue = None, [], None
    end = market_end
    try:
        sessions = calendar_days(cutoff - timedelta(days=21), cutoff)
        if sessions:
            end = sessions[-1]
            start, history_days = window_days(end, lookback)
    except ValueError as error:
        calendar_issue = str(error)
    replay = analytics.history_replay(state, index, history_days, start, end)
    actual_start = (date.fromisoformat(end) - timedelta(days=lookback - 1)).isoformat()
    actual = analytics.actual_window(daily, actual_start, end)
    if calendar_issue:
        replay["issue"] = calendar_issue
    return {
        "benchmark": index, "as_of": as_of, "coverage": coverage, "valued_day": valued["day"] if valued else None,
        "tracked_through": daily[-1]["day"] if daily else None,
        "weights": {"day": weights["day"], "count": len(weights["rows"])} if weights else None,
        "blacklist": {"day": blacklist["day"], "count": len(blacklist["rows"]),
                      "matched": len(inputs["prices"].keys() & inputs["blacklist"].keys())} if blacklist else None,
        "holdings": {"day": anchors[-1]["day"], "count": len(anchors[-1]["rows"]),
                     "cash": anchors[-1]["cash"]} if anchors else None,
        "opening": opening_audit(state, end),
        "trades_count": len(state["trades"]),
        "metrics": {str(window): analytics.metrics(daily[:metrics_end], window) for window in (20, 60)},
        "daily": daily[-120:], "history": replay, "actual": actual, "lookback": lookback,
        "imports": state["recent"],
    }, inputs


def create_app(database=DEFAULT_DB, *, ddb_profile=None, ddb_python=None, wind_python=None,
               profile_endpoint=False, runner=market.run_worker):
    deps = MODULE / ".deps"
    if deps.is_dir() and str(deps) not in sys.path:
        sys.path.append(str(deps))
    app = Flask(__name__)
    fallback_profile, fallback_python = market.connection_defaults()
    app.config.update(
        DATABASE=market.local_path(database), DDB_PROFILE=market.local_path(ddb_profile or fallback_profile),
        DDB_PROFILE_EXPLICIT=ddb_profile is not None, WIND_PYTHON_EXPLICIT=wind_python is not None,
        DDB_PYTHON=str(market.local_path(ddb_python or fallback_python)),
        WIND_PYTHON=str(market.local_path(wind_python or market.console_python())),
        MARKET_RUNNER=runner, PROFILE_ENDPOINT=profile_endpoint,
        DDB_JOBS=DDBJobs(),
        MAX_CONTENT_LENGTH=MAX_FILE + 65536, TRUSTED_HOSTS=["localhost", "127.0.0.1"],
        MAX_FORM_MEMORY_SIZE=512 * 1024,
    )
    store.initialize(app.config["DATABASE"])
    root_database = app.config["DATABASE"]
    shared = market.local_path(root_database.with_name("ddb_quotes.sqlite3"))
    if shared == root_database:
        raise ValueError("篮子数据库请使用与 DDB 共享行情库不同的文件名")
    store.initialize_market_cache(shared)
    app.config["DDB_CACHE"] = shared
    store.merge_legacy_ddb(shared, root_database, "default")
    legacy_dir = root_database.parent / "baskets"
    for identifier in store.basket_cache_ids(root_database):
        try:
            legacy = market.local_path(legacy_dir / (identifier + ".sqlite3"))
            if legacy.parent == legacy_dir:
                store.merge_legacy_ddb(shared, legacy, identifier)
        except (ValueError, sqlite3.Error) as error:
            app.logger.warning("旧篮子 DDB 缓存未复制（%s）", type(error).__name__)

    @app.before_request
    def require_local_ui():
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if request.headers.get("X-Tracking-Request") != "1" or origin not in (None, request.host_url.rstrip("/")):
                abort(403)

    @app.after_request
    def response_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.errorhandler(ValueError)
    def invalid(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(sqlite3.Error)
    def database_error(error):
        app.logger.error("读取账簿或行情失败: %s", error)
        return jsonify(error="账簿或行情库暂时无法读取。请等同步结束后再试，仍失败请核对当前账簿路径。"), 503

    @app.errorhandler(413)
    def too_large(_error):
        if request.endpoint == "save_connection":
            return jsonify(error="连接设置内容过长"), 413
        return jsonify(error="文件超过 12 MB，请删去无关工作表后重试"), 413

    @app.get("/")
    def page():
        database = app.config["DATABASE"]
        return render_template("index.html", api_version=API_VERSION, manage_browser=bool(app.config.get("BROWSER_LIFECYCLE")),
                               baskets=store.list_baskets(database), database=database)

    @app.get("/api/browser-tab")
    def browser_tab():
        lifecycle = app.config.get("BROWSER_LIFECYCLE")
        if lifecycle is None:
            abort(404)
        if (request.headers.get("Origin") not in (None, request.host_url.rstrip("/"))
                or request.headers.get("Sec-Fetch-Site") not in (None, "same-origin")):
            abort(403)
        page_id = secrets.token_hex(16)

        def presence():
            lifecycle.update(page_id, "open")
            try:
                yield "retry: 400\n\n"
                # Renew periodically so other tabs can use the browser's HTTP connection pool.
                for _ in range(8):
                    if lifecycle.exiting.wait(1):
                        return
                    lifecycle.update(page_id, "ping")
                    yield ": connected\n\n"
            finally:
                lifecycle.update(page_id, "close")

        return Response(presence(), mimetype="text/event-stream")

    def revision(path):
        result = []
        for file in (path, path.with_name(path.name + "-wal")):
            try:
                stat = file.stat()
                # Include SQLite's file change counter for same-size, same-timestamp writes.
                counter = None
                if file == path:
                    with file.open("rb") as stream:
                        stream.seek(24)
                        counter = stream.read(4)
                result.append((stat.st_mtime_ns, stat.st_size, counter))
            except FileNotFoundError:
                result.append(None)
        return tuple(result)

    @lru_cache(maxsize=12)
    def dashboard_data(database, index, day, coverage, lookback, ledger_version, quote_version, today):
        return tracking_report(app.config, index, day, coverage, database, lookback)

    @app.get("/api/dashboard")
    def dashboard():
        basket, database = basket_scope(app.config, request.args.get("basket"))
        index = workbooks.symbol(request.args.get("index") or basket["benchmark"], benchmark=True)
        day = request_day(request.args.get("day"))
        coverage = request.args.get("coverage", store.get_preference(database, "coverage"))
        coverage = request_day(coverage) if coverage else ""
        capital = workbooks.number(request.args.get("notional", "100000000"), "名义本金")
        lookback = requested_lookback(request.args.get("lookback") or saved_lookback(database))
        result, inputs = dashboard_data(database, index, day, coverage, lookback, revision(database),
                                        revision(shared), market.china_now().date())
        target = analytics.size_basket(capital, request.args.get("rounded") == "1", **inputs)
        return jsonify(**result, basket=target, api_version=API_VERSION,
                       basket_id=basket["id"], baskets=store.list_baskets(app.config["DATABASE"]),
                       can_archive_baskets=True, ddb_progress=True,
                       **enabled_sources(app.config))

    @app.post("/api/baskets")
    def add_basket():
        payload = request.get_json()
        benchmark = workbooks.symbol(payload.get("index") or DEFAULT_BENCHMARK, benchmark=True)
        return jsonify(store.create_basket(app.config["DATABASE"], payload.get("name"), benchmark)), 201

    @app.post("/api/baskets/archive")
    def remove_basket():
        identifier = request.get_json().get("basket")
        if not isinstance(identifier, str) or not identifier or len(identifier) > 32:
            raise ValueError("请选择要删除的篮子")
        return jsonify(basket_id=store.archive_basket(app.config["DATABASE"], identifier))

    @app.get("/api/connections")
    def connections():
        return jsonify(connection_settings.status(app.config))

    @app.post("/api/connections/<kind>")
    def save_connection(kind):
        if kind not in (*connection_settings.PROFILE_FILENAMES, "wind"):
            abort(404)
        request.max_content_length = 16 * 1024
        connection_settings.save(app.config, kind, request.get_json(silent=True))
        return jsonify(connection_settings.status(app.config))

    @app.post("/api/stop")
    def stop_app():
        callback = app.config.get("STOP_SERVER")
        if callback is None:
            raise ValueError("当前运行环境请从启动终端关闭服务")
        threading.Timer(0.2, callback).start()
        return jsonify(message="应用正在退出，可以关闭这个浏览器标签页")

    @app.post("/api/coverage")
    def save_coverage():
        payload = request.get_json()
        basket, database = basket_scope(app.config, payload.get("basket"))
        value = payload.get("date")
        day = request_day(value) if value else ""
        lookback = requested_lookback(payload.get("lookback") or saved_lookback(database))
        index = workbooks.symbol(payload["index"], benchmark=True) if payload.get("index") else basket["benchmark"]
        store.set_preference(database, "coverage", day)
        store.set_preference(database, "lookback", str(lookback))
        store.set_basket_benchmark(app.config["DATABASE"], basket["id"], index)
        return jsonify(date=day, lookback=lookback)

    @app.get("/api/template/<kind>")
    def download_template(kind):
        return send_file(BytesIO(workbooks.template(kind)), as_attachment=True, download_name=f"{kind}-template.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.post("/api/import/preview")
    def import_preview():
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            raise ValueError("请选择 Excel 文件")
        filename = PurePosixPath(upload.filename.replace("\\", "/")).name[:160]
        kind = request.form.get("kind")
        _, database = basket_scope(app.config, request.form.get("basket"))
        replace = request.form.get("replace_id")
        replace_id = workbooks.number(replace, "导入编号", integer=True, positive=True) if replace else None
        raw = upload.read(MAX_FILE + 1)
        if len(raw) > MAX_FILE:
            abort(413)
        if not raw:
            raise ValueError("文件为空")
        opening = request.form.get("opening", "")
        if opening:
            if kind != "holdings":
                raise ValueError("首仓计划须按持仓导入")
            opening = request_day(opening)
            if not calendar_days(opening, opening):
                raise ValueError("首仓日期应为沪深交易日")
        try:
            document = workbooks.preview(raw, filename, kind, request.form.get("sheet", ""),
                                         request.form.get("unit", "auto"), opening=bool(opening))
        except (BadZipFile, InvalidFileException, KeyError, OSError, EOFError):
            raise ValueError("文件内容不是可读取的 Excel，请重新保存后导入") from None
        except Exception as error:
            if type(error).__module__.split(".")[0] in {"xlrd", "xml", "lxml"}:
                raise ValueError("Excel 内容损坏或加密，请另存为可读取的工作簿") from None
            raise
        token = None
        if opening:
            if document["date"] and document["date"] != opening:
                raise ValueError("首仓日期与持仓表日期不一致")
            document["opening"] = opening
        if not document["errors"] and (kind != "trades" or document["records"] or replace_id is not None):
            token = store.stage(database, kind, filename, document, replace_id)
        records = document["records"]
        return jsonify(**{key: value for key, value in document.items() if key not in ("records", "original")},
                       rows=records[:12], count=len(records), token=token, filename=filename)

    @app.post("/api/import/confirm")
    def import_confirm():
        payload = request.get_json()
        basket, database = basket_scope(app.config, payload.get("basket"))
        kind = payload.get("kind")
        if kind not in workbooks.KINDS or not isinstance(payload.get("token"), str):
            raise ValueError("请先预览导入文件")
        day = workbooks.iso_day(payload["date"]) if kind != "trades" and payload.get("date") else ""
        if kind != "trades" and not day:
            raise ValueError("请填写业务日期或生效日期")
        if kind == "holdings":
            request_day(day)
            if not calendar_days(day, day):
                raise ValueError("持仓日期应为沪深交易日")
        benchmark = workbooks.symbol(payload.get("index"), benchmark=True) if kind == "weights" else ""
        cash = payload.get("cash")
        cash = workbooks.number(cash, "日终现金") if kind == "holdings" and cash not in (None, "") else None
        result = store.commit(database, payload["token"], day, benchmark, cash, kind)
        if result["saved"] and kind == "weights":
            store.set_basket_benchmark(app.config["DATABASE"], basket["id"], benchmark)
        return jsonify(result)

    @app.post("/api/quotes/<source>")
    def market_refresh(source):
        if source not in ("ddb", "wind-live", "wind-close", "wind-history"):
            abort(404)
        payload = request.get_json()
        basket, database = basket_scope(app.config, payload.get("basket"))
        index = workbooks.symbol(payload.get("index") or basket["benchmark"], benchmark=True)
        lookback = requested_lookback(payload.get("lookback") or saved_lookback(database))
        return jsonify(refresh(app.config, index, request_day(payload.get("day")), source,
                               since=payload.get("since", ""), recent=payload.get("recent") is True,
                               database=database, lookback=lookback, allow_vpn=source == "ddb"))

    @app.post("/api/quotes/ddb/jobs")
    @app.post("/api/quotes/wind-history/jobs")
    def start_quote_job():
        payload = request.get_json()
        basket, database = basket_scope(app.config, payload.get("basket"))
        index = workbooks.symbol(payload.get("index") or basket["benchmark"], benchmark=True)
        day = request_day(payload.get("day"))
        wind = request.path.endswith("/wind-history/jobs")
        study = bool(payload.get("study_start"))
        label = basket["name"]
        if study or wind:
            cutoff = min(day, (market.china_now().date() - timedelta(days=1)).isoformat())
            if study:
                start = workbooks.iso_day(payload["study_start"])
                label = "极端回撤 · 仅指数"
                stocks = []
            else:
                start = workbooks.iso_day(payload.get("since"))
                stocks = stock_codes(store.state(database, index, day, include_quotes=False))
                if len(stocks) > 1500:
                    raise ValueError("当前篮子超过 1,500 个证券")
            if start > cutoff:
                raise ValueError("补数起日不能晚于最后可补日期")
            run = partial(sync_history, app.config, database, index, stocks, start, cutoff, wind)
        else:
            lookback = requested_lookback(payload.get("lookback") or saved_lookback(database))
            run = partial(refresh, app.config, index, day, "ddb", database=database, lookback=lookback, allow_vpn=True)
        job = app.config["DDB_JOBS"].start(label, index, run, source="Wind" if wind else "DDB")
        return jsonify(job.snapshot()), 202

    @app.post("/api/quotes/wind-history/jobs/<identifier>/stop")
    def stop_wind_job(identifier):
        job = app.config["DDB_JOBS"].find(identifier)
        if not job or job.source != "Wind":
            abort(404)
        job.cancel.set()
        return jsonify(job.snapshot())

    @lru_cache(maxsize=8)
    def scenario_paths(database, index, as_of, start, ledger_version, quote_version, today):
        days, missing_years = historical_sessions(shared, start, as_of)
        if missing_years:
            raise CalendarNeeded("需要补齐沪市交易日历")
        if not days:
            raise ValueError("区间内没有交易日")
        quotes = analytics.quote_index(cached_closes(app.config, database, index, [], days))
        if as_of == today.isoformat() and ("index", index, as_of) not in quotes:
            as_of = (today - timedelta(days=1)).isoformat()
            days = [day for day in days if day <= as_of]
        if not days:
            raise ValueError("区间内没有已完成的交易日")
        values = [quotes.get(("index", index, day), {}).get("close") for day in days]
        return days, as_of, values

    @app.errorhandler(500)
    def unexpected(error):
        cause = type(error.original_exception).__name__
        label = "极端回撤计算" if request.endpoint == "drawdown_study" else "接口处理"
        return jsonify(error=f"{label}异常（{cause}），请记录篮子、日期和参数并核对后台日志"), 500

    @app.post("/api/drawdown")
    def drawdown_study():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise ValueError("极端回撤请求格式错误，请刷新页面后重试")
        basket, database = basket_scope(app.config, payload.get("basket"))
        index = workbooks.symbol(payload.get("index") or basket["benchmark"], benchmark=True)
        as_of = request_day(payload.get("day"))
        start = workbooks.iso_day(payload.get("start"))
        end = workbooks.iso_day(payload.get("end"))
        threshold = workbooks.number(payload.get("threshold"), "建仓点位", positive=True)
        points = drawdown.parse_percentiles(payload.get("percentiles", list(drawdown.DEFAULT_PERCENTILES)))
        months = payload.get("months")
        if not isinstance(months, list) or not months or len(months) > 12:
            raise ValueError("请设置 1 至 12 个未来窗口")
        horizons = sorted({workbooks.number(value, "未来月数", integer=True, positive=True) for value in months})
        if horizons[-1] > 36:
            raise ValueError("未来窗口须在 1 至 36 个月内")
        if start > end or end > as_of:
            raise ValueError("请检查回看起日、止日和估值日的先后顺序")
        try:
            days, as_of, series = scenario_paths(
                database, index, as_of, start, revision(database), revision(shared), market.china_now().date())
        except CalendarNeeded as error:
            return jsonify(api_version=API_VERSION, benchmark=index, as_of=as_of, calendar_needed=True,
                           missing=[], windows=[], notice=str(error))
        missing = [day for day, value in zip(days, series) if value is None]
        if missing:
            return jsonify(api_version=API_VERSION, benchmark=index, as_of=as_of, expected=len(days), missing=missing, windows=[],
                           notice=f"指数缺 {len(missing)} 个交易日收盘，暂不计算。请补齐回看日线或手动用 Wind 补指数。")
        result = drawdown.study(series, days, end, as_of, threshold, horizons, points)
        if not result["entries"]:
            result["notice"] = "回看期内没有低于建仓点位的收盘，请核对阈值和日期。"
        elif all(not window["samples"] for window in result["windows"]):
            result["notice"] = "样本尚未走完所选未来窗口，请选择更早的日期或较短的窗口。"
        return jsonify(**result, api_version=API_VERSION, benchmark=index, expected=len(days), missing=[], as_of=as_of)

    @app.get("/api/quotes/ddb/jobs/<identifier>")
    def ddb_progress(identifier):
        job = app.config["DDB_JOBS"].find(identifier)
        if job is None:
            abort(404)
        return jsonify(job.snapshot())

    @app.get("/api/quotes/ddb/jobs/<identifier>/missing")
    def missing_ddb_quotes(identifier):
        job = app.config["DDB_JOBS"].find(identifier)
        if job is None:
            abort(404)
        offset = workbooks.number(request.args.get("offset", "0"), "缺口页起始行", integer=True)
        return jsonify(job.missing(offset, 12))

    return app


def main():
    parser = argparse.ArgumentParser(description="指数跟踪误差")
    parser.add_argument("action", nargs="?", default="serve", choices=("serve", "refresh", "ddb-check"))
    parser.add_argument("--database", type=Path, default=DEFAULT_DB)
    parser.add_argument("--ddb-profile", type=Path)
    parser.add_argument("--ddb-python")
    parser.add_argument("--wind-python")
    parser.add_argument("--profile-endpoint", action="store_true", help="按已授权的连接配置端点连接")
    parser.add_argument("--index")
    parser.add_argument("--basket", default="", help="篮子 ID，缺省使用第一个在用篮子")
    parser.add_argument("--lookback", type=int)
    parser.add_argument("--as-of")
    parser.add_argument("--since")
    parser.add_argument("--recent", action="store_true")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    app = create_app(args.database, ddb_profile=args.ddb_profile, ddb_python=args.ddb_python,
                     wind_python=args.wind_python, profile_endpoint=args.profile_endpoint)
    if args.action == "serve":
        from werkzeug.serving import make_server
        with make_server("127.0.0.1", args.port, app, threaded=True) as server:
            lifecycle = BrowserLifecycle(server.shutdown)
            app.config["BROWSER_LIFECYCLE"] = lifecycle
            app.config["STOP_SERVER"] = lifecycle.stop
            app.config["MARKET_RUNNER"] = partial(market.run_worker, owner=lifecycle)
            if args.open:
                threading.Timer(0.4, webbrowser.open, args=(f"http://127.0.0.1:{args.port}/",)).start()
            try:
                server.serve_forever()
            finally:
                lifecycle.stop(shutdown=False)
    else:
        try:
            basket, database = basket_scope(app.config, args.basket)
            lookback = requested_lookback(args.lookback) if args.lookback is not None else saved_lookback(database)
            index = workbooks.symbol(args.index or basket["benchmark"], benchmark=True)
            result = refresh(app.config, index, request_day(args.as_of), "ddb", since=args.since or "",
                             smoke=args.action == "ddb-check", recent=args.recent, database=database, lookback=lookback)
            if args.action == "refresh":
                coverage = store.get_preference(database, "coverage")
                summary = report(app.config, index, request_day(args.as_of), coverage, 0, False,
                                 database=database, lookback=lookback)
                result.update(valued_day=summary["valued_day"], metrics=summary["metrics"],
                              actual={key: value for key, value in summary["actual"].items() if key != "daily"},
                              history={key: value for key, value in summary["history"].items()
                                       if key not in ("daily", "weights")})
        except ValueError as error:
            parser.exit(1, f"{error}\n")
        import json
        print(json.dumps(result, ensure_ascii=False, indent=2))
