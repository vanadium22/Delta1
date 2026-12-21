"""Standalone and embedded UFX offline diagnostics. No dependency on the research stack."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from .local_paths import local_path
from .ufx_offline import LOCAL, MESSAGES, QUERIES, STEPS

VERSION = "UFX V0.1 · 仅离线"
HOST = "Python %d.%d.%d / %d 位" % (*sys.version_info[:3], struct.calcsize("P") * 8)
OUT = Path(__file__).absolute().parents[1] / "local_artifacts" / "minute_etf_basis" / "ufx_reports"


def launch(key, folder):
    body = json.dumps({"version": "offline-1", "step": key, "folder": folder}).encode()
    proc = subprocess.Popen(
        [sys.executable, "-I", "-S", "-B", str(Path(__file__).with_name("ufx_offline.py"))],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        proc.stdin.write(body)
        proc.stdin.close()
        proc.stdin = None
    except OSError:
        proc.kill()
        proc.communicate()
        raise
    return proc


def finish(proc, abort=None):
    if abort and proc.poll() is None:
        proc.kill()
    raw = proc.communicate()[0]
    if abort:
        return abort
    try:
        value = json.loads(raw)["result"]
        if proc.returncode == 0 and value in MESSAGES:
            return value
    except (ValueError, KeyError, TypeError):
        pass
    return "worker"


def row(key, result, elapsed):
    if type(result) is not str or result not in MESSAGES:
        result = "worker"
    if type(elapsed) is not int or not 0 <= elapsed <= 999999:
        elapsed = 0
    status, advice = MESSAGES[result]
    return {"步骤": STEPS[key], "类型": "本地" if key in LOCAL else "模拟",
            "功能号": QUERIES[key][0] if key in QUERIES else "—",
            "状态": status, "本地耗时ms": elapsed, "诊断码": result, "说明": advice}


REPORT_NOTE = "未加载 SDK，未连接、登录或收发真实消息。耗时含进程启动。"


def report(results):
    records = [row(k, *results[k]) for k in STEPS if k in results]
    heading = [VERSION, HOST, REPORT_NOTE,
               f"已记录 {len(records)}/{len(STEPS)} 项，未记录项未验证。"]
    lines = [" · ".join(map(str, rec.values())) for rec in records]
    return "\n".join(heading + lines), json.dumps(
        {"摘要": heading, "检查": records}, ensure_ascii=False, indent=2)


def export(results):
    folder = local_path(OUT)
    folder.mkdir(parents=True, exist_ok=True)
    prefix = "ufx_offline_" + str(time.time_ns())
    for suffix, content in zip((".txt", ".json"), report(results)):
        with local_path(folder / (prefix + suffix)).open("x", encoding="utf-8") as stream:
            stream.write(content)
    return folder


class Access(ttk.Frame):
    instructions = "先点「全部离线检查」。目录可留空，请勿输入密码。SDK 目录放置二进制和两份 INI。"

    def __init__(self, master):
        super().__init__(master, padding=10)
        self.proc = None
        self.results = {}
        self.paths = []
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)
        ttk.Label(self, text=f"{VERSION}     {HOST}     连接 / 登录 / 心跳均未启用",
                  foreground="#135882").grid(sticky="w")
        ttk.Label(self, text=self.instructions).grid(sticky="w")
        for title in ("SDK 目录", "Python 3.7 目录"):
            bar = ttk.Frame(self)
            bar.grid(sticky="ew", pady=2)
            ttk.Label(bar, text=title, width=18).pack(side="left")
            field = ttk.Entry(bar)
            field.pack(side="left", fill="x", expand=True)
            self.paths.append(field)
        buttons = ttk.Frame(self)
        buttons.grid(sticky="ew", pady=5)
        self.actions = []
        for title, command in (("全部离线检查", lambda: self.start(list(STEPS))),
                               ("检查选中项", self.selected), ("停止", self.stop),
                               ("复制脱敏报告", self.copy), ("导出 TXT + JSON", self.save)):
            button = ttk.Button(buttons, text=title, command=command)
            button.pack(side="left", padx=2)
            self.actions.append(button)
        area = ttk.Frame(self)
        area.grid(sticky="nsew")
        columns = ("类型", "步骤", "功能号", "状态", "本地耗时ms", "诊断码")
        self.table = ttk.Treeview(area, columns=columns, show="headings", height=8, selectmode="browse")
        for column, width in zip(columns, (55, 150, 70, 85, 90, 180)):
            self.table.heading(column, text=column)
            self.table.column(column, width=width, minwidth=40)
        scroll = ttk.Scrollbar(area, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        for key in STEPS:
            self.table.insert("", "end", iid=key)
        self.table.tag_configure("失败", foreground="#a32222")
        self.table.tag_configure("提示", foreground="#956300")
        self.table.bind("<<TreeviewSelect>>", self.describe)
        self.status = tk.StringVar(value="等待开始")
        self.detail = tk.StringVar()
        ttk.Label(self, textvariable=self.status).grid(sticky="w")
        ttk.Label(self, textvariable=self.detail, foreground="#135882", wraplength=710).grid(sticky="w")
        self.log = ScrolledText(self, height=5, state="disabled", wrap="word")
        self.log.grid(sticky="ew")
        self.bind("<Destroy>", self.destroyed)
        self.buttons(False)
        self.reset()

    def buttons(self, busy):
        for i, widget in enumerate(self.actions):
            enabled = busy if i == 2 else not busy and (i < 3 or bool(self.results))
            widget.configure(state="normal" if enabled else "disabled")
        for field in self.paths:
            field.configure(state="disabled" if busy else "normal")

    def reset(self):
        self.results.clear()
        self.detail.set("")
        for k, name in STEPS.items():
            self.table.item(k, values=("本地" if k in LOCAL else "模拟", name,
                                       QUERIES[k][0] if k in QUERIES else "—", "未检查", "—", "—"), tags=())
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def describe(self, event=None):
        selection = self.table.selection()
        if selection and selection[0] in self.results:
            self.detail.set(MESSAGES[self.results[selection[0]][0]][1])
        else:
            self.detail.set("")

    def selected(self):
        selection = self.table.selection()
        if selection:
            self.start(list(selection))
        else:
            self.status.set("请先在表中选择一项。")

    def start(self, keys):
        self.reset()
        self.pending = keys
        self.buttons(True)
        self.next_step()

    def next_step(self):
        if not self.pending:
            self.buttons(False)
            self.status.set(f"离线检查结束，共记录 {len(self.results)} 项。选中一行查看建议，可复制报告。")
            return
        self.key = self.pending.pop(0)
        self.status.set("正在检查  " + STEPS[self.key])
        self.table.see(self.key)
        folder = self.paths[int(self.key == "runtime")].get().strip().strip('"') if self.key in LOCAL and self.key != "host" else ""
        self.started = time.monotonic()
        try:
            self.proc = launch(self.key, folder if len(folder) <= 512 else "!")
        except OSError:
            self.record("worker")
            return
        self.timer = self.after(40, self.poll)

    def poll(self):
        if not self.proc:
            return
        if self.proc.poll() is not None:
            self.record(finish(self.proc))
        elif time.monotonic() - self.started > 10:
            self.record(finish(self.proc, "timeout"))
        else:
            self.timer = self.after(40, self.poll)

    def record(self, result):
        self.proc = None
        ms = round((time.monotonic() - self.started) * 1000)
        self.display_result(result, ms)
        self.next_step()

    def display_result(self, result, ms):
        self.results[self.key] = (result, ms)
        rec = row(self.key, result, ms)
        self.table.item(self.key, values=[rec[k] for k in self.table["columns"]], tags=(rec["状态"],))
        self.log.configure(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S ") + " · ".join(map(str, rec.values())) + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")
        self.describe()

    def stop(self):
        self.pending.clear()
        if self.proc:
            self.after_cancel(self.timer)
            self.record(finish(self.proc, "stopped"))

    def destroyed(self, event):
        if event.widget is self and self.proc:
            self.after_cancel(self.timer)
            finish(self.proc, "stopped")
            self.proc = None

    def copy(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(report(self.results)[0])
            self.status.set("已复制脱敏摘要，请审阅后反馈。")
        except tk.TclError:
            self.status.set("剪贴板不可用，请导出报告。")

    def save(self):
        try:
            folder = export(self.results)
        except (OSError, ValueError):
            self.status.set("导出失败，请检查本机目录权限，或复制脱敏报告。")
            return
        messagebox.showinfo("已导出，请审阅后反馈 TXT", str(folder), parent=self)


if __name__ == "__main__":
    window = tk.Tk()
    window.title("Delta1 交易接入 · 离线诊断")
    window.geometry("920x680")
    window.minsize(730, 510)
    Access(window).pack(fill="both", expand=True)
    window.mainloop()
