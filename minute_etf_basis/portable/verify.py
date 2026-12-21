"""Exercise both self-test launch paths in a clean, temporary Windows directory."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from build import OUT, TITLE


def verify():
    package = OUT / (TITLE + ".zip")
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    if digest != package.with_suffix(".sha256").read_text().split()[0]:
        raise ValueError("unexpected digest")
    env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "WINDIR", "COMSPEC")}
    env.update(PATH=env["SystemRoot"] + "\\System32", PYTHONHOME="invalid",
               PYTHONPATH="invalid", TCL_LIBRARY="invalid", TK_LIBRARY="invalid")
    with tempfile.TemporaryDirectory(prefix="内网 验证 ", dir=OUT) as tmp:
        with ZipFile(package) as z:
            if z.testzip() or any(name.lower().endswith((".ini", ".dat", ".xls", ".rar",
                                                         "t2sdk.dll", "amd64.pyd")) for name in z.namelist()):
                raise ValueError("unexpected package contents")
            z.extractall(tmp)
        root = Path(tmp) / TITLE
        for command in ([root / "启动离线检查.exe", "--self-test"],
                        [env["COMSPEC"], "/d", "/c", "离线自检.cmd"]):
            subprocess.run(command, cwd=root, env=env, timeout=90, check=True,
                           input=b"\r\n", creationflags=subprocess.CREATE_NO_WINDOW)
        reports = list((root / "报告").glob("*.json"))
        if len(reports) != 2:
            raise ValueError("missing reports")
        for path in reports:
            text = path.read_text("utf8")
            summary = json.loads(text)
            counts = Counter(item["状态"] for item in summary["检查"])
            if counts != {"通过": 3, "未验证": 4, "模拟通过": 21}:
                raise ValueError(counts)
            if not any(item["诊断码"] == "verified37" for item in summary["检查"]):
                raise ValueError("3.7 probe failed")
            if tmp in path.with_suffix(".txt").read_text("utf8") or tmp in str(summary):
                raise ValueError("unexpected path in report")
            print(summary["摘要"][1], counts)
        # Reject additions to the bundled interpreter before it can start.
        (root / "Python37" / "unexpected.txt").write_text("fixture")
        (root / "SDK" / "t2sdk.ini").write_text("[t2sdk]\nservers=private_test_value\n")
        (root / "SDK" / "t2sdk.dll").write_bytes(b"invalid")
        result = subprocess.run([root / "启动离线检查.exe", "--self-test"], cwd=root,
                                env=env, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
        extra, = set((root / "报告").glob("*.json")) - set(reports)
        text = extra.read_text("utf8")
        codes = {item["诊断码"] for item in json.loads(text)["检查"]}
        if (result.returncode != 24 or "private_test_value" in text or
                not {"integrity", "missing_license_file", "missing_py_t2sdk.cp37-win_amd64.pyd"} <= codes):
            raise ValueError("unexpected failure handling")
    print("Verified", digest)


if __name__ == "__main__":
    verify()
