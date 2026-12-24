# Strategy API v1. Only explicitly started, trusted local Python code is executed.
import ast
import hashlib
import itertools
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pandas as pd

from .. import workbuddy as wb, research, dividends, trade_review
from ..app_settings import local_path, output_directory
from ..basis import PRODUCTS
from ..signals import TIMES
from ..trading.simulate import simulate
from . import carry3, replay
from .directions import Signal, collect
from .discount import Market, Signals, Rule

HOME = Path(__file__).resolve().parents[1]
SOURCES = HOME / "strategies"
TYPES = {"int": int, "float": float, "str": str, "bool": bool}
MODES = carry3.MODES
UNIVERSE = ("IH","IF","IC","IM")


def digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def catalog():
    for path in sorted(SOURCES.glob("*.py")):
        if not path.name.startswith("_"):
            yield local_path(path)


@dataclass(frozen=True)
class Target:
    contract: str
    position: float
    reason: str
    reduce_by: float | None = None


@dataclass(frozen=True)
class Hold:
    reason: str = "等待"


class BaseStrategy:
    def __init__(self, params):
        self.p = SimpleNamespace(**params)

    def prepare(self, history):
        pass

    def on_fill(self, ctx, fill):
        pass


def parameter(field, value):
    kind = TYPES[field["type"]]
    if kind is float and type(value) is int:
        value = float(value)
    if type(value) is not kind:
        raise ValueError(f"{field['name']} 类型错误")
    if kind in (float, int):
        if not math.isfinite(value) or not field["min"] <= value <= field["max"]:
            raise ValueError(f"{field['name']} 越界")
        step = field["step"]
        if not math.isfinite(step) or step <= 0 or (kind is int and type(step) is not int):
            raise ValueError("参数步长无效")
        ticks = (value-field["min"])/step
        if abs(ticks-round(ticks)) > 1e-7:
            raise ValueError(f"{field['name']} 不符合步长")
    if "choices" in field and value not in field["choices"]:
        raise ValueError(f"{field['name']} 不在选项内")
    return value


class Spec:
    def __init__(self, source):
        self.source, self.sha = source, digest(source)
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node,ast.Call) and getattr(node.func,"attr","") in ("shift","diff","pct_change"):
                periods = next((k.value for k in node.keywords if k.arg=="periods"),node.args[0] if node.args else None)
                if isinstance(periods,ast.UnaryOp) and isinstance(periods.op,ast.USub):
                    raise ValueError("不支持负周期前视运算")
            if isinstance(node,ast.Call) and getattr(node.func,"attr","") in ("bfill","backfill"):
                raise ValueError("不支持使用未来行情回填")
        fields = {n.targets[0].id: ast.literal_eval(n.value) for n in tree.body
                  if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                  and n.targets[0].id in ("META", "PARAMS")}
        self.meta, self.params = fields["META"], fields["PARAMS"]
        if not isinstance(self.meta,dict) or not isinstance(self.params,dict):
            raise ValueError("声明须为字典")
        m = self.meta
        self.output = m.get("output","target")
        if self.output not in ("target","signals"):
            raise ValueError("output 须为 target 或 signals")
        if not all(isinstance(m.get(k), str) and m[k] for k in ("id","version","name","author","description")):
            raise ValueError("策略信息不完整")
        if not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,63}", m["id"]) or not m["products"] or not set(m["products"]) <= set(UNIVERSE):
            raise ValueError("策略编号或品种无效")
        if type(m["warmup"]) is not int or not 0 <= m["warmup"] <= 500:
            raise ValueError("预热日无效")
        if not any(isinstance(n, ast.ClassDef) and n.name == "Strategy" for n in tree.body):
            raise ValueError("缺少 Strategy 类")
        for k, field in self.params.items():
            if not k.isidentifier() or not field["name"] or type(field["optimize"]) is not bool:
                raise ValueError("参数声明无效")
        self.values({})

    def values(self, supplied):
        if supplied.keys()-self.params.keys():
            raise ValueError("未知参数，检查策略版本")
        return {k:parameter(f, supplied.get(k,f["default"])) for k,f in self.params.items()}

    def build(self, values):
        scope = dict(__name__="strategy_v1", BaseStrategy=BaseStrategy, Target=Target, Hold=Hold, Signal=Signal)
        exec(compile(self.source, self.meta["id"]+".py","exec"), scope)
        if not issubclass(scope["Strategy"], BaseStrategy):
            raise ValueError("Strategy 需要继承 BaseStrategy")
        return scope["Strategy"](self.values(values))


def candidates(spec, base, limit):
    if not 1 <= limit <= 500:
        raise ValueError("候选数量范围 1–500")
    base = spec.values(base)
    yield base
    # Single-parameter neighbours first, then combinations. Never materialise a full grid.
    axes = {}
    for k,f in spec.params.items():
        if not f["optimize"]:
            continue
        options = f.get("grid", f.get("choices"))
        if options is None:
            if f["type"] == "bool":
                options = [False, True]
            else:
                if f["type"] == "str":
                    raise ValueError("字符串参数需声明 choices")
                n = int(round((f["max"]-f["min"])/f["step"]))
                if n > 10000:
                    raise ValueError("请用 grid 指定有限的候选值")
                options = [round(f["min"]+i*f["step"],12) for i in range(n+1)]
                options.sort(key=lambda x:abs(x-base[k]))
        axes[k] = list(dict.fromkeys(parameter(f,x) for x in options if x != base[k]))
    count = 1
    # Give every optimisable parameter a turn before exhausting a long first axis.
    for i in range(max(map(len,axes.values()),default=0)):
        for k,options in axes.items():
            if count >= limit:
                return
            if i<len(options):
                yield dict(base,**{k:options[i]})
                count += 1
    for size in range(2,len(axes)+1):
        for keys in itertools.combinations([k for k in axes if axes[k]],size):
            for values in itertools.product(*(axes[k] for k in keys)):
                if count >= limit:
                    return
                yield dict(base, **dict(zip(keys,values)))
                count += 1


class Runtime:
    def __init__(self, strategy, market, cfg, warmup, trace):
        from .pairs import Paired
        self.paired = isinstance(strategy,Paired)
        if self.paired:
            strategy.trace = trace
        self.strategy, self.market, self.cfg = strategy, market, cfg
        # Reuse the research FIFO book and decomposition for actual fills.
        self.book = Signals(market, Rule(0), cfg)
        self.warmup, self.trace, self.log = warmup, trace, []
        self.stock = {}
        self.ctx = None

    def account(self, **values):
        self.stock = values

    def settle(self, day, fills):
        if not fills:
            return
        for f in fills:
            self.book.settle(day,[f])
            self.ctx.entries = {c:tuple(map(tuple,q)) for c,q in self.book.queue.items() if q}
            self.strategy.on_fill(self.ctx, dict(f))

    def receive(self,ctx,fills,tail=False):
        for f in fills:
            self.book.settle(ctx.day,[f])
        ctx.entries = {c:tuple(map(tuple,q)) for c,q in self.book.queue.items() if q}
        self.strategy.feedback(ctx,tail)

    def context(self, day, minute, lots):
        m = self.market
        i = m.offset[day]+minute
        d = i//240
        codes = m.codes[d]

        def quantile(field, days, q):
            if field not in m.fields or not 1 <= days <= self.warmup or not 0 <= q <= 100:
                raise ValueError("分位参数超过行情或预热范围")
            return tuple(m.lines(field, days, q)[d])

        def trailing(field, n):
            if field not in m.fields or not 1 <= n <= self.warmup*240:
                raise ValueError("回看窗口无效")
            return getattr(m,field)[i-n:i].copy()

        return SimpleNamespace(day=day, time=TIMES[minute], product=m.product,
            etf=PRODUCTS[m.product][1][:6], signal_only=False,
            codes=codes, lots=dict(lots), allowed=tuple(m.allowed[d]), quantile=quantile,
            trailing=trailing, switch_cost=self.book.switch_cost,
            **{field:tuple(getattr(m,field)[i]) for field in m.fields}, **self.stock)

    def __call__(self, day, minute, lots, fills):
        ctx = self.ctx = self.context(day,minute,lots)
        codes = ctx.codes
        ctx.entries = {c:tuple(map(tuple,self.book.queue[c])) for c in lots}
        if self.paired:
            self.receive(ctx,fills)
        else:
            self.settle(day,fills)
        if fills:
            ctx.entries = {c:tuple(map(tuple,self.book.queue[c])) for c in lots}
        result = self.strategy.on_bar(ctx)
        if isinstance(result, Hold):
            records = []
        elif isinstance(result, Target):
            if result.contract not in codes or not 0 <= result.position <= 1 or not result.reason:
                raise ValueError("目标合约、比例或原因无效")
            r = dict(期货=result.contract, 信号=int(result.position>0), 原因=result.reason)
            if result.reduce_by is None:
                r["目标仓位"] = float(result.position)
            elif result.position == 0 and 0 < result.reduce_by <= 1:
                r["本次比例"] = result.reduce_by
            else:
                raise ValueError("减仓比例无效")
            records = [r]
        else:
            raise ValueError("on_bar 必须返回 Target 或 Hold")
        if self.trace:
            self.log.append((day,ctx.time,getattr(result,"contract",""),getattr(result,"position",None),
                             getattr(result,"reduce_by",None),str(result.reason)))
        return records


@dataclass
class Sample:
    market: Market
    prepared: tuple
    fingerprint: str
    scope: str
    cash_events: object = dividends


def sample(root, product, policy, warmup, train, first="", last=""):
    if train:
        raw, (history, sessions), _ = wb.prepare(root,"训练",product,volume_days=policy.volume_days)
        days = sorted(raw.trade_date.unique())
        if len(days)<=warmup:
            raise ValueError("训练行情不足预热")
        sessions = tuple(s for s in sessions if s[0] >= days[warmup])
        sessions = sessions[:int(len(sessions)*.6)]
        if not sessions or sessions[-1][0] > wb.SPANS["训练"][1]:
            raise ValueError("开发区间无效")
        end = sessions[-1][0]
        raw = raw.loc[raw.trade_date.le(end)]
        front, calendar, _ = history
        front = front.loc[front.trade_date.le(end)]
    else:
        days = research.local_days(root,product)
        if len(days) <= warmup:
            raise ValueError("可用行情不足预热")
        selected = [d for d in days[warmup:] if (not first or d>=first) and (not last or d<=last)]
        if not selected:
            raise ValueError("区间内无预热后的交易日")
        start,end = selected[0], selected[-1]
        raw = research.read_minutes(root,product,days[0],end)
        front = raw.loc[raw.slot.eq("00")].sort_values("minute_end")
        replay.resolve(front,days[0],end,product)
        calendar = replay.session_calendar(root,front,product,datetime.fromisoformat(end).date())
        front = replay.volume_profile(front,policy.volume_days)
        sessions = tuple(replay.market_days(root,[product],start,end))
        if [s[0] for s in sessions] != selected:
            raise ValueError("交易日与行情不匹配")
    market = Market(raw,calendar,policy)
    fingerprint = hashlib.sha256(pd.util.hash_pandas_object(raw,index=False).values.tobytes()).hexdigest()
    history = front,calendar,raw.loc[raw.trade_date.ge(sessions[0][0])]
    return Sample(market,(history,sessions),fingerprint,"训练前段" if train else "人工回放",dividends.for_root(root))


def execute(root, spec, params, data, env, trace=True, progress=None):
    m, sessions = data.market, data.prepared[1]
    if m.product not in spec.meta["products"]:
        raise ValueError("不支持该品种")
    p,cfg,intraday = env
    algo = spec.build(params)
    warmup = spec.meta["warmup"]
    start = m.offset[sessions[0][0]]
    if start < warmup*240:
        raise ValueError("预热不足")
    algo.prepare({k:getattr(m,k)[start-warmup*240:start].copy() for k in m.fields})
    source = Runtime(algo,m,cfg,warmup,trace)
    if source.paired:
        from .standard import Execution
        if isinstance(algo.trader,Execution):
            p = algo.trader.constrain(p)
    if source.paired and (not cfg.sync or cfg.full_position or not p.opportunity_minutes):
        raise ValueError("组合回测需要同步双腿、目标仓位和机会窗口")
    if spec.output=="signals":
        return {"方向信号":collect(source,sessions,progress or (lambda *_:None))}
    meta = pd.DataFrame([dict(日期=sessions[0][0],期货=m.product+"00")])
    meta.attrs.update(触发模式="成交确认",策略=spec.meta["name"],源码摘要=spec.sha,
                      策略参数=json.dumps(spec.values(params),ensure_ascii=False))
    out = simulate(root,meta,sessions[-1][0],p,cfg,progress,prepared=data.prepared,
                   intraday=intraday,long_only=True,signal_source=source,cash_events=data.cash_events)
    carry3.lab.audit(out,data.cash_events)
    carry3.check_inventory(out,PRODUCTS[m.product][1][:6],intraday)
    if trace:
        out["策略判断"] = pd.DataFrame(source.log,columns=["日期","时间","合约","目标仓位","减仓比例","原因"])
    if trace and source.paired:
        out["仓位追踪"] = pd.DataFrame(algo.log)
        out["订单反馈"] = pd.DataFrame(algo.events,columns="日期 时间 任务 交易组 标的 方向 状态 数量 成交 余量 均价 原因".split())
    book = source.book
    out["参数"] = out["参数"].assign(自然收敛估算=book.natural,额外收敛估算=book.extra,未归因手数=book.unattributed)
    return out


def score(out):
    daily = out["每日"]
    nav = (1+daily.额度收益率).cumprod()
    dd = float((1-nav/nav.cummax().clip(lower=1)).max())
    annual = float(nav.iloc[-1]**(252/len(nav))-1) if nav.min()>0 else -1.
    active = int(daily.最大占用.gt(0).sum())
    return dict(年化=annual,回撤=dd,占用日=active,手续费=float(daily.手续费.sum()),
                评分=annual-dd if active>=3 and nav.min()>0 else None)


def sensitivity(ranking):
    # One-factor differences against the submitted defaults, not marginal causal effects.
    if not ranking:
        return []
    initial = next(r for r in ranking if r["序号"]==1)
    lines = []
    for r in ranking:
        changed = [k for k,v in r["params"].items() if v!=initial["params"][k]]
        if len(changed)==1:
            key = changed[0]
            lines.append(f"{key}  {initial['params'][key]} → {r['params'][key]}   年化变化 {r['年化']-initial['年化']:+.2%}"
                         f"   回撤变化 {r['回撤']-initial['回撤']:+.2%}   占用 {r['占用日']} 日")
    return lines


def folder(root):
    return local_path(output_directory(root)/"studio_v1")


def engine_id():
    modules = sorted(p for d in (HOME,HOME/"trading",HOME/"lab") for p in d.glob("*.py")
                     if not p.name.startswith("test"))
    return digest("".join(digest(p.read_text(encoding="utf-8-sig")) for p in modules))


def save(root,spec,data,env,mode,params,out,ranking,*,evaluation=None):
    path = local_path(folder(root)/(datetime.now().strftime("%Y%m%d_%H%M%S_")+uuid4().hex[:10]))
    path.mkdir(parents=True)
    p,cfg,intraday = env
    def dump(name, obj):
        (path/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf8")
    (path/"strategy.py").write_bytes(spec.source.encode("utf8"))
    dump("parameters.json",params)
    dump("execution.json",dict(policy=asdict(p),settings=asdict(cfg),intraday=intraday))
    dump("ranking.json",ranking)
    manifest = dict(meta=spec.meta,sha=spec.sha,engine=engine_id(),data=data.fingerprint,dividends=data.cash_events.VERSION,
                    product=data.market.product,mode=mode,scope=data.scope,spans=wb.SPANS,
                    first=data.prepared[1][0][0],last=data.prepared[1][-1][0],ranked=len(ranking))
    if spec.output=="target":
        # A missing NAV affects all four ETF-based signals. Keep the gap visible
        # to the human reviewer; never substitute the index or a future NAV.
        market = data.market
        manifest["missing_etf_days"] = [
            day for day,_,_ in data.prepared[1]
            if not np.isfinite(market.spot[market.offset[day]:market.offset[day]+240]).any()]
    if evaluation is not None:
        manifest["evaluation"] = evaluation
    if spec.output=="signals":
        events = out["方向信号"]
        events.to_csv(path/"directions.csv",index=False,encoding="utf-8-sig")
        manifest.update(scope="仅方向信号",mode="不撮合",legs=len(events),
                        groups=len(events.drop_duplicates(["日期","交易组"])))
    elif out is not None:
        curves,fills = trade_review.prepare(root,out)
        fills.to_parquet(path/"future_fills.parquet",index=False)
        if evaluation is not None:
            evaluation["curves"] = bool(curves)
        if curves:
            pd.concat(curves,names=["合约","minute_end"]).to_parquet(path/"curves.parquet")
        metrics = score(out)
        dump("metrics.json",metrics)
        manifest.update(metrics=metrics)
        for k,file in (("每日","equity"),("成交","trades"),("策略判断","decisions"),("组合","holdings")):
            out[k].to_parquet(path/(file+".parquet"),index=False)
        for k,frame in out.items():
            if k not in ("每日","成交","策略判断","组合"):
                # Some policy and order columns mix numeric and text values.
                frame.to_json(path/(k+".jsonl"),orient="records",lines=True,force_ascii=False,
                              double_precision=15,date_format="iso")
        dump("columns.json",{k:list(v.columns) for k,v in out.items()})
        (path/"analysis.md").write_text(
            f"# {spec.meta['name']} · {data.scope}\n\n年化 {metrics['年化']:.2%}，最大回撤 {metrics['回撤']:.2%}，"
            f"占用 {metrics['占用日']} 天，手续费 {metrics['手续费']:,.2f} 元。\n",encoding="utf8")
        daily = out["每日"]
        breakdown = [f"- {year} 年区间累计 {(1+g.额度收益率).prod()-1:.2%}，手续费 {g.手续费.sum():,.2f} 元"
                     for year,g in daily.groupby(daily.日期.str[:4])]
        with (path/"analysis.md").open("a",encoding="utf8") as handle:
            handle.write("\n"+"\n".join(breakdown)+"\n")
            if ranking:
                handle.write("\n相对初始参数的单项变化\n\n"+"\n".join(sensitivity(ranking))+"\n")
    # Publish last. Incomplete folders are invisible to the library.
    dump("manifest.tmp",manifest)
    (path/"manifest.tmp").rename(path/"manifest.json")
    return path


def run(root, spec, product, mode, params, *, optimize=0, first="", last="", env=None, progress=lambda *_:None):
    if product not in spec.meta["products"]:
        raise ValueError("策略不支持该品种")
    if spec.output=="signals" and optimize:
        raise ValueError("仅方向信号不参与收益优化，请先定义执行与仓位")
    env = env or carry3.environment(mode)
    params = spec.values(params)
    if optimize and (first or last):
        raise ValueError("优化固定使用训练前段，不接受自选日期")
    if optimize and not 1<=optimize<=500:
        raise ValueError("候选数量范围 1–500")
    for date_value in (first,last):
        if date_value:
            datetime.strptime(date_value,"%Y-%m-%d")
            if len(date_value)!=10:
                raise ValueError("日期格式 YYYY-MM-DD")
    data = sample(root,product,env[0],spec.meta["warmup"],bool(optimize),first,last)
    return evaluate(root,spec,data,env,mode,params,optimize,progress)


def evaluate(root,spec,data,env,mode,params,optimize,progress,*,resume=(),checkpoint=None):
    ranking = []
    if optimize:
        if spec.output!="target" or data.scope!="训练前段":
            raise ValueError("优化仅接受训练前段目标仓位策略")
        for i,values in enumerate(candidates(spec,params,optimize)):
            progress(f"开发样本 · 候选 {i+1}")
            if i<len(resume):
                if resume[i]["params"]!=values:
                    raise ValueError("候选与断点不一致")
                ranking.append(resume[i])
                continue
            result = execute(root,spec,values,data,env,False)
            ranking.append(dict(序号=i+1,params=values,**score(result)))
            if checkpoint:
                checkpoint(ranking)
            del result
        ranking.sort(key=lambda r:r["评分"] if r["评分"] is not None else -math.inf,reverse=True)
        if ranking[0]["评分"] is None:
            return save(root,spec,data,env,mode,params,None,ranking),None
        params = ranking[0]["params"]
    out = execute(root,spec,params,data,env,True,progress)
    if ranking and score(out) != {k:v for k,v in ranking[0].items() if k not in ("params","序号")}:
        raise ValueError("重复回测不一致，请检查随机数与策略状态")
    return save(root,spec,data,env,mode,params,out,ranking),out


def load(path):
    return json.loads(local_path(path).read_text(encoding="utf8"))


def records(root):
    for path in sorted(folder(root).glob("*/manifest.json"),reverse=True):
        try:
            yield path.parent,load(path)
        except (OSError,ValueError):
            continue


def restore(path):
    # Restore the archived run without executing strategy code or reading current quotes.
    out = {}
    for k,file in (("每日","equity"),("成交","trades"),("策略判断","decisions"),("组合","holdings")):
        out[k] = pd.read_parquet(local_path(path/(file+".parquet")))
    for k,columns in load(path/"columns.json").items():
        if k in out:
            continue
        if not re.fullmatch(r"[一-龥A-Za-z0-9_]+",k):
            raise ValueError("无效快照表名")
        lines = local_path(path/(k+".jsonl")).read_text(encoding="utf8").splitlines()
        out[k] = pd.DataFrame.from_records((json.loads(x) for x in lines if x),columns=columns)
    return out,restore_review(path)


def restore_review(path):
    fills = pd.read_parquet(local_path(path/"future_fills.parquet"))
    curves = {}
    curve_path = local_path(path/"curves.parquet")
    if curve_path.exists():
        curves = {code:part.droplevel(0) for code,part in pd.read_parquet(curve_path).groupby(level=0)}
    return curves,fills


def main():
    import argparse
    parser = argparse.ArgumentParser(description="独立策略开发样本优化")
    parser.add_argument("file",choices=[p.name for p in catalog()])
    parser.add_argument("product",choices=UNIVERSE)
    parser.add_argument("mode",choices=MODES)
    parser.add_argument("--limit",type=int,default=12,choices=range(1,501),metavar="1–500")
    args = parser.parse_args()
    spec = Spec(local_path(SOURCES/args.file).read_text(encoding="utf-8-sig"))
    from ..app_settings import Settings
    root = output_directory(Settings().data.get("output_directory") or str(wb.DEFAULT_OUTPUT))
    with wb._writer_lock(local_path(carry3.lab.folder(root)/"workbuddy")):
        path,_ = run(root,spec,args.product,args.mode,{},optimize=args.limit,progress=print)
    print(path/"ranking.json")


if __name__ == "__main__":
    main()
