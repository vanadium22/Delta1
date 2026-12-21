"""Local packaging only. Read approved files from the previous offline FULL ZIP, never load them."""
import hashlib
import sys
from zipfile import ZipFile, ZIP_DEFLATED

from build import HERE, TITLE, OUT

PREVIOUS = "Delta1_UFX_V0.1.2_Win_x64_FULL"
NAMES = ("py_t2sdk.cp37-win_amd64.pyd", "t2sdk.dll", "license.dat", "t2sdk.ini", "subscriber.ini")


def build_full():
    source = OUT / (PREVIOUS + ".zip")
    if hashlib.sha256(source.read_bytes()).hexdigest() != sys.argv[1].lower():
        raise ValueError("source digest mismatch")
    title = TITLE + "_FULL"
    relative = OUT.resolve().relative_to(HERE.parents[1])
    if relative.parts[0] != "local_artifacts":
        raise ValueError("expected local-only destination")
    dest = OUT / (title + ".zip")
    with ZipFile(source) as z:
        files = {n: z.read(PREVIOUS + "/SDK/" + n) for n in NAMES}
    manifest = {n: hashlib.sha256(files[n]).hexdigest() for n in NAMES[:2]}
    with ZipFile(OUT / (TITLE + ".zip")) as base, ZipFile(dest, "x", ZIP_DEFLATED, compresslevel=7) as z:
        for member in base.namelist():
            name = member.split("/", 1)[1]
            data = base.read(member)
            if name == "使用说明.txt":
                data = (HERE / "完整包说明.txt").read_text("utf8").encode("utf-8-sig")
            elif name == "SDK/复制清单.txt":
                data = ("完整包已配齐，请勿修改或转发。\r\n" + "\r\n".join(NAMES)).encode("utf-8-sig")
            elif name == "runtime/minute_etf_basis/runtime_manifest.py":
                data += ("SDK_HASHES = " + repr(manifest) + "\n").encode("ascii")
            z.writestr(title + "/" + name, data)
        for name, data in files.items():
            z.writestr(title + "/SDK/" + name, data)
    with ZipFile(dest) as z:
        if z.testzip() or len(z.namelist()) != len(set(z.namelist())) or any(
                z.read(title + "/SDK/" + name) != data for name, data in files.items()):
            raise ValueError("package check failed")
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    dest.with_suffix(".sha256").write_text(digest + "  " + dest.name + "\n", encoding="ascii")
    print(dest.name, dest.stat().st_size, digest)


if __name__ == "__main__":
    build_full()
