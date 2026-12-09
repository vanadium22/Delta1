"""Local browser application and repeatable DDB refresh entry point."""

import argparse
from datetime import date, time, timedelta
from io import BytesIO
from pathlib import Path, PurePosixPath
import sys
import threading
import webbrowser
from zipfile import BadZipFile

from flask import Flask, abort, jsonify, render_template, request, send_file
from openpyxl.utils.exceptions import InvalidFileException

from . import analytics, connection_settings, market, store, workbooks


MODULE = Path(__file__).resolve().parent
DEFAULT_DB = MODULE / "runtime/portfolio.sqlite3"
DEFAULT_BENCHMARK = "000300.SH"
MAX_FILE = 12 * 1024 * 1024


def calendar_days(start, end):
    from dashboard.backtest.calendar import verified_days
    try:
        return verified_days(start, end)
    except ValueError:
        raise ValueError("所选区间有尚未核验的交易日历年份") from None


def enabled_sources(config):
    profile, _, _ = connection_settings.active_ddb(config)
    return {"ddb_configured": profile.is_file(), "today": market.china_now().date().isoformat()}


def request_day(value):
    today = market.china_now().date().isoformat()
    result = workbooks.iso_day(value) if value else today
    if result > today:
        raise ValueError("估值日期不能晚于今天")
    return result


def stock_codes(data):
    result = {row["symbol"] for row in (data["weights"] or {"rows": []})["rows"]}
    result.update(row["symbol"] for anchor in data["snapshots"] for row in anchor["rows"] if row["quantity"])
    result.update(row["symbol"] for row in data["trades"])
    return sorted(result)


def refresh(config, index, as_of, source, *, since="", smoke=False, recent=False):
    today = market.china_now()
    today_text = today.date().isoformat()
    snapshot = store.state(config["DATABASE"], index, as_of)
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
    elif smoke or recent or not snapshot["snapshots"]:
        start = (end - timedelta(days=8)).isoformat()
    else:
        start = max(snapshot["snapshots"][0]["day"], (end - timedelta(days=365)).isoformat())
    if (end - date.fromisoformat(start)).days > 366 or start > cutoff:
        raise ValueError("行情同步区间无效。单次请选择不超过 366 天的日期范围。")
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
    arguments = {"benchmark": index, "stocks": stocks, "days": days}
    if source == "ddb":
        profile, own_endpoint, _ = connection_settings.active_ddb(config)
        arguments.update(profile=str(profile), profile_endpoint=own_endpoint)
        rows = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb", arguments)
    else:
        mode = source.removeprefix("wind-")
        rows = config["MARKET_RUNNER"](config["WIND_PYTHON"], mode, arguments)
    if not rows:
        raise ValueError("行情源未返回有效开收盘。已保留既有行情。")
    if not smoke:
        store.store_quotes(config["DATABASE"], rows)
    sources = sorted({row["source"] for row in rows})
    index_rows = sum(row["asset"] == "index" for row in rows)
    if smoke and index_rows in (0, len(rows)):
        raise ValueError(f"DDB 已连接，指数日线 {index_rows} 条，股票日线 {len(rows) - index_rows} 条。请核对缺项源表。")
    covered = {(row["asset"], row["symbol"], row["day"]) for row in rows}
    expected = len(days) * (len(stocks) + 1)
    return {"count": len(rows), "index_rows": index_rows, "stock_rows": len(rows) - index_rows,
            "through": max(row["day"] for row in rows), "expected": expected, "covered": len(covered),
            "sources": sources, "checked": smoke, "sample": rows if smoke else []}


def report(config, index, as_of, coverage, notional, rounded):
    state = store.state(config["DATABASE"], index, as_of)
    if state["snapshots"]:
        start = state["snapshots"][0]["day"]
        market_end = as_of
        current = market.china_now().date()
        if as_of == current.isoformat() and not any(
            row["day"] == as_of and row["asset"] == "index" and row["source"] != "Wind 实时"
            for row in state["quotes"]
        ):
            market_end = (current - timedelta(days=1)).isoformat()
        days = calendar_days(start, market_end) if start <= market_end else []
        daily = analytics.simulation(state, index, days, coverage)
    else:
        daily = []
    weights = state["weights"]
    blacklist = state["blacklist"]
    anchors = state["snapshots"]
    valued = next((row for row in reversed(daily) if row["equity"] is not None and row["index_close"]), None)
    metrics_end = next((i + 1 for i in range(len(daily) - 1, -1, -1) if daily[i]["active"] is not None), 0)
    target = analytics.basket(state, notional, as_of, rounded=rounded)
    return {
        "benchmark": index, "as_of": as_of, "coverage": coverage, "valued_day": valued["day"] if valued else None,
        "tracked_through": daily[-1]["day"] if daily else None,
        "weights": {"day": weights["day"], "count": len(weights["rows"])} if weights else None,
        "blacklist": {"day": blacklist["day"], "count": len(blacklist["rows"]),
                      "matched": sum(row["blocked"] for row in target["rows"])} if blacklist else None,
        "holdings": {"day": anchors[-1]["day"], "count": len(anchors[-1]["rows"]),
                     "cash": anchors[-1]["cash"]} if anchors else None,
        "trades_count": len(state["trades"]),
        "metrics": {str(window): analytics.metrics(daily[:metrics_end], window) for window in (20, 60)},
        "daily": daily[-120:], "basket": target, "imports": state["recent"],
    }


def create_app(database=DEFAULT_DB, *, ddb_profile=None, ddb_python=None, wind_python=None,
               profile_endpoint=False, runner=market.run_worker):
    deps = MODULE / ".deps"
    if deps.is_dir() and str(deps) not in sys.path:
        sys.path.append(str(deps))
    app = Flask(__name__)
    fallback_profile, fallback_python = market.connection_defaults()
    app.config.update(
        DATABASE=market.local_path(database), DDB_PROFILE=market.local_path(ddb_profile or fallback_profile),
        DDB_PROFILE_EXPLICIT=ddb_profile is not None,
        DDB_PYTHON=str(market.local_path(ddb_python or fallback_python)),
        WIND_PYTHON=str(market.local_path(wind_python or sys.executable)),
        MARKET_RUNNER=runner, PROFILE_ENDPOINT=profile_endpoint,
        MAX_CONTENT_LENGTH=MAX_FILE + 65536, TRUSTED_HOSTS=["localhost", "127.0.0.1"],
        MAX_FORM_MEMORY_SIZE=512 * 1024,
    )
    store.initialize(app.config["DATABASE"])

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

    @app.errorhandler(413)
    def too_large(_error):
        if request.endpoint == "save_connection":
            return jsonify(error="连接设置内容过长"), 413
        return jsonify(error="文件超过 12 MB，请删去无关工作表后重试"), 413

    @app.get("/")
    def page():
        return render_template("index.html")

    @app.get("/api/dashboard")
    def dashboard():
        index = workbooks.symbol(request.args.get("index") or DEFAULT_BENCHMARK, benchmark=True)
        day = request_day(request.args.get("day"))
        coverage = request.args.get("coverage", store.get_preference(app.config["DATABASE"], "coverage"))
        coverage = request_day(coverage) if coverage else ""
        capital = workbooks.number(request.args.get("notional", "100000000"), "名义本金")
        return jsonify(**report(app.config, index, day, coverage, capital,
                                request.args.get("rounded") == "1"), **enabled_sources(app.config))

    @app.get("/api/connections")
    def connections():
        return jsonify(connection_settings.status(app.config))

    @app.post("/api/connections/<kind>")
    def save_connection(kind):
        if kind not in connection_settings.PROFILE_FILENAMES:
            abort(404)
        request.max_content_length = 16 * 1024
        connection_settings.save(app.config, kind, request.get_json(silent=True))
        return jsonify(connection_settings.status(app.config))

    @app.post("/api/coverage")
    def save_coverage():
        value = request.get_json().get("date")
        day = request_day(value) if value else ""
        store.set_preference(app.config["DATABASE"], "coverage", day)
        return jsonify(date=day)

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
        raw = upload.read(MAX_FILE + 1)
        if len(raw) > MAX_FILE:
            abort(413)
        if not raw:
            raise ValueError("文件为空")
        try:
            document = workbooks.preview(raw, filename, kind, request.form.get("sheet", ""),
                                         request.form.get("unit", "auto"))
        except (BadZipFile, InvalidFileException, KeyError, OSError, EOFError):
            raise ValueError("文件内容不是可读取的 Excel，请重新保存后导入") from None
        except Exception as error:
            if type(error).__module__.split(".")[0] in {"xlrd", "xml", "lxml"}:
                raise ValueError("Excel 内容损坏或加密，请另存为可读取的工作簿") from None
            raise
        token = None
        records = document["records"]
        if not document["errors"]:
            token = store.stage(app.config["DATABASE"], kind, filename, document)
        return jsonify(**{key: value for key, value in document.items() if key != "records"},
                       rows=records[:12], count=len(records), token=token, filename=filename)

    @app.post("/api/import/confirm")
    def import_confirm():
        payload = request.get_json()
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
        return jsonify(store.commit(app.config["DATABASE"], payload["token"], day, benchmark, cash, kind))

    @app.post("/api/quotes/<source>")
    def market_refresh(source):
        if source not in ("ddb", "wind-live", "wind-close", "wind-history"):
            abort(404)
        payload = request.get_json()
        index = workbooks.symbol(payload.get("index") or DEFAULT_BENCHMARK, benchmark=True)
        return jsonify(refresh(app.config, index, request_day(payload.get("day")), source,
                               since=payload.get("since", ""), recent=payload.get("recent") is True))

    return app


def main():
    parser = argparse.ArgumentParser(description="指数跟踪误差")
    parser.add_argument("action", nargs="?", default="serve", choices=("serve", "refresh", "ddb-check"))
    parser.add_argument("--database", type=Path, default=DEFAULT_DB)
    parser.add_argument("--ddb-profile", type=Path)
    parser.add_argument("--ddb-python")
    parser.add_argument("--wind-python")
    parser.add_argument("--profile-endpoint", action="store_true", help="按已授权的连接配置端点连接")
    parser.add_argument("--index", default=DEFAULT_BENCHMARK)
    parser.add_argument("--as-of")
    parser.add_argument("--since")
    parser.add_argument("--recent", action="store_true")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    app = create_app(args.database, ddb_profile=args.ddb_profile, ddb_python=args.ddb_python,
                     wind_python=args.wind_python, profile_endpoint=args.profile_endpoint)
    if args.action == "serve":
        if args.open:
            threading.Timer(0.75, webbrowser.open, args=(f"http://127.0.0.1:{args.port}/",)).start()
        app.run("127.0.0.1", args.port, debug=False, use_reloader=False)
    else:
        try:
            result = refresh(app.config, workbooks.symbol(args.index, benchmark=True), request_day(args.as_of),
                             "ddb", since=args.since or "", smoke=args.action == "ddb-check", recent=args.recent)
            if args.action == "refresh":
                coverage = store.get_preference(app.config["DATABASE"], "coverage")
                summary = report(app.config, workbooks.symbol(args.index, benchmark=True),
                                 request_day(args.as_of), coverage, 0, False)
                result.update(valued_day=summary["valued_day"], metrics=summary["metrics"])
        except ValueError as error:
            parser.exit(1, f"{error}\n")
        import json
        print(json.dumps(result, ensure_ascii=False, indent=2))
