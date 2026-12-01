"""Freeze one generated PnL report for the existing workbench mail queue."""

from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

from shared_data.io import atomic_json, file_lock, sha256
from .index_enhancement import CHART_NAME as INDEX_CHART
from .index_enhancement import REPORT_NAME as INDEX_REPORT
from .strategy_reconciliation import BOOK_NAME, CHART_NAME


RECIPIENT = "meiyifan@swhysc.com"


def create_manifest(outputs):
    outputs = Path(outputs).resolve()
    book_path = outputs / BOOK_NAME
    book_fingerprint = sha256(book_path)
    index_report = json.loads((outputs / INDEX_REPORT).read_text(encoding="utf-8"))
    index_day = index_report["valuation_date"]
    index_status = "估值日报待补"
    if index_day:
        index_day = date.fromisoformat(index_day).isoformat()
        index_status = f"估值日 {index_day}"
        if not index_report.get("otc"):
            index_status += "，数据待核"
    if index_report.get("interval_baseline"):
        interval_day = date.fromisoformat(index_report["interval_baseline"]["date"]).isoformat()
        index_status += f"，区间累计自 {interval_day} 收盘"
    book = load_workbook(book_path, read_only=True, data_only=True)
    try:
        title = book["收益汇总"]["A1"].value
        if not isinstance(title, str) or not title.startswith("项目 · "):
            raise ValueError("策略台汇总日期无法识别。")
        report_day = date.fromisoformat(title.removeprefix("项目 · ")).isoformat()
        content = [[sheet.title, list(sheet.values)] for sheet in book.worksheets]
    finally:
        book.close()

    def serialize(value):
        if isinstance(value, (date, datetime, Decimal)):
            return str(value)
        raise TypeError(f"不支持的汇总单元格类型：{type(value).__name__}")

    parts = ((book_path, BOOK_NAME, None), (outputs / CHART_NAME, "策略台收益.png", "strategy-pnl@daily"),
             (outputs / INDEX_CHART, INDEX_CHART, "index-enhancement@daily"))
    digests = {source: sha256(source) for source, _, _ in parts}
    index_fingerprint = digests[outputs / INDEX_CHART]
    if digests[book_path] != book_fingerprint or index_report.get("chart_sha256", index_fingerprint) != index_fingerprint:
        raise ValueError("生成邮件期间报表发生变化，请重试。")
    subject = f"业务收益分拆 汇总-{max(report_day, index_day or report_day)}"
    body = f"策略台收益对账日 {report_day}。指数增强收益{index_status}。"
    html = (f'<h2>策略台收益</h2><p>对账日 {report_day}</p>'
            '<p><img src="cid:strategy-pnl@daily" alt="策略台收益" width="860" style="max-width:100%;height:auto"></p>'
            f'<h2>指数增强收益</h2><p>{index_status}</p>'
            '<p><img src="cid:index-enhancement@daily" alt="指数增强收益" width="860" style="max-width:100%;height:auto"></p>')
    identity = json.dumps({"subject": subject, "sheets": content, "html": html,
                           "source": (index_report.get("source") or {}).get("sha256"),
                           "common_source": (index_report.get("common_otc") or {}).get("sha256"),
                           "index_comparison": index_report.get("comparison"),
                           "index_history": {day: value["sha256"] for day, value in index_report.get("history_sources", {}).items()},
                           "images": [digests[path] for path, _, cid in parts if cid]},
                          ensure_ascii=False, sort_keys=True, default=serialize).encode("utf-8")
    key = hashlib.sha256(identity).hexdigest()
    archive = outputs / "mail" / key
    descriptor = archive / "manifest.json"
    with file_lock(archive.parent / ".writer.lock"):
        if descriptor.is_file():
            existing = json.loads(descriptor.read_text(encoding="utf-8"))
            for item in existing["mail"]["attachments"]:
                path = Path(item["path"])
                if not path.is_file() or path.stat().st_size != item["size"] or sha256(path) != item["sha256"]:
                    raise ValueError("已归档邮件附件发生变化，请检查发送记录。")
            return existing
        with TemporaryDirectory(prefix=".pnl-mail-", dir=archive.parent) as temporary:
            staging = Path(temporary)
            attachments = []
            for source, name, content_id in parts:
                frozen = staging / name
                shutil.copyfile(source, frozen)
                fingerprint = sha256(frozen)
                if fingerprint != digests[source]:
                    raise ValueError("邮件附件复制期间发生变化，请重试。")
                item = {"path": str(archive / name), "size": frozen.stat().st_size, "sha256": fingerprint}
                if content_id:
                    item.update(content_id=content_id, content_type="image/png", also_attach=True)
                attachments.append(item)
            manifest = {"delivery_key": "account-pnl-" + key,
                        "mail": {"to": [RECIPIENT], "cc": [], "bcc": [], "subject": subject, "body": body,
                                 "html_body": html, "attachments": attachments}}
            atomic_json(staging / "manifest.json", manifest)
            staging.rename(archive)
            return manifest
