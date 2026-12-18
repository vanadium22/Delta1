"""WorkBuddy drives the hypothesis loop. This module only executes training and reports."""
import argparse
import ast
import json
from datetime import datetime
from uuid import uuid4

from . import workbuddy as wb, benchmark
from .app_settings import DEFAULT_OUTPUT, Settings, local_path, output_directory
from .lab.performance import pct
from .lab import screen, evolution, carry, shared, regimes

ROUNDS = 4
TAGS = ("窗口", "开平阈值", "绝对贴水", "期限结构", "变化速度", "波动", "时段", "动态仓位", "复合条件")


def ledger(root,multi=False):
    path = screen.wb_path(root) if multi else wb.record(root)
    return wb.lab.load(path) if path.exists() else wb.initial()


def read_plan(path, expected, prior, parents=None, rows=None):
    if path.stat().st_size > 64000 or path.stat().st_nlink != 1:
        raise ValueError("方案文件过大或为硬链接")
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    return parse_plan(obj,expected,prior,parents,rows)


def parse_plan(obj,expected,prior,parents=None,rows=None):
    if not isinstance(obj,dict) or obj.get("轮次") != expected:
        raise ValueError("请使用当前轮次")
    for k in ("分析","假设"):
        if not isinstance(obj.get(k),str) or not 1 <= len(obj[k].strip()) <= 110:
            raise ValueError(k+"须为 1–110 字")
    if type(obj.get("参照")) is not int or obj["参照"] not in prior:
        raise ValueError("参照必须是上轮返回的可用编号")
    items = obj.get("候选")
    if not isinstance(items,list) or not 3 <= len(items) <= 6:
        raise ValueError("每轮需生成 3–6 套候选")
    seen = set()
    result = []
    for item in items:
        if not isinstance(item,dict) or item.get("方向") not in TAGS:
            raise ValueError("研究方向须使用给定选项")
        lines = item.get("代码")
        if "继承" in item:
            lines = [evolution.derive(item,parents or {})]
        if not isinstance(lines,list) or not lines or not all(isinstance(x,str) for x in lines):
            raise ValueError("代码须为非空字符串数组")
        source = "\n".join(lines)
        parent = (parents or {}).get(item.get("继承"),{})
        slot = item.get("合约",parent.get("合约","00"))
        if slot not in ("00","01","02","03") or (rows is None and slot!="00"):
            raise ValueError("合约须为允许的两位代码")
        key = wb.digest({"脚本":source,"合约":slot})
        if key in seen:
            raise ValueError("本轮脚本重复，请提出不同的策略")
        seen.add(key)
        result.append(dict(方向=item["方向"],脚本=source))
        if rows is not None:
            result[-1]["合约"] = slot
        if "继承" in item:
            result[-1]["继承"] = item["继承"]
    plan = dict(参照=obj["参照"],分析=obj["分析"],假设=obj["假设"],候选=result)
    if "组合" in obj:
        raise ValueError("已取消共享资金研究，请删除组合字段")
    if rows is not None:
        for k,minimum,default in (("轮次上限",1,4),("停滞停止",0,0)):
            value = obj.get(k,default)
            if type(value) is not int or not minimum<=value<=20:
                raise ValueError(k+"超出范围")
            plan[k] = value
        plan["模式"] = obj.get("模式","自主")
        if plan["模式"] not in ("自主","分析","继承优化","新策略","稳健性"):
            raise ValueError("研究模式无效")
    goal = obj.get("目标","")
    if not isinstance(goal,str) or len(goal)>180:
        raise ValueError("目标须为 180 字以内")
    plan["目标"] = goal.strip()
    return plan


def score(t):
    m = t["训练"]
    return m["收益"]-m["回撤"]


def rank(rows):
    return sorted((t for t in rows if "训练" in t),key=score,reverse=True)


def features(t):
    """Only bounded indicator parameters, never arbitrary names, comments or literals."""
    if t.get("规则",{}).get("factor")=="初步信号00":
        return "指数年化 30日 25/90"
    if "脚本" not in t or "训练" not in t:
        return "—"
    labels = {"basis":"指数年化","etf":"折算年化","points":"指数点差","dte":"到期天数",
              "next_basis":"次月年化","clock":"时段","regime":"昨日环境"}
    used = []
    for node in ast.walk(wb.formula.parse(t["脚本"])):
        if isinstance(node,ast.Name) and node.id in labels:
            used.append(labels[node.id])
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in ("q","lag"):
            field = labels[node.args[0].id]
            period = node.args[1].value
            if node.func.id=="q":
                used.append(f"{field} {period}日 {node.args[2].value}分位")
            else:
                used.append(f"{field} 滞后{period}分钟")
    return "、".join(dict.fromkeys(used)) or "—"


def brief(t):
    if "训练" not in t:
        return dict(编号=t["编号"],品种=t.get("品种","IM"),基准=t.get("基准"),状态=t["状态"],原因=t.get("原因","")[:120])
    data = wb.view(t)
    if "品种" in t:
        data["训练"] = {k:v for k,v in data["训练"].items() if k not in ("分组已实现","限制") or not t["训练"]["成交日"]}
    return dict(编号=t["编号"],合约=t.get("合约","00") if not t.get("基准") else carry.NAMES[t["基准"]],品种=t.get("品种","IM"),方向=screen.label(t) if "品种" in t else screen.LONG,指标=features(t),训练=data["训练"],不足=data["训练不足"])


def delta(t, ref):
    a,b = t["训练"],ref["训练"]
    return "，".join(f"{label}{100*(a[k]-b[k]):+.3f} 个百分点" for label,k in
                    (("年化","年化收益"),("回撤","回撤"),("盈利月占比","盈利月占比"))
                    if a.get(k) is not None and b.get(k) is not None)


def summary(cycle, state):
    # Return only controlled labels and numeric aggregates, never model text, code or paths.
    trials = {t["编号"]:t for t in state["试验"]}
    base = trials[cycle["基准"]]
    grouped = [[trials[i] for i in r["编号"]] for r in cycle["轮报"]]
    all_rows = [t for group in grouped for t in group]
    top = rank(all_rows)
    traded = [t for t in top if t["训练"]["成交日"]]
    multi = cycle.get("全部")
    def matched(t):
        return next((r for r in trials.values() if r.get("品种")==t.get("品种")
                     and screen.direction(r)==screen.direction(t) and "训练" in r
                     and r.get("规则",{}).get("factor")=="初步信号00"),None) if multi else base
    def caption(t):
        return (t["品种"]+" "+screen.label(t)+" ") if multi else ""
    lines = ["# "+("四标的双向" if multi else "IM00")+" 自主研究 · 训练报告","",
             f"完成 {len(grouped)} 轮，提交 {len(all_rows)} 套，完成回测 {len(top)} 套，"
             f"重复 {sum(t['状态']=='重复' for t in all_rows)} 套，失败 {sum(t['状态']=='模拟异常' for t in all_rows)} 套。"]
    if traded:
        best = traded[0]
        reference = matched(best)
        lines.append(f"有成交组合中训练评分最高为 {caption(best)}#{best['编号']}。")
        if reference:
            lines.append(f"相对同标的同方向满仓基准 #{reference['编号']}，{delta(best,reference)}。")
        if not reference:
            lines.append("该组合缺少可比基准。")
        elif score(best) <= score(reference):
            lines.append("领先方案没有提高对应基准的训练评分。")
        elif best["训练"]["回撤"] > reference["训练"]["回撤"]:
            lines.append("评分改善伴随回撤扩大，需检查仓位和收益集中程度。")
        else:
            lines.append("训练评分提高且回撤未扩大，仍需独立验证。")
    else:
        lines.append("没有新方案完成有成交的回测，不作收益判断。")
    first,last = wb.SPANS["训练"]
    lines.extend(["",f"仅训练 {first} 至 {last}。30 日 25/90 满仓为基准，双腿同步，普通 TWAP 不加额外滑点，含模拟费用和红利。"
                  "收盘份额使用率按多空合计除以 ETF 底仓，空仓日也计入日均。按额度日收益复合年化 252 日，评分为累计收益减实际最大回撤。未进行验证和留出检验。",
                  "", "## 每轮检验",""])
    references = [t for t in trials.values() if t.get("规则",{}).get("factor")=="初步信号00" and "训练" in t] if multi else [base]
    if multi:
        references += [t for t in trials.values() if "基准" in t and "训练" in t]
        lines[3:3] = carry.acceptance(cycle,references,top)
    labels = {t["编号"]:carry.NAMES.get(t.get("基准"),"B5 满仓择时") for t in references}
    if multi:
        lines.append("按标的和方向独立计数，不合并净值。单个组合达标即可保留。")
        for product in screen.PRODUCTS:
            for side in (1,-1):
                group = [t for t in top if t["品种"]==product and screen.direction(t)==side]
                good = [t for t in group if not t.get("原因")]
                failures = sorted({t["原因"] for t in all_rows if t["品种"]==product
                                   and screen.direction(t)==side and t["状态"]=="模拟异常"})
                lines.append(f"- {product} {screen.LONG if side==1 else screen.SHORT}，完成 {len(group)}，"
                             f"训练达标 {len(good)}，领先编号 {[t['编号'] for t in (good or group)[:3]]}。"+"、".join(failures))
    for n,(group,r) in enumerate(zip(grouped,cycle["轮报"]),1):
        ranked = rank(group)
        ref = trials[r["参照"]] if r["参照"] else base
        labels.update(zip(r["编号"],r["方向"]))
        ids = "、".join("#"+str(t["编号"]) for t in ranked[:3]) or "无"
        lines.append(f"- 第 {n} 轮试验{'、'.join(dict.fromkeys(r['方向']))}，完成 {len(ranked)}/{len(group)}，排名前三 {ids}。")
        if ranked:
            t = ranked[0]
            issues = wb.view(t)["训练不足"]
            ref = matched(t) if multi else ref
            comparison = f"相对 #{ref['编号']}，{delta(t,ref)}。" if ref else "无可比基准。"
            lines.append(f"  当轮领先方案 {caption(t)}"+comparison+("、".join(issues) or "继续检查交易成本及参数敏感性。"))
    lines.extend(["","## 基准与全部候选","",
                  "|编号|方向|年化|累计|回撤|Sharpe|盈利月占比|最差月|日均份额使用率|使用日占比|使用日平均|成交日|闭合周期|费用及滑点率|",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"])
    for t in references+top:
        m = t["训练"]
        sharpe = "—" if m["夏普"] is None else f"{m['夏普']:.2f}"
        lines.append(f"|{t['编号']}|{caption(t)}{t.get('合约','')} {labels[t['编号']]}|{pct(m['年化收益'])}|{pct(m['收益'])}|"
                     f"{pct(m['回撤'])}|{sharpe}|{pct(m['盈利月占比'])}|{pct(m['最差月损益率'])}|"
                     f"{pct(m.get('平均份额使用率'))}|{pct(m.get('份额使用日占比'))}|{pct(m.get('使用日平均份额率'))}|{m['成交日']}|{m['完整周期']}|{pct(m['费用率']+m['滑点率'])}|")
    lines.extend(["","## 理论贴水对比","",
                  "按各品种四档日均指数年化等权取负，00 到期使用三档。只作事后比较。"])
    for t in references+top:
        if benchmark.describe(t["训练"]):
            lines.append(f"- #{t['编号']} {caption(t)}"+benchmark.describe(t["训练"]))
            lines.extend(benchmark.curves(t["训练"]))
    lines.extend(["","## 领先策略的指标与成本",""])
    for t in traded[:3]:
        m = t["训练"]
        lines.append(f"- #{t['编号']} {features(t)}。年化双腿成交额为额度的 {m['年化双腿成交额倍数']:.2f} 倍，"
                     f"持仓日占比 {pct(m['持仓日占比'])}，周期胜率 {pct(m['周期胜率'])}。")
    if multi:
        lines.extend(shared.sections([],top))
        lines.extend(regimes.sections(state["试验"],top))
    lines.extend(["", "多轮训练筛选存在过拟合风险。盈利月含首尾不完整月份，低交易次数需谨慎解释。"])
    return "\n".join(lines)+"\n"


def finished(cycle):
    return bool(cycle.get("结束原因")) or len(cycle["轮报"])>=cycle.get("轮次上限",ROUNDS)


def keep_progress(cycle,state,entry,batch):
    ids = set(entry["编号"])
    records = {}
    improved = []
    for t in state["试验"]:
        if not evolution.usable(t) or t.get("原因") or "脚本" not in t:
            continue
        key = t["品种"]+screen.label(t)
        score_now = evolution.low_score(t)
        if score_now>records.get(key,-float("inf")):
            records[key] = score_now
            if t["编号"] in ids and key not in improved:
                improved.append(key)
    stale = 0 if improved else cycle.get("停滞",0)+1
    cycle["停滞"] = stale
    entry["进展"] = dict(模式=batch.get("模式","自主"),改善方向=improved,连续无改善=stale,
                         下一步="切换研究假设" if stale>=2 else "检验相邻参数及成本")
    stop = cycle.get("停滞停止",0)
    if stop and stale>=stop:
        cycle["结束原因"] = f"连续{stale}轮未刷新任一品种方向的达标低换手评分"
    elif len(cycle["轮报"])>=cycle.get("轮次上限",ROUNDS):
        cycle["结束原因"] = "达到轮次上限"


def run(root, action, multi=False, *, driver=None, proposal=None, **hooks):
    private = local_path(wb.lab.folder(root)/"workbuddy"/("cycle_all" if multi else "cycle"))
    if driver:
        private = local_path(driver)
    with wb._writer_lock(private):
        checkpoint = local_path(private/"active.json")
        cycle = wb.lab.load(checkpoint) if checkpoint.exists() else None
        state = ledger(root,multi)
        if action not in ("start","submit","new"):
            raise ValueError("只支持 start、submit、new")
        if "验证名单" in state or (multi and "验证名单" in ledger(root)):
            raise ValueError("验证名单已锁定，不能继续训练")
        if action == "new" and cycle and not finished(cycle):
            raise ValueError("上次研究尚未结束，请用 start 继续")
        if cycle is None or action == "new":
            if action == "submit":
                raise ValueError("请先执行 start")
            uid = datetime.now().strftime("%Y%m%d_%H%M%S_")+uuid4().hex[:6]
            cycle = dict(任务=uid,轮报=[],全部=multi)
            wb.lab.save(checkpoint,cycle)
        uid = cycle["任务"]
        directory = local_path(wb.workspace(root)/uid)
        directory.mkdir(exist_ok=True,parents=True)
        rounds = cycle["轮报"]
        limit = cycle.get("轮次上限",ROUNDS)
        n = len(rounds)+1
        if multi and "待测" not in cycle and state.get("当前",{}).get("文件"):
            raise ValueError("请先从原入口续跑尚未完成的批次")
        if multi and not finished(cycle) and "待测" not in cycle and action in ("start","new"):
            if not state.get("当前",{}).get("文件") and not cycle.get("基准已检查"):
                screen.wb_run(root,{},"独立持有对照",**hooks)
                state = ledger(root,True)
                cycle["基准已检查"] = True
                wb.lab.save(checkpoint,cycle)
        plan = local_path(directory/f"round{n}.json")
        previous = rounds[-1]["编号"] if rounds else []
        by_id = {t["编号"]:t for t in state["试验"]}
        prior = [i for i in previous if "训练" in by_id[i]] or [cycle.get("基准",0)]
        if multi and state["试验"] and any(state[k]!=wb.initial()[k] for k in ("交易","撮合","分红版本","区间")):
            raise ValueError("研究配置、训练区间或分红版本已变化，不能混用历史模板")
        parents = evolution.shortlist(state) if multi else {}
        if action=="submit" and not finished(cycle):
            if "待测" not in cycle:
                cycle["待测"] = (parse_plan(proposal,n,prior,parents,by_id) if proposal is not None
                                else read_plan(plan,n,prior,parents,by_id if multi else None))
                if multi and n==1:
                    limit = cycle["轮次上限"] = cycle["待测"]["轮次上限"]
                    cycle["停滞停止"] = cycle["待测"]["停滞停止"]
                if multi and not cycle.get("目标"):
                    cycle["目标"] = cycle["待测"].get("目标") or "独立对照满仓持有，降低换手并改善收益回撤"
                wb.lab.save(checkpoint,cycle)
            batch = cycle["待测"]
            scripts = {f"wb{uid}_{n}_{i}.py":c for i,c in enumerate(batch["候选"],1)}
            def completed(s):
                return {t["策略名"]:t for t in s["试验"] if t.get("策略名") in scripts
                        and t["状态"] not in ("待训练",) and t.get("脚本")==scripts[t["策略名"]]["脚本"]}
            missing = [key for key in scripts if key not in completed(state)]
            note = f"第{n}轮 参照#{batch['参照']}。{batch['分析']}。{batch['假设']}"
            if multi:
                note = cycle.get("目标","")+"。"+note
                if "当前" in state or missing:
                    screen.wb_run(root,scripts,note,**hooks)
            elif missing:
                wb.run(root,"train",missing,note,proposals=scripts)
            state = ledger(root,multi)
            done = completed(state)
            baseline = next((t for t in state["试验"] if t.get("规则")==wb.BASE and "训练" in t),None)
            if multi and not baseline:
                baseline = next((t for t in state["试验"] if t.get("规则",{}).get("factor")=="初步信号00" and "训练" in t),None)
            if multi and not baseline:
                baseline = next((t for t in state["试验"] if t.get("基准")=="B1" and "训练" in t),None)
            if not baseline or len(done)!=len(scripts):
                raise ValueError("基准失败或批次未完成，检查本地策略库，再执行 start")
            cycle["基准"] = baseline["编号"]
            previous = [done[name]["编号"] for name in scripts]
            if multi:
                previous = [t["编号"] for t in state["试验"] if t["策略名"] in scripts]
            rounds.append(dict(编号=previous,参照=batch["参照"],方向=[
                scripts[state["试验"][i-1]["策略名"]]["方向"] for i in previous]))
            if multi:
                keep_progress(cycle, state, rounds[-1], batch)
            del cycle["待测"]
            wb.lab.save(checkpoint,cycle)
            by_id = {t["编号"]:t for t in state["试验"]}
            prior = [i for i in previous if "训练" in by_id[i]] or [cycle["基准"]]
        report = None
        if rounds:
            report = local_path(root/"workbuddy"/"reports"/(("ALL-" if multi else "IM00-")+uid+".md"))
            if action=="submit" or not report.exists():
                wb._atomic_bytes(report,summary(cycle,state).encode("utf8"))
        recent = [by_id[i] for i in previous]
        result = dict(已完成轮次=len(rounds),状态="完成" if finished(cycle) else
                      "续测" if "待测" in cycle else "生成下一轮",可用参照=prior,
                      本轮反馈=[brief(t) for t in recent],
                      本轮前三=[t["编号"] for t in rank(recent)[:3]],
                      历史训练前三=[brief(t) for t in wb.training_order(state)[:3]])
        if multi:
            result["当轮模板"] = {}
            for t in recent:
                if "训练" in t and "脚本" in t:
                    key = t["策略名"].split("_")[-1].split(".")[0]
                    result["当轮模板"][key] = dict(合约=t.get("合约","00"),赋值=evolution.template(t))
            result["滚动择优"] = regimes.walk(state["试验"])
            result["稳定性"] = {str(t["编号"]):regimes.compact(t)
                                for t in [*recent,*parents.values(),*[r for r in state["试验"] if "基准" in r or r.get("规则",{}).get("factor")=="初步信号00"]]
                                if "稳定性" in t}
            result["目标"] = cycle.get("目标","")
            controls = {(t["品种"],t["基准"]):t for t in state["试验"] if "基准" in t}
            result["基准失败"] = [brief(t) for t in controls.values() if "训练" not in t]
            result["历史模板"] = [dict(编号=k,品种=t["品种"],方向=screen.label(t),合约=t.get("合约","00"),赋值=evolution.template(t),
                                      贴水对比={field:t["训练"].get(field) for field in benchmark.FIELDS},
                                      年化=t["训练"]["年化收益"],回撤=t["训练"]["回撤"],夏普=t["训练"]["夏普"],
                                      年度累计=t["训练"].get("年度累计"),季度累计=t["训练"].get("季度累计"),
                                      不足=wb.view(t)["训练不足"],
                                      换手=t["训练"]["年化双腿成交额倍数"],低换手评分=evolution.low_score(t))
                                  for k,t in evolution.shortlist(state).items()]
            result["低换手前三"] = [brief(t) for t in sorted(
                (t for t in recent if evolution.usable(t)),key=evolution.low_score,reverse=True)[:3]]
            result["持有基准"] = [dict(brief(t),基准=t["基准"],理论收敛=t.get("理论收敛"))
                                   for t in state["试验"] if "基准" in t and "训练" in t]
            result["停滞停止"] = cycle.get("停滞停止",0)
            result["研究进展"] = [r["进展"] for r in rounds if "进展" in r]
            result["轮次上限"] = limit
            result["结束原因"] = cycle.get("结束原因","")
            result["各组合基准"] = [brief(t) for t in state["试验"] if t.get("规则",{}).get("factor")=="初步信号00" and "训练" in t]
            result["组合结果"] = [dict(品种=p,方向=label,完成=len(group),训练达标=sum(not t["原因"] for t in group),
                                         前三=[brief(t) for t in rank([r for r in group if not r.get("同成交")])[:3]])
                                 for p in screen.PRODUCTS for label in (screen.LONG,screen.SHORT)
                                 for group in [[t for t in recent if t["品种"]==p and screen.label(t)==label and "训练" in t]]]
            result["本轮反馈"] = [dict(编号=t["编号"],品种=t["品种"],方向=screen.label(t),状态=t["状态"],
                                     合约=t.get("合约","00"),相对持有=t.get("持有对照",{}).get("B1"),
                                     继承=t.get("继承"),对照=t.get("对照编号"),改变量=t.get("改变量"),
                                     同成交=t.get("同成交"),同信号=t.get("同信号"),
                                     原因=t.get("原因",""),策略序号=t["策略名"].split("_")[-1].split(".")[0])
                                 for t in recent]
        if rounds:
            result.update(基准=brief(by_id[cycle["基准"]]),报告=str(report))
        if not finished(cycle):
            result.update(方案文件=str(local_path(directory/f"round{len(rounds)+1}.json")))
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=["start","submit","new"])
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    root = output_directory(Settings().data.get("output_directory") or str(DEFAULT_OUTPUT))
    print(json.dumps(run(root,args.action,args.all),ensure_ascii=False,allow_nan=False))


if __name__ == "__main__":
    main()
