"""Resend a frozen OCI message through Work Automation without running the daily job."""
import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sys

from . import market
from index_futures_basis.recent_brief.work_automation import find_work_automation

PROGRAM = Path(__file__).resolve().with_name("oci_daily.py")


def original(service, day):
    # Work Automation stores the actual post-override payload in the outbox.
    # A later failed same-key run may point to the same original.
    with service.connect() as db:
        rows = db.execute("""
            SELECT r.task_id, r.spec, json_extract(r.result,'$.mail_manifest.delivery_key') AS token,
                   p.request_key, o.id, o.status, o.payload
            FROM work_runs r JOIN pipeline_sends p
              ON p.request_key=json_extract(r.result,'$.delivery.request_key')
            JOIN outbox o ON o.id=p.outbox_id
            WHERE json_extract(r.result,'$.mail_manifest.delivery_key') LIKE ?
            ORDER BY o.rowid DESC
        """, (f"oci-{day}-%",))
        for row in rows:
            if Path(json.loads(row["spec"])["program"]).resolve() != PROGRAM:
                continue
            expected = hashlib.sha256(f"{row['task_id']}:{row['token']}".encode()).hexdigest()
            if row["request_key"] != "work-" + expected:
                raise ValueError("原邮件发送键与任务不匹配")
            if row["status"] != "accepted":
                raise ValueError(f"原邮件 {row['id']} 状态为 {row['status']}，请先核对工作台投递记录")
            return row["id"], json.loads(row["payload"])
    raise ValueError(f"未找到运行日 {day} 的 OCI 已发送邮件，请核对工作台和日期")


def addresses(raw):
    from mail_app.mail import resolve_addresses

    items = [s.strip().lower() for s in re.split("[,，;；]", raw)]
    if not 1 <= len(items) <= 100 or any(not re.fullmatch(r"[^\s@<>{},;]+@[^\s@<>{},;]+", x) for x in items):
        raise ValueError("请填写 1 至 100 个纯邮箱地址，多个地址用英文逗号分隔")
    unique = list(dict.fromkeys(items))
    if resolve_addresses(unique, {}) != unique:
        raise ValueError("邮箱地址格式不正确，请核对")
    return unique


def resend(service, day, raw, *, batch=None, confirm=input):
    from mail_app import pipeline_api

    if batch is not None and not re.fullmatch("[a-zA-Z0-9_-]{1,40}", batch):
        raise ValueError("重发批次名须为 1 至 40 位英文字母、数字、下划线或横线")
    requested = addresses(raw)
    source_id, source = original(service, day)
    existing = {a.lower() for field in ("to", "cc", "bcc") for a in source.get(field, [])}
    mail = {k: source[k] for k in ("subject", "body", "html_body") if k in source}
    mail["attachments"] = [{k: v for k, v in item.items() if k != "name"}
                           for item in source.get("attachments", [])]
    for item in mail["attachments"]:
        market.local_path(item["path"])
    print(f"运行日 {day} ｜ 原邮件 {source_id}\n{mail['subject']} ｜ 附件 {len(mail['attachments'])} 个")
    if batch:
        print(f"指定重发批次 {batch}，允许向已收件地址再次投递。")
    requests = []
    for address in requested:
        if not batch and address in existing:
            print(f"跳过原邮件已有地址 {address}")
            continue
        scope = "repeat:" + batch if batch else "new"
        key = "oci-resend-" + hashlib.sha256(f"{source_id}:{scope}:{address}".encode()).hexdigest()
        previous = pipeline_api.send_status(service, key)
        if previous:
            print(f"跳过已有补发记录 {address} ｜ {previous['id']} ｜ {previous['status']}")
            continue
        # Never inherit task overrides or any original To/Cc/Bcc.
        single = dict(mail, to=[address])
        checked = pipeline_api.preview(service, single, subject_prefix="")
        if checked["to"] != [address] or checked["cc"] or checked["bcc"]:
            raise ValueError("预览收件人不符，未提交")
        requests.append(dict(idempotency_key=key, mail=single, subject_prefix=""))
    if not requests:
        print("没有需要补发的地址，未提交。")
        return
    print("仅向以下邮箱逐一补发，无抄送或密送：")
    for item in requests:
        print(item["mail"]["to"][0])
    if confirm("输入 YES 确认入队，其他输入取消：").strip() != "YES":
        print("已取消，未提交。")
        return
    if original(service, day)[0] != source_id:
        raise ValueError("预览后原邮件发生变化，请重新确认")
    for item in requests:
        result = pipeline_api.send(service, item)
        print(f"{item['mail']['to'][0]} ｜ {result['id']} ｜ {result['status']}", flush=True)
    print("请在工作台核对投递状态。queued 表示待发送，accepted 表示邮件服务器已接收。")


def main():
    parser = argparse.ArgumentParser(description="单独补发已发送的 OCI 日报，默认跳过原收件人")
    parser.add_argument("--date", type=date.fromisoformat, help="原任务运行日期，默认北京时间今天")
    parser.add_argument("--to", help="目标邮箱，多个地址以英文逗号分隔")
    parser.add_argument("--batch", help="明确需要向已投递地址再次发送时指定独立批次名")
    args = parser.parse_args()
    try:
        root = find_work_automation(PROGRAM.parent)
        sys.path.insert(0, str(root))
        from mail_app.store import Store
        raw = args.to if args.to is not None else input("请输入补发邮箱，多个地址用英文逗号分隔：")
        resend(Store(root), args.date or market.china_now().date(), raw, batch=args.batch)
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("操作已中断，请核对工作台发送记录。") from None
    except (ValueError, OSError, RuntimeError) as exc:
        raise SystemExit(f"补发停止，请核对工作台记录。{exc}") from None


if __name__ == "__main__":
    main()
