"""One-click model driver. Only the local cycle can accept plans and run simulations."""
import json
from time import monotonic
from uuid import uuid4, UUID

from .. import buddy_cycle as cycle
from ..app_settings import local_path
from . import experiment as lab, screen, evolution


def question(cfg, result, error):
    # Never serialize the ledger, plan paths, previous notes, exception messages or daily curves.
    def metrics(t):
        return {key:t[key] for key in ("编号","品种","方向","基准","合约","训练","不足") if key in t}

    data = dict(目标=cfg["目标"],轮次=result["已完成轮次"]+1,轮次上限=cfg["轮次"],
                格式提示=error,当轮模板=result["当轮模板"],进展=result["研究进展"][-2:],历史模板=result["历史模板"],
                持有=[metrics(t) for t in result["持有基准"]],
                B5=[metrics(t) for t in result["各组合基准"]],
                上轮=[{k:t[k] for k in ("编号","品种","方向","状态","策略序号","同成交","同信号","继承")}
                    for t in result["本轮反馈"]],
                领先=[metrics(t) for g in result["组合结果"] for t in g["前三"]],
                滚动择优=result["滚动择优"],稳定性=result["稳定性"])
    return json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":"))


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
                    save("预算到限或用量未知，停止新请求 · "+s["报告"])
                    break
                if attempts>=2:
                    save("连续请求失败或方案无效，已暂停")
                    break
                prompt = question(cfg,result,error)
                attempts += 1
                s["调用"] += 1
                s["未报用量"] += 1
                save("模型请求中" if attempts==1 else "重试模型请求")
                try:
                    text,usage = ask(cfg,prompt)
                except (TimeoutError,RuntimeError):
                    save("模型请求失败")
                    continue
                if usage is not None:
                    s["tokens"] += usage
                    s["未报用量"] -= 1
                save("校验候选")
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
                except (ValueError,TypeError,SyntaxError,RecursionError):
                    error = "上次格式无效，严格按示例返回3至6套不同公式、合法方向和简短分析假设"
                    save(error)
                    continue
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
