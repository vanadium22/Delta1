"""Chronological splits, feedback, checkpoints and one locked final evaluation."""
from dataclasses import asdict, replace
from datetime import date, datetime
from hashlib import sha256
import json
from time import monotonic
from uuid import uuid4

import pandas as pd

from ..app_settings import local_path, output_directory, _atomic_bytes
from ..backtest import export_results
from ..diagnostics import log
from ..execution import MULTIPLIER
from ..liquidity import history_start
from ..research import read_minutes
from ..sessions import interval_info, resolve
from ..strategy import run_intents
from .rules import DEFAULT, OPTIONS, decode, signals, validate
from dashboard.marketdata.bars import _writer_lock


class Pause(Exception):
    pass


def split(days, train, valid):
    a, b = len(days)*train//100, len(days)*(train+valid)//100
    if train <= 0 or valid <= 0 or train+valid >= 100 or min(a, b-a, len(days)-b) < 2:
        raise ValueError("按交易日划分后每段至少需两个交易日，请扩大区间或调整比例")
    return {k: [v[0], v[-1]] for k, v in zip(("训练", "验证", "留出"), (days[:a], days[a:b], days[b:]))}


def audit(out):
    """Rebuild daily cash and inventory value from fills and marked closing prices."""
    cash = previous = 0.
    inventory = {}
    for day in out["每日"].itertuples():
        trades = out["成交"]
        for f in trades.loc[trades.日期.eq(day.日期)].itertuples():
            code = f.实际标的
            signed = f.数量*(1 if f.方向.startswith("买") else -1)
            inventory[code] = inventory.get(code, 0)+signed
            cash -= signed*f.成交价*MULTIPLIER.get(code[:2], 1)+f.手续费+f.印花税
        marks = out["持仓"]
        marks = marks.loc[marks.日期.eq(day.日期)]
        if {k: v for k, v in inventory.items() if v} != marks.groupby("实际标的").持仓.sum().to_dict():
            raise ValueError("按成交重建的收盘持仓不一致")
        equity = cash+sum(m.收盘价*m.持仓*MULTIPLIER.get(m.实际标的[:2], 1) for m in marks.itertuples())
        if abs(equity-previous-day.净损益) > .01:
            raise ValueError("按成交现金流复算的日损益差异超过一分")
        previous = equity


def metrics(out):
    audit(out)
    d, trades = out["每日"], out["成交"]
    r = d.额度收益率
    vol = r.std()
    return dict(收益=float(d.额度净值.iloc[-1]-1), 回撤=float(d.额度回撤.max()),
                ETF损益=float(d.ETF损益.sum()), 期货损益=float(d.期货损益.sum()),
                平均峰值占用=float(d.最大占用.mean()), 峰值口径收益=float(d.实际净值.iloc[-1]-1),
                夏普=float(r.mean()/vol*252**.5) if vol > 1e-12 else None,
                盈利天数=int((r > 0).sum()), 交易日=len(d), 成交日=int(trades.日期.nunique()),
                成交笔数=len(trades), 净损益=float(d.净损益.sum()), 峰值占用=float(d.最大占用.max()),
                费用滑点=float(d[["手续费", "滑点成本", "印花税"]].sum().sum()),
                日期=d.日期.tolist(), 净值=d.额度净值.tolist())


def assess(scores, min_days, drawdown):
    return all(s["成交日"] >= min_days and s["收益"] > 0 and s["回撤"] <= drawdown for s in scores)


def public_feedback(trial):
    # Neither prices, absolute amounts, dates, filenames nor actual account details leave the app.
    data = {"规则": trial.get("规则"), "状态": trial["状态"]}
    for name in ("训练", "验证"):
        if name in trial:
            s = trial[name]
            data[name] = dict(收益方向="正" if s["收益"] > 0 else "非正",
                              回撤档="高" if s["回撤"] > .05 else "低", 有成交=bool(s["成交日"]))
    return data


def prompt(state, review=False):
    action = "独立检查最近规则并提出一组改进的不同规则" if review else "提出一组与之前不同的新规则"
    return (f"你是分钟基差研究员。{action}。只输出以下结构的 JSON，不附带解释。"
            "因子为期货减现货年化或各期限年化相对均值。side=-1 高分位买基差，1 反向。"
            "分位按此前完整交易日计算。slots 用 00 至 03 的非空不重复数组，期限差至少两档。"
            f"days 为 1 至 {state['最大窗口']} 的整数，0<=exit<entry<=100，0<size<=1。"
            "重视跨样本稳定性，结合交易时段、波动和仓位调整。"
            +json.dumps(dict(格式=DEFAULT, 选项=OPTIONS, 研究方向=state["配置"]["方向"],
                             起点=state["配置"].get("起点"), 已试=[public_feedback(x) for x in state["试验"][-8:]]),
                        ensure_ascii=False))


def folder(root):
    path = local_path(output_directory(root)/".minute_etf_basis"/"lab")
    path.mkdir(parents=True, exist_ok=True)
    return path


def save(path, state):
    _atomic_bytes(local_path(path), json.dumps(state, ensure_ascii=False, allow_nan=False, indent=2).encode())


def load(path):
    return json.loads(local_path(path).read_text(encoding="utf8"))


def summary(state):
    cfg = state["配置"]
    lines = ["# 分钟基差自动研究", "", f"**{state['状态']}**　{cfg['品种']} · {cfg['方向']}。"
             f"共记录 {len(state['试验'])} 轮，模型调用 {state['调用']} 次，已报告 {state['tokens']} tokens。",
             "", "仅为历史模拟，筛选门槛不代表未来有效。每段独立从中性仓开始。", ""]
    for k, (a, b) in state["区间"].items():
        lines.append(f"- {k}　{a} 至 {b}")
    lines.extend(["", "| 轮次 | 状态 | 训练收益 | 验证收益 | 验证回撤 | 规则 |", "|---|---|---|---|---|---|"])
    for t in state["试验"]:
        train, valid = t.get("训练"), t.get("验证")
        values = [f"{m[k]:.3%}" if m else "—" for m, k in [(train,"收益"), (valid,"收益"), (valid,"回撤")]]
        lines.append("| "+" | ".join([str(t["轮次"]), t["状态"], *values,
                                      json.dumps(t.get("规则"), ensure_ascii=False)])+" |")
    if "留出" in state:
        lines.extend(["", f"## 第 {state['锁定轮次']} 轮锁定后的表现", ""])
        for k in ("留出", "压力"):
            m = state[k]
            lines.append(f"- {k}　收益 {m['收益']:.3%}，回撤 {m['回撤']:.3%}，成交 {m['成交日']} 日，"
                         f"净损益 {m['净损益']:,.2f} 元，费用及滑点 {m['费用滑点']:,.2f} 元。")
        lines.extend(["", "压力情形将两腿滑点同时加倍。下表只使用验证段，每次只改变一项设置。",
                      "", "| 验证对照 | 收益 | 回撤 | 峰值名义占用（元） |", "|---|---|---|---|"])
        for k, m in state.get("对照", {}).items():
            lines.append(f"| {k} | {m['收益']:.3%} | {m['回撤']:.3%} | {m['峰值占用']:,.0f} |")
    lines.extend(["", "## WorkBuddy 复核", "",
                  "按项目规范复查模拟异常、日历缺口、未来数据扰动与逐日现金流。失败记录保留，修复后另开研究并重新划分样本，不用已查看的留出收益调参。"])
    return "\n".join(lines)


def run(root, config, policy, cfg, ask, report, stop, resume=None):
    with _writer_lock(folder(root)):
        return _run(root, config, policy, cfg, ask, report, stop, resume)


def _run(root, config, policy, cfg, ask, report, stop, resume):
    root = output_directory(root)
    path = local_path(resume) if resume else folder(root)/(datetime.now().strftime("%Y%m%d-%H%M%S-")+uuid4().hex[:8]+".json")
    if path.parent != folder(root):
        raise ValueError("只能续跑本行情目录下的研究")
    if resume:
        state = load(path)
        if state["状态"] not in ("暂停", "运行中", "中断"):
            raise ValueError("该研究已经结束")
        config = state["配置"]
        if state["调用"] >= config["调用上限"] and len(state["试验"]) < config["轮次"]:
            raise ValueError("本任务的调用额度已用完，请在策略库中选择规则另开研究")
        policy, cfg = type(policy)(**state["交易"]), type(cfg)(**state["撮合"])
    if not (1 <= config["轮次"] <= 100 and 1 <= config["调用上限"] <= 300
            and 1 <= config["分钟"] <= 1440 and 0 < config["回撤上限"] <= 1 and config["最少成交日"] >= 1):
        raise ValueError("请核对轮次、调用上限、时间、回撤和成交日设置")
    product = config["品种"]
    start, end = config["起始"], config["结束"]
    raw = read_minutes(root, product, history_start(date.fromisoformat(start), 60), end)
    front = raw.loc[raw.slot.eq("00")]
    start, end = resolve(front, start, end, product)
    days = sorted(front.loc[front.trade_date.ge(start), "trade_date"].unique())
    spans = split(days, config["训练%"], config["验证%"])
    if spans["留出"][0] <= config.get("已看至", ""):
        raise ValueError("留出区间与已查看样本重叠，请调整研究日期或分段比例")
    warmup = int(min(60, front.loc[front.trade_date.lt(start), "trade_date"].nunique()))
    if not warmup:
        raise ValueError("首个训练日之前无预热行情，请将起始日后移或补数")
    fingerprint = sha256(pd.util.hash_pandas_object(raw, index=False).values.tobytes()).hexdigest()
    if resume:
        if state["行情摘要"] != fingerprint:
            raise ValueError("行情已有变化，请新建研究以免混用结果")
    else:
        state = dict(配置=config, 交易=asdict(policy), 撮合=asdict(cfg), 区间=spans, 最大窗口=warmup,
                     行情摘要=fingerprint, 调用=0, tokens=0, 未报用量=0, 试验=[], 状态="运行中")
    deadline = monotonic()+config["分钟"]*60
    def check(*_):
        if stop.is_set() or monotonic() >= deadline:
            raise Pause()

    def evaluate(spec, name, settings=cfg):
        check()
        a, b = spans[name]
        frame = signals(raw, product, a, b, spec)
        check()
        out = run_intents(root, frame, policy, settings, progress=check)
        return metrics(out), out

    def call(model, question):
        for attempt in range(2):
            check()
            if state["调用"] >= config["调用上限"]:
                raise RuntimeError("已达调用上限，已保存此前各轮结果")
            state["调用"] += 1
            save(path, state)
            try:
                text, count = ask(model, question)
                state["tokens"] += count or 0
                state["未报用量"] += int(count is None)
                return decode(text)
            except (RuntimeError, TimeoutError):
                if attempt or stop.wait(2):
                    raise

    state["状态"] = "运行中"
    save(path, state)
    adjustment = interval_info(config["起始"], config["结束"], start, end)["日期调整"]
    if adjustment:
        report(path, adjustment)
    report(path, f"实际 {start} 至 {end}，预热 {warmup} 日。训练、验证后锁定一个方案。")
    try:
        while len(state["试验"]) < config["轮次"] and state["调用"] < config["调用上限"]:
            check()
            n = len(state["试验"])+1
            review = bool(config["复核模型"] and n % 2 == 0)
            model = config["复核模型"] if review else config["模型"]
            trial = dict(轮次=n, 模型=model, 状态="待验证")
            report(path, f"第 {n} 轮 · {model} · 生成规则")
            try:
                if n == 1 and config.get("起点"):
                    spec = validate(config["起点"])
                else:
                    spec = call(model, prompt(state, review))
                trial["规则"] = spec
                if spec["days"] > warmup:
                    raise ValueError("预热不足")
                if any(t.get("规则") == spec for t in state["试验"]):
                    trial["状态"] = "重复"
                else:
                    for phase in ("训练", "验证"):
                        report(path, f"第 {n} 轮 · {phase} · 生成信号、回测与复算")
                        trial[phase], _ = evaluate(spec, phase)
                    ok = assess([trial["训练"], trial["验证"]], config["最少成交日"], config["回撤上限"])
                    trial["状态"] = "候选" if ok else "未通过"
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
                log("研究", "规则或模拟失败", error=exc, 轮次=n)
                trial["状态"] = "模拟异常" if "规则" in trial else "格式无效"
                trial["异常"] = type(exc).__name__
            state["试验"].append(trial)
            log("研究", "完成试验", 轮次=n, 结果=trial["状态"], 总调用=state["调用"])
            save(path, state)
            report(path, f"第 {n} 轮 · {trial['状态']} · 累计调用 {state['调用']}")
        pool = [t for t in state["试验"] if t["状态"] == "候选"]
        if pool:
            winner = max(pool, key=lambda t: t["验证"]["收益"]-t["验证"]["回撤"])
            state["锁定轮次"] = winner["轮次"]
            spec = winner["规则"]
            state["对照"] = {"锁定规则": winner["验证"]}
            for label, alt in (("全天", dict(spec, session="全天")), ("上午", dict(spec, session="上午")),
                               ("下午", dict(spec, session="下午")), ("半仓", dict(spec, size=spec["size"]/2)),
                               ("固定仓位", dict(spec, sizing="固定")), ("波动降仓", dict(spec, sizing="波动降仓"))):
                if alt != spec:
                    report(path, "验证段对照 · "+label)
                    state["对照"][label], _ = evaluate(alt, "验证")
            save(path, state)
            report(path, "参数已锁定，评估留出样本及双倍滑点")
            final, output = evaluate(winner["规则"], "留出")
            stress, _ = evaluate(winner["规则"], "留出", replace(cfg, etf_slip=cfg.etf_slip*2,
                                                                future_slip=cfg.future_slip*2))
            state.update(留出=final, 压力=stress, 导出=str(export_results(output, root)))
            state["状态"] = ("通过筛选" if assess([final, stress], config["最少成交日"], config["回撤上限"])
                           else "留出未通过")
        else:
            state["状态"] = "无候选" if any("验证" in t for t in state["试验"]) else "无有效试验"
    except Pause:
        state["状态"] = "暂停"
    except Exception:
        state["状态"] = "中断"
        raise
    finally:
        save(path, state)
        report_bytes = summary(state).encode("utf-8")
        _atomic_bytes(local_path(path.with_suffix(".md")), report_bytes)
        if "导出" in state:
            _atomic_bytes(local_path(output_directory(state["导出"])/"研究报告.md"), report_bytes)
        report(path, f"{state['状态']} · {state['调用']} 次调用，已报告 {state['tokens']} tokens")
    return path
