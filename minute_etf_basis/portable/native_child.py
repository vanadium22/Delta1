"""Python 3.7 compatibility probe. No settings, account or session APIs."""
import ctypes as c
import importlib.util
import os
import sys
import time


def confined():
    kernel = c.WinDLL("kernel32")
    adv = c.WinDLL("advapi32")
    token = c.c_void_p()
    if not adv.OpenProcessToken(c.c_void_p(-1), 8, c.byref(token)):
        return False
    try:
        for kind, expected in ((29, 1), (30, 0)):  # TokenIsAppContainer, TokenCapabilities
            data = (c.c_uint32 * 64)()
            used = c.c_uint32()
            if not adv.GetTokenInformation(token, kind, data, c.sizeof(data), c.byref(used)):
                return False
            if used.value < 4 or data[0] != expected:
                return False
        return bool(kernel.SetDefaultDllDirectories(0xA00))  # application + System32
    finally:
        kernel.CloseHandle(token)


def mark(step):
    with open("progress", "a", encoding="ascii") as stream:
        stream.write("%d %d\n" % (step, int(time.monotonic() * 1000)))


def run():
    if not confined() or not sys.flags.isolated:
        return 30
    c.windll.kernel32.SetErrorMode(0x8003)
    mark(1)
    try:
        dll = c.WinDLL(os.path.abspath("t2sdk.dll"))
    except OSError as exc:
        return {126: 41, 193: 42, 1114: 43}.get(exc.winerror, 40)
    mark(2)
    try:
        spec = importlib.util.spec_from_file_location(
            "py_t2sdk", os.path.abspath("py_t2sdk.cp37-win_amd64.pyd"))
        sdk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sdk)
        initialize, finalize = sdk.PyT2sdkInitialize, sdk.PyT2sdkFinalize
    except (AttributeError, ImportError, OSError):
        return 44
    mark(3)
    try:
        status = initialize()
    except Exception:
        return 45
    # Vendor example does not document return values. Only classify call completion.
    try:
        mark(4)
    finally:
        try:
            end = finalize()
        except Exception:
            return 46
    mark(5)
    if any(value is not None and not (type(value) is int and value == 0) for value in (status, end)):
        return 47
    return 0


if __name__ == "__main__":
    sys.exit(run())
