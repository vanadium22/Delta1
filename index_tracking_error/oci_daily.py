"""Work Automation entry point for a buy-and-hold execution basket."""
import argparse
from collections import Counter
from datetime import date, timedelta
import hashlib
import html
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE / ".deps"))
from index_tracking_error import analytics, app, connection_settings, market, store, workbooks
from dashboard import app_config
from dashboard.marketdata import ddb_vpn
from dashboard.marketdata.ddb_connection import app_endpoint
from index_futures_basis.recent_brief.work_automation import find_work_automation

INDEX = "000300.SH"
BOOK = HERE / "runtime/oci-opening.json"


def opening(path):
    positions = Counter()
    amounts = []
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
    if len(dates) != 1:
        raise ValueError("需要单日建仓流水")
    return dict(day=dates.pop(), positions=dict(positions), cost=round(sum(amounts), 2))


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


def download(book, now, config):
    config = dict(config, MARKET_RUNNER=vpn_runner(config))
    end = (now.date() - timedelta(days=1)).isoformat()
    start = book["day"]
    if end < start:
        return [], []
    lower = min(start, (date.fromisoformat(end) - timedelta(days=400)).isoformat())
    try:
        days = app.calendar_days(lower, end)
    except ValueError:
        args = app.ddb_arguments(config, INDEX, [], [lower, end], False)
        days = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb",
                                      dict(args, calendar_only=True))
    if (not days or start not in days or days != sorted(set(days)) or days[-1] > end
            or any(date.fromisoformat(d).weekday() >= 5 for d in days)
            or (date.fromisoformat(end) - date.fromisoformat(days[-1])).days > 12):
        raise ValueError("请核实建仓日和沪市交易日历")
    # Keep a buffer before the rolling year for delayed sessions.
    stocks = sorted(book["positions"])
    app.sync_ddb(config, INDEX, stocks, days, force=False, allow_vpn=False, job=None)
    quotes = store.market_quotes(config["DDB_CACHE"], INDEX, stocks, days[-1],
                                 start=days[0], ddb=True, prior=True)
    return days, quotes


def pending(book, now, recipient, reason):
    body = (f"建仓日 {book['day']} ｜ {len(book['positions'])} 只股票。{reason}。"
            "实盘收益和历史年化跟踪误差暂缺，后续运行自动补数。")
    mail = dict(to=[recipient], subject=f"OCI 沪深300 跟踪误差日报 {now.date()}（缺数据）",
                body=body, attachments=[])
    return dict(delivery_key=f"oci-{now.date()}-pending", mail=mail)


def report(book, days, quotes, now, recipient, folder):
    if not days:
        return pending(book, now, recipient, "仅统计前一日及以前的收盘，尚无建仓后日线")
    snapshot = dict(day=book["day"], cash=0, rows=[
        dict(symbol=k, quantity=v) for k, v in book["positions"].items()])
    state = dict(snapshots=[snapshot], trades=[], indexed_quotes=analytics.quote_index(quotes))
    target = days[-1]
    rows = analytics.simulation(state, INDEX, days[days.index(book["day"]):], None)
    valid = [r for r in rows if r["equity"] is not None and r["index_close"]]
    if not valid:
        return pending(book, now, recipient, f"截至 {target} 暂无可用的组合与指数收盘")
    end = valid[-1]["day"]
    window = (date.fromisoformat(end) - timedelta(days=364)).isoformat()
    prior = [d for d in days if d < window]
    replay_days = [d for d in days if prior and prior[-1] <= d <= end]
    replay = analytics.history_replay(state, INDEX, replay_days, window, end)
    daily = [r for r in rows if r["day"] <= end]
    days = [r["day"] for r in daily]
    base = daily[0]
    last = daily[-1]
    stats = analytics.window_statistics(daily[1:])
    lines = [f"估值截至 {end} ｜ DDB 收盘 ｜ {len(book['positions'])} 只",
             f"自成交以来组合收益 {last['equity']/book['cost']-1:+.3%}（按成交金额，未计费用）"]
    if end != target:
        lines.append(f"{target} 缺数据，已回退至 {end}。")
    intraday = base["equity"] / book["cost"] - 1 if base["equity"] is not None else None
    if intraday is not None:
        lines.append(f"建仓日 {days[0]} 成交至收盘 {intraday:+.3%}")
    complete = len(valid) == len(daily)
    if not complete:
        lines.append("实盘区间缺数据，暂不展示连续收益曲线和累计超额。")
    elif len(days) > 1:
        lines += [f"当日组合 {last['portfolio']:+.3%} ｜ 沪深300 {last['benchmark']:+.3%} ｜ 超额 {last['active']:+.3%}",
                  f"建仓收盘以来组合 {stats['portfolio_return']:+.3%} ｜ 沪深300 {stats['index_return']:+.3%} ｜ 超额 {stats['excess']:+.3%}"]
    else:
        lines.append("建仓收盘为共同基准，下一交易日开始比较超额收益。")
    te = "缺数据" if replay["te"] is None else f"{replay['te']:.3%}"
    lines.insert(1, f"历史年化跟踪误差 {te} ｜ 近365自然日，最新收盘固定权重模拟，"
                    f"有效 {replay['samples']}/{replay['days']} 日")
    estimated = sum(bool(r["carried"] or r["zero_return"]) for r in replay["daily"])
    if estimated:
        lines.append(f"历史模拟有 {estimated} 日含前收沿用或缺价零贡献估算。")
    if replay.get("issue"):
        lines.append(replay["issue"])
    lines.append(f"实盘按建仓股数续持，估算 {stats['estimated_days']} 日，其中沿用前收 {stats['carry_days']} 日。")
    if last["issues"]:
        lines.append("；".join(last["issues"]))
    attachments = []

    def chart(name, dates, values):
        image = folder.resolve() / f"oci-{name}.png"
        payload = dict(days=dates, series=values, first=intraday, path=str(image), history=name == "history")
        script = (HERE / "oci_chart.ps1").read_text(encoding="utf8")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       input=json.dumps(payload).encode("ascii"), check=True, timeout=45)
        data = image.read_bytes()
        attachments.append(dict(path=str(image), sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                                content_id=name+"@oci", content_type="image/png", also_attach=True))

    if complete:
        series = [[r["equity"]/base["equity"]-1, r["index_close"]/base["index_close"]-1] for r in daily]
        chart("returns", days, series)
    if replay["te"] is not None and not replay["fund_gaps"]:
        values = [[0, 0]]
        for row in replay["daily"]:
            values.append([(1 + prev) * (1 + row[key]) - 1
                           for prev, key in zip(values[-1], ("portfolio", "benchmark"))])
        chart("history", replay_days, values)
    images = "".join(f'<p><img width="780" src="cid:{a["content_id"]}"></p>' for a in attachments)
    body = "\n".join(lines)
    mail = dict(to=[recipient], subject=f"OCI 沪深300 跟踪误差日报 {end}" + ("（回退）" if end != target else ""), body=body,
                html_body="<p>" + "<br>".join(map(html.escape, lines)) + "</p>" + images,
                attachments=attachments)
    return dict(delivery_key=f"oci-{now.date()}-{days[-1]}", mail=mail)


def main():
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--register", type=Path)
    action.add_argument("--wa-output", type=Path)
    args = parser.parse_args()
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
    now = market.china_now()
    days, quotes = download(book, now, app.create_app().config)
    output = args.wa_output
    result = report(book, days, quotes, now, recipient, output.parent)
    output.write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")


if __name__ == "__main__":
    main()
