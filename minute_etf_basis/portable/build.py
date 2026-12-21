"""Build from a trusted, unmodified CPython 3.13 x64 Windows installation."""
from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
MODULE = HERE.parent
OUT = MODULE.parent / "local_artifacts" / "minute_etf_basis" / "portable"
BASE = Path(sys.base_prefix)
TITLE = "Delta1_UFX_V0.2.0_Win_x64"


def copy(source, target):
    if not source.is_file() or source.is_symlink():
        raise ValueError(source.name)
    target.parent.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(source, target)


PY37_SHA256 = "114638061d636285600cbc3d4def64b45c43da9b225cb9eeead30fe7fe7d60d4"


def add_compatibility_runtime(root, app):
    source = Path(sys.argv[1])
    if hashlib.sha256(source.read_bytes()).hexdigest() != PY37_SHA256:
        raise ValueError("Expected official python-3.7.6-embed-amd64.zip")
    folder = root / "Python37"
    folder.mkdir()
    hashes = {}
    with ZipFile(source) as archive:
        for name in ("python.exe", "python37.dll", "python3.dll", "python37.zip",
                     "python37._pth", "vcruntime140.dll", "LICENSE.txt", "_ctypes.pyd",
                     "_queue.pyd", "unicodedata.pyd", "select.pyd"):
            data = archive.read(name)
            (folder / name).write_bytes(data)
            hashes[name] = hashlib.sha256(data).hexdigest()
    (app / "runtime_manifest.py").write_text("FILES = " + repr(hashes), encoding="ascii")
    for name in ("batch.py", "native_box.py", "native_child.py", "native_steps.py"):
        copy(HERE / name, app / name)
    with (app / "runtime_manifest.py").open("a", encoding="ascii") as manifest:
        manifest.write("\nSDK_HASHES = {}\n")
    copy(HERE / "复制清单.txt", root / "SDK" / "复制清单.txt")


def assemble(root):
    rt = root / "runtime"
    rt.mkdir(parents=True)
    for name in ("python.exe", "pythonw.exe", "python313.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        copy(BASE / name, rt / name)
    for name in ("_ctypes.pyd", "libffi-8.dll", "_tkinter.pyd", "tcl86t.dll",
                 "tk86t.dll", "zlib1.dll", "unicodedata.pyd", "_queue.pyd"):
        copy(BASE / "DLLs" / name, rt / name)
    for sub in ("tcl8.6", "tk8.6"):
        for path in (BASE / "tcl" / sub).rglob("*"):
            if path.is_file() and "demos" not in path.parts and path.suffix in (
                    ".tcl", ".enc", ".msg", ".terms", ".gif", ".png", ""):
                copy(path, rt / path.relative_to(BASE))
    lib = BASE / "Lib"
    with ZipFile(rt / "python313.zip", "w", ZIP_DEFLATED) as z:
        for src in lib.glob("*.py"):
            if src.stem not in {"sitecustomize", "usercustomize"}:
                z.write(src, src.name)
        for package in ("collections", "ctypes", "encodings", "importlib", "json",
                        "pathlib", "sysconfig", "re", "tkinter", "urllib"):
            for src in (lib / package).rglob("*.py"):
                if "test" not in src.parts:
                    z.write(src, src.relative_to(lib))
    (rt / "python313._pth").write_bytes(b"python313.zip\r\n.\r\n")
    app = rt / "minute_etf_basis"
    for name in ("__init__.py", "local_paths.py", "ufx_offline.py", "ufx_check.py"):
        copy(MODULE / name, app / name)
    copy(HERE / "entry.py", app / "portable_entry.py")
    add_compatibility_runtime(root, app)
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/codepage:65001", "/target:winexe",
                    "/platform:x64", "/optimize+", "/r:System.Windows.Forms.dll",
                    "/out:" + str(root / "启动离线检查.exe"), str(HERE / "Launcher.cs")], check=True)
    (root / "使用说明.txt").write_text((HERE / "使用说明.txt").read_text("utf8"), encoding="utf-8-sig")
    (root / "离线自检.cmd").write_bytes(r'''@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0runtime" || exit /b 1
python.exe -I -B -S -m minute_etf_basis.portable_entry --self-test 2>nul
set "rc=%errorlevel%"
popd
echo Delta1 UFX offline self-test result: %rc%
if "%rc%"=="0" echo Reports saved beside the launcher. Review TXT before sharing.
pause
exit /b %rc%
'''.replace("python.exe -I", r'".\python.exe" -I').replace("\n", "\r\n").encode("ascii"))


def build():
    if sys.version_info[:2] != (3, 13) or sys.maxsize < 2**32 or os.name != "nt":
        raise SystemExit("Use CPython 3.13 Windows x64")
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT) as folder:
        root = Path(folder) / TITLE
        assemble(root)
        target = OUT / (TITLE + ".zip")
        temp = root.parent / target.name
        with ZipFile(temp, "w", ZIP_DEFLATED, compresslevel=7) as z:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    z.write(path, path.relative_to(root.parent))
        temp.replace(target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        target.with_suffix(".sha256").write_bytes((digest + "  " + target.name + "\r\n").encode())
        print(target, target.stat().st_size, digest)


if __name__ == "__main__":
    build()
