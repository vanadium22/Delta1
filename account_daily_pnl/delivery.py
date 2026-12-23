"""Account PnL reminders and oldest-first recovery in the Work Automation queue."""

from copy import copy
import hashlib
import json
from pathlib import Path
import sys

from shared_data.io import atomic_json
from .daily_mail import PARTIAL, RECIPIENT, create_manifest
from .desk_pnl import DESKS
from .index_enhancement import REPORT_NAME
from .reporting import REPORTING_START, report_target


SUBMITTED = {"queued", "sending", "accepted"}


def missing_files(day, issues):
    files = {}
    for issue in issues:
        name = issue.split("（")[0]
        stamp = issue.partition("（")[2].partition(" ")[0]
        stamp = stamp if len(stamp) == 10 else day
        if name in DESKS or name == "盈亏统计":
            source = f"盈亏统计_{stamp}_linear_real.xlsx"
        elif name == "策略台":
            source = f"D1策略台日报_{stamp}.xlsx"
        elif name in ("收益互换", "swap"):
            source = f"收益互换日报({stamp})-D1.xlsx"
        elif name.startswith("flows/"):
            source = name
        elif name in ("场内账户", "account"):
            source = f"场内账户_{day}.xlsx"
        else:
            source = "补充业务收益.xlsx"
        files.setdefault(source, []).append(issue)
    return files


def reminder(day, files):
    identity = json.dumps([day, sorted(files)], ensure_ascii=False).encode()
    lines = [f"{day} 收益汇总暂缓发送。以下报表存在缺项或归属待核，请同时检查报表日及前一交易日的来源。"]
    for source, details in sorted(files.items()):
        lines.extend(["", source, "涉及项目  " + "、".join(details)])
        if source.startswith("盈亏统计_"):
            lines.append("请核对该期「累积盈亏统计」的当日收入、净利润和相邻余额。")
    lines.extend(["", "下次工作台运行会重新核对，数据齐全后按日期补发正式汇总。"])
    return {"delivery_key": "account-pnl-missing-" + hashlib.sha256(identity).hexdigest(),
            "mail": {"subject": f"业务收益分拆 待补提醒-{day}", "to": [RECIPIENT], "cc": [], "bcc": [],
                     "body": "\n".join(lines), "attachments": []}}


class WorkQueue:
    """Use the current run's immutable task settings and the host's delivery key."""

    def __init__(self, output):
        run = output.resolve().parent
        root = run.parent.parent.parent
        if run.parent != root / "data" / "work_runs" or not (root / "local/maildesk.sqlite3").is_file():
            raise ValueError("未找到当前工作台运行记录，保留欠报。")
        sys.path.insert(0, str(root))
        try:
            from mail_app import pipeline_api
            from mail_app.store import Store
        finally:
            sys.path.pop(0)
        self.api, self.store = pipeline_api, Store(root)
        with self.store.connect() as db:
            row = db.execute("SELECT task_id,spec FROM work_runs WHERE id=? AND status='running'",
                             (run.name,)).fetchone()
        if not row:
            raise ValueError("无法确认工作台运行批次，保留欠报。")
        self.task_id = row["task_id"]
        self.spec = json.loads(row["spec"])
        module = Path(__file__).resolve().parent
        if (root / self.spec["program"]).resolve() not in {
                module / "workbench_entry.py", module / "start.cmd", module.parent / "收益统计.cmd"}:
            raise ValueError("工作台任务与收益统计入口不符。")
        self.enabled = self.spec.get("result_mail") == "queue"

    def key(self, delivery_key):
        return "work-" + hashlib.sha256(f"{self.task_id}:{delivery_key}".encode()).hexdigest()

    def status(self, delivery_key):
        result = self.api.send_status(self.store, self.key(delivery_key))
        return result["status"] if result else None

    def submit(self, manifest):
        if not self.enabled:
            raise ValueError("工作台未开启正式入队。")
        result = self.api.send(self.store, {
            "idempotency_key": self.key(manifest["delivery_key"]), "mail": manifest["mail"],
            "subject_prefix": self.spec.get("subject_prefix"), "mail_overrides": self.spec.get("mail_overrides")})
        return result["status"]


def load_debt(path, outputs, calendar):
    if path.is_file():
        return {d: v for d, v in json.loads(path.read_text(encoding="utf-8")).items() if d >= REPORTING_START}
    # The preceding release left an incomplete desk snapshot but no recovery ledger.
    old = outputs / REPORT_NAME
    if old.is_file():
        report = json.loads(old.read_text(encoding="utf-8"))
        day = report.get("requested_date")
        desks = report.get("desk_days", {})
        if day in calendar and day >= REPORTING_START and any(g in desks and desks[g] != day for g in DESKS):
            return {day: {}}
    return {}


def prepare_delivery(args, root, outputs, now, calendar, run, queue):
    """Submit earlier reports here. The workbench consumes the final manifest itself."""
    target = report_target(calendar)
    path = root / "pending_pnl.json"
    live = queue is not None and queue.enabled
    debt = load_debt(path, outputs, calendar) if live else {}
    if live:
        atomic_json(path, debt)
    for day in sorted({target} | {d for d in debt if d < target}):
        record = debt.setdefault(day, {})
        earlier = day < target
        if earlier and record.get("formal_key"):
            status = queue.status(record["formal_key"])
            if status in SUBMITTED:
                del debt[day]
                atomic_json(path, debt)
                continue
            if status:
                print(f"{day} 已有邮件状态 {status}，请在工作台核实，保留欠报。", flush=True)
                continue
        job = copy(args)
        job.report_cutoff = day
        job.missing_reports = []
        print(f"{'复核欠报' if earlier else '本次汇总'} {day}", flush=True)
        result = run(job, root, outputs, now) or 0
        if result == 2 and job.missing_reports:
            files = missing_files(day, job.missing_reports)
            notices = record.setdefault("notices", [])
            known = {name for n in notices for name in n["files"]}
            fresh = {k: v for k, v in files.items() if k not in known}
            if fresh:
                notices.append({"files": sorted(fresh), "manifest": reminder(day, fresh)})
            manifest = next(n["manifest"] for n in reversed(notices) if files.keys() & set(n["files"]))
            print(f"{day} 待补 {'、'.join(files)}，相同提醒复用发送记录。", flush=True)
        elif result:
            return result
        else:
            manifest = create_manifest(outputs)
            subject = f"业务收益分拆 汇总-{day}"
            if live and manifest["mail"]["subject"] not in (subject, PARTIAL + subject):
                raise ValueError(f"{day} 汇总日期与预期不符。")
            if manifest["mail"]["subject"] == PARTIAL + subject:
                record.pop("formal_key", None)
                record["partial_key"] = manifest["delivery_key"]
            elif earlier or record:
                record["formal_key"] = manifest["delivery_key"]
            else:
                del debt[day]
        if live:
            atomic_json(path, debt)
        if earlier:
            status = queue.status(manifest["delivery_key"]) or queue.submit(manifest)
            print(f"{day} {manifest['mail']['subject']} 工作台状态 {status}", flush=True)
            if record.get("formal_key") == manifest["delivery_key"] and status in SUBMITTED:
                debt.pop(day, None)
                atomic_json(path, debt)
        else:
            atomic_json(args.wa_output, manifest)
            print("邮件结果已交给工作台，相同内容复用发送记录，不重复入队。", flush=True)
    return 0
