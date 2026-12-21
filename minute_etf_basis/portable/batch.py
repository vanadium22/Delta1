"""One isolated worker per diagnostic run. No SDK import or client connection."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from _sha2 import sha256

from . import ufx_offline as checks
from .local_paths import local_path
from .runtime_manifest import FILES, SDK_HASHES
from .native_steps import STEPS as NATIVE, classify

ROOT = Path(sys.executable).parent.parent
checks.LOCAL.update(probe="内置 3.7 启动", license="许可文件")
if SDK_HASHES:
    checks.LOCAL.update(NATIVE)
checks.STEPS.clear()
checks.STEPS.update(checks.LOCAL)
checks.STEPS.update({k: v[1] for k, v in checks.QUERIES.items()})
checks.STEPS.update(checks.SCENARIOS)
checks.MESSAGES.update({
    "verified37": ("通过", "内置 Python 3.7.6 x64 可独立启动，未导入厂商组件。"),
    "integrity": ("失败", "Python37 目录与发行包不符。请完整解压到新目录，厂商文件只放 SDK。"),
    "launch37": ("失败", "内置 3.7 自检未通过。请反馈报告和系统提示类型。"),
    "absent": ("未验证", "尚未放入相应文件，请对照 SDK 目录里的复制清单。"),
    "license_present": ("通过", "license.dat 存在且非空，未读取内容或验证授权。"),
    "replace": ("提示", "订阅替换已开启或取值未知，不要修改配置或运行 Demo，先反馈报告。"),
    "vc": ("未验证", "缺少完整的 x64 VC 依赖，请先反馈报告。"),
})
for key, (status, note) in list(checks.MESSAGES.items()):
    checks.MESSAGES[key] = status, note.replace("请 IT 核实", "请先反馈报告，需核实").replace(
        "请 IT 确认", "请先反馈报告，需确认")


def probe():
    # The selected candidate and SDK folder are never executable inputs.
    try:
        home = local_path(ROOT / "Python37")
        if {p.name for p in home.iterdir()} != set(FILES):
            return "integrity"
        for name, digest in FILES.items():
            path = local_path(home / name)
            if path.stat().st_size > 16 * 1024**2 or sha256(path.read_bytes()).hexdigest() != digest:
                return "integrity"
    except (ValueError, OSError):
        return "integrity"
    script = ("import sys,struct,ctypes,json,queue,threading,encodings.gbk;"
              "print(sys.version_info[:3],struct.calcsize('P'),sys.flags.isolated)")
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP") if k in os.environ}
    env["PATH"] = str(Path(env["SystemRoot"]) / "System32")
    try:
        result = subprocess.run([str(home / "python.exe"), "-I", "-B", "-S", "-c", script],
                                env=env, cwd=home, capture_output=True, timeout=12,
                                stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode == 0 and result.stdout.strip() == b"(3, 7, 6) 8 1":
            return "verified37"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "launch37"


def inspect(key, sdk, candidate):
    if key == "probe":
        return probe()
    if key == "license":
        if not sdk:
            return "absent"
        path = local_path(local_path(sdk) / "license.dat")
        if not path.is_file():
            return "absent"
        return "license_present" if path.stat().st_size else "missing_license.dat"
    if key in checks.LOCAL:
        folder = candidate if key == "runtime" else sdk
        if key in ("sdk", "business", "subscriber") and folder:
            root = local_path(folder)
            names = checks.BINARY[:2] if key == "sdk" else [checks.INI[key]]
            if root.is_dir() and not any(local_path(root / name).exists() for name in names):
                return "absent"
        return checks.static_check(key, folder, separate_license=True)
    return "sample" if checks.simulate(key) else "mock"


def run_checks(keys, sdk, candidate):
    if (not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k in checks.STEPS for k in keys)
            or len(set(keys)) != len(keys) or not all(isinstance(p, str) and len(p) <= 512 for p in (sdk, candidate))):
        raise ValueError
    rows = []
    native = None
    for key in keys:
        if key in NATIVE:
            if native is None:
                start = time.monotonic()
                try:
                    from .native_box import execute
                    status, ticks = execute(ROOT)
                except Exception:
                    status, ticks = "native_exit", []
                native = dict(zip(NATIVE, classify(status, ticks, round((time.monotonic()-start)*1000))))
            rows.append(native[key])
            continue
        start = time.monotonic()
        try:
            code = inspect(key, sdk, candidate)
        except (ValueError, OSError):
            code = "path"
        except Exception:
            code = "worker"
        rows.append([code, round((time.monotonic() - start) * 1000)])
    return rows


class Batch:
    def __init__(self, keys, sdk, candidate):
        self.keys = keys
        self.start = time.monotonic()
        body = json.dumps([keys, sdk, candidate], ensure_ascii=False).encode()
        if len(body) > 3900:
            raise ValueError
        self.proc = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-m", "minute_etf_basis.batch"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.proc.stdin.write(body + b"\n")
            self.proc.stdin.flush()
        except OSError:
            self.proc.kill()
            self.proc.communicate()
            raise

    def poll(self, stop=False):
        cause = "worker"
        if self.proc.poll() is None:
            if not stop and time.monotonic() - self.start < 55:
                return None
            cause = "stopped" if stop else "timeout"
            self.proc.stdin.close()
            self.proc.stdin = None
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        raw = self.proc.communicate()[0]
        try:
            rows = json.loads(raw)
            if (not stop and self.proc.returncode == 0 and isinstance(rows, list) and len(rows) == len(self.keys)
                    and all(code in checks.MESSAGES and type(ms) is int and 0 <= ms < 999999 for code, ms in rows)):
                return dict(zip(self.keys, rows))
        except (ValueError, TypeError):
            pass
        return {self.keys[0]: (cause, round((time.monotonic() - self.start) * 1000))}


if __name__ == "__main__":
    print(json.dumps(run_checks(*json.loads(sys.stdin.buffer.readline(4096)))))
