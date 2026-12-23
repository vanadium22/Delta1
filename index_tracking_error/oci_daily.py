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
    # Preflight every actual worker launch, including cache hits followed by today's query.
    config = dict(config, MARKET_RUNNER=vpn_runner(config))
    today = now.date().isoformat()
    end = today if (now.hour, now.minute) >= (15, 15) else (now.date() - timedelta(days=1)).isoformat()
    start = book["day"]
    if end < start:
        raise ValueError("首日请等北京时间 15:15 后且 DDB 日线入库再运行")
    lower = min(start, (date.fromisoformat(end) - timedelta(days=400)).isoformat())
    try:
        days = app.calendar_days(lower, end)
    except ValueError:
        args = app.ddb_arguments(config, INDEX, [], [lower, end], False)
        days = config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb",
                                      dict(args, calendar_only=True, report_close=True))
    if (not days or start not in days or days != sorted(set(days)) or days[-1] > end
            or any(date.fromisoformat(d).weekday() >= 5 for d in days)
            or (date.fromisoformat(end) - date.fromisoformat(days[-1])).days > 12):
        raise ValueError("请核实建仓日和沪市交易日历")
    window = (date.fromisoformat(days[-1]) - timedelta(days=364)).isoformat()
    prior = [d for d in days if d < window]
    if not prior:
        raise ValueError("历史回放缺少窗口前基准日")
    days = [d for d in days if d >= min(start, prior[-1])]
    stocks = sorted(book["positions"])
    history = [d for d in days if d < today]
    quotes = []
    if history:
        app.sync_ddb(config, INDEX, stocks, history, force=False, allow_vpn=False, job=None)
        quotes = store.market_quotes(config["DDB_CACHE"], INDEX, stocks, history[-1], start=history[0], ddb=True, prior=True)
    if today in days:
        # Same-day data must not seed the historical cache before final revisions.
        args = app.ddb_arguments(config, INDEX, stocks, [today], False)
        quotes.extend(config["MARKET_RUNNER"](config["DDB_PYTHON"], "ddb", dict(args, report_close=True)))
    return days, quotes


def report(book, days, quotes, now, recipient, folder):
    snapshot = dict(day=book["day"], cash=0, rows=[
        dict(symbol=k, quantity=v) for k, v in book["positions"].items()])
    state = dict(snapshots=[snapshot], trades=[], indexed_quotes=analytics.quote_index(quotes))
    window = (date.fromisoformat(days[-1]) - timedelta(days=364)).isoformat()
    replay_days = days[days.index(next(d for d in days if d >= window))-1:]
    replay = analytics.history_replay(state, INDEX, replay_days, window, days[-1])
    days = days[days.index(book["day"]):]
    daily = analytics.simulation(state, INDEX, days, None)
    for row in daily:
        if row["equity"] is None or not row["index_close"] or (
                row["day"] == now.date().isoformat() and row["carried"]):
            raise ValueError(f"{row['day']} DDB 日线不完整，请入库后重跑。{row['issues']}")
    base = daily[0]
    last = daily[-1]
    stats = analytics.window_statistics(daily[1:])
    intraday = base["equity"] / book["cost"] - 1
    lines = [f"估值截至 {days[-1]} ｜ DDB 收盘 ｜ {len(book['positions'])} 只",
             f"建仓日 {days[0]} 成交至收盘 {intraday:+.3%}（按成交金额，未计费用）",
             f"自成交以来组合收益 {last['equity']/book['cost']-1:+.3%}"]
    series = [[r["equity"]/base["equity"]-1, r["index_close"]/base["index_close"]-1] for r in daily]
    if len(days) > 1:
        lines += [f"当日组合 {last['portfolio']:+.3%} ｜ 沪深300 {last['benchmark']:+.3%} ｜ 超额 {last['active']:+.3%}",
                  f"建仓收盘以来组合 {stats['portfolio_return']:+.3%} ｜ 沪深300 {stats['index_return']:+.3%} ｜ 超额 {stats['excess']:+.3%}"]
    else:
        lines.append("建仓收盘为共同基准，下一交易日开始比较超额收益。")
    if replay["te"] is None:
        raise ValueError(replay.get("issue") or "历史日线不足，无法计算年化误差")
    lines.insert(1, f"历史年化跟踪误差 {replay['te']:.3%} ｜ 近365自然日，最新收盘固定权重模拟，"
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

    chart("returns", days, series)
    if not replay["fund_gaps"]:
        values = [[0, 0]]
        for row in replay["daily"]:
            values.append([(1 + prev) * (1 + row[key]) - 1
                           for prev, key in zip(values[-1], ("portfolio", "benchmark"))])
        chart("history", replay_days, values)
    images = "".join(f'<p><img width="780" src="cid:{a["content_id"]}"></p>' for a in attachments)
    body = "\n".join(lines)
    mail = dict(to=[recipient], subject=f"OCI 沪深300 跟踪误差日报 {days[-1]}", body=body,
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
