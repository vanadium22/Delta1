"""Local disk validation shared with the isolated diagnostic worker."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import stat

OUTPUT_ERROR = "请选择本机磁盘上的目录，使用公司授权的数据保存位置。"


def local_path(value):
    """Only ordinary paths on a local mounted Windows volume are accepted."""
    value = Path(value)
    if os.name == "nt":
        if not value.is_absolute() or not re.fullmatch(r"[A-Za-z]:", value.drive) or value.drive.upper() == "Z:":
            raise ValueError(OUTPUT_ERROR)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        mount = kernel.GetVolumeNameForVolumeMountPointW
        mount.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        mount.restype = wintypes.BOOL
        volume = ctypes.create_unicode_buffer(260)
        if not mount(value.anchor, volume, len(volume)):
            raise ValueError(OUTPUT_ERROR)
    elif not value.is_absolute():
        raise ValueError(OUTPUT_ERROR)
    if ".." in value.parts or any(":" in part for part in value.parts[1:]):
        raise ValueError(OUTPUT_ERROR)
    parent = Path(value.anchor)
    for part in value.parts[1:]:
        parent /= part
        try:
            status = parent.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(status.st_mode) or getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("请选择实体目录，数据路径须避开目录链接、联接和挂载点。")
    return value.resolve()
