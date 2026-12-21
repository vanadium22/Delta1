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

from . import ufx_check as ui
from . import ufx_offline as worker

ui.VERSION = "UFX V0.1.1 便携版 · 仅离线"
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
    results = {}
    for key in worker.STEPS:
        start = time.monotonic()
        path = (candidate if key == "runtime" else sdk) if key in worker.LOCAL else ""
        process = ui.launch(key, path)
        while process.poll() is None and time.monotonic() - start < 10:
            time.sleep(0.02)
        code = ui.finish(process, "timeout" if process.poll() is None else None)
        results[key] = code, round(1000 * (time.monotonic() - start))
    try:
        ui.export(results)
    except (OSError, ValueError):
        return 23
    if results["host"][0] != "ok" or any(
        code in {"worker", "timeout", "mock"} or (key not in worker.LOCAL and code != "sample")
        for key, (code, _) in results.items()
    ):
        return 24
    return 0


class Window(ui.tk.Tk):
    def readprofile(self, *args):
        # No per-user Tk/Python startup scripts on the offline machine.
        pass


def main():
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    window = Window()
    window.title("Delta1 交易接入 · V0.1.1 内网离线便携版")
    window.geometry("920x670")
    window.minsize(730, 510)
    panel = ui.Access(window)
    panel.pack(fill="both", expand=True)
    for field, folder in zip(panel.paths, directories()):
        field.insert(0, folder)
    window.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
