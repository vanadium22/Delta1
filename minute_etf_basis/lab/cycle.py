# One local, resumable research round per invocation. WorkBuddy supplies new source files.
import argparse
import ast
import re
from dataclasses import asdict

import pandas as pd

from ..app_settings import Settings, DEFAULT_OUTPUT, output_directory, local_path
from . import studio as api
from .carry3 import environment
from .studio import UNIVERSE
from .experiment import folder, save

MODES = ("窗口日内","理想日内")
LIMITS = (12,24,36,24,24)
WIDTHS = (6,3,2,2,2)
BASES = {"当月持有":0,"年化分位":1}


def plan(job, state):
    n = len(state["rounds"])
    if n>=len(LIMITS):
        return []
    tasks = []
    for product in UNIVERSE:
        if n==0:
            selected = [{"line":j+1} for j in range(WIDTHS[0])]
        else:
            selected = sorted((v for v in state["best"].values()
                               if v["product"]==product and v["stale"]<2),
                              key=lambda v:-v["score"])[:WIDTHS[n]]
        for item in selected:
            line = item["line"]
            tasks.append(dict(product=product,line=line,parent=item.get("file"),
                              file=f"{job}_{product.lower()}_{line}_v{n+1}.py",limit=LIMITS[n]))
    return tasks


def update_best(state, results):
    for row in results:
        key = f"{row['product']}/{row['line']}"
        previous = state["best"].get(key)
        score = row.get("窗口日内",{}).get("评分")
        if score is not None and (not previous or score>previous["score"]+1e-10):
            state["best"][key] = dict(product=row["product"],line=row["line"],file=row["file"],
                                      score=score,stale=0)
        elif previous:
            previous["stale"] += 1


def read_spec(file,product):
    path = local_path(api.SOURCES/file)
    if path.stat().st_nlink!=1:
        raise ValueError("不接受硬链接")
    spec = api.Spec(path.read_text(encoding="utf-8-sig"))
    if spec.output!="target" or product not in spec.meta["products"] or spec.meta["warmup"]>90:
        raise ValueError(f"{file} 须为支持 {product} 且预热不超过 90 日的仓位策略")
    return spec


def logic(spec):
    # Detect copied implementations with renamed metadata and different parameter grids.
    return api.digest("".join(ast.dump(node) for node in ast.parse(spec.source).body
                              if isinstance(node,(ast.FunctionDef,ast.ClassDef))))


def metrics(out):
    daily,stats = out["每日"],out["绩效"].iloc[0]
    if pd.isna(stats.get("基准年化收益率")) or stats.get("基准缺失日",0):
        raise ValueError("开发区间贴水基准不完整")
    m = api.score(out)
    returns = daily.额度收益率
    volatility = returns.std()
    m.update(夏普=float(returns.mean()/volatility*252**.5) if volatility>1e-12 else None,
             双腿换手倍数=float(out["成交"].成交额.sum()/daily.额度本金.iloc[0]),
             最远月年化=float(stats.基准年化收益率),超额=m["年化"]-float(stats.基准年化收益率),
             成交笔数=len(out["成交"]),使用率=float(out["组合"].ETF份额使用率.mean()),
             年度={y:float((1+g.额度收益率).prod()-1) for y,g in daily.groupby(daily.日期.str[:4])})
    if "策略判断" in out:
        m["常见判断"] = out["策略判断"].原因.value_counts().head(8).to_dict()
        if "处理" in out["决策"]:
            m["执行反馈"] = out["决策"].处理.value_counts().head(8).to_dict()
    return m


def study(root, data, spec, task, mode, work, persist):
    key = task["file"]+mode
    env = environment(mode)
    resume = work["partial"].get(key,[])

    def checkpoint(rows):
        work["partial"][key] = list(rows)
        persist()

    path,out = api.evaluate(root,spec,data,env,mode,spec.values({}),task["limit"],
                            lambda msg:print(key,msg,flush=True) if "候选" in msg else None,
                            resume=resume,checkpoint=checkpoint)
    ranking = api.load(path/"ranking.json")
    summary = dict(记录=path.name,候选数=len(ranking),敏感性=api.sensitivity(ranking))
    if out is not None:
        summary.update(metrics(out),参数=ranking[0]["params"])
    else:
        summary.update(评分=None,说明="无合格候选")
    return summary


def product_round(root, state, product, specs, persist):
    work = state["work"]
    jobs = [row for row in work["results"] if row["product"]==product]
    if not jobs:
        return
    data = api.sample(root,product,environment(MODES[0])[0],90,True)
    first,last = data.prepared[1][0][0],data.prepared[1][-1][0]
    if data.scope!="训练前段" or last>api.wb.SPANS["训练"][1]:
        raise ValueError("开发数据越界")
    identity = [first,last,data.fingerprint]
    if state["samples"].setdefault(product,identity)!=identity:
        raise ValueError("开发数据变化，需另建任务")
    baseline = state["bases"].setdefault(product,{})
    for mode in MODES:
        if mode not in baseline:
            ref = read_spec("carry.py",product)
            baseline[mode] = {name:metrics(api.execute(root,ref,{"family":family},data,environment(mode),False))
                              for name,family in BASES.items()}
            persist()
    for row in jobs:
        spec = specs[row["file"]]
        for mode in MODES:
            if mode in row:
                continue
            key = row["file"]+mode
            try:
                row[mode] = study(root,data,spec,row,mode,work,persist)
            except (ValueError,TypeError,ArithmeticError,LookupError,AttributeError,RuntimeError,NameError,AssertionError) as exc:
                row[mode] = dict(失败=str(exc)[:250],评分=None)
            work["partial"].pop(key,None)
            persist()
        # Replay the window winner with exactly the same parameters under ideal execution.
        window = row[MODES[0]]
        if window.get("参数") is not None and "同参理想" not in row:
            try:
                out = api.execute(root,spec,window["参数"],data,environment(MODES[1]),False)
                row["同参理想"] = metrics(out)
                row["执行年化差"] = row["同参理想"]["年化"]-window["年化"]
            except (ValueError,TypeError,ArithmeticError,LookupError,AttributeError,RuntimeError,NameError,AssertionError) as exc:
                row["同参理想"] = dict(失败=str(exc)[:250])
            persist()
    data.market.lines.cache_clear()


def feedback(state, tasks):
    all_rows = [row for stage in state["rounds"] for row in stage]
    winners = {}
    for product in UNIVERSE:
        winners[product] = {}
        for mode in MODES:
            valid = [r for r in all_rows if r["product"]==product and r[mode].get("评分") is not None]
            ordered = sorted(valid,key=lambda r:-r[mode]["评分"])
            chosen = {}
            for r in ordered:
                chosen.setdefault(r["line"],r["file"])
            winners[product][mode] = list(chosen.values())[:3]
    failed = sum("失败" in row[m] for row in all_rows for m in (*MODES,"同参理想") if m in row)
    return dict(状态="等待源码" if tasks else ("结束含失败" if failed else "结束"),失败数=failed,
                轮次=len(state["rounds"]),开发样本=state["samples"],基准=state["bases"],
                排名=winners,历轮=state["rounds"],下一轮=tasks)


def run(root, job, trading=None):
    from . import play
    directory_source = api.SOURCES
    load_spec = read_spec
    if trading is not None:
        if trading not in play.TRADING:
            raise ValueError("请选择通用交易策略")
        directory_source = api.SOURCES/"signal"

        def load_spec(file,product):
            spec = play.spec_for(file,trading)
            if product not in spec.meta["products"] or spec.meta["warmup"]>90:
                raise ValueError("检查信号策略的品种和预热")
            return spec
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,23}",job):
        raise ValueError("任务名用小写字母开头，限 24 位英文数字和下划线")
    directory = local_path(output_directory(root)/"workbuddy"/"cycles"/job)
    directory.mkdir(parents=True,exist_ok=True)
    path = local_path(directory/"state.json")
    report = local_path(directory/"feedback.json")
    signature = [api.engine_id(),read_spec("carry.py","IF").sha,api.wb.SPANS["训练"],
                 api.dividends.for_root(root).VERSION,[[asdict(p),asdict(c),a] for p,c,a in map(environment,MODES)]]
    if trading:
        signature.extend([trading,api.digest(play.manual.source_file(play.source(trading,"trading")))])
    state = api.load(path) if path.exists() else dict(signature=signature,rounds=[],best={},samples={},bases={})
    if state["signature"]!=signature:
        raise ValueError("引擎、分红或成交配置已变更，请另起任务名")

    def persist():
        save(path,state)

    def publish(todo):
        save(report,feedback(state,todo))
        print(report)
        return report

    for stage in state["rounds"]:
        for row in stage:
            if load_spec(row["file"],row["product"]).sha!=row["sha"]:
                raise ValueError("既有源码被修改，请恢复旧版本或使用新任务名")
    tasks = plan(job,state)
    if not tasks:
        return publish([])
    if any(not local_path(directory_source/t["file"]).is_file() for t in tasks):
        persist()
        return publish(tasks)
    specs = {t["file"]:load_spec(t["file"],t["product"]) for t in tasks}
    known = {(r["product"],r["logic"]) for stage in state["rounds"] for r in stage}
    for task in tasks:
        item = specs[task["file"]]
        signal = api.Spec(play.manual.source_file(directory_source/task["file"])) if trading else item
        identity = (task["product"],logic(signal))
        if identity in known:
            raise ValueError(task["file"]+" 与同品种已有策略逻辑重复，请修改逻辑")
        known.add(identity)
        task.update(sha=item.sha,logic=identity[1])
    work = state.setdefault("work",dict(results=tasks,partial={}))
    if [r["sha"] for r in work["results"]]!=[t["sha"] for t in tasks]:
        raise ValueError("运行中的源码已变化，请还原该版或使用新任务名")
    persist()
    for product in UNIVERSE:
        product_round(root,state,product,specs,persist)
    rows = state.pop("work")["results"]
    update_best(state,rows)
    state["rounds"].append(rows)
    persist()
    return publish(plan(job,state))


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("job")
    parser.add_argument("--trading")
    args = parser.parse_args()
    root = output_directory(Settings().data.get("output_directory") or str(DEFAULT_OUTPUT))
    with api.wb._writer_lock(local_path(folder(root)/"workbuddy")):
        run(root,args.job,args.trading)
