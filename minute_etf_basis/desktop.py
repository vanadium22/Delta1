"""Standalone Windows desktop for downloading and reviewing a completed session."""
from datetime import date
import os
from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import pandas as pd

from dashboard.marketdata.ddb_connection import APP_HOST, APP_PORT
from dashboard.marketdata.ddb_vpn import VPNCancelled, VPNError
from dashboard.vpn_profile_settings import display_defaults
from index_strategy.history.protected_config import CredentialError

from .app_download import error_message, local_result, run
from .range_history import export_range
from .app_settings import DEFAULT_HOME, DEFAULT_OUTPUT, Settings, credential_fields, local_path, output_directory
from .basis import PRODUCTS
from .chart import BasisChart
from .lab.panels import Lab, Logs
from .diagnostics import log
from .backtest_ui import BacktestPanel
from .strategy_ui import InitialPanel, TradePanel
from .sample import REPO
from .ufx_check import Access


BG = "#edf2f7"
INK = "#182a3b"
MUTED = "#506777"
ACCENT = "#205d9c"
WHITE = "#ffffff"
FONT = "Microsoft YaHei UI"


class App:
    def __init__(self, root, home=DEFAULT_HOME):
        self.root = root
        root.report_callback_exception = self.callback_error
        self.settings = Settings(home)
        self.events = Queue()
        self.stop = Event()
        self.running = self.closing = False
        self.last_output = None
        root.title("ETF 与期指分钟基差")
        root.geometry(f"{min(1280,root.winfo_screenwidth()-32)}x{min(850,root.winfo_screenheight()-90)}")
        root.minsize(840, 630)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.style()
        header = tk.Frame(root, bg="#122c46", padx=17, pady=8)
        header.pack(fill="x")
        tk.Label(header, text="ETF 与期指分钟基差", font=(FONT, 15, "bold"),
                 bg="#122c46", fg=WHITE).pack(side="left")
        from .navigation import Navigation,DataView
        from .lab.pair_ui import Quick,Components
        self.section = tk.StringVar()
        tk.Label(header,textvariable=self.section,bg="#122c46",fg="#92ded9",font=(FONT,12)).pack(side="left",padx=24)
        tabs = Navigation(root,self.section)
        tabs.pack(fill="both",expand=True)
        tabs.group("准 备")
        work = ttk.Frame(tabs, padding=15, style="Panel.TFrame")
        tabs.add(work, text="下载与处理")
        self.chart = BasisChart(tabs, lambda: self.directory.get())
        def directory():
            return self.directory.get()

        from .lab.workbench import Workbench
        self.workbench = Workbench(tabs,directory)
        tabs.add(DataView(tabs,directory),text="数据预览")
        tabs.add(self.chart,text="基差走势")
        self.quick = Quick(tabs,directory)
        self.quick.research = self.workbench
        tabs.add(self.quick,text="策略回测")
        tabs.group("研 究")
        tabs.add(Components(tabs,directory,"signal",self.quick),text="策略")
        tabs.add(Components(tabs,directory,"trading",self.quick),text="交易策略")
        tabs.add(self.workbench,text="策略工作台")
        backtest = BacktestPanel(tabs, directory)
        trade = TradePanel(tabs, directory, backtest)
        tabs.add(InitialPanel(tabs, directory, trade, backtest), text="初步信号",tool=True)
        tabs.add(trade, text="交易信号",tool=True)
        tabs.add(backtest, text="回测",tool=True)
        self.build_work(work)
        self.lab = Lab(tabs, directory, self.settings, backtest)
        self.quick.link = self.workbench.link = self.lab
        self.lab.studio.workbench = self.workbench
        tabs.add(self.lab, text="AI 研究")
        tabs.add(self.lab.library, text="策略库")
        tabs.add(Access(tabs), text="交易接入",tool=True)
        settings_tabs = ttk.Notebook(tabs)
        tabs.add(settings_tabs, text="设置",tool=True)
        accounts = ttk.Frame(settings_tabs, padding=12, style="Panel.TFrame")
        settings_tabs.add(accounts, text="行情账号")
        settings_tabs.add(self.lab.credentials(settings_tabs), text="模型密钥")
        settings_tabs.add(Logs(settings_tabs, self.settings, directory), text="运行日志与诊断")
        self.build_accounts(accounts)
        self.download_progress = tk.StringVar()
        ttk.Label(header, textvariable=self.download_progress, background="#122c46",
                  foreground=WHITE).pack(anchor="w")
        self.status = tk.StringVar(value="选择目录和起止日期后补数，两栏留空时取最近已收盘日。")
        ttk.Label(root, textvariable=self.status, style="Footer.TLabel", wraplength=775,
                  padding=(19, 0, 12, 12)).pack(fill="x")
        self.load_accounts()
        root.after(60, self.poll)
        root.after_idle(self.refresh_local)

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=(FONT, 10), foreground=INK)
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(9, 7), background=BG)
        style.map("TNotebook.Tab", background=[("selected", WHITE)],
                  foreground=[("selected", ACCENT)])
        style.configure("Panel.TFrame", background=WHITE)
        style.configure("Panel.TLabel", background=WHITE)
        style.configure("Panel.TCheckbutton", background=WHITE)
        style.configure("Hint.TLabel", background=WHITE, foreground=MUTED)
        style.configure("Heading.TLabel", background=WHITE, font=(FONT, 12, "bold"))
        style.configure("Value.TLabel", background=WHITE, foreground=ACCENT, font=(FONT, 16, "bold"))
        style.configure("Footer.TLabel", background=BG, foreground=MUTED)
        style.configure("TEntry", padding=(6, 5), fieldbackground=WHITE)
        style.configure("TButton", padding=(9, 6))
        style.configure("Primary.TButton", background=ACCENT, foreground=WHITE, borderwidth=0)
        style.map("Primary.TButton", background=[("disabled", "#d7e2eb"), ("active", "#174f88")],
                  foreground=[("disabled", "#657889"), ("!disabled", WHITE)])
        style.configure("Treeview", rowheight=27, background=WHITE, fieldbackground=WHITE)
        style.configure("Treeview.Heading", background=BG, foreground=INK, font=(FONT, 10, "bold"))
        style.map("Treeview", background=[("selected", "#d9e8f6")], foreground=[("selected", INK)])

    def build_work(self, frame):
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(4, weight=1)
        default = self.settings.data.get("output_directory") or str(DEFAULT_OUTPUT)
        self.directory = tk.StringVar(value=default)
        self.first_date = tk.StringVar()
        self.last_date = tk.StringVar()
        ttk.Label(frame, text="保存目录", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        self.directory_entry = ttk.Entry(frame, textvariable=self.directory)
        self.directory_entry.grid(row=0, column=1, sticky="ew", padx=(12, 8))
        self.browse_button = ttk.Button(frame, text="选择目录", command=self.choose_directory)
        self.browse_button.grid(row=0, column=2, sticky="ew")
        self.open_button = ttk.Button(frame, text="打开结果目录", command=self.open_output, state="disabled")
        self.open_button.grid(row=0, column=3, padx=(8, 0))
        ttk.Label(frame, text="日期范围", style="Panel.TLabel").grid(row=1, column=0, sticky="w")
        date_area = ttk.Frame(frame, style="Panel.TFrame")
        date_area.grid(row=1, column=1, sticky="ew", padx=(12, 8), pady=8)
        self.start_entry = ttk.Entry(date_area, textvariable=self.first_date, width=13)
        self.start_entry.pack(side="left")
        ttk.Label(date_area, text="至", style="Panel.TLabel").pack(side="left", padx=6)
        self.end_entry = ttk.Entry(date_area, textvariable=self.last_date, width=13)
        self.end_entry.pack(side="left")
        ttk.Label(date_area, text="YYYY-MM-DD", style="Hint.TLabel").pack(side="left", padx=8)
        self.run_button = ttk.Button(frame, text="下载并处理", style="Primary.TButton", command=self.start)
        self.run_button.grid(row=1, column=2, sticky="ew", pady=8)
        self.cancel_button = ttk.Button(frame, text="停止", command=self.cancel, state="disabled")
        self.cancel_button.grid(row=1, column=3, padx=(8, 0), pady=8)
        cards = ttk.Frame(frame, style="Panel.TFrame", padding=(0, 8, 0, 10))
        cards.grid(row=2, column=0, columnspan=4, sticky="ew")
        self.metrics = {}
        for i, name in enumerate(("交易日数", "跳过完整日", "基差行数", "缺失分钟", "数据齐备率")):
            cards.columnconfigure(i, weight=1)
            cell = ttk.Frame(cards, style="Panel.TFrame")
            cell.grid(row=0, column=i, sticky="w", padx=(0, 14))
            ttk.Label(cell, text=name, style="Hint.TLabel").pack(anchor="w")
            self.metrics[name] = tk.StringVar(value="—")
            ttk.Label(cell, textvariable=self.metrics[name], style="Value.TLabel").pack(anchor="w")
        controls = ttk.Frame(frame, style="Panel.TFrame")
        controls.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(0, 8))
        ttk.Label(controls, text="查看交易日", style="Panel.TLabel").pack(side="left")
        self.review_day = ttk.Combobox(controls, width=19, state="readonly")
        self.review_day.pack(side="left", padx=10)
        self.review_day.bind("<<ComboboxSelected>>", self.review_session)
        self.refresh_button = ttk.Button(controls, text="刷新本地数据", command=self.refresh_local)
        self.refresh_button.pack(side="left")
        self.export_button = ttk.Button(controls, text="导出当前范围 CSV", command=self.export_csv, state="disabled")
        self.export_button.pack(side="left", padx=8)
        self.sessions = ()
        review = ttk.Notebook(frame)
        review.grid(row=4, column=0, columnspan=4, sticky="nsew")
        self.coverage = self.table(review, "分钟覆盖", (
            ("标的", 108), ("有效/应有", 95), ("缺失分钟", 92), ("无效收盘", 92),
            ("缺成交量", 78), ("重复", 65), ("剔除记录", 92),
        ))
        self.gaps = self.table(review, "缺失明细", (
            ("标的", 135), ("缺项", 160), ("分钟（上海时间）", 220),
        ))
        self.mapping = self.table(review, "合约映射", (
            ("连续代码", 85), ("实际合约", 112), ("到期日", 105), ("剩余天数", 85),
            ("指数", 108), ("ETF", 108),
        ))
        self.basis = self.table(review, "收盘基差", (
            ("实际合约", 110), ("剩余天数", 85), ("指数基差（点）", 108), ("ETF 基差（点）", 106),
            ("指数年化（%）", 111), ("ETF 年化（%）", 110),
        ))

    @staticmethod
    def table(notebook, name, columns):
        panel = ttk.Frame(notebook, style="Panel.TFrame")
        notebook.add(panel, text=name)
        names = [item[0] for item in columns]
        table = ttk.Treeview(panel, columns=names, show="headings", height=7)
        for title, width in columns:
            table.heading(title, text=title)
            table.column(title, width=width, minwidth=width, anchor="w" if title == names[0] else "e")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        table.pack(side="left", fill="both", expand=True)
        return table

    def build_accounts(self, panel):
        panel.columnconfigure((0, 1), weight=1, uniform="account")
        credentials = []
        for i, title in enumerate(("DolphinDB", "JC VPN")):
            form = ttk.Frame(panel, style="Panel.TFrame", padding=(0, 5, 14, 0))
            form.grid(row=0, column=i, sticky="nsew", padx=(0 if not i else 14, 0))
            form.columnconfigure(0, weight=1)
            ttk.Label(form, text=title, style="Heading.TLabel").grid(sticky="w", pady=(0, 7))
            credentials.append(form)
        ddb, vpn = credentials
        self.ddb_fields = self.fields(ddb, ("DDB 地址", "端口", "账号", "密码"))
        self.ssl = tk.BooleanVar(value=True)
        ttk.Checkbutton(ddb, text="使用 SSL", variable=self.ssl, style="Panel.TCheckbutton").grid(sticky="w")
        self.save_ddb = ttk.Button(ddb, text="保存 DDB 账号", command=self.save_database)
        self.save_ddb.grid(sticky="w", pady=8)
        self.vpn_fields = self.fields(vpn, ("HTTPS 网关", "证书 SHA256 指纹", "账号", "密码"))
        self.save_vpn = ttk.Button(vpn, text="保存 JC VPN 账号", command=self.save_tunnel)
        self.save_vpn.grid(sticky="w", pady=8)
        ttk.Label(panel, text="账号保存在当前 Windows 用户下。修改设置时，密码留空可沿用已保存密码。",
                  style="Hint.TLabel", wraplength=600).grid(row=1, column=0, columnspan=2, sticky="w", pady=13)

    @staticmethod
    def fields(form, labels):
        fields = {}
        for name in labels:
            ttk.Label(form, text=name, style="Panel.TLabel").grid(sticky="w", pady=(5, 0))
            value = tk.StringVar()
            ttk.Entry(form, textvariable=value, show="●" if name == "密码" else "").grid(sticky="ew", pady=(1, 4))
            fields[name] = value
        return fields

    def load_accounts(self):
        self.ddb_fields["DDB 地址"].set(APP_HOST)
        self.ddb_fields["端口"].set(str(APP_PORT))
        try:
            ddb = credential_fields(self.settings.ddb, ("host", "port", "username", "enable_ssl"))
            for field, key in (("DDB 地址", "host"), ("端口", "port"), ("账号", "username")):
                if ddb.get(key):
                    self.ddb_fields[field].set(str(ddb[key]))
            self.ssl.set(ddb.get("enable_ssl", True))
        except (CredentialError, OSError, ValueError):
            self.status.set("当前 Windows 用户无法读取已保存的 DDB 账号，请重新输入。")
        try:
            config, trust = self.settings.vpn_files()
            metadata = display_defaults(config, trust)
            self.vpn_fields["HTTPS 网关"].set(metadata.get("gateway", ""))
            self.vpn_fields["证书 SHA256 指纹"].set(metadata.get("fingerprint", ""))
            saved = credential_fields(config, ("id",))
            self.vpn_fields["账号"].set(saved.get("id") or "")
        except (CredentialError, OSError, ValueError):
            self.status.set("当前 Windows 用户无法读取已保存的 JC VPN 账号，请重新输入。")

    def save_database(self):
        fields = self.ddb_fields
        try:
            self.settings.save_ddb(fields["DDB 地址"].get(), fields["端口"].get(),
                                   fields["账号"].get(), fields["密码"].get(), self.ssl.get())
        except (CredentialError, OSError, ValueError):
            self.status.set("DDB 账号未保存。请核对地址、端口和密码，并确认本机配置目录可写。")
        else:
            fields["密码"].set("")
            self.status.set("DDB 账号已加密保存。")

    def save_tunnel(self):
        fields = self.vpn_fields
        try:
            self.settings.save_vpn(fields["HTTPS 网关"].get(), fields["证书 SHA256 指纹"].get(),
                                   fields["账号"].get(), fields["密码"].get())
        except (CredentialError, OSError, ValueError, VPNError):
            self.status.set("JC VPN 账号未保存。请核对 HTTPS 网关、已核验的证书指纹和账号密码。")
        else:
            fields["密码"].set("")
            self.status.set("JC VPN 账号已加密保存。下载时会先检查 DDB 网络。")

    def choose_directory(self):
        try:
            initial = output_directory(self.directory.get().strip())
        except (ValueError, OSError):
            initial = REPO
        if not initial.is_dir():
            initial = REPO
        chosen = filedialog.askdirectory(parent=self.root, initialdir=initial, title="选择行情保存目录")
        if not chosen:
            return
        try:
            path = output_directory(chosen)
            self.settings.update(output_directory=str(path))
        except (ValueError, OSError) as exc:
            self.status.set(str(exc) if isinstance(exc, ValueError) else "保存目录设置失败。")
        else:
            self.directory.set(str(path))
            self.refresh_local()

    def refresh_local(self):
        if self.running:
            return
        try:
            output = output_directory(self.directory.get().strip())
            if str(output) != self.settings.data.get("output_directory", str(DEFAULT_OUTPUT)):
                self.settings.update(output_directory=str(output))
        except (ValueError, OSError) as exc:
            self.status.set(error_message(exc))
            return
        self.stop.clear()
        self.set_running(True)
        self.cancel_button.configure(state="disabled")
        self.status.set("正在读取本地历史，无需连接 DDB")
        Thread(target=self.scan, args=(output, ""), daemon=True).start()

    def scan(self, output, notice):
        try:
            result = local_result(output)
        except Exception as exc:
            self.events.put(("done", notice + f" 本地读取失败（{type(exc).__name__}）"))
        else:
            self.events.put(("local", (result, notice)))

    def export_csv(self):
        if self.running or not self.sessions:
            return
        self.stop.clear()
        self.set_running(True)
        self.status.set("导出当前查看范围")
        Thread(target=self.write_csv, args=(self.data_root, self.sessions), daemon=True).start()

    def write_csv(self, output, days):
        def report(message):
            if self.stop.is_set():
                raise VPNCancelled()
            self.events.put(("status", message))

        try:
            folder, _ = export_range(output, days, (days[0].day, days[-1].day), len(days),
                                     pd.Timestamp.now(), report)
        except VPNCancelled:
            self.events.put(("done", "已取消导出。"))
        except Exception as exc:
            self.events.put(("done", f"导出失败（{type(exc).__name__}），请核对分区完整性和目录权限。"))
        else:
            self.events.put(("export", folder))

    def open_output(self):
        try:
            os.startfile(local_path(self.last_output))
        except (OSError, ValueError):
            self.status.set("无法打开结果目录，请核对本机目录。")

    def start(self):
        if self.running:
            return
        first_raw, last_raw = self.first_date.get().strip(), self.last_date.get().strip()
        try:
            first = date.fromisoformat(first_raw or last_raw) if first_raw or last_raw else None
            last = date.fromisoformat(last_raw or first_raw) if first else None
            if first and (first.isoformat() != (first_raw or last_raw)
                          or last.isoformat() != (last_raw or first_raw) or first > last):
                raise ValueError()
        except ValueError:
            self.status.set("请按 YYYY-MM-DD 输入日期，开始日期应早于或等于结束日期。")
            return
        try:
            output = output_directory(self.directory.get().strip())
            self.settings.update(output_directory=str(output))
        except (ValueError, OSError) as exc:
            self.status.set(str(exc) if isinstance(exc, ValueError) else "保存目录设置失败。")
            return
        self.stop.clear()
        self.set_running(True)
        self.download_progress.set("正在准备下载")
        self.status.set("正在准备下载")
        Thread(target=self.worker, args=(output, (first, last)), daemon=True).start()

    def worker(self, output, requested):
        try:
            result = run(self.settings, output, requested, lambda msg: self.events.put(("status", msg)), self.stop.is_set)
        except VPNCancelled:
            self.scan(output, "已停止下载，已保留完成的批次。")
        except Exception as exc:
            log("下载", "行情更新中止", error=exc)
            self.scan(output, error_message(exc))
        else:
            self.events.put(("result", result))

    def set_running(self, running):
        self.running = running
        for item in (self.run_button, self.directory_entry, self.start_entry, self.end_entry, self.browse_button,
                     self.save_ddb, self.save_vpn, self.refresh_button):
            item.configure(state="disabled" if running else "normal")
        self.export_button.configure(state="normal" if self.sessions and not running else "disabled")
        self.cancel_button.configure(state="normal" if running else "disabled")

    def cancel(self):
        self.stop.set()
        self.cancel_button.configure(state="disabled")
        self.status.set("正在停止，等待当前操作完成并保存已返回的行情。")

    def callback_error(self, kind, exc, trace):
        log("桌面", "界面回调失败", error=exc)
        messagebox.showerror("操作中止", f"{kind.__name__}，请在设置中查看运行日志与诊断。")

    def close(self):
        reader = getattr(self.lab.studio,"results",None)
        if reader is not None and reader.winfo_exists() and reader.busy:
            self.status.set("请等待人工成果包读取完毕再关闭。")
            return
        if self.workbench.busy or self.quick.busy:
            self.status.set("策略正在回测，请等保存完成后关闭。")
            return
        if self.workbench.dirty() and not messagebox.askyesno("策略未保存","放弃策略工作台中未保存的源码并退出？",parent=self.root):
            return
        if self.lab.running:
            self.lab.stop.set()
            self.status.set("正在等待当前研究请求或交易日结束并保存进度。")
            self.root.after(500, self.close)
            return
        if self.running:
            self.closing = True
            self.cancel()
        else:
            self.root.destroy()

    def poll(self):
        while True:
            try:
                event, data = self.events.get_nowait()
            except Empty:
                break
            if event == "status":
                if not self.stop.is_set():
                    if " · 已完成 " in data:
                        progress, _, message = data.rpartition(" · ")
                        self.download_progress.set(progress)
                        self.status.set(message)
                    else:
                        self.status.set(data)
                continue
            self.set_running(False)
            if self.closing:
                self.root.destroy()
                return
            if event == "result":
                self.show_result(data)
            elif event == "export":
                self.last_output = data
                self.status.set(f"CSV 已导出到 {data}")
            elif event == "local":
                result, notice = data
                if result:
                    self.show_result(result)
                    self.download_progress.set(f"本地范围  {result.sessions[0].day} 至 {result.sessions[-1].day}")
                    self.status.set(notice + f" 已加载本地 {len(result.sessions)} 个交易日。")
                else:
                    self.download_progress.set("")
                    self.sessions = ()
                    self.clear_review()
                    self.review_day.set("")
                    self.review_day.configure(values=[])
                    for metric in self.metrics.values():
                        metric.set("—")
                    self.open_button.configure(state="disabled")
                    self.export_button.configure(state="disabled")
                    self.chart.set_range("", "")
                    self.status.set(notice + " 当前目录未找到可查看的数据。")
            else:
                self.status.set(data)
        self.root.after(60, self.poll)

    def show_result(self, result):
        summary = result.summary
        for name, key in (("交易日数", "trading_days"), ("跳过完整日", "reused_days"),
                          ("基差行数", "basis_rows"), ("缺失分钟", "missing_minute_rows")):
            self.metrics[name].set(str(summary[key]))
        self.metrics["数据齐备率"].set(f"{summary['complete_pct']:.4f}%")
        self.sessions = result.sessions
        self.review_day.configure(values=[
            str(item.day) + ("" if item.summary.get("complete") else "  · 有缺项") for item in self.sessions
        ])
        self.review_day.current(len(self.sessions) - 1)
        self.show_session(result.coverage, result.latest_basis, self.sessions[-1])
        self.data_root = self.last_output = result.directory
        self.export_button.configure(state="normal")
        self.open_button.configure(state="normal")
        self.chart.set_range(summary["first_session"], summary["last_session"])
        label = "已保存，分钟及基差完整" if not summary["incomplete_sessions"] else "已保存，有缺项，详见缺失明细"
        self.status.set(f"{label}  {result.directory}")

    def review_session(self, _event):
        item = self.sessions[self.review_day.current()]
        try:
            frame = item.basis()
            self.show_session(item.quality().items(), frame.loc[frame.minute_end.eq(frame.minute_end.max())], item)
        except (OSError, ValueError, KeyError):
            self.clear_review()
            self.status.set("该日批次无法读取，请重新处理所选日期。")

    def clear_review(self):
        for table in (self.coverage, self.basis, self.mapping, self.gaps):
            table.delete(*table.get_children())

    def show_session(self, coverage, latest, item):
        self.clear_review()
        for product in item.summary.get("missing_anchors", []):
            anchor = item.summary.get("reference", {}).get(product, {})
            title = "缺 ETF 单位净值" if pd.isna(anchor.get("etf_unit_nav")) else "缺指数换算锚点"
            self.gaps.insert("", "end", values=(product, title, anchor.get("anchor_date", "全天")))
        for code, audit in coverage:
            need_volume = code.endswith(".CFE") or code in {pair[1] for pair in PRODUCTS.values()}
            for field, title in (("missing_labels", "缺行情"), ("invalid_close_labels", "无效收盘"),
                                 ("missing_volume_labels", "缺成交量")):
                if field == "missing_volume_labels" and not need_volume:
                    continue
                for timestamp in audit[field]:
                    self.gaps.insert("", "end", values=(code, title, timestamp[11:16]))
            self.coverage.insert("", "end", values=(
                code, f"{audit['valid_closes']}/{audit['expected_rows']}",
                len(audit["missing_labels"]), len(audit["invalid_close_labels"]),
                len(audit["missing_volume_labels"]) if need_volume else "—",
                audit["identical_duplicates_removed"], len(audit["excluded_labels"]),
            ))
        for row in latest.itertuples():
            self.mapping.insert("", "end", values=(
                row.series, row.contract, row.expiry, row.remaining_days, row.index, row.etf,
            ))
            values = (row.index_basis_points, row.etf_basis_points, row.index_annualized_pct, row.etf_annualized_pct)
            self.basis.insert("", "end", values=(
                row.contract, row.remaining_days, *("—" if pd.isna(v) else f"{v:.3f}" for v in values),
            ))


def main():
    root = tk.Tk()
    try:
        App(root)
    except (OSError, ValueError):
        root.withdraw()
        messagebox.showerror("ETF 与期指分钟基差", "本机 App 设置不可读，请检查 localsetting 的文件与权限。")
        root.destroy()
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
