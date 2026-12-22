"""Company-local training for three ETF pairs. No API or validation/holdout reads."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .. import workbuddy as wb
from ..app_settings import Settings, DEFAULT_OUTPUT, output_directory, local_path
from ..basis import PRODUCTS
from ..decision import Policy
from ..trading.simulate import simulate
from . import experiment as lab
from .discount import Market, Rule, Signals

UNIVERSE = ("IF","IC","IM")
MODES = ("窗口日内","理想日内","窗口单向","理想单向")
NAME = "carry3-v1"


def environment(mode):
    if mode not in MODES:
        raise ValueError("未知研究情景")
    free = mode.startswith("理想")
    policy = Policy(follow="完全跟随", max_ratio=1., ignore_opportunity=free)
    cfg = replace(wb.CFG, full_position=False, etf_slip=0., future_slip=0.,
                  instant=free, guaranteed=free, unlimited=free, fast=False)
    if free:
        cfg = replace(cfg, etf_fee=0., open_fee=0., close_fee=0., today_fee=0.)
    return policy,cfg,mode.endswith("日内")


def candidates(winner):
    for k,values in (("days",(20,60,90)),("size",(.5,.75)),("low",(10,30)),("high",(70,95))):
        for v in values:
            yield replace(winner,**{k:v})
    # Recombine learned parameters with other contract, entry and exit rules.
    yield replace(winner,entry="both",selection="best",allocation="ladder",exit="split")
    yield replace(winner,entry="ratio",selection="roll",allocation="core",exit="time",capture=.5)


def extras(path):
    if not path.exists():
        raise ValueError("缺少首轮返回的候选文件")
    if path.stat().st_size>32768:
        raise ValueError("候选文件过大")
    if path.stat().st_nlink != 1:
        raise ValueError("候选文件不能是硬链接")
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj,dict) or not set(obj)<={p+"/"+m for p in UNIVERSE for m in MODES}:
        raise ValueError("候选须按品种和模式分别提供")
    for k,items in obj.items():
        if not isinstance(items,list) or len(items)>4:
            raise ValueError("每组最多四个附加候选")
        for item in items:
            if not isinstance(item,dict) or not Rule(**item).family:
                raise ValueError("附加候选不能修改基线")
    return obj


def check_inventory(out,etf,intraday):
    # Independent of the simulator's order checks. Buys replenish only tomorrow.
    holdings = out["组合"]
    available = int(holdings.ETF底仓.iloc[0])
    inventory = available
    lots = {}
    days = 0
    for day,g in out["成交"].groupby("日期",sort=True):
        available = inventory
        sides = set()
        for f in g.itertuples():
            code = f.实际标的
            sign = 1 if f.方向.startswith("买") else -1
            if code==etf:
                sides.add(sign)
                inventory += sign*f.数量
                if sign<0:
                    available -= f.数量
                if available<0 or inventory>int(holdings.ETF底仓.iloc[0]):
                    raise ValueError(f"{day} 可卖库存或 ETF 方向异常")
            else:
                lots[code] = lots.get(code,0)+sign*f.数量
                if lots[code]<0 or f.方向 not in ("买开","卖平"):
                    raise ValueError(f"{day} 期货方向异常")
        days += int(len(sides)>1)
    if days and not intraday:
        raise ValueError("单向对照发生日内反向")
    return days


def gain(values):
    return float(np.prod(1+np.asarray(values))-1)


def evaluate(root, market, prepared, rule, mode):
    p,cfg,intraday = environment(mode)
    sessions = prepared[1]
    product = market.product
    source = Signals(market,rule,cfg)
    meta = pd.DataFrame([dict(日期=sessions[0][0],期货=product+"00")])
    meta.attrs["触发模式"] = "成交确认"
    out = simulate(root, meta, sessions[-1][0], p, cfg, prepared=prepared,
                   intraday=intraday, long_only=True, signal_source=source)
    lab.audit(out)
    flips = check_inventory(out,PRODUCTS[product][1][:6],intraday)
    daily,stats,fills = out["每日"],out["绩效"].iloc[0],out["成交"]
    if daily.日期.tolist()!=[s[0] for s in sessions] or pd.isna(stats.get("超额年化收益率")):
        raise ValueError("研究日期或最远月基准缺失")
    returns = daily.额度收益率.to_numpy()
    n = int(len(daily)*.6)
    active = int(daily.最大占用.iloc[:n].gt(0).sum())
    # Score only development days. Penalise drawdown, not the sign of later results.
    prefix = np.cumprod(1+returns[:n])
    drawdown = float((1-prefix/np.maximum.accumulate(np.maximum(prefix,1))).max())
    annual = float(prefix[-1]**(252/n)-1)
    years = {str(y):gain(g.额度收益率) for y,g in daily.groupby(daily.日期.str[:4])}
    attr = {k:float(daily[k].sum()) for k in ("期货损益","ETF价差损益","分红损益","手续费","滑点成本","净损益")}
    attr["已平自然收敛估算"] = float(source.natural)
    attr["已平额外收敛估算"] = float(source.extra)
    attr["已平未归因手数"] = int(source.unattributed)
    edges = np.linspace(n,len(returns),4,dtype=int)
    return dict(规则=asdict(rule),开发评分=annual-drawdown,开发年化=annual,开发占用日=active,
                开发回撤=drawdown,开发手续费=float(daily.手续费.iloc[:n].sum()),
                开发平均使用率=float(out["组合"].ETF份额使用率.iloc[:n].mean()),
                开发分年={str(y):gain(g.额度收益率) for y,g in daily.iloc[:n].groupby(daily.日期.iloc[:n].str[:4])},
                后段收益=gain(returns[n:]),后段分期=[gain(returns[l:r]) for l,r in zip(edges,edges[1:])],
                年化=float(stats.额度年化收益率),累计=gain(returns),回撤=float(stats.额度最大回撤),
                最远月年化超额=float(stats.超额年化收益率),分年收益=years,损益归因元=attr,
                平均份额使用率=float(out["组合"].ETF份额使用率.mean()),
                双腿换手倍数=float(fills.成交额.sum()/p.initial_cash),成交笔数=len(fills),
                同日双向天数=flips,撤余订单=int(stats.撤余订单数),完整周期=int(stats.已平周期))


def key(rule):
    return json.dumps(asdict(rule),sort_keys=True,ensure_ascii=False)


def search(evaluate_one,custom):
    pool = [Rule(i) for i in range(10)]
    def ranked():
        rows = [evaluate_one(rule) for rule in dict.fromkeys(pool)]
        return sorted([r for r in rows if r["规则"]["family"] and r["开发占用日"]>=3],
                      key=lambda r:r["开发评分"],reverse=True)
    first = ranked()
    if first:
        pool.extend(candidates(Rule(**first[0]["规则"])))
    final = ranked()
    if custom:
        # Keep the entire first-round pool even when a new rule wins.
        pool.extend(Rule(**r) for r in custom)
        extended = ranked()
        if extended and (not final or extended[0]["规则"] != final[0]["规则"]):
            pool.extend(candidates(Rule(**extended[0]["规则"])))
        final = ranked()
    base = evaluate_one(Rule(0))
    return dict(持有=base,首轮最优=first[0]["规则"] if first else None,
                排名=final,淘汰数=len(set(pool))-1-len(final),
                优胜规则=final[0]["规则"] if final else None,
                后段相对持有=final[0]["后段收益"]-base["后段收益"] if final else None)


def prepare(root,product):
    raw,(history,sessions),digest = wb.prepare(root,"训练",product)
    a,b = wb.SPANS["训练"]
    if raw.trade_date.max()>b or any(not a<=d<=b for d,_,_ in sessions):
        raise ValueError("行情超出训练边界")
    market = Market(raw,history[1],environment(MODES[0])[0])
    sessions = tuple(s for s in sessions if market.offset[s[0]]>=90*240)
    if len(sessions)<120 or sessions[-1][0]!=b:
        raise ValueError("至少需要 90 个预热日和 120 个训练日")
    return market,(history,sessions),digest


def signature():
    folder = Path(__file__).resolve().parents[1]
    files = ("lab/carry3.py","lab/discount.py","lab/experiment.py","workbuddy.py","strategy.py",
             "execution.py","backtest.py","benchmark.py","decision.py","liquidity.py","basis.py",
             "signals.py","dividends.py","opportunity.py","trading/simulate.py","trading/portfolio.py")
    code = sha256(b"".join((folder/f).read_bytes() for f in files)).hexdigest()
    return [code,wb.dividends.VERSION,wb.SPANS["训练"],[list(map(asdict,environment(m)[:2])) for m in MODES]]


def run(root,stage="start"):
    if stage not in ("start","finish"):
        raise ValueError("仅支持 start 或 finish")
    a,b = wb.SPANS["训练"]
    if not wb.dividends.DISTRIBUTIONS or not wb.dividends.FIRST<=a<=b<=wb.dividends.LAST:
        raise ValueError("分红覆盖不足")
    if wb.record(root).exists() and "验证名单" in lab.load(wb.record(root)):
        raise ValueError("已有锁定名单，不能追加训练")
    sig = signature()
    job = sha256(json.dumps(sig,sort_keys=True).encode()).hexdigest()[:16]
    path = local_path(root/"workbuddy"/"reports"/f"{NAME}-{job}.json")
    path.parent.mkdir(parents=True,exist_ok=True)
    state = lab.load(path) if path.exists() else dict(signature=sig,markets={},rows={})
    if state["signature"]!=sig:
        raise ValueError("配置冲突，请保留原研究")
    proposal = local_path(root/"workbuddy"/"strategies"/f"{NAME}-{job}.json")
    proposal.parent.mkdir(parents=True,exist_ok=True)
    custom = {}
    if stage=="finish":
        if not state.get("ready"):
            raise ValueError("先完成 start")
        custom = extras(proposal)
        if state.setdefault("frozen",custom)!=custom:
            raise ValueError("候选已经冻结，请勿修改")
        lab.save(path,state)
    report = dict(训练边界=[a,b],任务=job,分组={},交叉测试={})
    dates = None
    # Load one product at a time. Freeze all twelve winners before any transfers.
    for cross in ((False,True) if stage=="finish" else (False,)):
        for product in UNIVERSE:
            market,prepared,digest = prepare(root,product)
            days = [s[0] for s in prepared[1]]
            if dates is None:
                dates = days
                cut = int(len(days)*.6)
                edges = np.linspace(cut,len(days),4,dtype=int)
                report.update(实际训练=[days[0],days[-1]],开发截止=days[cut-1],
                              后段分期=[[days[l],days[r-1]] for l,r in zip(edges,edges[1:])])
            if days!=dates or state["markets"].setdefault(product,digest)!=digest:
                raise ValueError("训练日期或行情快照不一致，停止并保留断点")
            for mode in MODES:
                name = product+"/"+mode
                cache = state["rows"].setdefault(name,{})
                def one(rule):
                    k = key(rule)
                    if k not in cache:
                        cache[k] = evaluate(root,market,prepared,rule,mode)
                        lab.save(path,state)
                        print(name,len(cache),"完成 S"+str(rule.family),flush=True)
                    return cache[k]
                if not cross:
                    report["分组"][name] = search(one,custom.get(name,[]))
                else:
                    tests = report["交叉测试"][name] = {}
                    for origin,group in report["分组"].items():
                        src,env = origin.split("/")
                        if origin!=name and (src==product or env==mode) and group["优胜规则"]:
                            tests[origin] = one(Rule(**group["优胜规则"]))
            del market,prepared
    if stage=="start":
        feedback = dict(任务=job,开发截止=report["开发截止"],分组={})
        for name,group in report["分组"].items():
            feedback["分组"][name] = [{k:v for k,v in row.items() if k=="规则" or k.startswith("开发")}
                                    for row in [group["持有"],*group["排名"]]]
        brief = local_path(path.with_suffix(".development.json"))
        lab.save(brief,feedback)
        if not proposal.exists():
            lab.save(proposal,{k:[] for k in report["分组"]})
        state["ready"] = True
        lab.save(path,state)
        print("开发反馈",brief)
        print("已冻结" if "frozen" in state else "可补充候选",proposal)
        return feedback
    summary = local_path(path.with_suffix(".summary.json"))
    lab.save(summary,report)
    print("训练完成，汇总",summary)
    return report


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("stage",choices=("start","finish"))
    args = parser.parse_args()
    root = output_directory(Settings().data.get("output_directory") or str(DEFAULT_OUTPUT))
    with wb._writer_lock(local_path(lab.folder(root)/"workbuddy")):
        run(root,args.stage)
