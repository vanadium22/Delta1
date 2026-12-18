"""One-click model driver. Only the local cycle can accept plans and run simulations."""
import json
from datetime import datetime
from . import provider
from time import monotonic
from uuid import uuid4, UUID

from .. import buddy_cycle as cycle
from ..app_settings import local_path
from . import experiment as lab, screen, evolution


def question(cfg, result, error, compact=False):
    """Budget complete JSON records, never cut an expression or include the full ledger."""
    limit = 9500 if compact else 20000

    def encode():
        return json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":"))

    def pick(obj, keys):
        return {k:obj[k] for k in keys.split() if k in obj}

    def metrics(t):
        info = pick(t,"编号 品种 方向 基准 合约")
        fields = "年化收益 回撤 平均份额使用率 基准年化收益率"
        if not compact:
            fields += " 夏普 成交日 年化双腿成交额倍数 一基点年化 贴水捕获率 红利差额率 费用率"
        info.update(pick(t["训练"],fields))
        return info

    data = dict(目标=cfg["目标"],轮次=result["已完成轮次"]+1,轮次上限=cfg["轮次"],
                格式提示=error,进展=result["研究进展"][-1:],历史模板=[],持有=[],B5=[],上轮=[],
                领先=[],滚动择优={},稳定性={},当轮模板={})
    for p,v in result["滚动择优"].items():
        tests = v.get("明细",[])
        data["滚动择优"][p] = dict(完整窗=len(tests),胜B1=sum(t["超B1累计差"]>0 for t in tests),
                                    选择=[t["选择"] for t in tests],不足=v.get("不足"))
    for k,key in (("持有","持有基准"),("B5","各组合基准")):
        for t in result[key]:
            data[k].append(metrics(t))
    for g in result["组合结果"]:
        if g["前三"]:
            data["领先"].append(metrics(g["前三"][0]))
    for t in result["本轮反馈"]:
        if compact and t["状态"]=="已训练":
            continue
        data["上轮"].append([t[k] for k in ("策略序号","品种","方向","状态","同成交","继承")])
    data["上轮列"] = "序号 品种 方向 状态 同成交 继承"
    while len(encode())>limit*.72 and data["上轮"]:
        data["上轮"].pop()
    while len(encode())>limit*.78 and data["持有"]:
        candidates = data["持有"]
        candidates.pop(next((i for i,t in enumerate(candidates) if t.get("基准")!="B1"),-1))
    parents = sorted(result["历史模板"],key=lambda t:t["低换手评分"],reverse=True)
    pairs = set()
    for t in parents:
        pair = t["品种"],t["方向"]
        if pair in pairs:
            continue
        data["历史模板"].append(pick(t,"编号 品种 方向 合约 赋值 年化 回撤 换手 不足"))
        if len(encode())>limit*.82:
            data["历史模板"].pop()
        else:
            pairs.add(pair)
    for t in data["领先"]+data["持有"]+data["历史模板"]+data["B5"]:
        key = str(t["编号"])
        v = result["稳定性"].get(key)
        if not v or key in data["稳定性"]:
            continue
        info = pick(v,"完整窗 正收益窗 胜B1窗 最差窗累计")
        info["近期年化"] = {n:r["年化"] for n,r in v.get("近期",{}).items()}
        info["环境天数及日均bp"] = {k:[r["天"],r["日均bp"]] for k,r in v.get("环境",{}).items()}
        data["稳定性"][key] = info
        if len(encode())>limit*(.91 if result["当轮模板"] else 1):
            del data["稳定性"][key]
            break
    for k,v in result["当轮模板"].items():
        data["当轮模板"][k] = v
        if len(encode())>limit:
            del data["当轮模板"][k]
            break
    if len(encode())>limit:
        raise ValueError("必要研究字段超过上下文上限，未发出请求")
    return encode()


def directory(root):
    return local_path(lab.folder(root)/"workbuddy"/"front")


def load(root):
    return lab.load(local_path(directory(root)/"driver.json"))


def run(root, cfg, ask, stop, report, resume=False):
    folder = directory(root)
    with cycle.wb._writer_lock(folder), cycle.wb._writer_lock(local_path(folder.parent/"cycle_all")):
        path = local_path(folder/"driver.json")
        old = lab.load(path) if path.exists() else {}
        if resume:
            if not old or old.get("结束"):
                raise ValueError("没有可续跑的前端自主研究")
            s = old
            cfg = s["配置"]
        else:
            if old and not old.get("结束"):
                raise ValueError("已有未完成的自主研究，请点续跑自主研究")
            if not (1<=cfg["轮次"]<=20 and 0<=cfg["停滞轮数"]<=20 and cfg["分钟"]>0
                    and cfg["调用上限"]>0 and cfg["Token预算"]>=0 and 1<=len(cfg["目标"])<=180):
                raise ValueError("目标1至180字，轮次1至20，停滞0至20，分钟和调用上限须为正，Token预算非负")
            s = dict(任务=uuid4().hex,配置=cfg,调用=0,tokens=0,未报用量=0,轮次=0)
        private = local_path(folder/UUID(s["任务"]).hex)
        start = monotonic()

        def save(status):
            s["阶段"] = status
            lab.save(path,s)
            target = screen.wb_path(root)
            report(target if target.exists() else None,
                   f"{cfg['模型']} · 完成{s['轮次']}/{cfg['轮次']}轮 · {s['调用']}次 · "
                   f"{s['tokens']} tokens（未报{s['未报用量']}次） · {status}")

        def diagnostic(message):
            entry = datetime.now().isoformat(timespec="seconds")+" "+message
            s["请求诊断"] = s.get("请求诊断",[])[-49:]+[entry]
            save(message)

        def check(*_):
            if stop.is_set() or monotonic()-start>=cfg["分钟"]*60:
                raise lab.Pause()

        def step(action, obj=None):
            return cycle.run(root,action,True,driver=private,proposal=obj,
                             model=cfg["模型"],progress=save,check=check)

        try:
            save("检查训练基准")
            result = step("start")
            if not result["持有基准"] and not result["各组合基准"]:
                s["结束"] = True
                save("全部基准缺失，请检查训练行情后重新开始")
                raise ValueError(s["阶段"])
            attempts = 0
            error = ""
            while True:
                s["轮次"] = result["已完成轮次"]
                s["报告"] = result.get("报告","")
                if result["状态"]=="完成":
                    s["结束"] = True
                    save("完成 · "+result["结束原因"]+" · "+s["报告"])
                    break
                check()
                if result["状态"]=="续测":
                    result = step("submit")
                    continue
                if s["调用"]>=cfg["调用上限"] or (cfg["Token预算"] and
                        (s["tokens"]>=cfg["Token预算"] or s["未报用量"])):
                    s["结束"] = True
                    save("预算到限或用量未知，停止新请求 · "+s.get("最近错误","")+s["报告"])
                    break
                if attempts>=2:
                    save("已暂停 · "+s.get("最近错误","连续请求失败或方案无效"))
                    break
                prompt = question(cfg,result,error,compact=attempts>0)
                remaining = int(cfg["分钟"]*60-(monotonic()-start))
                if remaining<5:
                    raise lab.Pause()
                limit = min(remaining,provider.seconds(cfg["推理"]))
                started = monotonic()
                attempts += 1
                s["调用"] += 1
                s["未报用量"] += 1
                status = "模型请求中" if attempts==1 else "精简重试"
                diagnostic(f"{status} · {cfg['模型']} {cfg['推理']} · 正文 {len(prompt)} 字符 / "
                           f"{len(prompt.encode())} 字节 · 上限 {limit} 秒")
                try:
                    text,usage = ask(dict(cfg,请求秒数=limit),prompt)
                except (TimeoutError,RuntimeError) as exc:
                    issue = provider.failure(exc,limit=limit)
                    s["最近错误"] = f"{issue} · 耗时 {monotonic()-started:.1f} 秒"
                    diagnostic("模型请求失败 · "+s["最近错误"])
                    if not issue.retry:
                        save("已暂停，不自动重试 · "+s["最近错误"])
                        break
                    if attempts<2 and s["调用"]<cfg["调用上限"] and not cfg["Token预算"]:
                        wait = 10 if "限流" in str(issue) else 2
                        save(f"等待 {wait} 秒后精简重试")
                        if stop.wait(min(wait,max(0,remaining-(monotonic()-started)))):
                            raise lab.Pause()
                    continue
                if usage is not None:
                    s["tokens"] += usage
                    s["未报用量"] -= 1
                receipt = f"{usage} tokens" if usage is not None else "用量未报"
                diagnostic(f"模型已响应 · 耗时 {monotonic()-started:.1f} 秒 · 正文 {len(text)} 字符 · {receipt} · 校验候选")
                try:
                    if len(text.encode())>64000:
                        raise ValueError()
                    obj = json.loads(text.strip().removeprefix("```json").removesuffix("```"))
                    if not isinstance(obj,dict):
                        raise ValueError()
                    obj.update(目标=cfg["目标"],轮次=s["轮次"]+1,参照=result["可用参照"][0],
                               轮次上限=cfg["轮次"],停滞停止=cfg["停滞轮数"])
                    state = cycle.ledger(root,True)
                    cycle.parse_plan(obj,s["轮次"]+1,result["可用参照"],evolution.shortlist(state),{})
                except (ValueError,TypeError,SyntaxError,RecursionError) as exc:
                    reason = (f"JSON 第{exc.lineno}行第{exc.colno}列错误" if isinstance(exc,json.JSONDecodeError)
                              else "方案超过64KB" if len(text.encode())>64000 else "候选结构或表达式无效")
                    error = "上次格式无效，严格按示例返回3至6套不同公式、合法方向和简短分析假设"
                    s["最近错误"] = reason
                    diagnostic(reason+" · "+error)
                    continue
                s.pop("最近错误",None)
                attempts,error = 0,""
                result = step("submit",obj)
        except lab.Pause:
            save("已暂停，续跑沿用目标和预算")
        except Exception:
            if not s["调用"]:
                s["结束"] = True
            save("中止，请检查研究配置与训练行情")
            raise
        return s
