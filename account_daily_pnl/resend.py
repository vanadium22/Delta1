"""Interactive resend of a complete, frozen report through Work Automation."""

import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from shared_data.io import sha256
from .setup_daily import find_work_automation


def latest_report(outputs):
    folder = outputs / "mail"
    pointer = folder / "latest_complete.json"
    if not pointer.is_file():
        raise ValueError("没有可重发的完整汇总。请先运行新版收益统计。")
    info = json.loads(pointer.read_text(encoding="utf-8"))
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
    return info, mail


def resend_request(mail, task):
    if task.get("result_mail") != "queue":
        raise ValueError("当前任务未开启邮件入队，请先检查工作台发送设置。")
    return {"idempotency_key": "account-pnl-resend-" + uuid4().hex, "mail": mail,
            "subject_prefix": task.get("subject_prefix"), "mail_overrides": task.get("mail_overrides")}


def show_resend(repo, outputs, work_root):
    info, mail = latest_report(outputs)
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
    box.setWindowTitle("账户收益统计 · 重发完整汇总")
    box.setTextFormat(Qt.PlainText)
    recipients = "\n".join(label + "  " + "、".join(preview[field])
                           for field, label in (("to", "收件人"), ("cc", "抄送"), ("bcc", "密送")) if preview.get(field))
    box.setText(f"{preview['subject']}\n截止日  {info['day']}\n生成时间  {info['generated']}\n"
                f"{recipients}\n\n将再次发送这份归档，即使内容没有变化。")
    send = box.addButton("强制发送", QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.exec()
    if box.clickedButton() == send:
        delivery = pipeline_api.send(store, request)
        QMessageBox.information(None, "已提交工作台", f"邮件已入队，投递状态请在工作台查看。\n编号 {delivery['id']}")
    return 0
