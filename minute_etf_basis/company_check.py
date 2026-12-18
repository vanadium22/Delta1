"""One-click local IM00 fixtures. Only allowlisted training aggregates leave the library."""
from datetime import datetime
from uuid import uuid4

from . import workbuddy as wb, benchmark
from .app_settings import DEFAULT_OUTPUT, Settings, local_path, output_directory
from .lab.performance import overview, pct


def cases():
    yield "30日 25/90", dict(规则=wb.BASE)
    for days,entry in [(15,25),(25,35)]:
        source = wb.EXAMPLE.replace("30, 25",f"{days}, {entry}").replace("30, 90",f"{days}, 90")
        yield f"{days}日 {entry}/90", dict(脚本=source)


def check(root, lines):
    first,last = wb.SPANS["训练"]
    if not wb.dividends.DISTRIBUTIONS or not wb.dividends.FIRST <= first <= last <= wb.dividends.LAST:
        raise ValueError("分红未覆盖训练区间")
    with wb._writer_lock(local_path(wb.lab.folder(root)/"workbuddy")):
        if wb.record(root).exists() and "验证名单" in wb.lab.load(wb.record(root)):
            raise ValueError("已锁定验证名单")
        print("准备 IM00 训练行情，核对交易日链与分红…",flush=True)
        data = wb.prepare(root,"训练")
        state = wb.initial()
        state["配置"]["轮次"] = 1
        state["状态"] = "一键验收，仅训练"
        name = "WB-check-"+datetime.now().strftime("%m%d%H%M%S")+"-"+uuid4().hex[:6]
        path = local_path(wb.lab.folder(root)/(name+".json"))
        lines.extend([f"训练 {first} 至 {last}。同步成交，目标满仓，普通 TWAP 免额外滑点，含手续费和分红。",
                      "每段独立起仓，252 交易日复合年化。未运行验证、留出或企业模型。", "",
                      "|策略|交易日|年化|累计|Sharpe|最大回撤|成交日|闭合周期|",
                      "|---|---:|---:|---:|---:|---:|---:|---:|"])
        success = True
        for i,(label,spec) in enumerate(cases(),1):
            print(f"[{i}/3] {label}  生成信号、回测与独立复算",flush=True)
            t = dict(**spec, 策略名=label, 版本摘要=wb.digest(spec), 来源="WorkBuddy", 模型="本地固定对照",
                     依据={"假设":"核对同步成交与分段统计"}, 轮次=1, 编号=i, 状态="已训练")
            try:
                t["训练"] = m = wb.evaluate(root,"训练",t,data)
                total = overview(state,t)[0][0]
                if not total or any(abs(total[k]-m[k])>1e-8 for k in ("收益","回撤","年化收益")) or (
                        total["夏普"] != m["夏普"] and abs(total["夏普"]-m["夏普"])>1e-8):
                    raise ValueError("汇总核对失败")
                sharpe = "—" if total["夏普"] is None else f"{total['夏普']:.3f}"
                lines.append(f"|{label}|{total['交易日']}|{pct(total['年化收益'])}|{pct(total['收益'])}|"
                             f"{sharpe}|{pct(total['回撤'])}|{m['成交日']}|{m['完整周期']}|")
            except (ArithmeticError,ValueError,KeyError,TypeError,OSError) as exc:
                success = False
                t.update(状态="模拟异常",原因=type(exc).__name__)
                lines.append(f"|{label}|失败|{type(exc).__name__}|—|—|—|—|—|")
            state["试验"].append(t)
        lines.extend(["","## 理论贴水对比",""])
        for t in state["试验"]:
            if "训练" in t:
                lines.append("- "+t["策略名"]+"　"+benchmark.describe(t["训练"]))
                lines.extend(benchmark.curves(t["训练"]))
        wb.save(path,state,"验收完成" if success else "部分失败")
        return success


def main():
    directory = local_path(DEFAULT_OUTPUT/"company_checks")
    directory.mkdir(parents=True,exist_ok=True)
    dest = local_path(directory/("IM00-"+datetime.now().strftime("%Y%m%d-%H%M%S")+"-"+uuid4().hex[:5]+".md"))
    lines = ["# IM00 策略库一键验收",""]
    ok = False
    try:
        root = output_directory(Settings().data.get("output_directory") or str(DEFAULT_OUTPUT))
        ok = check(root,lines)
    except Exception as exc:
        # No environment paths, market rows, stack traces or custom strategy text in the return file.
        reason = str(exc) if str(exc) in ("分红未覆盖训练区间","已锁定验证名单") else type(exc).__name__
        if isinstance(exc,FileNotFoundError) or str(exc).startswith("缺少 IM "):
            reason = "缺少训练行情分区"
        lines.append("测试中止，"+reason+"。请核对应用保存的行情目录、分红文件、数据完整性和任务状态。")
        print("本机提示",str(exc))
    lines.insert(2,"三组计算与汇总核对完成。" if ok else "存在未完成的检查。")
    wb._atomic_bytes(dest,("\n".join(lines)+"\n").encode("utf8"))
    print("仅回传以下汇总文件，发送前请检查内容。",dest,sep="\n")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
