"""Portable-only bootstrap. Loaded from the bundled isolated search path."""
import os
from pathlib import Path
import sys
import time

from .local_paths import local_path

RUNTIME = local_path(Path(sys.executable).parent)
ROOT = RUNTIME.parent
for name in ("TCLLIBPATH", "TCL_LIBRARY", "TK_LIBRARY", "TCL_PACKAGE_PATH"):
    os.environ.pop(name, None)
os.environ["TCL_LIBRARY"] = str(local_path(RUNTIME / "tcl/tcl8.6"))
os.environ["TK_LIBRARY"] = str(local_path(RUNTIME / "tcl/tk8.6"))

from .batch import Batch, NATIVE
from . import ufx_check as ui
from . import ufx_offline as worker

ui.VERSION = "UFX V0.2.0 便携版 · 仅离线"
ui.REPORT_NOTE = "仅离线，原生检查仅限隔离进程，不调用连接、登录和订阅。单项耗时不含批次进程启动。"
ui.OUT = ROOT / "报告"
build = sys.getwindowsversion().build
ui.HOST = "Windows build %d x64 · 内置 %s" % (build, ui.HOST)


def vc_status():
    try:
        system = local_path(Path(os.environ["SystemRoot"]) / "System32")
        return "已检出" if worker.runtime_present(system) else "不齐全"
    except (OSError, ValueError, KeyError):
        return "未验证"


ui.HOST += " · 系统 VC " + vc_status()


def directories():
    values = []
    for name in ("SDK", "Python37"):
        path = ROOT / name
        try:
            values.append(str(path) if local_path(path).is_dir() else "")
        except (OSError, ValueError):
            values.append("!")
    return values


def self_test():
    # Also usable on a host where Tk cannot create windows.
    if not sys.flags.isolated or not all(Path(p).is_relative_to(RUNTIME) for p in sys.path):
        return 21
    interp = ui.tk.Tcl()
    if not interp.call("info", "patchlevel").startswith("8.6") or not (RUNTIME / "tcl/tk8.6/tk.tcl").is_file():
        return 22
    sdk, candidate = directories()
    job = Batch(list(worker.STEPS), sdk, candidate)
    results = job.poll()
    while results is None:
        time.sleep(0.05)
        results = job.poll()
    elapsed_note(job)
    try:
        ui.export(results)
    except (OSError, ValueError):
        return 23
    if len(results) != len(worker.STEPS) or results["host"][0] != "ok" or results["probe"][0] != "verified37" or any(
        code in {"worker", "timeout", "mock"} or (key not in worker.LOCAL and code != "sample")
        for key, (code, _) in results.items()
    ):
        return 24
    if "final" in results and results["final"][0] != "returned":
        return 25
    return 0


def elapsed_note(job):
    elapsed = time.monotonic() - job.start
    ui.REPORT_NOTE = f"离线检查耗时 {elapsed:.1f} 秒，单项不含批次启动。原生检查仅限隔离进程，不调用连接、登录和订阅。"
    return elapsed


class PortableAccess(ui.Access):
    instructions = "自动检测固定包内文件。原生五项联测，不连接服务器。完成后请导出报告。"

    def buttons(self, busy):
        super().buttons(busy)
        if not busy and "box" in worker.STEPS:
            for field in self.paths:
                field.configure(state="readonly")

    def start(self, keys):
        if len(keys) == 1 and keys[0] in NATIVE:
            keys = list(NATIVE)
        self.reset()
        self.buttons(True)
        self.status.set("正在离线检查，请稍候…")
        self.keys = keys
        try:
            self.proc = Batch(keys, *(field.get().strip().strip('"') for field in self.paths))
        except (OSError, ValueError):
            self.buttons(False)
            self.status.set("无法开始，请检查目录长度和系统对子进程的限制。")
            return
        self.timer = self.after(60, self.poll)

    def poll(self, stop=False):
        results = self.proc.poll(stop)
        if results is None:
            self.timer = self.after(60, self.poll)
            return
        elapsed = elapsed_note(self.proc)
        self.proc = None
        for self.key, (code, ms) in results.items():
            self.display_result(code, ms)
        self.buttons(False)
        attention = [k for k, (code, _) in results.items()
                     if worker.MESSAGES[code][0] not in ("通过", "模拟通过", "已返回")]
        attention.sort(key=lambda k: k not in NATIVE)
        if attention:
            self.table.selection_set(attention[0])
            self.table.see(attention[0])
        self.status.set(f"已记录 {len(results)}/{len(self.keys)} 项，耗时 {elapsed:.1f} 秒。请导出并反馈报告。")

    def stop(self):
        if self.proc:
            self.after_cancel(self.timer)
            self.poll(True)

    def destroyed(self, event):
        if event.widget is self and self.proc:
            self.after_cancel(self.timer)
            self.proc.poll(True)
            self.proc = None


class Window(ui.tk.Tk):
    def readprofile(self, *args):
        # No per-user Tk/Python startup scripts on the offline machine.
        pass


def main():
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    window = Window()
    window.title("Delta1 交易接入 · V0.2.0 内网离线便携版")
    window.geometry("920x670")
    window.minsize(730, 510)
    panel = PortableAccess(window)
    panel.pack(fill="both", expand=True)
    if "box" in worker.STEPS:
        panel.table.see("final")
    for field, folder in zip(panel.paths, directories()):
        field.configure(state="normal")
        field.insert(0, folder)
    panel.buttons(False)
    window.after(300, lambda: panel.start(list(worker.STEPS)) if not panel.proc else None)
    window.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
