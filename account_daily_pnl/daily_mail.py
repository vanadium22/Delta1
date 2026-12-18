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
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

from shared_data.io import atomic_json, file_lock, sha256
from .desk_pnl import DESKS
from .index_enhancement import CHART_NAME as INDEX_CHART
from .index_enhancement import REPORT_NAME as INDEX_REPORT
from .reporting import REPORTING_START, incomplete_reports
from .strategy_reconciliation import BOOK_NAME, CHART_NAME
from .supplemental import BOOK_NAME as SUPPLEMENTAL_BOOK
from .swap_business import CHARTS as SWAP_BUSINESS_CHARTS


RECIPIENT = "meiyifan@swhysc.com"


def mark_pending(outputs, day, issues):
    atomic_json(outputs / "mail" / "current.json", {"day": day, "issues": issues})


def publish_complete(stage, outputs, root, target):
    """Publish a complete set together, keeping the previous set on failure."""
    # Validate all eight attachments before touching the visible reports.
    key, day, local = create_manifest(stage, validate_only=True)
    if day != target:
        raise ValueError("汇总日期与目标收益日不符。")
    backup = stage / ".previous"
    backup.mkdir()
    replaced = []
    try:
        for source in list(stage.iterdir()):
            if not source.is_file():
                continue
            path = (root if source.name == "reports.json" else outputs) / source.name
            old = backup / source.name
            if path.exists():
                if sha256(path) == sha256(source):
                    continue
                path.replace(old)
            replaced.append((path, old))
            source.replace(path)
        frozen = create_manifest(outputs)
        if frozen["delivery_key"] != "account-pnl-" + key:
            raise ValueError("发布期间附件发生变化，请重新生成。")
        descriptor = outputs / "mail" / key / "manifest.json"
        atomic_json(outputs / "mail" / "current.json",
                    {"day": target, "key": key, "manifest_sha256": sha256(descriptor), "local": local,
                     "generated": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")})
    except BaseException:
        for path, old in reversed(replaced):
            if old.exists():
                old.replace(path)
            else:
                path.replace(stage / path.name)
        raise


def daily_comparison(rows):
    """Use the same rounded values as the attached strategy workbook."""
    title = "逐日收益核对（元）"
    note = ("原报差额＝实际日报收入减《盈亏统计》对应行。四业务差额＝指增、融券、多头、替换后策略之和"
            "减《盈亏统计》的互换日报与策略合约收入之和，不含财通、指数台和期权台。差额仅提示，不调整收益。")
    labels = rows[0][:8]
    lines = [title, note, " | ".join(labels)]
    html = [f"<h2>{title}</h2><p>{note}</p>", '<table cellpadding="5" cellspacing="0" border="1" '
            'style="border-collapse:collapse;font-size:13px"><tr style="background:#e7eff6">',
            *(f"<th>{escape(label)}</th>" for label in labels), "</tr>"]
    for row in reversed(rows[1:]):
        cells = [row[0].strftime("%Y-%m-%d"), *row[1:3]]
        for i, number in enumerate(row[3:8], 3):
            cells.append("待补" if number is None else format(number, "+,.2f" if i in (3, 4, 7) else ",.2f"))
        lines.append(" | ".join(cells))
        html.append("<tr>" + "".join(f'<td align="right">{escape(value)}</td>' for value in cells) + "</tr>")
    html.append("</table>")
    return "\n".join(lines), "".join(html)


def create_manifest(outputs, *, validate_only=False):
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
        # Download diagnostics can change on a cache hit without changing the report.
        content = [[sheet.title, list(sheet.values)] for sheet in book.worksheets if sheet.title != "数据检查"]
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
    if index_report.get("supplemental_sha256"):
        expected[outputs / SUPPLEMENTAL_BOOK] = index_report["supplemental_sha256"]
    exposure_day = reporting["exposure"]["latest"] if reporting else None
    extra_charts = index_report.get("additional_charts", {})
    image_ids = {views["annual"]: f"{group}-annual@daily" for group, views in SWAP_BUSINESS_CHARTS.items()}
    image_ids.update({f"{desk}收益.png": f"desk-{idx}@daily" for idx, desk in enumerate(DESKS)})
    history_charts = {views["history"] for views in SWAP_BUSINESS_CHARTS.values()}
    if not isinstance(extra_charts, dict) or extra_charts.keys() - (image_ids.keys() | history_charts):
        raise ValueError("补充收益图清单包含未知文件。")
    for name, cid in image_ids.items():
        if name in extra_charts:
            checksum = extra_charts[name]
            if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                raise ValueError("补充收益图清单缺少有效指纹。")
            parts.append((outputs / name, name, cid))
            expected[outputs / name] = checksum
    digests = {source: sha256(source) for source, _, _ in parts}
    if digests[book_path] != book_fingerprint or any(digests.get(path) != checksum for path, checksum in expected.items() if checksum):
        raise ValueError("生成邮件期间报表发生变化，请重试。")
    target = index_report.get("requested_date")
    if reporting and target and target >= REPORTING_START:
        pending = incomplete_reports(target, report_day, index_report)
        if pending or len(parts) != 8:
            raise ValueError(f"{target} 报表未齐，不能发送：{'、'.join(pending) or '缺少附件'}")
    mail_day = target if reporting and target else max(filter(None, (report_day, index_day, exposure_day)))
    subject = f"业务收益分拆 汇总-{mail_day}"
    body = f"策略台收益对账日 {report_day}。指数增强收益{index_status}。"
    descriptions = {"strategy-pnl@daily": f"对账日 {report_day}", "index-enhancement@daily": index_status}
    if reporting:
        exposure_status = f"共同交易日 {exposure_day}" if exposure_day else "共同交易日待补"
        body += f"5524 敞口{exposure_status}。"
        descriptions["index-enhancement@daily"] += f"。5524 敞口{exposure_status}"
    actual = index_report.get("actual_dates", {}).get(mail_day)
    sections = []
    if actual:
        body = (f"盈亏统计报表日 {mail_day}。互换、2602、5524 实际日 {actual['swap']}。"
                f"策略台、5526 实际日 {actual['strategy']}。指数台和期权台取《盈亏统计_{mail_day}_linear_real.xlsx》。"
                f"指增、融券、多头取《收益互换日报({actual['swap']})-D1.xlsx》，"
                f"2602、5524 取《场内账户_{actual['swap']}.xlsx》。"
                f"策略台取《D1策略台日报_{actual['strategy']}.xlsx》，"
                f"5526 取《场内账户_{actual['strategy']}.xlsx》。")
        descriptions = {}
        sections.append(f"<p>{escape(body)}</p>")
        from .business_check import DAILY_CHECK
        check = dict(content).get(DAILY_CHECK)
        if check:
            text_table, html_table = daily_comparison(check)
            body += "\n\n" + text_table
            sections.append(html_table)
    for _, name, cid in parts:
        if cid:
            title = escape(Path(name).stem.replace("_", " · "))
            subtitle = f"<p>{escape(descriptions[cid])}</p>" if cid in descriptions else ""
            sections.append(f'<h2>{title}</h2>{subtitle}<p><img src="cid:{cid}" alt="{title}" '
                            'width="860" style="max-width:100%;height:auto"></p>')
    html = "".join(sections)
    identity = json.dumps({"subject": subject, "sheets": content, "html": html,
                           "supplement": index_report.get("supplemental_content") or digests.get(outputs / SUPPLEMENTAL_BOOK),
                           "images": {name: digests[path] for path, name, cid in parts if cid}},
                          ensure_ascii=False, sort_keys=True, default=serialize).encode("utf-8")
    key = hashlib.sha256(identity).hexdigest()
    if validate_only:
        local = {p.name: checksum for p, checksum in digests.items()}
        local[INDEX_REPORT] = sha256(outputs / INDEX_REPORT)
        return key, mail_day, local
    archive = outputs / "mail" / key
    descriptor = archive / "manifest.json"
    def remember(manifest):
        if reporting and target and target >= REPORTING_START:
            pointer = archive.parent / "latest_complete.json"
            last = json.loads(pointer.read_text(encoding="utf-8")) if pointer.exists() else {}
            if target >= last.get("day", "") and key != last.get("key"):
                atomic_json(pointer, {"key": key, "day": target, "manifest_sha256": sha256(descriptor),
                                      "generated": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")})
        return manifest

    with file_lock(archive.parent / ".writer.lock"):
        if descriptor.is_file():
            existing = json.loads(descriptor.read_text(encoding="utf-8"))
            for item in existing["mail"]["attachments"]:
                path = Path(item["path"])
                if not path.is_file() or path.stat().st_size != item["size"] or sha256(path) != item["sha256"]:
                    raise ValueError("已归档邮件附件发生变化，请检查发送记录。")
            return remember(existing)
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
            return remember(manifest)
