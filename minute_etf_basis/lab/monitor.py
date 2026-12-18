"""Compact views computed from local checkpoints, including older records."""
from datetime import datetime
import tkinter as tk
from tkinter import ttk, filedialog
from tkinter.scrolledtext import ScrolledText
from time import monotonic

from . import experiment as lab
from .feedback import annual_text, counts, rank, score
from ..backtest import annualized
from .provider import system_prompt, autonomous_prompt
from ..workbuddy import report as workbuddy_report, training_order


def curve(canvas, series, title):
    canvas.delete("all")
    width = max(180, canvas.winfo_width()-44)
    height = max(60, int(canvas["height"])-40)
    values = [x for seq in series.values() for x in seq if x is not None]
    if not values:
        return
    low, high = min(values), max(values)
    canvas.create_text(10, 12, anchor="w", text=title)
    for j, (label, seq) in enumerate(series.items()):
        color = ("#007c78", "#b34c27")[j]
        pts = [(22+i*width/max(1,len(seq)-1), 26+height*(high-x)/(high-low or 1))
               for i,x in enumerate(seq) if x is not None]
        if not pts:
            continue
        last = next(x for x in reversed(seq) if x is not None)
        canvas.create_text(220+j*160, 12, anchor="w", fill=color, text=f"{label} {last:.3%}")
        if len(pts)>1:
            canvas.create_line(*pts, width=2, fill=color)
        x,y = pts[-1]
        canvas.create_oval(x-3,y-3,x+3,y+3,fill=color,outline="")


def overview(state, seconds):
    cfg, batch = state["配置"], state.get("当前", {})
    rounds, rows = state.get("轮报", []), state["试验"]
    if state.get("来源") == "WorkBuddy":
        return (f"WorkBuddy {cfg['品种']}  第 {cfg['轮次']} 轮  {state['状态']}  已记录 {len(rows)} 套  "
                f"训练完成 {sum('训练' in t for t in rows)}  验证完成 {sum('验证' in t for t in rows)}  "
                f"耗时 {seconds:.0f} 秒  外部模型用量未接入")
    n = len(rounds)
    eta = f"约 {seconds/n*(cfg['轮次']-n):.0f} 秒（按轮估算）" if n and n < cfg["轮次"] else "—"
    total = counts(rows)
    total["生成"] += len(batch.get("待测", []))
    if state.get("终检原因"):
        total["终检淘汰"] = 1
    alerts = []
    if state["状态"] == "运行中":
        timestamp = state.get("最近有效") or state.get("启动时间")
        if timestamp and (datetime.now()-datetime.fromisoformat(timestamp)).total_seconds() > 300:
            alerts.append("⚠ 超过五分钟无新有效回测，请检查日志和请求状态")
    return "\n".join([
        f"{cfg['品种']}  {batch.get('模型',cfg['模型'])}  第 {batch.get('轮次',n)}/{cfg['轮次']} 轮  "
        f"{batch.get('方向',cfg['方向'])}  {state['状态']}  {state.get('结束原因','')}",
        "    ".join(f"{k} {v}" for k,v in total.items()),
        f"调用 {state['调用']}/{cfg['调用上限']}   已报 tokens {state['tokens']}（缺报或在途 {state['未报用量']}）"
        f"   累计 {seconds:.0f} 秒   剩余 {eta if state['状态']=='运行中' else '—'}",
        f"最近响应 {state.get('最近响应','—')}    最近有效回测 {state.get('最近有效','—')}", *alerts])


def history_lines(state):
    if state.get("来源") == "WorkBuddy":
        lines = {"训练年化":[], "训练评分":[]}
        best = None
        for n in range(1,state["配置"]["轮次"]+1):
            for t in state["试验"]:
                if t["轮次"] == n and "训练" in t:
                    m = t["训练"]
                    if best is None or m["收益"]-m["回撤"] > best["收益"]-best["回撤"]:
                        best = m
            lines["训练年化"].append(best["年化收益"] if best else None)
            lines["训练评分"].append(best["收益"]-best["回撤"] if best else None)
        return lines
    days = next((t["验证"].get("交易日") for t in state["试验"] if "验证" in t), None)
    rounds = state.get("轮报", [])
    return {"历史年化": [r["历史年化"] if "历史年化" in r else annualized(r.get("历史收益"), days) for r in rounds],
            "历史评分": [r["历史评分"] for r in rounds]}


def ranking(state):
    from .screen import label
    def tag(t):
        return f"{t['品种']} {label(t)} " if "品种" in t else ""
    lines = ["全局验证排名  ·  累计收益减最大回撤，含待优化方案。年化按 252 交易日复合"]
    if state.get("来源") == "WorkBuddy":
        lines = ["训练排名  ·  累计收益减最大回撤，含待优化方案"]
        for t in training_order(state)[:10]:
            m = t["训练"]
            lines.append(f"#{t['编号']} {tag(t)}{t['策略名']}  年化 {annual_text(m)}  回撤 {m['回撤']:.3%}")
        lines += ["", "验证排名  ·  仅锁定名单，未经终检"]
    if state.get("锁定编号"):
        lines.append(f"锁定 #{state['锁定编号']}  {state['状态']}  {'、'.join(state.get('终检原因',[]))}")
    for i,t in enumerate(rank(state["试验"])[:state["配置"].get("保留数",3)],1):
        m = t["验证"]
        lines.append(f"{i}   #{t.get('编号','—')} 第{t['轮次']}轮 {tag(t)}{t.get('规则',{}).get('factor',t.get('策略名','—'))}  "
                     f"年化 {annual_text(m)}  累计 {m['收益']:.3%}  回撤 {m['回撤']:.3%}  评分 {score(t):.3%}  {t['状态']}")
    for r in reversed(state.get("轮报", [])):
        c = r["统计"]
        rates = "  ".join(f"{k} {c[k]/c['生成']:.1%}" if c["生成"] else f"{k} —" for k in ("有效","重复","失败"))
        delta = "—" if r["变化"] is None else f"{r['变化']:+.3%}"
        lines += ["", f"第{r['轮次']}轮  {r['方向']}  {rates}  较上轮 {delta}  {r['提醒']}"]
        for idx in r["排名"][:3]:
            t = state["试验"][idx-1]
            lines.append(f"  #{idx} {tag(t)}{t.get('规则',{}).get('factor',t.get('策略名','—'))} 年化 {annual_text(t['验证'])} 评分 {score(t):.3%}  {t.get('原因') or t['状态']}")
        lines.append("下一步  "+r["计划"])
    return "\n".join(lines)


def display(box, text, tail=False):
    offset = box.yview()[0]
    box.configure(state="normal")
    box.delete("1.0", "end")
    box.insert("end", text)
    box.configure(state="disabled")
    box.yview_moveto(1 if tail else offset)


class Monitor(tk.Toplevel):
    def __init__(self, ctrl, path=None):
        super().__init__(ctrl)
        self.ctrl, self.path = ctrl, path
        self.title("自动研究 · 任务监控")
        self.geometry("960x720")
        self.stamp = None
        self.state_data = None
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Button(bar, text="导出诊断报告", command=self.export).pack(side="right")
        self.name = ttk.Label(bar)
        self.name.pack(side="left")
        self.head = ttk.Label(self, justify="left", padding=8)
        self.head.pack(fill="x")
        self.phase = ttk.Label(self, wraplength=890, foreground="#007c78")
        self.phase.pack(fill="x")
        self.canvas = tk.Canvas(self, height=125, background="#f5f8fa", highlightthickness=0)
        self.canvas.pack(fill="x", pady=5)
        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True)
        self.board, self.instructions, self.report = [ScrolledText(tabs, wrap="word") for _ in range(3)]
        for title, box in zip(("排名与反馈","系统提示词与研究目标","中文报告"),(self.board,self.instructions,self.report)):
            tabs.add(box, text=title)
        self.log = ScrolledText(self, height=7, wrap="word")
        self.log.pack(fill="x")
        display(self.instructions, system_prompt()+"\n\n一键自主研究\n"+autonomous_prompt())
        self.refresh()

    def export(self):
        if self.state_data:
            path = filedialog.asksaveasfilename(parent=self, initialfile="研究诊断.md", defaultextension=".md")
            if path:
                s = self.state_data
                text = overview(s,s.get("耗秒",0))+"\n\n"+ranking(s)+"\n\n"+"\n".join(s.get("日志",[]))
                source = self.path or self.ctrl.active
                if source and source.name=="WorkBuddy-ALL-v1.json":
                    driver = lab.local_path(source.parent/"workbuddy"/"front"/"driver.json")
                    if driver.exists():
                        text += "\n\n前端自主研究最近任务请求诊断\n"+"\n".join(lab.load(driver).get("请求诊断",[]))
                lab._atomic_bytes(lab.local_path(path), text.encode("utf8"))

    def refresh(self):
        try:
            path = self.path or self.ctrl.active
            if not path:
                self.head.configure(text="新任务 · "+self.ctrl.fields["方向"].get()+"   启动后显示进度")
                return
            stamp = (path, path.stat().st_mtime_ns)
            if stamp != self.stamp:
                s = lab.load(path)
                self.state_data = s
                self.stamp, self.asof = stamp, monotonic()
                self.name.configure(text=path.stem)
                display(self.board, ranking(s))
                display(self.instructions, "方向  "+s.get("当前",{}).get("方向",s["配置"]["方向"])+"\n"+system_prompt()
                        +"\n\n最近请求正文（仅含允许反馈的字段）\n"+s.get("最近请求正文","尚未请求"))
                if s.get("来源") == "WorkBuddy":
                    display(self.instructions, "WorkBuddy 本地策略研究。仅训练和锁定验证，任务说明见 WORKBUDDY.md。")
                    if path==self.ctrl.active and getattr(self.ctrl,"front_goal",""):
                        display(self.instructions,"自主目标　"+self.ctrl.front_goal+"\n"+autonomous_prompt())
                    display(self.report, workbuddy_report(s))
                else:
                    display(self.report, lab.summary(s) if s.get("版本")==2 else "旧版报告见原目录")
            s = self.state_data
            live = self.ctrl.active == path and self.ctrl.running
            seconds = s.get("耗秒",0)+(monotonic()-self.asof if live else 0)
            front = path==self.ctrl.active and getattr(self.ctrl,"front_goal","")
            self.head.configure(text=("前端自主研究 · "+front[:55]) if front else overview(s,seconds))
            text = self.ctrl.status.get() if live or front else s.get("阶段",s["状态"])
            if not live and s["状态"] == "运行中":
                text = "磁盘记录为运行中，本窗口未连接到执行线程。"
            self.phase.configure(text=text)
            display(self.log, "\n".join(self.ctrl.events if live or front else s.get("日志",[])), True)
            curve(self.canvas, history_lines(s),"历轮训练领先方案" if s.get("来源")=="WorkBuddy" else "历轮验证最高值")
        except (OSError, ValueError) as exc:
            self.phase.configure(text=str(exc))
        finally:
            self.after(1000, self.refresh)
