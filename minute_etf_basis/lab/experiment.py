"""Chronological splits, feedback, checkpoints and one locked final evaluation."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, datetime
from functools import lru_cache, partial
from hashlib import sha256
import json
from threading import Lock
from time import monotonic
from uuid import uuid4

import pandas as pd

from ..app_settings import local_path, output_directory, _atomic_bytes
from ..backtest import export_results, market_days
from .. import dividends, benchmark
from ..diagnostics import log
from ..execution import MULTIPLIER
from ..liquidity import history_start
from ..research import read_minutes
from ..sessions import interval_info, resolve
from ..signals import normalize_intents
from ..trading.simulate import history, simulate
from . import provider
from .rules import DEFAULT, HOLD, features, signals, validate
from .feedback import (DEFAULTS, LONG_ONLY, annual, annual_text, counts, decode_batch, objective, prompt, public_feedback,
                       diagnose, next_control, training_rank, rank, reasons, score, sensitivity, statistics)
from dashboard.marketdata.bars import _writer_lock


class Pause(Exception):
    pass


def split(days, train, valid):
    a, b = len(days)*train//100, len(days)*(train+valid)//100
    if train <= 0 or valid <= 0 or train+valid >= 100 or min(a, b-a, len(days)-b) < 2:
        raise ValueError("按交易日划分后每段至少需两个交易日，请扩大区间或调整比例")
    return {k: [v[0], v[-1]] for k, v in zip(("训练", "验证", "留出"), (days[:a], days[a:b], days[b:]))}


def audit(out, cash_events=dividends):
    """Rebuild daily cash and inventory value from fills and marked closing prices."""
    cash = previous = 0.
    inventory = {}
    for day in out["每日"].itertuples():
        expected = sum(inventory.get(code, 0)*rate for ex, _, code, rate in cash_events.DISTRIBUTIONS
                       if ex == day.日期)
        if abs(expected-day.分红损益) > .005:
            raise ValueError("按登记日成交重建的分红损益不一致")
        cash += expected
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
    performance = out["绩效"].iloc[0]
    return dict(**statistics(out), **benchmark.metrics(out), 年化收益=performance.额度年化收益率, 峰值口径年化收益=performance.实际年化收益率,
                收益=float(d.额度净值.iloc[-1]-1), 回撤=float(d.额度回撤.max()),
                分红损益=float(d.分红损益.sum()), 分红覆盖=performance.分红覆盖,
                ETF损益=float(d.ETF损益.sum()), 期货损益=float(d.期货损益.sum()),
                平均峰值占用=float(d.最大占用.mean()), 峰值口径收益=float(d.实际净值.iloc[-1]-1),
                夏普=float(r.mean()/vol*252**.5) if vol > 1e-12 else None,
                盈利天数=int((r > 0).sum()), 交易日=len(d), 成交日=int(trades.日期.nunique()),
                成交笔数=len(trades), 净损益=float(d.净损益.sum()), 峰值占用=float(d.最大占用.max()),
                费用滑点=float(d[["手续费", "滑点成本", "印花税"]].sum().sum()),
                日期=d.日期.tolist(), 净值=d.额度净值.tolist())


def assess(scores, min_days, drawdown):
    return all(s["成交日"] >= min_days and s["收益"] > 0 and s["回撤"] <= drawdown for s in scores)


def folder(root):
    path = local_path(output_directory(root)/".minute_etf_basis"/"lab")
    path.mkdir(parents=True, exist_ok=True)
    return path


def save(path, state):
    _atomic_bytes(local_path(path), json.dumps(state, ensure_ascii=False, allow_nan=False, indent=2).encode())


def load(path):
    return json.loads(local_path(path).read_text(encoding="utf8"))


def stress_settings(cfg):
    # Zero extra slippage is a reference price, not a useful stress scenario.
    return replace(cfg, twap_at_close=False, etf_slip=cfg.etf_slip*2 or .0001,
                   future_slip=cfg.future_slip*2 or .0001)


def summary(state):
    cfg = state["配置"]
    lines = ["# 分钟基差自动研究", "", f"**{state['状态']}**　{cfg['品种']} · {cfg['方向']}。"
             f"共记录 {len(state.get('轮报',state['试验']))} 轮，模型调用 {state['调用']} 次，已报告 {state['tokens']} tokens。",
             "", "仅为历史模拟，筛选门槛不代表未来有效。每段独立从中性仓开始。按全部样本交易日复合年化（252 日），短期折算不代表未来收益。评分仍为验证累计收益减最大回撤。", ""]
    lines.append(f"分红口径 {state.get('分红版本','旧版未计')}。有覆盖时按登记日偏离底仓的份额核算红利。"
                 f"两腿同步成交 {'是' if state.get('撮合',{}).get('sync') else '否'}，TWAP 免额外滑点 {'是' if state.get('撮合',{}).get('twap_at_close') else '否'}。")
    for k, (a, b) in state["区间"].items():
        lines.append(f"- {k}　{a} 至 {b}")
    lines.extend(["", "| 轮次 | 状态 | 训练年化 | 验证年化 | 验证回撤 | 规则 |", "|---|---|---|---|---|---|"])
    for t in state["试验"]:
        train, valid = t.get("训练"), t.get("验证")
        values = [annual_text(train), annual_text(valid), f"{valid['回撤']:.3%}" if valid else "—"]
        tag = ""
        if "品种" in t:
            from .screen import label
            tag = f"{t['品种']} {label(t)} "
        lines.append("| "+" | ".join([str(t["轮次"])+" #"+str(t.get("编号","—")), tag+t["状态"], *values,
                                      json.dumps(t.get("规则"), ensure_ascii=False)])+" |")
    if "留出" in state:
        lines.extend(["", f"## 第 {state['锁定轮次']} 轮锁定后的表现", ""])
        for k in ("留出", "压力"):
            if k not in state:
                continue
            m = state[k]
            lines.append(f"- {k}　年化 {annual_text(m)}，累计 {m['收益']:.3%}，回撤 {m['回撤']:.3%}，成交 {m['成交日']} 日，"
                         f"净损益 {m['净损益']:,.2f} 元，费用及滑点 {m['费用滑点']:,.2f} 元。")
        lines.extend(["", "压力情形取消 TWAP 免滑点，按两腿设置值加倍，零值改用万一。下表只使用验证段，每次只改变一项设置。",
                      "", "| 验证对照 | 年化收益 | 回撤 | 峰值名义占用（元） |", "|---|---|---|---|"])
        for k, m in state.get("对照", {}).items():
            lines.append(f"| {k} | {annual_text(m)} | {m['回撤']:.3%} | {m['峰值占用']:,.0f} |")
    if state.get("对照"):
        base = state["对照"]["锁定规则"]
        for label, m in state["对照"].items():
            if label != "锁定规则":
                a, b = annual(m), annual(base)
                delta = "—" if a is None or b is None else f"{100*(a-b):+.3f} 个百分点"
                lines.append(f"\n验证改为{label}，年化收益变化 {delta}，"
                             f"回撤变化 {m['回撤']-base['回撤']:+.3%}。")
    lines.extend(["","## 理论贴水对比",""])
    for t in state["试验"]:
        for phase in ("训练","验证"):
            note = benchmark.describe(t.get(phase))
            if note:
                lines.append(f"- #{t.get('编号',t['轮次'])} {t.get('品种',cfg['品种'])} {phase}　"+note)
                lines.extend(benchmark.curves(t[phase]))
    if benchmark.describe(state.get("留出")):
        lines.append("- 锁定留出　"+benchmark.describe(state["留出"]))
        lines.extend(benchmark.curves(state["留出"]))
    lines.extend(round_text(state))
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
        policy, cfg = type(policy)(**({"opportunity_minutes": None} | state["交易"])), type(cfg)(**({"sync": False} | state["撮合"]))
    if not (1 <= config["轮次"] <= 100 and 1 <= config["调用上限"] <= 300
            and 1 <= config["分钟"] <= 1440 and 0 < config["回撤上限"] <= 1 and config["最少成交日"] >= 1):
        raise ValueError("请核对轮次、调用上限、时间、回撤和成交日设置")
    product = config["品种"]
    start, end = config["起始"], config["结束"]
    raw = read_minutes(root, product, history_start(date.fromisoformat(start), max(60, policy.volume_days)), end)
    front = raw.loc[raw.slot.eq("00")]
    start, end = resolve(front, start, end, product)
    days = sorted(front.loc[front.trade_date.ge(start), "trade_date"].unique())
    spans = split(days, config["训练%"], config["验证%"])
    if resume and state["区间"] != spans:
        raise ValueError("样本划分与原研究不一致")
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

    legacy = state.setdefault("旧执行口径", bool(resume and "版本" not in state))
    state["版本"] = 2
    config = state["配置"] = DEFAULTS | config
    if not (3 <= config["候选数"] <= 20 and 3 <= config["保留数"] <= 50
            and 0 <= config["探索%"] <= 100 and 1 <= config["并行"] <= 4
            and config["Token预算"] >= 0 and config["停滞轮数"] >= 0):
        raise ValueError("候选3–20，保留3–50，探索0–100%，并行1–4，预算及停滞轮数非负")
    long_only = config["方向"] == LONG_ONLY
    if long_only and config.get("起点") and validate(config["起点"])["side"] != 1:
        raise ValueError("单向研究起点必须卖ETF买期货")
    if config.get("起点") and validate(config["起点"])["days"] > warmup:
        raise ValueError("起点规则预热不足")
    if legacy and "轮报" not in state:
        backup = local_path(path.with_suffix(".v1.bak"))
        if not backup.exists():
            _atomic_bytes(backup, path.read_bytes())
    if state.get("分红版本") != dividends.VERSION:
        if resume and not dividends.DISTRIBUTIONS and state.get("分红版本","").startswith("cash-"):
            raise ValueError("请先恢复本机分红文件再继续研究")
        if "留出" in state:
            raise ValueError("旧口径任务已打开留出段，保留原结果，不跨口径重复终检")
        if resume and state["试验"]:
            backup = local_path(path.with_suffix(".pre-dividend.bak"))
            if not backup.exists():
                _atomic_bytes(backup, path.read_bytes())
            state["待复算"] = [i for i,t in enumerate(state["试验"]) if "规则" in t and
                               t["状态"] in ("候选","未通过","模拟异常")]
            for k in ("对照","锁定编号","锁定轮次","提前停止","前缀检查"):
                state.pop(k,None)
        state["分红版本"] = dividends.VERSION
    if "轮报" not in state:
        state["轮报"] = []
        for i, trial in enumerate(state["试验"], 1):
            trial["编号"] = i
            if "验证" in trial:
                trial["原因"] = "、".join(p+x for p in ("训练","验证") for x in reasons(trial[p], config))
            finish_round(state, trial["轮次"], "旧版单项", "旧记录")
    started = monotonic()
    elapsed = state.get("耗秒", 0)
    lock = Lock()

    def check(*_):
        if stop.is_set() or monotonic()-started >= config["分钟"]*60:
            raise Pause()

    def checkpoint():
        state["耗秒"] = round(elapsed+monotonic()-started, 2)
        with lock:
            save(path, state)

    def emit(stage, text="", spec=None):
        with lock:
            now = datetime.now().strftime("%H:%M:%S")
            line = f"{now} · {stage} · {text}"
            if spec:
                line += " "+json.dumps(spec, ensure_ascii=False)
            state["阶段"] = stage
            state["日志"] = state.get("日志", [])[-199:]+[line]
            report(path, line)

    @lru_cache(maxsize=3)
    def prepared(name):
        a, b = spans[name]
        return history(root, product, a, b, policy.volume_days), tuple(market_days(root, [product], a, b))

    cache = lru_cache(maxsize=12)(partial(features, raw))

    def evaluate(spec, name, settings=cfg, trial=None):
        check()
        label = f"#{trial['编号']} {name}" if trial else name
        emit("生成信号中", label, spec)
        a, b = spans[name]
        frame = signals(raw, product, a, b, spec, cache)
        if legacy:
            frame = frame.drop(columns="允许交易合约")
        check()
        emit("回测中", label, spec)
        if trial is not None:
            trial["开始回测"] = True
        out = simulate(root, normalize_intents(frame), b, policy, settings, check, prepared=prepared(name))
        emit("复算中", label, spec)
        return metrics(out), out

    def test(trial):
        if "状态" in trial:
            return trial
        try:
            issues = []
            for phase in ("训练", "验证"):
                trial[phase], _ = evaluate(trial["规则"], phase, trial=trial)
                issues.extend(phase+x for x in reasons(trial[phase], config))
            trial.update(状态="未通过" if issues else "候选", 原因="、".join(issues))
        except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError) as exc:
            log("研究", "模拟失败", error=exc, 轮次=trial["轮次"])
            trial.pop("验证", None)
            trial.update(状态="模拟异常", 原因=phase+type(exc).__name__)
        return trial

    def budget():
        if state["调用"] >= config["调用上限"]:
            return "调用上限"
        if config["Token预算"] and (state["未报用量"] or state["tokens"] >= config["Token预算"]):
            return "Token预算耗尽或用量未知"
        return ""

    def request(batch, count):
        for attempt in range(2):
            check()
            if budget():
                return []
            question = prompt(state, batch["复核"], count, compact=attempt>0)
            state["最近请求正文"] = question
            state["调用"] += 1
            state["未报用量"] += 1
            emit("模型请求中", f"{batch['模型']} 第{batch['轮次']}轮 · 调用{state['调用']} · 正文 {len(question)} 字符")
            checkpoint()
            sent = monotonic()
            try:
                text, tokens = ask(batch["模型"], question)
            except (TimeoutError, RuntimeError) as exc:
                issue = provider.failure(exc)
                msg = str(issue)
                batch["异常"].append(msg)
                emit("请求失败", f"{msg} · 耗时 {monotonic()-sent:.1f} 秒")
                checkpoint()
                if not issue.retry:
                    raise Pause()
                if attempt or budget():
                    return []
                emit("等待重试", msg)
                if stop.wait(2):
                    raise Pause()
                continue
            if tokens is not None:
                state["tokens"] += int(tokens)
                state["未报用量"] -= 1
            state["最近响应"] = datetime.now().isoformat(timespec="seconds")
            required = long_only and not any(t.get("规则") == HOLD for t in state["试验"])
            result = decode_batch(text, count, warmup, long_only, required)
            if required and not any(t.get("规则") == HOLD for t in result):
                batch["异常"].append("模型未生成标准单向基准")
                emit("预警", "模型未生成标准单向基准，核对首项格式与方向")
            return result

    state["状态"] = "运行中"
    state["启动时间"] = datetime.now().isoformat(timespec="seconds")
    checkpoint()
    adjustment = interval_info(config["起始"], config["结束"], start, end)["日期调整"]
    if adjustment:
        report(path, adjustment)
    emit("准备", f"{start} 至 {end}，预热 {warmup} 日")
    for phase, (a, b) in spans.items():
        if sum(a <= d <= b for d in days) < config["最少成交日"]:
            emit("预警", phase+"交易日少于最低成交日要求，必然无法通过")
    rows = state["试验"]
    try:
        check()
        if "待复算" in state:
            emit("复算中","升级账务，沿用原规则重算训练和验证，不追加模型请求")
            while state["待复算"]:
                check()
                i = state["待复算"][0]
                original = rows[i]
                trial = {k:v for k,v in original.items() if k not in
                         ("训练","验证","状态","原因","异常","改动检验","开始回测")}
                rows[i] = test(trial)
                state["待复算"].pop(0)
                checkpoint()
            old_rounds = state["轮报"]
            state.update(轮报=[],停滞=0,排行榜=[])
            for r in old_rounds:
                finish_round(state, r["轮次"], r["方向"], "原轮次复算")
            del state["待复算"]
            checkpoint()
        while not state.get("锁定轮次") and len(state["轮报"]) < config["轮次"]:
            check()
            if "当前" not in state and (budget() or state.get("提前停止")):
                break
            n = len(state["轮报"])+1
            review = bool(config["复核模型"] and n % 2 == 0)
            if "当前" not in state:
                pending = []
                if n == 1:
                    if config.get("起点"):
                        pending.append(dict(规则=config["起点"], 来源="起点"))
                    for side in ((1,) if long_only else (-1, 1)):
                        pending.append(dict(规则=dict(DEFAULT, side=side, days=min(5, warmup), slots=["00"]),
                                            来源="基础对照", 依据={"假设":"当月指数年化极端后回归"}))
                elif config["探索%"] < 100:
                    control = next_control(rows, config)
                    if control:
                        pending.append(control)
                state["当前"] = dict(轮次=n, 复核=review, 模型=config["复核模型"] if review else config["模型"],
                                   方向=objective(state), 待测=pending, 请求批次=0, 异常=[])
            batch = state["当前"]
            emit("本轮目标", f"第{n}轮 {batch['模型']} · {batch['方向']} · {config['候选数']}套")
            while True:
                check()
                current = [t for t in rows if t["轮次"] == n]
                if not batch["待测"]:
                    missing = 3-len(training_rank(current))
                    need_hold = long_only and not any(t.get("规则") == HOLD for t in rows)
                    if (batch["请求批次"] and missing <= 0 and not need_hold) or budget():
                        break
                    remaining = config["轮次"]-n
                    if batch["请求批次"] and config["调用上限"]-state["调用"] <= remaining:
                        break
                    size = max(1, config["候选数"]-len(current)) if not batch["请求批次"] else max(3, missing)
                    batch["待测"] = request(batch, size)
                    batch["请求批次"] += 1
                    checkpoint()
                    if not batch["待测"] and batch["异常"]:
                        break
                seen = [t["规则"] for t in rows if "规则" in t]
                for i, item in enumerate(batch["待测"], len(rows)+1):
                    item.update(编号=i, 轮次=n, 模型=batch["模型"])
                    item.setdefault("来源", "模型")
                    if "状态" not in item:
                        if item["规则"] in seen:
                            item.update(状态="重复", 原因="已有同参数规则")
                        else:
                            seen.append(item["规则"])
                checkpoint()
                if any("状态" not in t for t in batch["待测"]):
                    for name in ("训练", "验证"):
                        check()
                        prepared(name)
                with ThreadPoolExecutor(max_workers=config["并行"]) as pool:
                    jobs = [pool.submit(test, dict(t)) for t in batch["待测"]]
                    for job in jobs:
                        item = job.result()
                        if "参照编号" in item and "验证" in item:
                            ref = rows[item["参照编号"]-1]
                            item["改动检验"] = {p:{k:item[p][k]-ref[p][k] for k in
                                ("年化收益","回撤","年化双腿成交额倍数","费用率","滑点率")
                                if item[p].get(k) is not None and ref[p].get(k) is not None}
                                for p in ("训练","验证") if p in ref}
                        rows.append(item)
                        batch["待测"].pop(0)
                        if "验证" in item:
                            state["最近有效"] = datetime.now().isoformat(timespec="seconds")
                        emit("反馈分析中", f"#{item['编号']} {item['状态']} {item.get('原因','')}")
                        checkpoint()
            check()
            why = budget() or ("请求重试已用尽" if batch["异常"] else "预留后续轮次调用")
            if batch["异常"]:
                why = "、".join(batch["异常"])+" "+why
            finish_round(state, n, batch["方向"], why)
            del state["当前"]
            result = state["轮报"][-1]
            emit("轮次结束", f"第{n}轮 {result['统计']} {result['提醒']} {result['计划']}")
            if config["停滞轮数"] and state["停滞"] >= config["停滞轮数"]:
                state["提前停止"] = "连续无改善达到设定轮数"
            checkpoint()
            _atomic_bytes(local_path(path.with_suffix(".md")), summary(state).encode())
        state["结束原因"] = state.get("提前停止") or budget() or "达到轮次"
        pool = rank([t for t in rows if t["状态"] == "候选"])
        if pool:
            winner = pool[0]
            spec = winner["规则"]
            for prior in path.parent.glob("*.json"):
                if prior == path:
                    continue
                old = load(prior)
                if (old.get("配置", {}).get("品种") == product and "留出" in old
                        and spans["留出"][0] <= old["区间"]["留出"][1]):
                    state.update(状态="留出已使用", 结束原因="同品种已有终检，须选择更晚的留出段")
                    return path
            state.update(锁定轮次=winner["轮次"], 锁定编号=winner["编号"])
            checkpoint()
            a, b = spans["验证"]
            prefix = signals(raw.loc[raw.trade_date.le(a)], product, a, a, spec)
            full = signals(raw, product, a, b, spec)
            if not prefix.equals(full.iloc[:len(prefix)]):
                raise ValueError("未来数据截断检查失败")
            state["前缀检查"] = "一致"
            comparisons = state.setdefault("对照", {"锁定规则": winner["验证"]})
            for label, alt in (("全天", dict(spec, session="全天")), ("上午", dict(spec, session="上午")),
                               ("下午", dict(spec, session="下午")), ("半仓", dict(spec, size=spec["size"]/2)),
                               ("固定仓位", dict(spec, sizing="固定")), ("波动降仓", dict(spec, sizing="波动降仓"))):
                if spec["factor"] in ("当月持有","初步信号00") and label != "半仓":
                    continue
                if alt != spec and label not in comparisons:
                    emit("验证段对照", label)
                    comparisons[label], _ = evaluate(alt, "验证")
                    checkpoint()
            emit("参数已锁定", "仅做最终检验与滑点压力测试")
            if "留出" not in state:
                final, output = evaluate(spec, "留出")
                dest = export_results(output, root)
                state.update(留出=final, 导出=str(dest))
                checkpoint()
            if "压力" not in state:
                state["压力"], _ = evaluate(spec, "留出", stress_settings(cfg))
            state["终检原因"] = [k+x for k in ("留出", "压力") for x in reasons(state[k], config)]
            state["状态"] = "留出未通过" if state["终检原因"] else "通过筛选"
        else:
            state["状态"] = "无候选" if rank(rows) else "无有效试验"
    except Pause:
        state["状态"] = "暂停"
    except Exception:
        state["状态"] = "中断"
        raise
    finally:
        emit("异常中断" if state["状态"] == "中断" else state["状态"],
             f"{state['调用']} 次调用，已报告 {state['tokens']} tokens")
        checkpoint()
        report_bytes = summary(state).encode("utf-8")
        _atomic_bytes(local_path(path.with_suffix(".md")), report_bytes)
        if "导出" in state and local_path(state["导出"]).is_relative_to(root):
            _atomic_bytes(local_path(output_directory(state["导出"])/"研究报告.md"), report_bytes)
    return path


def finish_round(state, n, direction, limit):
    rows = [t for t in state["试验"] if t["轮次"] <= n]
    batch = [t for t in rows if t["轮次"] == n]
    top, all_best = rank(batch), rank(rows)
    history = state["轮报"]
    last = history[-1] if history else {}
    previous = last.get("本轮评分")
    best = score(top[0]) if top else None
    record = score(all_best[0]) if all_best else None
    trained = training_rank(rows)
    best_train = trained[0]["训练"] if trained else None
    train_score = best_train["收益"]-best_train["回撤"] if best_train else None
    previous_train = last.get("训练最高分")
    stale = 0 if train_score is not None and (previous_train is None or train_score > previous_train) else state.get("停滞", 0)+1
    state["停滞"] = stale
    count = counts(batch)
    alerts = []
    if len(top) < 3:
        alerts.append(f"仅{len(top)}套完成，{limit}")
    if stale:
        alerts.append(f"连续{stale}轮无改善")
    for k in ("重复", "失败", "无成交"):
        if count[k]:
            alerts.append(f"{k}{count[k]}套")
    if len(top) >= 3:
        alerts.extend(state.get("当前", {}).get("异常", []))
    note = top[0].get("依据", {}) if top else {}
    plan = "切换至"+objective(state) if stale >= 2 else note.get("下一步") or (
        "检查触发频率、整手及成交限制" if not top or count["无成交"] else "对领先规则做单参数对照并探索其他因子")
    keep = state["配置"]["保留数"]
    state["排行榜"] = [t["编号"] for t in all_best[:keep]]
    history.append(dict(轮次=n, 方向=direction, 统计=count, 提醒="，".join(alerts), 计划=plan,
                        排名=[t["编号"] for t in top[:keep]], 本轮评分=best, 历史评分=record, 训练最高分=train_score,
                        历史年化=max((v for t in all_best if (v := annual(t["验证"])) is not None), default=None),
                        历史收益=max((t["验证"]["收益"] for t in all_best), default=None),
                        变化=best-previous if best is not None and previous is not None else None,
                        敏感性=sensitivity(batch)))


def round_text(state):
    lines = ["", "## 验证排名与逐轮诊断", "",
             f"按验证累计收益减最大回撤排序，含未达标结果。全局编号 {state.get('排行榜', [])}。"
             f"锁定编号 {state.get('锁定编号','—')}。{'、'.join(state.get('终检原因', []))}。{state.get('结束原因','')}",
             "占用率为日峰值名义金额均值除额度。分组列为成交笔数与已实现扣费损益占额度比例，未分配浮盈。"]
    for r in state.get("轮报", []):
        lines += ["", f"### 第 {r['轮次']} 轮 · {r['方向']}", "",
                  f"排名 {r['排名']}。{r['统计']}。{r['提醒']}",
                  f"相较上轮评分变化 {r['变化'] if r['变化'] is not None else '不可比'}。下一步 {r['计划']}",
                  f"单参数对照（字段、原值、新值、评分变化） {r['敏感性'] or '无可比组合'}"]
        for t in state["试验"]:
            if t["轮次"] != r["轮次"]:
                continue
            lines += ["", f"- #{t['编号']} {t.get('来源','旧记录')} · {t.get('模型','')} · {t['状态']} {t.get('原因','')}",
                      f"  研究依据 {t.get('依据') or '未提供'}"]
            for k in ("训练", "验证"):
                if k in t:
                    m = t[k]
                    lines.append(f"  {k}年化 {annual_text(m)}，累计 {m['收益']:.3%}，回撤 {m['回撤']:.3%}，开仓信号 {m.get('开仓信号','—')}，"
                                 f"指令 {m.get('指令行','—')} 行，成交 {m['成交笔数']} 笔/{m['成交日']} 日，"
                                 f"平均占用率 {m.get('平均占用率','—')}，周期胜率 {m.get('周期胜率','—')}。")
                    if "平均份额使用率" in m:
                        lines.append(f"  收盘份额使用率日均 {m['平均份额使用率']:.2%}，最高 {m['最高份额使用率']:.2%}，"
                                     f"使用日占比 {m['份额使用日占比']:.2%}。")
                    if "分红损益" in m:
                        lines.append(f"  {k}分红差额 {m['分红损益']:,.2f} 元，{m['分红覆盖']}。"
                                     f"持仓日占比 {m['持仓日占比']:.1%}，年化双腿成交额为额度的 {m['年化双腿成交额倍数']:.1f} 倍。")
            if "改动检验" in t:
                lines.append(f"  相对 #{t['参照编号']} 的变化（比例为小数） {t['改动检验']}")
            if "验证" in t:
                lines.append("  历史不足与建议 " + ("、".join(diagnose(t,state["配置"])) or "继续核对时段与成本稳定性"))
            if t["编号"] in r["排名"]:
                m = t["验证"]
                trend = t["规则"]["factor"] == "速度趋势"
                risk = "趋势延续可能获利，快速反转时易失效" if trend else "偏离收敛可能获利，持续单边偏离时易失效"
                if t["规则"]["factor"] == "当月持有":
                    risk = "只在当月合约首次出现时卖ETF买期货，期货相对ETF走弱或成本超过价差改善时亏损"
                lines.append(f"  {risk}。分组 {m.get('分组已实现',{})}。")
                if not m["成交日"]:
                    lines.append(f"  无法验证假设。先查触发与执行限制 {m.get('决策摘要',{})}。")
                elif m["收益"] <= 0 < t["训练"]["收益"]:
                    lines.append("  训练盈利未在验证延续，先查时段和换月差异，再比较半仓。")
                elif m.get("费用率",0)+m.get("滑点率",0) > abs(m["收益"]):
                    lines.append("  成本占额度比例超过验证净收益绝对值，优先比较降低换手后的收益。")
                else:
                    lines.append("  比较上午和下午单独开仓，核对减仓能否降低峰值占用及回撤。")
                lines += [f"  验证累计收益 {spark([v-1 for v in m['净值']])}",
                          f"  验证回撤 {spark(m.get('回撤序列',[]))}"]
    return lines

def spark(values):
    if not values:
        return "旧版未记录"
    low, high = min(values), max(values)
    seq = [values[round(i*(len(values)-1)/47)] for i in range(48)] if len(values)>48 else values
    graph = "".join("▁▂▃▄▅▆▇█"[round(7*(v-low)/(high-low or 1))] for v in seq)
    return f"{graph} （最低 {low:.3%}，最高 {high:.3%}）"
