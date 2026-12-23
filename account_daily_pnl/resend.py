"""Interactive resend of a complete, frozen report through Work Automation."""

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from shared_data.io import file_lock, sha256
from .setup_daily import find_work_automation


def latest_report(outputs, *, current=False):
    folder = outputs / "mail"
    pointer = folder / ("current.json" if current else "latest_complete.json")
    if not pointer.is_file():
        raise ValueError("没有可重发的完整汇总。请先运行新版收益统计。")
    info = json.loads(pointer.read_text(encoding="utf-8"))
    if info.get("issues"):
        raise ValueError(f"{info['day']} 报表尚未核验完成，已阻止重发旧邮件。" + "、".join(info["issues"]))
    if current:
        if not info.get("local"):
            raise ValueError("请先完整运行新版收益统计。")
        for name, checksum in info["local"].items():
            if Path(name).name != name or not (outputs / name).is_file() or sha256(outputs / name) != checksum:
                raise ValueError(f"{name} 与本次完整汇总不一致，请重新生成。")
    key = info["key"]
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("汇总归档编号无效。")
    archive = folder / key
    path = archive / "manifest.json"
    if sha256(path) != info["manifest_sha256"]:
        raise ValueError("归档清单已变化，请重新生成。")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    from .daily_mail import PARTIAL
    mail = manifest["mail"]
    prefix = PARTIAL if current and info.get("partial") else ""
    if (manifest["delivery_key"] != "account-pnl-" + key or
            mail["subject"] != prefix + "业务收益分拆 汇总-" + info["day"] or
            any(Path(a["path"]).resolve().parent != archive.resolve() for a in mail["attachments"])):
        raise ValueError("汇总日期或附件与归档不符。")
    for item in mail["attachments"]:
        if sha256(Path(item["path"])) != item["sha256"]:
            raise ValueError("归档附件已变化，请重新生成。")
    return info, mail


def resend_request(mail, task):
    if task.get("result_mail") != "queue":
        raise ValueError("当前任务未开启邮件入队，请先检查工作台发送设置。")
    return {"idempotency_key": "account-pnl-resend-" + uuid4().hex, "mail": mail,
            "subject_prefix": task.get("subject_prefix"), "mail_overrides": task.get("mail_overrides")}


def native_confirm(title, message):
    # Charts may have created an offscreen QGuiApplication in this process.
    # A native dialog does not depend on Qt's display plugin or event loop.
    box = ctypes.WinDLL("user32", use_last_error=True).MessageBoxW
    box.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
    box.restype = ctypes.c_int
    yes_no_cancel, question, default_no = 0x03, 0x20, 0x100
    foreground, topmost = 0x10000, 0x40000
    choice = box(None, message, title, yes_no_cancel | question | default_no | foreground | topmost)
    if not choice:
        raise ctypes.WinError(ctypes.get_last_error())
    return choice == 6  # IDYES only. Escape and close return IDCANCEL.


def confirm_send(title, message):
    print(message, flush=True)
    print("正在等待邮件确认。只有选择「是」才会提交。", flush=True)
    try:
        return native_confirm(title, message)
    except (OSError, AttributeError, ctypes.ArgumentError) as exc:
        print(f"无法打开确认窗口（{exc}），改用命令行确认。", flush=True)
        if sys.stdin is None or not sys.stdin.isatty():
            print("没有可用的交互终端。", flush=True)
            return False
        try:
            return input("是否发送本次邮件？输入 Y 并回车发送，其他输入取消：").strip().upper() == "Y"
        except (EOFError, KeyboardInterrupt, OSError):
            return False


def prepare_preview(repo, work_root, mail):
    root = work_root.resolve() if work_root else find_work_automation(repo / "account_daily_pnl")
    sys.path.insert(0, str(root))
    try:
        from mail_app import pipeline_api
        from mail_app.store import Store
        from mail_app.work import WorkTasks
    finally:
        sys.path.pop(0)
    store = Store(root)
    module = repo / "account_daily_pnl"
    programs = {module / "workbench_entry.py", module / "start.cmd", repo / "收益统计.cmd"}
    tasks = [t for t in WorkTasks(store).tasks() if Path(t["program"]).resolve() in programs]
    if len(tasks) != 1:
        raise ValueError("请在工作台确认已登记唯一的账户收益任务。")
    request = resend_request(mail, tasks[0])
    preview = pipeline_api.preview(store, mail, subject_prefix=request["subject_prefix"],
                                   mail_overrides=request["mail_overrides"])
    return pipeline_api, store, request, preview


def show_resend(repo, outputs, work_root, data, *, rerun=None):
    info, mail = rerun or latest_report(outputs, current=True)
    print("正在核对工作台任务和收件人…", flush=True)
    try:
        pipeline_api, store, request, preview = prepare_preview(repo, work_root, mail)
    except Exception as exc:
        raise ValueError(f"报表已保留，未提交邮件。工作台发送预览失败：{exc}") from exc
    title = "指定日期补跑成功 · 是否发送邮件？" if rerun else "账户收益统计 · 是否强制重发？"
    recipients = "\n".join(label + "  " + "、".join(preview[field])
                           for field, label in (("to", "收件人"), ("cc", "抄送"), ("bcc", "密送")) if preview.get(field))
    message = (f"{preview['subject']}\n盈亏统计报表日  {info['day']}\n生成时间  {info['generated']}\n"
               f"{recipients}\n版本  {info['key'][:10]}\n\n是否发送这份报表？即使已发送过，也会再次入队。")
    if not confirm_send(title, message):
        print("已保留报表，未发送邮件。", flush=True)
        return 0
    with file_lock(data / ".writer.lock", timeout=3):
        if latest_report(outputs, current=True) != (info, mail):
            raise ValueError("预览期间报表已更新，未提交邮件，请重新确认。")
        try:
            delivery = pipeline_api.send(store, request)
        except Exception as exc:
            raise RuntimeError(f"邮件入队结果未确认，请先在工作台核对发送记录，避免重复发送。{exc}") from exc
    print(f"工作台邮件编号 {delivery['id']}，状态 {delivery['status']}。实际投递结果请在工作台查看。", flush=True)
    return 0
