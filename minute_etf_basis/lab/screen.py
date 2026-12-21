"""Shared product/side screening, never promotes a result to final acceptance."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
from time import monotonic
from uuid import uuid4

from .. import workbuddy as wb, benchmark
from ..basis import PRODUCTS
from ..signals import normalize_intents
from . import provider, experiment as lab, feedback, formula, rules, evolution, carry, regimes

ALL = "全部"
LONG, SHORT = "卖ETF买期货","买ETF卖期货"


def direction(t):
    return t.get("方向值",t.get("规则",{}).get("side"))


def label(t):
    return {1:LONG,-1:SHORT}.get(direction(t),"—")


def expand(items, products, both=True):
    for product in products:
        for item in items:
            if "状态" in item:
                if product==products[0]:
                    yield item.copy()
                continue
            for side in ((1,-1) if both else (1,)):
                t = dict(item,品种=product,方向值=side)
                if "规则" in t:
                    t["规则"] = dict(t["规则"],side=side)
                yield t


def simulate(t, state, data, root, policy, cfg, check):
    trial = t.copy()
    product = trial["品种"]
    issues = []
    for phase,(raw,prepared,_) in data.items():
        check()
        a,b = state["区间"][phase]
        def signal(last):
            if "基准" in trial:
                return carry.signals(raw,product,a,last,trial["基准"],prepared[0][1],policy)
            if "脚本" in trial:
                return formula.generate(raw,a,last,trial["脚本"],product,trial["方向值"],trial.get("合约","00"))
            return rules.signals(raw.loc[raw.trade_date.le(last)],product,a,last,trial["规则"])
        try:
            frame = signal(b)
            if not signal(a).equals(frame.loc[frame.日期.eq(a)]):
                raise ValueError("前缀不一致")
            trial["开始回测"] = True
            selected = trial.get("基准") or ("B3" if trial.get("合约","00")!="00" else "")
            out = lab.simulate(root,normalize_intents(frame),b,carry.policy(policy,selected),cfg,check,prepared=prepared)
            if selected=="B1":
                trial["理论收敛"] = carry.theoretical(raw,a,b)
            trial[phase] = lab.metrics(out)
            if phase=="训练" and state.get("来源")=="WorkBuddy":
                evolution.annotate(trial,frame,out)
            issues.extend(phase+x for x in feedback.reasons(trial[phase],state["配置"]))
        except (ArithmeticError,ValueError,TypeError,KeyError,RecursionError,SyntaxError) as exc:
            trial.pop(phase,None)
            trial.update(状态="模拟异常",原因=phase+type(exc).__name__)
            return trial
    status = ("未通过" if issues else "候选") if "验证" in data else "已训练"
    trial.update(状态=status,原因="、".join(issues))
    return trial


def batch(root, state, policy, cfg, phases, check, save, links=None):
    pending = state["当前"]["待测"]
    rows = state["试验"]
    seen = {(t["品种"],direction(t),t["版本摘要"]) for t in rows if "版本摘要" in t and phases[-1] in t}
    while pending:
        check()
        product = pending[0].get("品种")
        group = []
        for item in pending:
            if item.get("品种") != product:
                break
            group.append(item)
        data = {}
        if product:
            try:
                for phase in phases:
                    check()
                    data[phase] = wb.prepare(root,phase,product,state["区间"],links,policy.volume_days)
            except (ValueError,FileNotFoundError,KeyError) as exc:
                for item in group:
                    item.update(状态="模拟异常",原因=product+" 行情缺失或不完整 "+type(exc).__name__)
            for phase,(_,_,fingerprint) in data.items():
                if state["摘要"].setdefault(product+phase,fingerprint)!=fingerprint:
                    raise ValueError(product+" 行情发生变化，无法合并")
        codes = {}
        if state.get("来源")=="WorkBuddy" and "训练" in data:
            codes = regimes.classes(data["训练"][0],product)
            base = next((t["训练"] for t in rows if t.get("基准")=="B1" and
                         t["品种"]==product and "训练" in t),None)
            for old in rows:
                if old["品种"]==product and "训练" in old:
                    upgrade = "基准缺失日" not in old["训练"]
                    benchmark.enrich(root,product,old["训练"])
                    if "稳定性" not in old or upgrade:
                        old["稳定性"] = regimes.evaluate(old["训练"],codes,base)
        tasks = []
        for i,t in enumerate(group,len(rows)+1):
            t.update(轮次=state["当前"]["轮次"],编号=i)
            if "状态" not in t:
                t["版本摘要"] = "carry-v1-"+t["基准"] if "基准" in t else wb.digest(t)
                key = product,direction(t),t["版本摘要"]
                if key in seen:
                    t.update(状态="重复",原因="同品种同方向已有相同策略")
                seen.add(key)
            tasks.append(t)
        save(f"{product or '模型'} · 第{state['当前']['轮次']}轮，处理 {len(tasks)} 项")
        def work(t):
            return t if "状态" in t else simulate(t,state,data,root,policy,cfg,check)
        with ThreadPoolExecutor(max_workers=state["配置"].get("并行",1)) as pool:
            for trial in pool.map(work,tasks):
                if state.get("来源")=="WorkBuddy":
                    if codes and "训练" in trial:
                        if trial.get("基准")=="B1":
                            base = trial["训练"]
                        trial["稳定性"] = regimes.evaluate(trial["训练"],codes,base)
                    evolution.compare(trial,rows)
                    if "脚本" in trial:
                        trial["持有对照"] = carry.incremental(trial,rows)
                rows.append(trial)
                pending.pop(0)
                if phases[-1] in trial:
                    state["最近有效"] = datetime.now().isoformat(timespec="seconds")
                save(f"#{trial['编号']} {product} {label(trial)} {trial['状态']}")
        data.clear()


def wb_path(root):
    return wb.local_path(lab.folder(root)/"WorkBuddy-ALL-v1.json")


def wb_run(root,scripts,note,*,model="WorkBuddy",check=None,progress=None):
    path = wb_path(root)
    with wb._writer_lock(wb.local_path(path.parent/"workbuddy")):
        if wb.record(root).exists() and "验证名单" in lab.load(wb.record(root)):
            raise ValueError("验证名单已锁定")
        s = lab.load(path) if path.exists() else wb.initial()
        if any(s[k]!=wb.initial()[k] for k in ("交易","撮合","分红版本","区间")):
            raise ValueError("研究配置或分红已变化")
        first,last = s["区间"]["训练"]
        if not wb.dividends.DISTRIBUTIONS or not wb.dividends.FIRST<=first<=last<=wb.dividends.LAST:
            raise ValueError("请先部署分红文件")
        if "验证名单" in s:
            raise ValueError("验证名单已锁定")
        if "当前" not in s:
            s["配置"].update(品种=ALL,方向="综合",并行=2)
            s["配置"]["轮次"]+=1
            items = [dict(来源="WorkBuddy" if model=="WorkBuddy" else "前端自主",模型=model,策略名=k,依据={"假设":note},研究方向=v["方向"],脚本=v["脚本"],继承=v.get("继承"),合约=v.get("合约","00"))
                     for k,v in scripts.items()]
            jobs = []
            for p in PRODUCTS:
                for t in expand([dict(规则=wb.BASE,来源="WorkBuddy",模型="WorkBuddy",策略名="满仓基准",
                                      依据={"假设":"30日 25/90 镜像对照"})], [p]):
                    if not any(r.get("品种")==p and r.get("规则")==t["规则"] and "训练" in r for r in s["试验"]):
                        jobs.append(t)
                for code,name in carry.NAMES.items():
                    if not any(r.get("品种")==p and r.get("基准")==code and ("训练" in r or scripts)
                               for r in s["试验"]):
                        jobs.append(dict(品种=p,方向值=1,基准=code,来源="WorkBuddy",模型="固定基准",
                                         策略名=name,依据={"假设":name+"，独立额度重放"}))
                jobs.extend(expand(items,[p]))
            if not scripts:
                for p in PRODUCTS:
                    old = [t for t in s["试验"] if t["品种"]==p and "训练" in t]
                    if not any("稳定性" not in t or "基准缺失日" not in t["训练"] for t in old) or any(t["品种"]==p for t in jobs):
                        continue
                    if check:
                        check()
                    raw,_,digest = wb.prepare(root,"训练",p,s["区间"])
                    if s["摘要"].get(p+"训练")!=digest:
                        raise ValueError(p+" 旧训练行情摘要不一致")
                    codes = regimes.classes(raw,p)
                    base = next((t["训练"] for t in old if t.get("基准")=="B1"),None)
                    for t in old:
                        upgrade = "基准缺失日" not in t["训练"]
                        benchmark.enrich(root,p,t["训练"])
                        if "稳定性" not in t or upgrade:
                            t["稳定性"] = regimes.evaluate(t["训练"],codes,base)
                    del raw,_
            if not jobs:
                s["配置"]["轮次"]-=1
                lab.save(path,s)
                return
            s["当前"] = dict(轮次=s["配置"]["轮次"],待测=jobs,文件=list(scripts))
        if s["当前"]["文件"] != list(scripts):
            raise ValueError("请先续跑原批次")
        s["状态"]="多标的训练中"
        def save(stage):
            wb.save(path,s,stage)
            if progress:
                progress(stage)
        save("准备训练")
        batch(root,s,wb.POLICY,wb.CFG,["训练"],check or (lambda *_:None),save)
        del s["当前"]
        s["状态"]="多标的训练完成"
        save(s["状态"])


def api_run(root,config,policy,cfg,ask,report,stop,resume=None):
    with wb._writer_lock(lab.folder(root)):
        return _api(root,config,policy,cfg,ask,report,stop,resume)


def _api(root,config,policy,cfg,ask,report,stop,resume):
    folder = lab.folder(root)
    path = wb.local_path(resume) if resume else folder/("ALL-"+uuid4().hex[:12]+".json")
    if path.parent!=folder:
        raise ValueError("任务路径无效")
    if resume:
        s = lab.load(path)
        if s.get("来源")!="多标的API" or s["状态"] not in ("运行中","暂停","中断"):
            raise ValueError("不可续跑")
        config = s["配置"]
        cfg,policy = type(cfg)(**s["撮合"]),type(policy)(**({"opportunity_minutes":None} | s["交易"]))
        if s["分红版本"]!=wb.dividends.VERSION:
            raise ValueError("分红版本已变化")
    else:
        config = feedback.DEFAULTS | config
        first = config["起始"] or wb.SPANS["训练"][0]
        last = config["结束"] or wb.SPANS["训练"][1]
        if last>wb.SPANS["验证"][1] or first>=last:
            raise ValueError("全部标的限已开放区间，结束日最晚 "+wb.SPANS["验证"][1])
        if not (1<=config["并行"]<=4 and 3<=config["候选数"]<=20 and 3<=config["保留数"]<=50
                and 1<=config["轮次"]<=100 and 1<=config["调用上限"]<=300 and 1<=config["分钟"]<=1440
                and 0<config["回撤上限"]<=1 and config["最少成交日"]>=1 and config["Token预算"]>=0
                and config["停滞轮数"]>=0 and 0<=config["探索%"]<=100):
            raise ValueError("请核对研究配置")
        if config.get("起点"):
            seed = rules.validate(config["起点"])
            if config["方向"]==feedback.LONG_ONLY and seed["side"]!=1:
                raise ValueError("单向研究须选择正向起点")
            if config["方向"]!=feedback.LONG_ONLY and seed["factor"]=="当月持有":
                raise ValueError("当月持有仅支持单向研究")
        calendars = []
        for product in PRODUCTS:
            if not any(wb.research._path(root,product,str(m)).is_file() for m in wb.pd.period_range(first,last,freq="M")):
                continue
            dates = wb.research.read_minutes(root,product,wb.history_start(wb.date.fromisoformat(first),max(60,policy.volume_days)),
                                             last,"00",columns=["trade_date"]).trade_date.unique()
            days = sorted(d for d in dates if d>=first)
            if days:
                calendars.append((days,sum(d<first for d in dates)))
        if not calendars:
            raise ValueError("没有可用行情")
        days,warm = max(calendars,key=lambda pair:(len(pair[0]),pair[1]))
        spans = lab.split(days,config["训练%"],config["验证%"])
        if not warm or spans["留出"][0]<=config.get("已看至",""):
            raise ValueError("预热不足或样本重叠")
        s = dict(版本=2,来源="多标的API",配置=config,交易=asdict(policy),撮合=asdict(cfg),分红版本=wb.dividends.VERSION,
                 区间=spans,日历=dict(zip(days,days[1:])),最大窗口=min(60,warm),摘要={},试验=[],轮报=[],
                 调用=0,tokens=0,未报用量=0,日志=[])
    start,elapsed = monotonic(),s.get("耗秒",0)
    s["启动时间"]=datetime.now().isoformat(timespec="seconds")
    s["状态"]="运行中"
    def save(stage):
        s["耗秒"]=elapsed+monotonic()-start
        s["阶段"]=stage
        s["日志"]=s["日志"][-149:]+[stage]
        lab.save(path,s)
        report(path,stage)
    def check(*_):
        if stop.is_set() or monotonic()-start>=config["分钟"]*60:
            raise lab.Pause()
    def budget():
        return s["调用"]>=config["调用上限"] or (config["Token预算"] and
                    (s["未报用量"] or s["tokens"]>=config["Token预算"]))
    one = config["方向"]==feedback.LONG_ONLY
    try:
        while len(s["轮报"])<config["轮次"]:
            check()
            n = len(s["轮报"])+1
            if "当前" not in s:
                if budget():
                    break
                model = config["复核模型"] if n%2==0 and config["复核模型"] else config["模型"]
                s["当前"]=dict(轮次=n,模型=model,方向=feedback.objective(s),异常=[],待测=[],尝试=0)
            current = s["当前"]
            while not current.get("生成完毕") and current["尝试"]<2 and not budget():
                check()
                question = feedback.prompt(s,n%2==0,config["候选数"],compact=current["尝试"]>0)
                s["最近请求正文"]=question
                s["调用"]+=1
                s["未报用量"]+=1
                current["尝试"]+=1
                save(f"模型请求中 · 正文 {len(question)} 字符")
                sent = monotonic()
                try:
                    text,usage = ask(current["模型"],question)
                except (TimeoutError,RuntimeError) as exc:
                    issue = provider.failure(exc)
                    current["异常"].append(str(issue))
                    save(f"模型请求失败 · {issue} · 耗时 {monotonic()-sent:.1f} 秒")
                    if not issue.retry:
                        current["尝试"] = 0
                        raise lab.Pause()
                    if not budget() and current["尝试"]<2 and stop.wait(2):
                        raise lab.Pause()
                    continue
                if usage is not None:
                    s["tokens"]+=int(usage)
                    s["未报用量"]-=1
                s["最近响应"]=datetime.now().isoformat(timespec="seconds")
                items = feedback.decode_batch(text,config["候选数"],s["最大窗口"],one)
                if n==1:
                    base = rules.HOLD if one else dict(rules.DEFAULT,slots=["00"],side=1,
                                                       days=min(5,s["最大窗口"]))
                    items.insert(0,dict(规则=config.get("起点") or base,来源="基础对照"))
                for item in items:
                    item.setdefault("来源","模型")
                    item["模型"]=current["模型"]
                current.update(生成完毕=True,待测=list(expand(items,list(PRODUCTS),not one)))
                save("已展开各标的及方向")
            batch(root,s,policy,cfg,["训练","验证"],check,save,s["日历"])
            lab.finish_round(s,n,current["方向"],"、".join(current["异常"]) or "本批已完成")
            del s["当前"]
            save(f"第{n}轮完成")
            if config["停滞轮数"] and s["停滞"]>=config["停滞轮数"]:
                break
        s["状态"]="多标的筛选结束，未终检"
    except lab.Pause:
        s["状态"]="暂停"
    except Exception:
        s["状态"]="中断"
        raise
    finally:
        save(s["状态"])
        wb._atomic_bytes(wb.local_path(path.with_suffix(".md")),lab.summary(s).encode())
    return path
