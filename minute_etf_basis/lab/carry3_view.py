"""Read-only desktop viewer for the three-product carry study (equity curves and metrics)."""
import json
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import numpy as np
import pandas as pd

from ..app_settings import local_path, output_directory
from ..trading.simulate import simulate
from . import carry3
from . import experiment as lab
from .discount import Rule, Signals


INK = "#182a3b"
MUTED = "#506777"
ACCENT = "#205d9c"
HOLD = "#bd6323"
BENCH = "#803aa7"
FONT = "Microsoft YaHei UI"
GROUPS = tuple(f"{p}/{m}" for p in carry3.UNIVERSE for m in carry3.MODES)


def pct(value):
    return "—" if value is None else f"{value:.2%}"


def annual_text(value):
    return "—" if value is None else f"{value:.2%}"


def summary_path(directory):
    root = output_directory(directory)
    folder = local_path(root / "workbuddy" / "reports")
    files = sorted(folder.glob("carry3-v1-*.summary.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def curve_path(summary_file):
    return summary_file.with_name(summary_file.name.replace(".summary.json", ".curves.json"))


def load_summary(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_curves(path):
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def save_curves(path, curves):
    lab.save(path, curves)


def _curve(root, market, prepared, product, mode, rule):
    policy, cfg, intraday = carry3.environment(mode)
    source = Signals(market, Rule(**rule), cfg)
    meta = pd.DataFrame([dict(日期=prepared[1][0][0], 期货=product + "00")])
    meta.attrs["触发模式"] = "成交确认"
    out = simulate(root, meta, prepared[1][-1][0], policy, cfg, prepared=prepared,
                   intraday=intraday, long_only=True, signal_source=source)
    daily, stats, holdings, fills = out["每日"], out["绩效"].iloc[0], out["组合"], out["成交"]
    returns = daily["额度收益率"].to_numpy(dtype=float)
    vol = returns.std()
    bench = daily["基准净值"].to_numpy(dtype=float) if "基准净值" in daily else None
    return dict(
        日期=daily["日期"].astype(str).tolist(),
        净值=daily["额度净值"].to_numpy(dtype=float).tolist(),
        回撤=daily["额度回撤"].to_numpy(dtype=float).tolist(),
        基准净值=bench.tolist() if bench is not None else None,
        份额使用率=holdings["ETF份额使用率"].to_numpy(dtype=float).tolist(),
        年化=float(stats.额度年化收益率) if pd.notna(stats.额度年化收益率) else None,
        累计=float(stats.额度累计收益率),
        最大回撤=float(stats.额度最大回撤),
        夏普=float(returns.mean() / vol * np.sqrt(252)) if vol > 1e-12 else None,
        成交笔数=int(len(fills)),
        成交日=int(fills.日期.nunique()) if len(fills) else 0,
        手续费=float(daily["手续费"].sum()),
    )


def group_curves(directory, product, mode, winner, hold):
    root = output_directory(directory)
    market, prepared, _ = carry3.prepare(root, product)
    return dict(
        优胜=_curve(root, market, prepared, product, mode, winner),
        持有=_curve(root, market, prepared, product, mode, hold),
    )


def rule_text(rule):
    defaults = {"family": None, "days": 45, "low": 20, "high": 90, "size": 1.0,
                "entry": "", "allocation": "", "selection": "", "exit": "", "capture": 0.65}
    extras = []
    for key in ("days", "low", "high", "size", "capture"):
        if rule.get(key) != defaults[key]:
            extras.append(f"{key}={rule.get(key)}")
    for key in ("entry", "allocation", "selection", "exit"):
        if rule.get(key):
            extras.append(f"{key}={rule[key]}")
    return f"S{rule.get('family')}" + (" " + " ".join(extras) if extras else "")


def metrics_text(name, group, summary):
    rule = group["优胜规则"]
    rows = group.get("排名") or []
    row = next((r for r in rows if r.get("规则") == rule), rows[0] if rows else {})
    hold = group.get("持有") or {}
    lines = [
        f"组别  {name}",
        f"优胜规则  {rule_text(rule)}   {json.dumps(rule, ensure_ascii=False)}",
        f"训练区间  {summary['实际训练'][0]} 至 {summary['实际训练'][1]}    开发截止  {summary['开发截止']}",
        f"全训练  年化 {annual_text(row.get('年化'))}   累计 {pct(row.get('累计'))}   "
        f"最大回撤 {pct(row.get('回撤'))}   最远月年化超额 {annual_text(row.get('最远月年化超额'))}",
        f"开发前段  评分 {pct(row.get('开发评分'))}   年化 {annual_text(row.get('开发年化'))}   "
        f"回撤 {pct(row.get('开发回撤'))}   占用日 {row.get('开发占用日')}   "
        f"手续费 {row.get('开发手续费', 0):,.0f} 元   平均份额使用率 {pct(row.get('开发平均使用率'))}",
        f"后段（训练内未用于搜索）  收益 {pct(row.get('后段收益'))}   分期 "
        + " / ".join(pct(x) for x in (row.get("后段分期") or [])),
        f"持有对照  年化 {annual_text(hold.get('年化'))}   回撤 {pct(hold.get('回撤'))}   "
        f"后段收益 {pct(hold.get('后段收益'))}   后段相对持有 {pct(group.get('后段相对持有'))}",
        f"交易  成交 {row.get('成交笔数')} 笔   双腿换手 {row.get('双腿换手倍数', 0):.2f} 倍   "
        f"平均份额使用率 {pct(row.get('平均份额使用率'))}   同日双向天数 {row.get('同日双向天数')}   "
        f"撤余订单 {row.get('撤余订单')}   完整周期 {row.get('完整周期')}",
    ]
    attribution = row.get("损益归因元") or {}
    if attribution:
        lines.append(
            "损益归因  期货 {0:,.0f}   ETF价差 {1:,.0f}   分红 {2:,.0f}   手续费 {3:,.0f}   "
            "滑点 {4:,.0f}   净损益 {5:,.0f}   自然收敛估算 {6:,.0f}   额外收敛估算 {7:,.0f}   "
            "未归因手数 {8}".format(
                attribution.get("期货损益", 0), attribution.get("ETF价差损益", 0),
                attribution.get("分红损益", 0), attribution.get("手续费", 0),
                attribution.get("滑点成本", 0), attribution.get("净损益", 0),
                attribution.get("已平自然收敛估算", 0), attribution.get("已平额外收敛估算", 0),
                attribution.get("已平未归因手数", 0))
        )
    years = row.get("分年收益") or {}
    if years:
        lines.append("分年收益  " + "   ".join(f"{k} {pct(v)}" for k, v in years.items()))
    dev_years = row.get("开发分年") or {}
    if dev_years:
        lines.append("开发分年  " + "   ".join(f"{k} {pct(v)}" for k, v in dev_years.items()))
    tests = (summary.get("交叉测试") or {}).get(name) or {}
    if tests:
        lines.append("交叉复测（同一目标环境，规则来自其他组）")
        for origin, item in tests.items():
            lines.append(
                f"  {origin}   年化 {annual_text(item.get('年化'))}   回撤 {pct(item.get('回撤'))}   "
                f"后段收益 {pct(item.get('后段收益'))}   成交 {item.get('成交笔数')} 笔"
            )
    return "\n".join(lines)


class Viewer(tk.Toplevel):
    def __init__(self, parent, directory, summary_file):
        super().__init__(parent)
        self.title("三品种贴水研究 · 收益图与指标")
        self.geometry("1240x790")
        self.minsize(1020, 680)
        self.configure(bg="#edf2f7")
        self.directory = directory
        self.summary_file = summary_file
        self.summary = load_summary(summary_file)
        self.cache = curve_path(summary_file)
        self.curves = load_curves(self.cache)
        self.errors = {}
        self.queue = Queue()
        self.worker = None
        self.wanted = None
        self.current = None
        self.groups = [name for name in GROUPS if name in self.summary.get("分组", {})]
        self._build()
        if self.groups:
            first = self.groups[0]
            self.tree.selection_set(first)
            self.tree.focus(first)
            self.select()
        self.after(150, self.poll)

    def _build(self):
        head = tk.Frame(self, bg="#122c46", padx=18, pady=12)
        head.pack(fill="x")
        tk.Label(head, text="三品种贴水研究 · 收益图与对应指标", font=(FONT, 15, "bold"),
                 bg="#122c46", fg="white").pack(anchor="w")
        tk.Label(head, text=f"任务 {self.summary.get('任务', '—')}   ·   {self.summary_file.name}",
                 font=(FONT, 9), bg="#122c46", fg="#c9d8e8").pack(anchor="w", pady=(3, 0))
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        cols = ("组别", "年化", "回撤", "后段")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse", height=12)
        for key in cols:
            self.tree.heading(key, text=key)
            self.tree.column(key, width={"组别": 116, "年化": 66, "回撤": 62, "后段": 66}.get(key, 62),
                             anchor="center", minwidth=48)
        scroll = ttk.Scrollbar(left, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        if hasattr(self.master,"studio"):
            ttk.Button(left,text="载入 Python 策略库 · 全历史复测",command=self.transfer).pack(side="bottom",fill="x")
        self.note = tk.StringVar(value="选择组别查看全训练收益曲线与对应指标。")
        ttk.Label(left, textvariable=self.note, wraplength=330, style="Hint.TLabel").pack(anchor="w", pady=(6, 0))
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        self.canvas = tk.Canvas(right, background="white", height=360, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", lambda _: self.redraw())
        self.text = ScrolledText(right, height=12, wrap="word", font=(FONT, 9))
        self.text.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        self.text.configure(state="disabled")
        for name in self.groups:
            group = self.summary["分组"][name]
            rows = group.get("排名") or []
            row = next((r for r in rows if r.get("规则") == group.get("优胜规则")), rows[0] if rows else {})
            self.tree.insert("", "end", iid=name, values=(
                name, annual_text(row.get("年化")), pct(row.get("回撤")), pct(row.get("后段收益"))))

    def select(self, *_):
        ids = self.tree.selection()
        if not ids:
            return
        name = ids[0]
        if name not in self.summary.get("分组", {}):
            return
        self.current = name
        group = self.summary["分组"][name]
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("end", metrics_text(name, group, self.summary))
        self.text.configure(state="disabled")
        if name in self.curves:
            self.redraw()
            self.note.set("收益曲线已缓存。")
        elif name in self.errors:
            self.redraw()
            self.note.set("收益曲线生成失败：" + self.errors[name])
        else:
            self.note.set("正在回测生成收益曲线（策略与 S0 持有，约需 1–2 分钟）…")
            self.redraw()
            self.request(name)

    def transfer(self):
        rule = self.summary["分组"].get(self.current,{}).get("优胜规则")
        if rule:
            self.master.studio.transfer(*self.current.split("/"),rule)
            self.destroy()
        else:
            self.note.set("该组没有优胜规则。")

    def request(self, name):
        if self.worker and self.worker.is_alive():
            self.wanted = name
            return
        self._start(name)

    def _start(self, name):
        group = self.summary["分组"][name]
        product, mode = name.split("/")
        winner, hold = group["优胜规则"], group["持有"]["规则"]
        directory = self.directory

        def work():
            try:
                data = group_curves(directory, product, mode, winner, hold)
            except Exception as exc:  # noqa: BLE001 - shown to the user
                data = exc
            self.queue.put((name, data))

        self.worker = Thread(target=work, daemon=True)
        self.worker.start()

    def poll(self):
        try:
            while True:
                name, data = self.queue.get_nowait()
                self.worker = None
                if isinstance(data, Exception):
                    self.errors[name] = str(data)
                else:
                    self.curves[name] = data
                    try:
                        save_curves(self.cache, self.curves)
                    except OSError:
                        pass
                if self.current == name:
                    self.select()
                if self.wanted:
                    nxt, self.wanted = self.wanted, None
                    self.request(nxt)
        except Empty:
            pass
        finally:
            try:
                self.after(150, self.poll)
            except tk.TclError:
                pass

    def redraw(self):
        self.canvas.delete("all")
        if not self.current:
            return
        data = self.curves.get(self.current)
        if not data:
            w = max(600, self.canvas.winfo_width())
            h = max(280, self.canvas.winfo_height())
            self.canvas.create_text(w / 2, h / 2,
                                    text=self.errors.get(self.current, "正在回测生成收益曲线…"),
                                    fill=MUTED, font=(FONT, 12), anchor="center")
            return
        draw_chart(self.canvas, data, self.summary.get("开发截止"), self.current)


def draw_chart(canvas, data, cut_date, title):
    w = max(720, canvas.winfo_width())
    h = max(300, canvas.winfo_height())
    left, right, top, bottom = 66, 22, 48, 44
    series = [("策略额度净值", data["优胜"]["净值"], ACCENT, ()),
              ("S0 当月持有", data["持有"]["净值"], HOLD, ())]
    bench = data["优胜"].get("基准净值")
    if bench:
        series.append(("03 贴水基准", bench, BENCH, (5, 3)))
    dates = data["优胜"]["日期"]
    values = [v - 1 for _, nav, _, _ in series for v in nav if v is not None]
    if not values or not dates:
        canvas.create_text(w / 2, h / 2, text="缺少完整净值序列", fill=MUTED, font=(FONT, 12))
        return
    low, high = min(values), max(values)
    pad = max(0.005, (high - low) * 0.08)
    low, high = low - pad, high + pad

    def x_at(i):
        return left + (w - left - right) * (i / max(1, len(dates) - 1))

    def y_at(v):
        return top + (high - v) / (high - low) * (h - top - bottom)

    canvas.create_text(left, 18, text=f"额度净值 · {title}", fill=INK, font=(FONT, 13, "bold"), anchor="w")
    legend_x = left + 250
    for label, _, color, dash in series:
        canvas.create_line(legend_x, 18, legend_x + 22, 18, fill=color, width=2, dash=dash or ())
        canvas.create_text(legend_x + 27, 18, text=label, fill=INK, font=(FONT, 9), anchor="w")
        legend_x += 120
    for k in range(5):
        value = low + (high - low) * k / 4
        y = y_at(value)
        canvas.create_line(left, y, w - right, y, fill="#e2e9ef", dash=(3, 4))
        canvas.create_text(left - 8, y, text=f"{value:+.1%}", fill=MUTED, font=(FONT, 9), anchor="e")
    zero = y_at(0.0)
    canvas.create_line(left, zero, w - right, zero, fill="#9fb1c0", dash=(2, 3))
    if cut_date and cut_date in dates:
        idx = dates.index(cut_date)
        x = x_at(idx)
        canvas.create_line(x, top, x, h - bottom, fill="#995310", dash=(4, 3))
        canvas.create_text(x + 4, top + 6, text=f"开发截止 {cut_date}", fill="#995310",
                           font=(FONT, 8), anchor="w")
    for label, nav, color, dash in series:
        points = [(x_at(i), y_at(v - 1)) for i, v in enumerate(nav) if v is not None]
        if len(points) > 1:
            canvas.create_line(*[c for point in points for c in point], fill=color, width=2, dash=dash or ())
        if points:
            x, y = points[-1]
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=color, outline="white")
    ticks = sorted({0, len(dates) // 4, len(dates) // 2, 3 * len(dates) // 4, len(dates) - 1})
    for idx in ticks:
        if 0 <= idx < len(dates):
            canvas.create_text(x_at(idx), h - bottom + 14, text=dates[idx], fill=MUTED,
                               font=(FONT, 8), anchor="center")
    canvas.create_text(w - right, h - 12, text="各段独立起仓 · 全训练区间连续累计", fill=MUTED,
                       font=(FONT, 8), anchor="e")


def open_viewer(parent, directory):
    path = summary_path(directory)
    if not path:
        messagebox.showinfo("三品种研究", "当前目录暂无完成的三品种研究汇总。请先完成 /carry3 两步流程。", parent=parent)
        return None
    return Viewer(parent, directory, path)
