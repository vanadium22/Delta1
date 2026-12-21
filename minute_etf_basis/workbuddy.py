"""Company-local WorkBuddy CLI. Fixed IM development samples, no final-test entry."""
import argparse
import ast
from dataclasses import asdict
from datetime import date, datetime
from hashlib import sha256
import json
import re
from time import monotonic

import pandas as pd

from dashboard.marketdata.bars import _atomic_bytes, _writer_lock
from . import dividends, research
from .app_settings import DEFAULT_OUTPUT, local_path, output_directory
from .decision import Policy
from .execution import Settings
from .lab import experiment as lab, feedback, formula, rules
from .liquidity import history_start, volume_profile
from .signals import normalize_intents

SPANS = {"训练":["2023-03-01","2025-10-16"], "验证":["2025-10-17","2026-05-13"]}
# Only calendar links for the last two risk checks. No subsequent partition reads.
CALENDAR = {"2025-10-16":"2025-10-17","2025-10-17":"2025-10-20",
            "2026-05-13":"2026-05-14","2026-05-14":"2026-05-15"}
BASE = dict(rules.FRONT, size=1.)
EXAMPLE = """# 只用截至当前分钟的量。q 使用此前完整交易日。
low = q(basis, 30, 25)
high = q(basis, 30, 90)
enter = basis <= low
leave = basis >= high
size = 1
"""
NAME = "WorkBuddy-IM00-v1"
CFG = Settings(sync=True, twap_at_close=True)
POLICY = Policy(opportunity_minutes=None)  # Frozen IM experiment


def workspace(root):
    return local_path(output_directory(root)/"workbuddy"/"strategies")


def record(root):
    return local_path(lab.folder(root)/(NAME+".json"))


def initial():
    # Keep the frozen execution schema for existing WorkBuddy jobs.
    settings = asdict(CFG)
    for key in ("instant","full_position","unlimited","guaranteed"):
        settings.pop(key)
    return dict(版本=2, 来源="WorkBuddy", 区间=SPANS, 交易={k:v for k,v in asdict(POLICY).items() if k not in ('opportunity_minutes','volume_days','ignore_opportunity')}, 撮合=settings,
                分红版本=dividends.VERSION, 配置=dict(品种="IM", 模型="WorkBuddy", 方向=feedback.LONG_ONLY,
                轮次=0, 调用上限=0, 最少成交日=3, 回撤上限=.05, 保留数=10),
                试验=[], 轮报=[], 调用=0, tokens=0, 未报用量=0, 日志=[], 状态="待训练", 摘要={})


def snapshot(root, name):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,50}\.(py|json)", name):
        raise ValueError("仅允许策略目录下英文文件名 .py 或 .json")
    path = local_path(workspace(root)/name)
    if path.stat().st_size > 8192 or path.stat().st_nlink != 1:
        raise ValueError("文件过大或为硬链接")
    source = path.read_text(encoding="utf-8-sig")
    if name.endswith(".json"):
        spec = rules.validate(json.loads(source))
        if spec["side"] != 1 or spec["slots"] != ["00"]:
            raise ValueError("只接受卖ETF买IM00的规则")
        return dict(规则=spec)
    return dict(脚本=source, 策略名=name)


def digest(item):
    canonical = (ast.dump(formula.parse(item["脚本"])) if "脚本" in item
                 else json.dumps(item["规则"], sort_keys=True))
    if item.get("合约","00")!="00":
        canonical = item["合约"]+"|"+canonical
    return sha256(canonical.encode()).hexdigest()


def prepare(root, phase, product="IM", spans=None, links=None, volume_days=30):
    first, last = (spans or SPANS)[phase]
    for month in pd.period_range(first, last, freq="M"):
        if not research._path(root, product, str(month)).is_file():
            raise ValueError(f"缺少 {product} {month} 分区")
    raw = research.read_minutes(root, product, history_start(date.fromisoformat(first), max(60, volume_days)), last)
    front = raw.loc[raw.slot.eq("00")].sort_values("minute_end")
    if raw.trade_date.max() != last or first not in set(front.trade_date):
        raise ValueError("样本首末日缺失")
    lab.resolve(front, front.trade_date.min(), last, product)
    calendar = dict(zip(front.anchor_date, front.trade_date))
    calendar.update(CALENDAR if links is None else links)
    history = volume_profile(front, volume_days), calendar, raw.loc[raw.trade_date.ge(first)]
    prepared = history, tuple(lab.market_days(root, [product], first, last))
    fingerprint = sha256(pd.util.hash_pandas_object(raw, index=False).values.tobytes()).hexdigest()
    return raw, prepared, fingerprint


def evaluate(root, phase, trial, data):
    first, last = SPANS[phase]
    raw, prepared, _ = data
    def signals(end):
        part = raw.loc[raw.trade_date.le(end)]
        if "脚本" in trial:
            return formula.generate(part, first, end, trial["脚本"])
        return rules.signals(part, "IM", first, end, trial["规则"])
    frame = signals(last)
    if not signals(first).equals(frame.loc[frame.日期.eq(first)]):
        raise ValueError("首日截断复算不一致")
    out = lab.simulate(root, normalize_intents(frame), last, POLICY, CFG, prepared=prepared)
    return lab.metrics(out)


def view(trial):
    result = feedback.public_feedback(trial)
    if "训练" in trial:
        m = trial["训练"]
        issues = feedback.reasons(m, {"回撤上限":.05,"最少成交日":3})
        if m.get("费用率",0)+m.get("滑点率",0) > abs(m["收益"]):
            issues.append("成本高，检查换手和开平间距")
        if m.get("ETF成交率") is not None and m["ETF成交率"] < .9:
            issues.append("ETF成交不足，检查目标仓位和时段")
        if m.get("平均份额使用率",1)<.25:
            issues.append("日均收盘份额使用不足四分之一，比较使用天数和仓位，勿追求频繁成交")
        if m.get("盈利月占比",1) < .5:
            issues.append("检查收益集中与最差月")
        result["训练不足"] = issues
    result.update(编号=trial["编号"], 轮次=trial["轮次"])
    if trial.get("来源") == "WorkBuddy":
        result.update(名称=trial.get("策略名","规则"), 依据=trial.get("依据"), 原因=trial.get("原因",""),
                      进度=trial["状态"])
    return result


def history(root):
    current = record(root)
    locked = current.exists() and "验证名单" in lab.load(current)
    for path in sorted(lab.folder(root).glob("*.json")):
        try:
            state = lab.load(path)
            if state["配置"]["品种"] != "IM" or any(state["区间"][p] != span for p,span in SPANS.items()):
                continue
            for t in state["试验"]:
                if state.get("来源") != "WorkBuddy":
                    if "规则" not in t:
                        continue
                    spec = rules.validate(t["规则"])
                    if spec["side"] != 1 or spec["slots"] != ["00"]:
                        continue
                if not locked:
                    if "训练" not in t and state.get("来源") != "WorkBuddy":
                        continue
                    t = {k:v for k,v in t.items() if k != "验证"}
                    if "训练" in t:
                        t.update(状态="已训练", 原因="")
                yield dict(任务=path.stem, 已锁定编号=state.get("验证名单",[]),
                           同步=state.get("撮合",{}).get("sync",False),
                           普通TWAP免滑点=state.get("撮合",{}).get("twap_at_close",False), **view(t))
        except (OSError, KeyError, TypeError, ValueError):
            continue


def training_order(s):
    return sorted((t for t in s["试验"] if "训练" in t),
                  key=lambda t: t["训练"]["收益"]-t["训练"]["回撤"], reverse=True)


def report(s):
    from .lab.screen import label
    from . import benchmark
    if s["配置"]["品种"]=="共享资金":
        from .lab.shared import sections
        return "\n".join(sections([dict(组合=t["分配"],组合绩效=t["训练"]) if t else {}
                    for n in range(1,s["配置"]["轮次"]+1)
                    for t in [next((x for x in s["试验"] if x["轮次"]==n),None)]],[]))
    lines = ["# WorkBuddy "+("全部" if s["配置"]["品种"]=="全部" else "IM00")+" 研究", "", f"{s['状态']}，仅训练和锁定验证。外部模型用量未接入。",
             f"样本 {s['区间']}。同步成交，普通 TWAP 不加滑点。分红版本 {s['分红版本']}。",
             f"训练累计收益减回撤前三 {[t['编号'] for t in training_order(s)[:3]]}。",
             f"验证名单 {s.get('验证名单','未锁定')}。验证累计收益减回撤排名 {s.get('排行榜',[])}，含待优化方案。",
             "各段从中性仓开始。年化按 252 个交易日复合。未进行最终检验。"]
    for t in s["试验"]:
        lines.extend(["", f"## 第 {t['轮次']} 轮 #{t['编号']} {t.get('品种','IM')} {label(t) if '品种' in t else '卖ETF买期货'} {t['策略名']}  {t['状态']}",
                      t["依据"]["假设"], t.get("原因",""), t.get("版本摘要","")])
        for phase in SPANS:
            if phase in t:
                m = t[phase]
                if benchmark.describe(m):
                    lines.append(f"- {phase} "+benchmark.describe(m))
                    lines.extend(benchmark.curves(m))
                lines.append(f"- {phase}年化 {feedback.annual_text(m)}，最大回撤 {m['回撤']:.3%}，"
                             f"成交 {m['成交日']} 天，完整周期 {m['完整周期']}，盈利月占比 {m['盈利月占比']:.1%}，"
                             f"平均偏离 {m['平均ETF偏离率']:.1%}，成本率 {m['费用率']+m['滑点率']:.3%}。")
        if "验证" in t:
            lines.append("、".join(feedback.diagnose(t,s["配置"])) or "继续核对换手、月度表现和成本。")
    return "\n".join(lines)


def save(path, s, stage):
    s["阶段"] = stage
    s["日志"] = s["日志"][-99:]+[datetime.now().isoformat(timespec="seconds")+" "+stage]
    lab.save(path, s)
    _atomic_bytes(local_path(path.with_suffix(".md")), report(s).encode())


def run(root, action, names, note="", *, proposals=None):
    if action not in ("train", "validate"):
        raise ValueError("不支持的研究动作")
    path = record(root)
    with _writer_lock(local_path(path.parent/"workbuddy")):
        s = lab.load(path) if path.exists() else initial()
        for t in s["试验"]:
            if t["状态"] == "待训练":
                t.update(状态="模拟异常", 原因="上轮中断，请重新提交该文件")
        if any(s[k] != initial()[k] for k in ("来源","区间","交易","撮合","分红版本")):
            raise ValueError("样本、交易参数或分红版本已变，请核对原任务")
        if not dividends.DISTRIBUTIONS or not dividends.FIRST <= SPANS["训练"][0] <= SPANS["验证"][1] <= dividends.LAST:
            raise ValueError("需先部署覆盖两段的分红文件")
        rows = s["试验"]
        phase = "训练" if action == "train" else "验证"
        if phase == "训练":
            if "验证名单" in s:
                raise ValueError("已锁定验证名单，不再接受训练")
            if not names or len(names)>20 or not note.strip() or len(note)>300:
                raise ValueError("每轮 1–20 个文件，附 1–300 字研究依据")
            if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,50}\.(py|json)", name) for name in names):
                raise ValueError("请使用策略目录下的英文文件名")
            jobs = [] if any(t.get("规则")==BASE and "训练" in t for t in rows) else [dict(规则=BASE)]
            jobs.extend(dict(文件=name) for name in names)
        else:
            ids = sorted(set(map(int, names)))
            if not ids or any(i<1 or i>len(rows) or "训练" not in rows[i-1] for i in ids):
                raise ValueError("须指定已完成训练的编号")
            if not any(rows[i-1].get("规则")==BASE for i in ids):
                raise ValueError("验证名单须包含已训练的满仓基准")
            if "验证名单" in s and ids != s["验证名单"]:
                raise ValueError("不可更换已锁定名单")
            jobs = [rows[i-1] for i in ids if "验证" not in rows[i-1]]
            if not jobs:
                return [view(rows[i-1]) for i in ids]
            if prepare(root,"训练")[2] != s["摘要"]["训练"]:
                raise ValueError("训练行情已变化")
            s["验证名单"] = ids
            save(path,s,"验证名单已锁定")
        data = prepare(root,phase)
        if s["摘要"].setdefault(phase,data[2]) != data[2]:
            raise ValueError("行情摘要改变")
        n = s["配置"]["轮次"] + (phase=="训练")
        s["配置"]["轮次"] = n
        results = []
        s["状态"] = phase+"处理中"
        for job in jobs:
            start = monotonic()
            if phase == "训练":
                t = dict(编号=len(rows)+1, 轮次=n, 来源="WorkBuddy", 模型="WorkBuddy",
                         依据={"假设":note if "文件" in job else "IM00 30日25/90满仓基准"},
                         状态="待训练", 策略名=job.get("文件","满仓基准"))
                rows.append(t)
            else:
                t = job
            save(path,s,f"{phase} #{t['编号']} 生成信号与复算")
            try:
                if phase == "训练":
                    if "文件" in job and proposals is not None:
                        proposal = proposals[job["文件"]]
                        t.update(脚本=proposal["脚本"],研究方向=proposal["方向"])
                    else:
                        t.update(snapshot(root, job["文件"]) if "文件" in job else job)
                    t["版本摘要"] = digest(t)
                    prior = next((r for r in rows[:-1] if r.get("版本摘要")==t["版本摘要"] and "训练" in r),None)
                    if prior:
                        t.update(状态="重复", 原因=f"同 #{prior['编号']}")
                if t["状态"] != "重复":
                    if digest(t) != t["版本摘要"]:
                        raise ValueError("策略快照校验失败")
                    t[phase] = evaluate(root,phase,t,data)
                    issues = [p+x for p in SPANS if p in t for x in feedback.reasons(t[p],s["配置"])]
                    t.update(状态="已训练" if phase=="训练" else ("未通过" if issues else "候选"),
                             原因="、".join(issues))
                    s["最近有效"] = datetime.now().isoformat(timespec="seconds")
            except (SyntaxError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError, OSError) as exc:
                detail = str(exc)[:120] if isinstance(exc, ValueError) and "脚本" in t else ""
                t.pop(phase,None)
                t.update(状态="模拟异常", 原因=phase+type(exc).__name__+" "+detail)
            s["耗秒"] = round(s.get("耗秒",0)+monotonic()-start,2)
            results.append(view(t))
            save(path,s,f"{phase} #{t['编号']} {t['状态']}")
            if t.get("规则")==BASE and phase not in t:
                break
        if phase == "训练":
            s["状态"] = "训练完成" if any("训练" in t for t in rows) else "训练失败"
        else:
            s["状态"] = "验证完成，未终检" if all("验证" in rows[i-1] for i in ids) else "验证待续"
        s["排行榜"] = [t["编号"] for t in feedback.rank(rows)]
        save(path,s,s["状态"])
        return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="WorkBuddy IM00 离线研究")
    parser.add_argument("--root", default=str(DEFAULT_OUTPUT), help="与应用一致的本机行情目录")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("history")
    train = sub.add_parser("train")
    train.add_argument("files", nargs="+")
    train.add_argument("--note", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("ids", nargs="+", type=int)
    args = parser.parse_args(argv)
    root = output_directory(args.root)
    if args.command == "init":
        directory = workspace(root)
        directory.mkdir(parents=True, exist_ok=True)
        example = local_path(directory/"example.py")
        if not example.exists():
            with example.open("x", encoding="utf8") as stream:
                stream.write(EXAMPLE.replace("30, 25", "30, 35"))
        print(directory)
        print(dividends.STATUS)
        return
    if args.command == "history":
        rows = history(root)
    else:
        rows = run(root, args.command, args.files if args.command=="train" else args.ids,
                   getattr(args,"note",""))
    for row in rows:
        print(json.dumps(row, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
