"""Synthetic isolation integration check. Only the trusted Python distribution is staged."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from build import OUT, TITLE


def verify():
    pkg = OUT / (TITLE + ".zip")
    with tempfile.TemporaryDirectory(dir=OUT) as temp:
        with ZipFile(pkg) as z:
            if any(n.lower().endswith(("t2sdk.dll", "amd64.pyd", ".ini", ".dat")) for n in z.namelist()):
                raise ValueError("not a clean diagnostic build")
            z.extractall(temp)
        root = Path(temp) / TITLE
        app = root / "runtime/minute_etf_basis"
        compat = root / "Python37"
        files = {"t2sdk.dll": "python3.dll", "py_t2sdk.cp37-win_amd64.pyd": "_queue.pyd"}
        hashes = {}
        for name, source in files.items():
            data = (compat / source).read_bytes()
            (root / "SDK" / name).write_bytes(data)
            hashes[name] = hashlib.sha256(data).hexdigest()
        with (app / "runtime_manifest.py").open("a", encoding="ascii") as stream:
            stream.write("SDK_HASHES = " + repr(hashes) + "\n")
        # Substitute a CPython fixture for vendor-specific module and lifecycle operations.
        child = app / "native_child.py"
        script = child.read_text("utf8").replace('"py_t2sdk", os.path', '"_queue", os.path')
        script = script.replace("sdk.PyT2sdkInitialize, sdk.PyT2sdkFinalize", "lambda: None, lambda: None")
        child.write_text(script, "utf8")
        def check(source, expected, rc):
            child.write_text(source, "utf8")
            old = set((root / "报告").glob("*.json"))
            result = subprocess.run([root / "启动离线检查.exe", "--self-test"], cwd=root, timeout=80)
            report, = set((root / "报告").glob("*.json")) - old
            summary = json.loads(report.read_text("utf8"))
            codes = [item["诊断码"] for item in summary["检查"]]
            print(result.returncode, codes[7:12])
            if len(codes) != 33 or codes[7:12] != expected or result.returncode != rc:
                raise ValueError("isolated fixture failed")

        ok = ["isolated", "loaded", "loaded", "returned", "returned"]
        check(script, ok, 0)
        check(script.replace("status = initialize()", "raise RuntimeError()"),
              ok[:3] + ["native_init", "skipped"], 25)
        check(script.replace("end = finalize()", "raise RuntimeError()"),
              ok[:4] + ["native_final"], 25)
        check(script.replace("status = initialize()", "status = 99"),
              ok[:3] + ["native_review", "native_review"], 25)
        check(script.replace("status = initialize()", "os._exit(78)"),
              ok[:3] + ["native_exit", "skipped"], 25)
        check(script.replace("status = initialize()", "time.sleep(30)"),
              ok[:3] + ["native_timeout", "skipped"], 25)
        (root / "SDK" / "t2sdk.dll").write_bytes(b"invalid")
        check(script, ["native_hash"] + ["skipped"]*4, 25)


if __name__ == "__main__":
    verify()
