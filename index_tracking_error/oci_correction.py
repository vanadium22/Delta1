"""Interactive full-list correction of today's OCI report. No scheduler changes."""
from functools import partial
import hashlib
import json
import os
import sys
from uuid import uuid4

from . import oci_daily as daily, oci_account, oci_resend


def settings(service):
    from mail_app.work import WorkTasks

    tasks = [task for task in WorkTasks(service).tasks()
             if (service.root / task["program"]).resolve() == oci_resend.PROGRAM]
    if len(tasks) != 1 or tasks[0].get("result_mail") != "queue":
        raise ValueError("请核对 OCI 定时子任务，需有唯一登记且开启邮件服务发送")
    task = tasks[0]
    overrides = task.get("mail_overrides") or {}
    return (task["id"], service.settings()["address"], task.get("subject_prefix"),
            {k: overrides[k] for k in ("to", "cc", "subject") if k in overrides})


def recalculate(now, recipient, folder):
    book = json.loads(daily.BOOK.read_text(encoding="utf8"))
    book, days, quotes = daily.download(
        book, now, daily.app.create_app().config,
        collect=partial(oci_account.collect, refresh=True), refresh=True)
    result = daily.report(book, days, quotes, now, recipient, folder)
    expected = {"history@oci"}
    if sum(day >= book["day"] for day in days) >= 2:
        expected.add("returns@oci")
    actual = {item.get("content_id") for item in result["mail"]["attachments"]}
    issues = list(book.get("warnings", []))
    if result["delivery_key"] != f"oci-{now.date()}-{days[-1]}":
        issues.append("估值日未达到目标交易日 " + days[-1])
    if not expected.issubset(actual):
        issues.append("缺少应有的收益图，检查账户日报与指数行情")
    return result["mail"], issues


def correction(service, now, archive, *, confirm=input, show=os.startfile):
    from mail_app import pipeline_api

    day = now.date()
    source_id, _ = oci_resend.original(service, day)
    current = settings(service)
    task_id, recipient, prefix, overrides = current
    # Keep the original unversioned key for corrections sent before V2 support.
    base = "oci-correction-" + hashlib.sha256(f"{task_id}:{source_id}".encode()).hexdigest()
    version, key = 1, base
    while previous := pipeline_api.send_status(service, key):
        if previous["status"] != "accepted":
            print(f"修正版 V{version} 邮件编号 {previous['id']}，状态 {previous['status']}，"
                  "请先核对工作台投递记录。未提交新版本。")
            return
        version += 1
        key = f"{base}-v{version}"
    label = "【修正版】" if version == 1 else f"【修正版 V{version}】"
    # Each run owns its files. A later preview must not overwrite queued images.
    folder = archive / str(day) / uuid4().hex
    folder.mkdir(parents=True)
    print("正在重新读取账户日报、同步 DDB 并计算收益，请稍候。", flush=True)
    mail, issues = recalculate(now, recipient, folder)
    # Apply current addressing and subject, preserving the new HTML cards and charts.
    mail = pipeline_api.apply_mail_overrides({k: v for k, v in mail.items() if k not in ("cc", "bcc")}, overrides)
    mail["subject"] = label + mail["subject"]
    preview = pipeline_api.preview(service, mail, subject_prefix=prefix)
    mail["subject"] = preview["subject"]
    path = daily.save_preview(mail, folder)
    print(f"运行日 {day} ｜ 原邮件编号 {source_id}\n{mail['subject']}\n{mail['body']}")
    print("收件人", "、".join(preview["to"]))
    print("抄送", "、".join(preview["cc"]) or "无")
    print("预览文件", path, flush=True)
    if issues:
        raise ValueError("；".join(issues) + "。未发送，请核对后重新运行")
    try:
        show(str(path))
    except OSError:
        print("请手动打开上方预览文件。")
    if confirm(f"将向以上全部地址发送修正版 V{version}。输入 YES 确认，其他输入取消：").strip() != "YES":
        print("已取消，未入队。")
        return
    if (daily.market.china_now().date() != day or settings(service) != current
            or oci_resend.original(service, day)[0] != source_id):
        raise ValueError("日期、工作台设置或原邮件已变化，请重新预览确认")
    if pipeline_api.send_status(service, key):
        print(f"预览期间修正版 V{version} 已提交，请核对工作台记录。未重复提交。")
        return
    # The exact rendered title and addresses have already been confirmed.
    outcome = pipeline_api.send(service, dict(idempotency_key=key, mail=mail, subject_prefix=""))
    print(f"修正版 V{version} 邮件编号 {outcome['id']}，状态 {outcome['status']}。请在工作台核对投递结果。")


def main():
    try:
        root = daily.find_work_automation(daily.HERE)
        sys.path.insert(0, str(root))
        from mail_app.store import Store
        correction(Store(root), daily.market.china_now(), daily.BOOK.parent / "oci-corrections")
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("操作中断，请核对工作台发送记录。") from None
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"修正版流程停止，请核对工作台记录。{exc}") from None


if __name__ == "__main__":
    main()
