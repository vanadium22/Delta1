"""Work Automation entry point for the OCI account and index tracking report."""
import argparse
from collections import Counter
from datetime import date, timedelta
import hashlib
import html
import json
from math import fsum, isfinite
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE / ".deps"))
from index_tracking_error import analytics, app, connection_settings, market, oci_account, store, workbooks
from dashboard import app_config
from dashboard.marketdata import ddb_vpn
from dashboard.marketdata.ddb_connection import app_endpoint
from index_futures_basis.recent_brief.work_automation import find_work_automation

INDEX = "000300.SH"
BOOK = HERE / "runtime/oci-opening.json"


def opening(path):
    positions = Counter()
    amounts = []
    executions = Counter()
    dates = set()
    with workbooks.workbook(path.read_bytes(), path.name) as (names, read):
        rows = iter(read(names[0]))
        header = [str(cell[0]).strip() for cell in next(rows)]
        required = "发生日期 组合名称 证券代码 委托方向 成交数量 成交金额".split()
        if any(header.count(k) != 1 for k in required):
            raise ValueError("请选择综合信息查询的成交回报原表")
        for line, row in enumerate(rows, 2):
            values = {k: row[header.index(k)][0] for k in required}
            if not any(values.values()):
                continue
            if any(row[header.index(k)][2] for k in required):
                raise ValueError(f"第 {line} 行含公式")
            if not any(values[k] for k in required[:4]):
                if (values["成交数量"] != sum(positions.values()) or
                        abs(float(values["成交金额"]) - sum(amounts)) > .005):
                    raise ValueError("流水合计与明细不符")
                continue
            if values["组合名称"] != "OCI-沪深300" or values["委托方向"] != "买入":
                raise ValueError(f"第 {line} 行不是目标组合买入记录")
            dates.add(workbooks.iso_day(values["发生日期"]))
            code = workbooks.symbol(values["证券代码"])
            positions[code] += workbooks.number(values["成交数量"], "数量", positive=True, integer=True)
            amounts.append(workbooks.number(values["成交金额"], "金额", positive=True))
            if "成交时间" in header:
                stamp = oci_account.execution_time(workbooks.iso_day(values["发生日期"]), row[header.index("成交时间")][0])
                if stamp:
                    executions[stamp] += amounts[-1]
    if len(dates) != 1:
        raise ValueError("需要单日建仓流水")
    book = dict(day=dates.pop(), positions=dict(positions), cost=round(fsum(amounts), 2))
    if executions and abs(fsum(executions.values()) - book["cost"]) < .005:
        book["executions"] = dict(executions)
    return book


def register(path, tasks, target=BOOK):
    book = opening(market.local_path(path))
    target.parent.mkdir(exist_ok=True)
    if target.exists() and json.loads(target.read_text(encoding="utf8")) != book:
        raise ValueError("已有不同建仓记录，未覆盖")
    if not target.exists():
        with target.open("x", encoding="utf8") as out:
            json.dump(book, out)
    for task in tasks.tasks():
        if Path(task["program"]).resolve() == Path(__file__).resolve():
            return task
    return tasks.save(dict(name="OCI 沪深300 跟踪误差日报", enabled=True,
                           program=str(Path(__file__).resolve()), cwd=str(HERE.parent),
                           interpreter=sys.executable, arguments=[], result_mail="queue",
                           schedule=dict(type="weekdays", time="09:10")))


def vpn_files(config):
    shared = market.ROOT.parent.parent / "project/dolphindb_data/localsetting"
    profile = market.local_path(shared / "sslvpn.json")
    trust = market.local_path(shared / "sslvpn.trust.local.json")
    if profile.is_file() and trust.is_file():
        return profile, trust
    saved = connection_settings.profile_path(config, "vpn")
    if saved.is_file():
        return saved, saved
    local = market.local_path(market.ROOT / "dashboard/localsetting/app")
    settings = connection_settings.read_profile(local / "native.json")
    fallback = app_config.vpn_profile(settings, local)
    return market.local_path(fallback["config"]), market.local_path(fallback["trust"])


def vpn_runner(config):
    runner = config["MARKET_RUNNER"]

    def run(python, mode, args, **kwargs):
        if mode != "ddb":
            raise ValueError("跟踪日报仅允许 DDB 行情")
        saved = connection_settings.read_profile(market.local_path(args["profile"]))
        endpoint = saved if args["profile_endpoint"] else app_endpoint({})
        if not endpoint.get("host") or not endpoint.get("port"):
            raise ValueError("请在跟踪误差连接设置核对 DDB 地址")
        target = dict(host=endpoint["host"], port=int(endpoint["port"]),
                      enable_ssl=saved.get("enable_ssl", True))
        try:
            ddb_vpn.ensure_connected(target, *vpn_files(config))
        except ddb_vpn.VPNError as error:
            if error.code == "configuration":
                raise ValueError("默认 JC VPN 配置或证书未就绪，请核对公司配置或先手动登录 JC VPN") from None
            raise ValueError("JC VPN：" + ddb_vpn.message(error)) from None
        return runner(python, mode, args, **kwargs)

    return run


def opening_index(config, day, amounts):
    if not amounts:
        return None
    args = app.ddb_arguments(config, INDEX, [], [day], False)
    try:
        prices = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb", dict(args, execution_times=sorted(amounts)))
        if not isinstance(prices, dict) or prices.keys() != amounts.keys():
            return None
        if any(not isfinite(price) or price <= 0 for price in prices.values()):
            return None
        # Buy benchmark units with the same cash at each fill.
        return fsum(amounts.values()) / fsum(amounts[t] / prices[t] for t in amounts)
    except (ValueError, OSError, TypeError, ArithmeticError):
        return None


def actual_series(book, daily):
    if not daily:
        return [], ""
    first = daily[0]
    anchor = book.get("opening_index") or first.get("index_close")
    if not anchor:
        return [], "建仓时点和建仓日指数收盘均缺失，累计比较待补。"
    source = ("按建仓各笔成交金额和同时点指数换算" if book.get("opening_index")
              else "实际成交时点或对应行情不完整，回退至建仓日收盘")
    note = f"沪深300 基准 {anchor:,.4f} 点（{source}）。组合从实际成交成本起算，含建仓日收益。"
    if any(row["equity"] is None or not row["index_close"] for row in daily):
        return [], note
    return [[row["equity"] / book["cost"] - 1, row["index_close"] / anchor - 1] for row in daily], note


def download(book, now, config, *, collect=None, refresh=False):
    config = dict(config, MARKET_RUNNER=vpn_runner(config))
    end = (now.date() - timedelta(days=1)).isoformat()
    start = book["day"]
    if start > now.date().isoformat():
        raise ValueError("建仓日不能晚于运行日")
    lower = min(start, (date.fromisoformat(end) - timedelta(days=400)).isoformat())
    try:
        days = app.calendar_days(lower, end)
    except ValueError:
        args = app.ddb_arguments(config, INDEX, [], [lower, end], False)
        days = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb",
                                      dict(args, calendar_only=True))
    if (not days or (start <= end and start not in days) or days != sorted(set(days)) or days[-1] > end
            or any(date.fromisoformat(d).weekday() >= 5 for d in days)
            or (date.fromisoformat(end) - date.fromisoformat(days[-1])).days > 12):
        raise ValueError("请核实建仓日和沪市交易日历")
    # Keep a buffer before the rolling year for delayed sessions.
    if collect is not None:
        accounts, warnings = collect(book, days)
        book = dict(book, accounts=accounts, warnings=warnings)
        if accounts:
            book["positions"] = accounts[max(accounts)]["positions"]
        print(f"目标交易日 {days[-1]}，已核验账户日报 {len(accounts)} 份", flush=True)
        for warning in warnings:
            print(warning, flush=True)
    stocks = sorted(book["positions"])
    try:
        app.sync_ddb(config, INDEX, stocks, days, force=refresh, allow_vpn=False, job=None)
    except (ValueError, OSError) as error:
        if not book.get("accounts"):
            raise
        book["warnings"].append("DDB 补数未完成，使用已核验日报与本地行情，缺项待补。")
        print(f"DDB 补数未完成：{error}", flush=True)
    quotes = store.market_quotes(config["DDB_CACHE"], INDEX, stocks, days[-1],
                                 start=days[0], ddb=True, prior=True)
    if collect is not None:
        opening_day = book["accounts"].get(start)
        if opening_day:
            fills = opening_day.get("executions") or book.get("executions")
            book["opening_index"] = opening_index(config, start, fills)
        return book, days, quotes
    return days, quotes


def metric_card(label, value, context, details, *, tracking=False):
    color = "#163F73"
    if value is None:
        text, color = "待更新", "#63758A"
    elif tracking:
        text = f"{value:.3%}"
    else:
        text = f"{value:+.3%}" if value else "0.000%"
        if value:
            color = "#BB3038" if value > 0 else "#08734F"
    note = "<br>".join(html.escape(line) for line in details)
    return (f'<td width="33%" valign="top" bgcolor="#F2F6FB" '
            f'style="padding:15px 12px;border-top:4px solid {color};color:#243C57">'
            f'<strong style="font-size:16px">{html.escape(label)}</strong>'
            f'<div style="font-size:30px;line-height:46px;font-weight:bold;color:{color}">{text}</div>'
            f'<div style="font-size:13px;color:#50647C">{html.escape(context)}</div>'
            f'<div style="font-size:13px;line-height:21px;padding-top:8px">{note}</div></td>')


def summary_html(book, end, target, daily, replay, notes, images=""):
    last = daily[-1] if daily else None
    cumulative = last["equity"] / book["cost"] - 1 if last and last["equity"] is not None else None
    series, _ = actual_series(book, daily)
    comparison = ["沪深300及超额待更新"]
    if series:
        portfolio, index = series[-1]
        comparison = [f"沪深300 {index:+.3%}", f"累计超额 {portfolio-index:+.3%}"]
    # A stale close may value the basket but is never the previous session's return.
    previous = last if last and last["day"] == target and last.get("portfolio") is not None else None
    day_details = ([f"沪深300 {previous['benchmark']:+.3%}", f"超额 {previous['active']:+.3%}"]
                   if previous and previous["active"] is not None else
                   ["成交至收盘" if previous and target == book["day"] else "等待相邻交易日收盘", "沪深300及超额待更新"])
    cards = [
        metric_card("年化跟踪误差", replay.get("te"), "近 365 个自然日 · 历史模拟",
                    ["最新收盘固定权重", f"有效样本 {replay.get('samples', 0)} 日"], tracking=True),
        metric_card("实盘累计收益", cumulative, "自成交起 · 未计费用", comparison),
        metric_card("上一交易日收益", previous["portfolio"] if previous else None,
                    target or "交易日待确认", day_details),
    ]
    header = f"OCI 沪深300　｜　{len(book['positions'])} 只　｜　" + (f"数据截至 {end}" if end else "暂无有效收盘")
    account = book.get("accounts", {}).get(end)
    account_html = oci_account.cards(account) if account else ""
    note = "<br>".join(map(html.escape, notes))
    return ('<div style="font-family:Microsoft YaHei,Arial,sans-serif;color:#233A55;max-width:780px">'
            f'<h2 style="font-size:19px">{html.escape(header)}</h2>'
            '<table role="presentation" width="100%" cellspacing="5" cellpadding="0" border="0">'
            '<tr>' + "".join(cards) + '</tr></table>' + account_html + images +
            f'<p style="font-size:13px;line-height:22px;color:#50647C">{note}</p></div>')


def pending(book, now, recipient, reason):
    body = (f"建仓日 {book['day']} ｜ {len(book['positions'])} 只股票。{reason}。"
            "实盘收益和历史年化跟踪误差暂缺，后续运行自动补数。")
    mail = dict(to=[recipient], subject=f"OCI 沪深300 跟踪误差日报 {now.date()}（缺数据）",
                body=body, html_body=summary_html(book, None, None, [], {}, [body]), attachments=[])
    return dict(delivery_key=f"oci-{now.date()}-pending", mail=mail)


def report(book, days, quotes, now, recipient, folder):
    if not days:
        return pending(book, now, recipient, "仅统计前一日及以前的收盘，暂无历史日线")
    snapshot = dict(day=book["day"], cash=0, rows=[
        dict(symbol=k, quantity=v) for k, v in book["positions"].items()])
    state = dict(snapshots=[snapshot], trades=[], indexed_quotes=analytics.quote_index(quotes))
    target = days[-1]
    actual_days = [d for d in days if d >= book["day"]]
    accounts = book.get("accounts")
    if accounts is not None:
        differences = 0
        latest = max(accounts, default=None)
        for day, account in accounts.items():
            for code, close in account["prices"].items():
                key = ("stock", code, day)
                prior = state["indexed_quotes"].get(key, {})
                if day == latest and prior and abs(prior["close"] - close) > .005:
                    differences += 1
                state["indexed_quotes"][key] = dict(prior, close=close, source="OCI 账户日报")
        rows = oci_account.returns(actual_days, accounts, state["indexed_quotes"], INDEX, book["cost"])
    else:
        rows = analytics.simulation(state, INDEX, actual_days, None)
    valid = [r for r in rows if r["equity"] is not None and r["index_close"]]
    if accounts:
        if rows and rows[0]["portfolio"] is not None and rows[0]["index_close"]:
            first = rows[0]
            anchor = book.get("opening_index") or first["index_close"]
            first["benchmark"] = first["index_close"] / anchor - 1
            first["active"] = first["portfolio"] - first["benchmark"]
        end = max(accounts)
        snapshot["day"] = end
    elif valid:
        end = valid[-1]["day"]
    else:
        # Value today's quantities on a prior close only for simulated weights.
        indexed = state["indexed_quotes"]
        observed, latest = analytics.stock_observations(indexed, days[0])
        end = None
        for day in days:
            if day >= book["day"]:
                break
            if ("index", INDEX, day) in indexed:
                _, _, missing, _ = analytics.valuation_marks(observed[day], latest, book["positions"])
                if not missing:
                    end = day
            latest.update((code, q["close"]) for code, q in observed[day].items())
        if end is None:
            return pending(book, now, recipient, f"截至 {target} 暂无可用的组合与指数收盘。" + "；".join(book.get("warnings", [])))
    window = (date.fromisoformat(end) - timedelta(days=364)).isoformat()
    prior = [d for d in days if d < window]
    replay_days = [d for d in days if prior and prior[-1] <= d <= end]
    replay = analytics.history_replay(state, INDEX, replay_days, window, end)
    daily = [r for r in rows if r["day"] <= end]
    days = [r["day"] for r in daily]
    notes = [f"建仓日 {book['day']} ｜ 模拟权重按 {end} 收盘计算 ｜ {len(book['positions'])} 只"]
    if end != target:
        notes.append(f"{target} 缺数据，已回退至 {end}。")
    notes.extend(book.get("warnings", []))
    series, basis_note = actual_series(book, daily)
    complete = bool(series)
    metrics = []
    if daily:
        last = daily[-1]
        notes.append(basis_note)
        if last["equity"] is None:
            metrics.append("账户日报不连续，累计投资收益待补。")
        else:
            metrics.append(f"自成交以来组合收益 {last['equity']/book['cost']-1:+.3%}（按成交金额，未计费用）")
        if not complete:
            notes.append("实盘区间缺数据，暂不展示连续收益曲线和累计超额。")
        else:
            portfolio, index = series[-1]
            metrics.append(f"建仓以来组合 {portfolio:+.3%} ｜ 沪深300 {index:+.3%} ｜ 累计超额 {portfolio-index:+.3%}")
            if len(days) > 1:
                notes.append(f"建仓日成交至收盘 {series[0][0]:+.3%}")
                metrics.append(f"{end} 当日组合 {last['portfolio']:+.3%} ｜ 沪深300 {last['benchmark']:+.3%} ｜ 超额 {last['active']:+.3%}")
        if accounts:
            prior = accounts.get(days[-2]) if len(days) > 1 else {"positions": {}}
            account = accounts[end]
            if differences:
                notes.append(f"{differences} 只收盘价与 DDB 相差超过 0.005 元，采用账户日报，请复核。")
            missing_prices = len(account["positions"]) - len(account["prices"])
            if missing_prices:
                notes.append(f"{missing_prices} 只缺少日报收盘价，回放按 DDB 和原缺价规则处理。")
            details = oci_account.describe(account, prior)
            metrics.extend(details[:3])
            notes.extend(details[3:])
            notes.append("投资收益按持仓盈亏计算，剔除资金成本及出借分成。账户经营按总表单列。")
            if not last["index_close"]:
                notes.append("指数收盘待补，暂不展示对应超额收益。")
        else:
            stats = analytics.window_statistics(daily[1:])
            notes.append(f"实盘按建仓股数续持，估算 {stats['estimated_days']} 日，其中沿用前收 {stats['carry_days']} 日。")
        if last["issues"]:
            notes.append("；".join(last["issues"]))
    te = "缺数据" if replay["te"] is None else f"{replay['te']:.3%}"
    metrics.insert(0, f"历史年化跟踪误差 {te} ｜ 近365自然日，最新收盘固定权重模拟，"
                    f"有效 {replay['samples']}/{replay['days']} 日")
    estimated = sum(bool(r["carried"] or r["zero_return"]) for r in replay["daily"])
    if estimated:
        notes.append(f"历史模拟有 {estimated} 日含前收沿用或缺价零贡献估算。")
    if replay.get("issue"):
        notes.append(replay["issue"])
    attachments = []

    def chart(name, dates, values):
        image = folder.resolve() / f"oci-{name}.png"
        payload = dict(days=dates, series=values, path=str(image), history=name == "history")
        script = (HERE / "oci_chart.ps1").read_text(encoding="utf8")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       input=json.dumps(payload).encode("ascii"), check=True, timeout=45)
        data = image.read_bytes()
        attachments.append(dict(path=str(image), sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                                content_id=name+"@oci", content_type="image/png", also_attach=True))

    if complete and len(daily) >= 2:
        chart("returns", days, series)
    if replay["te"] is not None and not replay["fund_gaps"]:
        values = [[0, 0]]
        for row in replay["daily"]:
            values.append([(1 + prev) * (1 + row[key]) - 1
                           for prev, key in zip(values[-1], ("portfolio", "benchmark"))])
        chart("history", replay_days, values)
    images = "".join(f'<p><img width="780" style="width:100%;max-width:780px;height:auto" src="cid:{a["content_id"]}"></p>' for a in attachments)
    body = "\n".join(metrics + notes)
    title = f"OCI 沪深300 跟踪误差日报 {end}" if daily else f"OCI 沪深300 历史模拟 {now.date()}（截至 {end}）"
    mail = dict(to=[recipient], subject=title + ("（回退）" if end != target else ""), body=body,
                html_body=summary_html(book, end, target, daily, replay, notes, images),
                attachments=attachments)
    return dict(delivery_key=f"oci-{now.date()}-{end}", mail=mail)


def save_preview(mail, folder):
    markup = mail["html_body"]
    for item in mail["attachments"]:
        markup = markup.replace("cid:" + item["content_id"], Path(item["path"]).name)
    path = folder / "report.html"
    path.write_text('<meta charset="utf-8">' + markup, encoding="utf8")
    return path


def main():
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--register", type=Path)
    action.add_argument("--wa-output", type=Path)
    action.add_argument("--verify-account", type=date.fromisoformat, help="只核验指定日期公盘日报，不入队")
    action.add_argument("--preview", action="store_true", help="按定时口径生成本地 HTML，不入队")
    args = parser.parse_args()
    if not args.verify_account and not args.preview:
        root = find_work_automation(HERE)
        sys.path.insert(0, str(root))
        from mail_app.store import Store
        from mail_app.work import WorkTasks
        service = Store(root)
        recipient = service.settings()["address"]
        if args.register:
            task = register(args.register, WorkTasks(service))
            print(task["name"], task["schedule"], task["enabled"], task["result_mail"], recipient)
            return
    book = json.loads(BOOK.read_text(encoding="utf8"))
    if args.verify_account:
        day = args.verify_account.isoformat()
        account = oci_account.read_day(day, book)
        print(f"核验通过 {day} ｜ {len(account['positions'])} 只 ｜ 持仓成本 {account['cost']:,.2f} 元")
        print("\n".join(oci_account.describe(account, None, verification=True)))
        if day == book["day"]:
            print(f"建仓投资收益 {account['pnl'] / book['cost']:+.4%}")
        return
    now = market.china_now()
    book, days, quotes = download(book, now, app.create_app().config, collect=oci_account.collect)
    if args.preview:
        folder = BOOK.parent / "oci-preview"
        folder.mkdir(exist_ok=True)
        mail = report(book, days, quotes, now, "preview@example.invalid", folder)["mail"]
        path = save_preview(mail, folder)
        print(mail["body"], path, sep="\n")
        return
    output = args.wa_output
    result = report(book, days, quotes, now, recipient, output.parent)
    output.write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")


if __name__ == "__main__":
    main()
