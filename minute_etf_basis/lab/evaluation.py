"""Human-only full-history reports. Neither the optimizer nor cycle imports this module."""
from datetime import date
import json
import re

import pandas as pd

from . import studio as api
from ..backtest import annualized

NAMES = {"IH":"上证50", "IF":"沪深300", "IC":"中证500", "IM":"中证1000"}
MODES = ("窗口日内","理想日内")


def frozen(spec, product, records, selected=None):
    # Never select on manual performance. Per-product training winners may differ.
    for path,r in records:
        if r["sha"] != spec.sha or r["product"] != product:
            continue
        if selected is not None:
            if selected != path:
                continue
        elif not (r["scope"]=="训练前段" and r["mode"]==MODES[0] and "metrics" in r):
            continue
        params = spec.values(api.load(path/"parameters.json"))
        dev = [r["first"],r["last"]] if r["scope"]=="训练前段" else r.get("evaluation",{}).get("development")
        return params,path.name,dev
    if selected is not None:
        raise ValueError("选定快照已失效")
    return spec.values({}),"默认参数",None


def development(days,warmup):
    first,last = api.wb.SPANS["训练"]
    if first not in days or last not in days:
        return None
    start = api.wb.history_start(date.fromisoformat(first),60).isoformat()
    valid = [d for d in days if start<=d<=last][warmup:]
    train = [d for d in valid if d>=first]
    n = int(len(train)*.6)
    return [train[0],train[n-1]] if n else None


def phase(day,spans,dev):
    first,last = spans["训练"]
    if day<first:
        return "训练前"
    if day<=last:
        if not dev:
            return "训练"
        return "开发" if dev[0]<=day<=dev[1] else "训练剩余"
    if day<=spans["验证"][1]:
        return "验证"
    return "留出"


def summarize(daily,spans,dev):
    labels = daily.日期.map(lambda day:phase(day,spans,dev))
    groups = labels.ne(labels.shift()).cumsum()
    for name,d in [("全期",daily),*((labels.loc[g.index[0]],g) for _,g in daily.groupby(groups))]:
        fixed = d.净损益.cumsum()/d.额度本金.iloc[0]
        nav = 1+fixed
        compound = (1+d.额度收益率).prod()-1
        ref = d.理论贴水收益率
        yield dict(区间=name,开始=d.日期.iloc[0],结束=d.日期.iloc[-1],天数=len(d),
                   净损益元=d.净损益.sum(),手续费元=d.手续费.sum(),固定收益=fixed.iloc[-1],
                   固定年化=annualized(fixed.iloc[-1],len(d)) if nav.min()>0 else None,
                   固定回撤=(1-nav/nav.cummax().clip(lower=1)).max(),复利收益=compound,
                   理论贴水=ref.sum() if ref.notna().all() else None,
                   缺基准日=ref.isna().sum(),分钟不足日=d.基准档位.str.contains("分钟不全",na=False).sum(),
                   平均峰值占用元=d.最大占用.mean(),最高占用元=d.最大占用.max())


def report_path(root,sha):
    return api.local_path(api.folder(root)/"human"/(sha+".json"))


def read_report(root,spec):
    path = report_path(root,spec.sha)
    return api.load(path) if path.is_file() else {}


def archive(root,spec,product,mode,entry):
    name = entry["record"]
    if not re.fullmatch(r"[0-9]{8}_[0-9]{6}_[a-f0-9]{10}",name):
        raise ValueError("无效回放编号")
    path = api.local_path(api.folder(root)/name)
    r = api.load(path/"manifest.json")
    if (r["sha"],r["product"],r["mode"],r["scope"]) != (spec.sha,product,mode,"人工回放"):
        raise ValueError("回放与策略、品种或环境不匹配")
    if r["evaluation"]["key"] != entry["key"]:
        raise ValueError("回放版本不一致")
    return path,r


def replay(root,spec,progress,selected=None):
    if spec.output!="target":
        raise ValueError("方向事件没有成交，无法计算收益")
    records = list(api.records(root))
    engine = api.engine_id()
    path = report_path(root,spec.sha)
    path.parent.mkdir(parents=True,exist_ok=True)
    report = {}
    cache = {}
    for p,r in records:
        if r.get("evaluation") and r["sha"]==spec.sha:
            cache.setdefault(r["evaluation"]["key"],p.name)
    def publish():
        api.wb._atomic_bytes(path,json.dumps(report,ensure_ascii=False,allow_nan=False).encode())
    for product in api.UNIVERSE:
        row = report[product] = {}
        if product not in spec.meta["products"]:
            row["状态"] = "策略未声明该品种"
            continue
        try:
            params,origin,dev = frozen(spec,product,records,selected[0] if selected and selected[1]==product else None)
            progress(product+" · 读取完整行情")
            data = api.sample(root,product,api.carry3.environment(MODES[0])[0],spec.meta["warmup"],False)
            if data.scope!="人工回放":
                raise ValueError("仅允许人工回放样本")
            dev = dev or development(data.market.days,spec.meta["warmup"])
            row.update(来源=origin,参数=params,开发=dev,引擎=engine,分红=data.cash_events.STATUS)
        except Exception as exc:
            row["状态"] = f"准备失败 · {exc}"
            publish()
            continue
        try:
            for mode in MODES:
                try:
                    env = api.carry3.environment(mode)
                    identity = [spec.sha,product,mode,params,engine,data.fingerprint,data.cash_events.VERSION,
                                api.wb.SPANS,dev,repr(env),sorted(data.prepared[0][1].items())]
                    key = api.digest(json.dumps(identity,sort_keys=True,default=str))
                    entry = dict(key=key,record=cache.get(key))
                    if entry["record"]:
                        try:
                            saved,manifest = archive(root,spec,product,mode,entry)
                            columns = api.load(saved/"columns.json")
                            files = ["equity.parquet","future_fills.parquet","trades.parquet",
                                     "decisions.parquet","holdings.parquet","parameters.json","strategy.py"]
                            files += [k+".jsonl" for k in columns if k not in ("每日","成交","策略判断","组合")]
                            if manifest["evaluation"].get("curves"):
                                files.append("curves.parquet")
                            if not all(api.local_path(saved/file).is_file() for file in files):
                                entry["record"] = None
                        except (ValueError,OSError,KeyError):
                            entry["record"] = None
                    if not entry["record"]:
                        out = api.execute(root,spec,params,data,env,progress=lambda day:progress(f"{product} {mode} {day}"))
                        saved = api.save(root,spec,data,env,mode,params,out,[],
                                         evaluation=dict(key=key,development=dev,origin=origin))
                        entry["record"] = saved.name
                        del out
                    row[mode] = entry
                except Exception as exc:
                    row[mode] = dict(error=f"{type(exc).__name__} · {exc}")
                publish()
        finally:
            data.market.lines.cache_clear()
            del data
    publish()
    return report


def curves(root,spec,report):
    result = {}
    for product,row in report.items():
        for mode in MODES:
            entry = row.get(mode,{})
            if not entry.get("record"):
                continue
            try:
                path,r = archive(root,spec,product,mode,entry)
                d = pd.read_parquet(api.local_path(path/"equity.parquet"))
                result[product,mode] = (path,d,r["spans"])
            except Exception as exc:
                row[mode] = dict(error=f"快照读取失败 · {exc}")
    return result


def history(root):
    """Read progress from checkpoints, including interrupted rounds. Never launch AI."""
    directory = api.local_path(api.output_directory(root)/"workbuddy"/"cycles")
    lines = []
    for path in sorted(directory.glob("*/state.json")):
        try:
            state = api.load(api.local_path(path))
            rounds = state["rounds"]
            work = state.get("work",{})
            feedback = path.with_name("feedback.json")
            report = api.load(api.local_path(feedback)) if feedback.exists() else {}
            status = report.get("状态","暂无反馈") if report.get("轮次")==len(rounds) else "反馈待更新"
            if work:
                status = "有未完成断点，进程状态未知"
            lines.append(f"{path.parent.name} · {status} · 已完成 {len(rounds)} 轮")
            for n,stage in enumerate([*rounds,work.get("results",[])],1):
                for row in stage:
                    lines.append(f"第{n}轮 {row['product']} {row['file']}  父版 {row.get('parent') or '—'}")
                    for mode in (*MODES,"同参理想"):
                        r = row.get(mode,{})
                        count = len(work.get("partial",{}).get(row["file"]+mode,[]))
                        detail = r.get("失败") or r.get("说明") or r.get("记录") or (f"已存 {count} 候选" if count else "—")
                        if "年化" in r:
                            detail += f"  年化 {r['年化']:.2%}  回撤 {r['回撤']:.2%}"
                        lines.append(f"    {mode}   {detail}")
        except (ValueError,KeyError,TypeError,OSError) as exc:
            lines.append(f"{path.parent.name} 读取失败 · {exc}")
    return "\n".join(lines) or "本行情目录没有多轮任务记录。单策略调参见策略库各训练快照。"
