"""Interactive resend of a complete, frozen report through Work Automation."""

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
    mail = manifest["mail"]
    if (manifest["delivery_key"] != "account-pnl-" + key or
            mail["subject"] != "业务收益分拆 汇总-" + info["day"] or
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


def show_resend(repo, outputs, work_root, data, *, rerun=None):
    info, mail = rerun or latest_report(outputs, current=True)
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
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([])
    box = QMessageBox()
    box.setWindowTitle("指定日期补跑成功 · 是否发送邮件？" if rerun else "账户收益统计 · 重发完整汇总")
    box.setTextFormat(Qt.PlainText)
    recipients = "\n".join(label + "  " + "、".join(preview[field])
                           for field, label in (("to", "收件人"), ("cc", "抄送"), ("bcc", "密送")) if preview.get(field))
    box.setText(f"{preview['subject']}\n盈亏统计报表日  {info['day']}\n生成时间  {info['generated']}\n"
                f"{recipients}\n\n版本 {info['key'][:10]} · 已核对本地文件。确认后将单独发送一次。")
    send = box.addButton("发送邮件" if rerun else "强制发送", QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton("仅保留报表" if rerun else "取消", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    if box.clickedButton() == send:
        with file_lock(data / ".writer.lock", timeout=3):
            if latest_report(outputs, current=True) != (info, mail):
                raise ValueError("预览期间报表已更新，请重新确认。")
            delivery = pipeline_api.send(store, request)
        QMessageBox.information(None, "已提交工作台", f"邮件已入队，投递状态请在工作台查看。\n编号 {delivery['id']}")
    elif rerun:
        print("已保留补跑报表，未发送邮件。")
    return 0
