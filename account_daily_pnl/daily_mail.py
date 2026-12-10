"""Freeze one generated PnL report for the existing workbench mail queue."""

from datetime import date, datetime
from decimal import Decimal
import hashlib
from html import escape
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

from shared_data.io import atomic_json, file_lock, sha256
from .desk_pnl import DESKS
from .index_enhancement import CHART_NAME as INDEX_CHART, EXPOSURE_CHART_NAME
from .index_enhancement import HISTORY_CHART_NAME as INDEX_HISTORY_CHART
from .index_enhancement import REPORT_NAME as INDEX_REPORT
from .reporting import REPORTING_START
from .strategy_reconciliation import BOOK_NAME, CHART_NAME
from .strategy_reconciliation import HISTORY_CHART_NAME as STRATEGY_HISTORY_CHART
from .supplemental import BOOK_NAME as SUPPLEMENTAL_BOOK
from .swap_business import CHARTS as SWAP_BUSINESS_CHARTS


RECIPIENT = "meiyifan@swhysc.com"


def create_manifest(outputs):
    outputs = Path(outputs).resolve()
    book_path = outputs / BOOK_NAME
    book_fingerprint = sha256(book_path)
    index_report = json.loads((outputs / INDEX_REPORT).read_text(encoding="utf-8"))
    reporting = index_report.get("reporting")
    index_day = reporting["profit"]["annual"]["latest"] if reporting else index_report["valuation_date"]
    index_status = "共同交易日待补" if reporting else "估值日报待补"
    if index_day:
        index_day = date.fromisoformat(index_day).isoformat()
        index_status = f"共同交易日 {index_day}" if reporting else f"估值日 {index_day}"
        if not reporting and not index_report.get("otc"):
            index_status += "，数据待核"
    if reporting:
        index_status += f"，年内起算 {reporting['profit']['annual']['start']}"
    elif index_report.get("interval_baseline"):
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

    parts = [(book_path, BOOK_NAME, None), (outputs / CHART_NAME, "策略台收益.png", "strategy-pnl@daily"),
             (outputs / INDEX_CHART, INDEX_CHART, "index-enhancement@daily")]
    if (index_report.get("requested_date") or report_day) >= REPORTING_START and (outputs / SUPPLEMENTAL_BOOK).is_file():
        parts.append((outputs / SUPPLEMENTAL_BOOK, SUPPLEMENTAL_BOOK, None))
    expected = {outputs / INDEX_CHART: index_report.get("chart_sha256")}
    exposure_day = None
    if reporting:
        exposure_day = reporting["exposure"]["latest"]
        parts.extend(((outputs / EXPOSURE_CHART_NAME, EXPOSURE_CHART_NAME, "index-exposure@daily"),
                      (outputs / STRATEGY_HISTORY_CHART, STRATEGY_HISTORY_CHART, "strategy-history@daily"),
                      (outputs / INDEX_HISTORY_CHART, INDEX_HISTORY_CHART, "index-history@daily")))
        expected.update({outputs / EXPOSURE_CHART_NAME: reporting["exposure"]["sha256"],
                         outputs / INDEX_HISTORY_CHART: reporting["profit"]["history"]["sha256"]})
    extra_charts = index_report.get("additional_charts", {})
    image_ids = {name: f"{group}-{scope}@daily" for group, views in SWAP_BUSINESS_CHARTS.items()
                 for scope, name in views.items()}
    image_ids.update({f"{desk}收益.png": f"desk-{idx}@daily" for idx, desk in enumerate(DESKS)})
    if not isinstance(extra_charts, dict) or extra_charts.keys() - image_ids.keys():
        raise ValueError("补充收益图清单包含未知文件。")
    account_charts = index_report.get("account_charts", {})
    if account_charts and (not isinstance(account_charts, dict) or len(account_charts) != 2
                           or "历史至今_账户收益.png" not in account_charts
                           or not any(re.fullmatch(r"[0-9]{4}年_账户收益\.png", n) for n in account_charts)):
        raise ValueError("账户收益图清单无效。")
    for name in account_charts:
        image_ids[name] = "account-history@daily" if name.startswith("历史") else "account-annual@daily"
    manifest_charts = extra_charts | account_charts
    for name, cid in image_ids.items():
        if name in manifest_charts:
            checksum = manifest_charts[name]
            if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                raise ValueError("补充收益图清单缺少有效指纹。")
            parts.append((outputs / name, name, cid))
            expected[outputs / name] = checksum
    digests = {source: sha256(source) for source, _, _ in parts}
    if digests[book_path] != book_fingerprint or any(digests[path] != checksum for path, checksum in expected.items() if checksum):
        raise ValueError("生成邮件期间报表发生变化，请重试。")
    subject = f"业务收益分拆 汇总-{max(filter(None, (report_day, index_day, exposure_day)))}"
    body = f"策略台收益对账日 {report_day}。指数增强收益{index_status}。"
    descriptions = {"strategy-pnl@daily": f"对账日 {report_day}", "index-enhancement@daily": index_status}
    if reporting:
        exposure_status = f"共同交易日 {exposure_day}" if exposure_day else "共同交易日待补"
        body += f"5524 敞口{exposure_status}。"
        descriptions["index-exposure@daily"] = exposure_status
    sections = []
    for _, name, cid in parts:
        if cid:
            title = escape(Path(name).stem.replace("_", " · "))
            subtitle = f"<p>{escape(descriptions[cid])}</p>" if cid in descriptions else ""
            sections.append(f'<h2>{title}</h2>{subtitle}<p><img src="cid:{cid}" alt="{title}" '
                            'width="860" style="max-width:100%;height:auto"></p>')
    html = "".join(sections)
    identity = json.dumps({"subject": subject, "sheets": content, "html": html,
                           "source": (index_report.get("source") or {}).get("sha256"),
                           "common_source": (index_report.get("common_otc") or {}).get("sha256"),
                           "index_comparison": index_report.get("comparison"),
                           "index_history": {day: value["sha256"] for day, value in index_report.get("history_sources", {}).items()},
                           "images": [digests[path] for path, _, _ in parts if path != book_path]},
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
