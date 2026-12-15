"""Parameter editor for one ETF / nearest futures combination per simulation."""
from tkinter import ttk
import tkinter as tk

from .basis import PRODUCTS
from .decision import Policy
from .strategy import Strategy


class StrategyForm(ttk.Frame):
    def __init__(self, parent, run):
        super().__init__(parent, padding=10)
        self.fields = {}
        self.profiles = {}
        self.product = "IF"
        pairs = [key+"00 / "+value[1][:6] for key, value in PRODUCTS.items()]
        rows = [
            (("pair", "组合", pairs), ("spot", "年化口径", ["指数", "ETF 折算"]), ("window", "窗口（日）", "60")),
            (("first", "起始日", ""), ("last", "结束日", ""), ("entry", "开仓分位", "15")),
            (("cash", "底仓额（万元）", "10000"), ("shares", "或指定份额", ""), ("exit", "平仓分位", "80")),
            (("amount", "单次（万元）", "10000"), ("lots", "或固定手数", ""), ("fraction", "方向比例 %", "100")),
            (("open", "开仓算法", ["TWAP", "GPercent"]), ("op", "参与率 %", "10"), ("on", "窗口分钟", "10")),
            (("close", "平仓算法", ["TWAP", "GPercent"]), ("cp", "参与率 %", "10"), ("cn", "窗口分钟", "10")),
            (("forecast", "预计参与 %", "33"), ("reduce", "减仓比例 %", "100"), ("limit", "实际上限 %", "33")),
        ]
        for r, specs in enumerate(rows):
            for i, (key, label, value) in enumerate(specs):
                ttk.Label(self, text=label).grid(row=r, column=2*i, sticky="w", pady=3)
                choices = isinstance(value, list)
                var = tk.StringVar(value=value[0] if choices else value)
                self.fields[key] = var
                widget = (ttk.Combobox(self, values=value, textvariable=var, width=14, state="readonly")
                          if choices else ttk.Entry(self, textvariable=var, width=14))
                widget.grid(row=r, column=2*i+1, sticky="ew", padx=(4, 14))
                self.columnconfigure(2*i+1, weight=1)
                if key == "pair":
                    widget.bind("<<ComboboxSelected>>", self.switch)
        self.add = tk.BooleanVar()
        ttk.Checkbutton(self, text="允许同向加仓", variable=self.add).grid(row=7, column=0, columnspan=2, sticky="w")
        self.button = ttk.Button(self, text="运行 00 组合策略", style="Primary.TButton", command=run)
        self.button.grid(row=7, column=4, columnspan=2, sticky="ew", pady=6)
        ttk.Label(self, wraplength=700, text="日期 YYYY-MM-DD。指定份额或手数优先，底仓额仍用于额度收益。TWAP 按 ETF 历史同期量估时，"
                  "历史不足时使用窗口分钟。GPercent 使用各行参与率和窗口。费用、同步与补单沿用参数页。").grid(
                      row=8, column=0, columnspan=6, sticky="w")

    def switch(self, event):
        keys = ("cash", "shares", "amount", "lots")
        self.profiles[self.product] = [self.fields[k].get() for k in keys]
        self.product = self.fields["pair"].get()[:2]
        for key, value in zip(keys, self.profiles.get(self.product, ("10000", "", "10000", ""))):
            self.fields[key].set(value)

    def values(self):
        v = {k: f.get().strip() for k, f in self.fields.items()}
        if not v["first"] or not v["last"]:
            raise ValueError("请填写组合策略起止日期 YYYY-MM-DD")
        strategy = Strategy(v["pair"][:2], "index" if v["spot"] == "指数" else "etf",
                            int(v["window"]), float(v["entry"]), float(v["exit"]))
        policy = Policy(initial_cash=float(v["cash"] or 10000)*10000,
                        initial_shares=int(v["shares"]) if v["shares"] else None,
                        order_cash=float(v["amount"] or 10000)*10000, lots=int(v["lots"]) if v["lots"] else None,
                        fraction=float(v["fraction"])/100, reduce=float(v["reduce"])/100, add=self.add.get(),
                        forecast_rate=float(v["forecast"])/100, open_algo=v["open"], close_algo=v["close"],
                        open_rate=float(v["op"])/100, close_rate=float(v["cp"])/100,
                        open_minutes=int(v["on"]), close_minutes=int(v["cn"]))
        return (v["first"], v["last"], strategy, policy), float(v["limit"])/100
