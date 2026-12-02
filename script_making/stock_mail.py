"""Independent filtered stock-exposure mail; no SMTP or scheduling side effects."""
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses
import hashlib
from html import escape
import json
import os
from pathlib import Path

from .option_exposure import HEADERS, PNG_NAME, TITLE, XLSX_NAME, XLSX_SUBTYPE, save_exposure_table
from .statistics_export import detail_table, document, money, save_image, stocks_page
from .storage import ReportError, atomic_json

CONFIG = 'stock_mail.local.json'
VERSION = 4
IMAGE_CID = 'swap-stocks@stock-report'
IMAGES = (('swap_stocks.png', IMAGE_CID, '收益互换 · 纯个股敞口'),
          (PNG_NAME, 'option-exposure@stock-report', TITLE))
DEFAULT = {'to': '', 'cc': '', 'subject': '收益互换纯个股敞口 {{date}}', 'note': ''}
REQUIRED = {name for name, _, _ in IMAGES} | {XLSX_NAME, '邮件草稿.eml', '邮件正文.txt', '邮件设置.json', '统计记录.json'}


def addresses(raw):
    if not isinstance(raw, str) or any(c in raw for c in '\r\n'):
        raise ReportError('邮箱地址必须为单行文本。')
    raw = raw.replace('，', ',').replace('；', ',').replace(';', ',').strip()
    if not raw:
        return []
    parsed = getaddresses([raw])
    if not parsed or any(not addr or addr.count('@') != 1 or not all(addr.split('@'))
                         or any(c.isspace() for c in addr) for _, addr in parsed):
        raise ReportError('请输入完整邮箱地址，多个地址用逗号分隔。')
    return list(dict.fromkeys(addr for _, addr in parsed))


def profile(values, *, require_to=False):
    if not isinstance(values, dict) or set(values) - set(DEFAULT):
        raise ReportError('纯个股任务邮件设置字段无效。')
    result = {**DEFAULT, **values}
    if any(not isinstance(v, str) for v in result.values()):
        raise ReportError('纯个股任务邮件设置必须为文本。')
    for field in ('to', 'cc'):
        result[field] = ', '.join(addresses(result[field]))
    if require_to and not result['to']:
        raise ReportError('请先在日报「统计 → 独立任务邮箱」配置纯个股任务收件人。')
    if not result['subject'].strip() or any(c in result['subject'] for c in '\r\n'):
        raise ReportError('邮件主题不能为空或包含换行。')
    return result


def load_profile(root, *, require_to=False):
    path = Path(root) / CONFIG
    return profile(json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}, require_to=require_to)


def content(snapshot, values):
    group, filters = snapshot['swap_stocks'], snapshot['config']
    option = snapshot['option_exposure']
    subject = values['subject'].replace('{{date}}', group['date'])
    body = (f"收益互换日报 {group['date']}｜筛选后纯个股敞口\n\n"
            f"来源：收益互换日报 / 风险盈亏统计。仅含股票，不含指数、股指期货及任何ETF。\n"
            f"筛选条件：|{filters['metric']}| ≥ {money(filters['threshold'])}；沿用日报阈值和永久剔除名单。\n"
            f"本次入选 {group['count']} 项；带符号Delta总敞口金额合计 {money(group['net'])} 元。\n"
            f"总盈亏合计 {money(group['total'])} 元；当日盈亏合计 {money(group['daily'])} 元。\n\n"
            '敞口金额按原表正负号相加；不同标的的Delta数量不相加，图片合计数量列为“—”。'
            '这是筛选后的纯个股子集，不是未筛选的全台敞口，合计不必等于包含其他ETF的原组。\n'
            '金额单位为元；Delta数量沿用原表单位。明细及高亮合计见正文图片及附件 swap_stocks.png。')
    if not group['count']:
        body += '\n本次没有达到筛选条件的股票，金额合计为零；来源已成功读取。'
    body += (f"\n\n场外期权 Linear 日报 {option['date']}｜筛选后敞口\n"
             f"|Delta风险敞口| > {money(option['threshold'])} 元，且总Delta ≠ 0。共 {option['count']} 项。"
             f"带符号敞口合计 {money(option['net'])} 元。\n"
             f"总盈亏合计 {money(option['total'])} 元；当日总盈亏合计 {money(option['daily'])} 元。\n"
             f"总Delta沿用原表单位，明细见正文图片及附件 {XLSX_NAME}。")
    if values['note'].strip():
        body += '\n\n' + values['note'].strip()
    return subject, body


def export(base, snapshot, values):
    values = profile(values, require_to=True)
    if snapshot.get('errors') or snapshot.get('swap_stocks') is None or snapshot.get('option_exposure') is None:
        raise ReportError('纯个股统计不完整，不能生成可发送草稿。')
    folder = Path(base) / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + snapshot['id'][:10])
    folder.mkdir(parents=True, exist_ok=False)
    try:
        save_image(stocks_page(snapshot), folder / 'swap_stocks.png')
        option = snapshot['option_exposure']
        body_html = (f"<p>场外期权 Linear 日报 · {option['date']} · 金额单位：元</p>"
                     f"<p>|Delta风险敞口| &gt; {money(option['threshold'])} 元，且总Delta ≠ 0。总Delta沿用原表单位。</p>"
                     + detail_table(option, HEADERS))
        save_image(document(TITLE, body_html, snapshot), folder / PNG_NAME)
        save_exposure_table(option, folder / XLSX_NAME)
        subject, body = content(snapshot, values)
        message = EmailMessage(policy=policy.SMTP)
        message['To'], message['Subject'], message['X-Unsent'] = values['to'], subject, '1'
        if values['cc']:
            message['Cc'] = values['cc']
        alternatives = EmailMessage(policy=policy.SMTP)
        alternatives.set_content(body)
        pictures = ''.join(f'<h2>{title}</h2><img src="cid:{cid}" alt="{title}" width="1100" '
                           'style="display:block;width:100%;max-width:1600px;height:auto">'
                           for _, cid, title in IMAGES)
        html = '<html><body><p>' + escape(body).replace('\n', '<br>') + '</p>' + pictures + '</body></html>'
        alternatives.add_alternative(html, subtype='html')
        message.make_related()
        message['MIME-Version'] = '1.0'
        message.set_param('type', 'multipart/alternative')
        message.attach(alternatives)
        images = [(name, cid, (folder / name).read_bytes()) for name, cid, _ in IMAGES]
        for name, cid, raw in images:
            message.add_related(raw, maintype='image', subtype='png',
                                filename=name, cid=f'<{cid}>', disposition='inline')
        for name, _, raw in images:
            message.add_attachment(raw, maintype='image', subtype='png', filename=name)
        message.add_attachment((folder / XLSX_NAME).read_bytes(), maintype='application',
                               subtype=XLSX_SUBTYPE, filename=XLSX_NAME)
        (folder / '邮件草稿.eml').write_bytes(message.as_bytes())
        (folder / '邮件正文.txt').write_text(subject + '\n\n' + body, encoding='utf-8')
        atomic_json(folder / '邮件设置.json', values)
        atomic_json(folder / '统计记录.json', snapshot)
    except Exception:
        (folder / '导出未完成.txt').write_text('本次导出未完成，请勿使用部分结果。', encoding='utf-8')
        raise
    return folder


def mail_manifest(folder):
    folder = Path(folder).resolve(strict=True)
    if (folder / '导出未完成.txt').exists() or not all((folder / name).is_file() for name in REQUIRED):
        raise ReportError('纯个股任务产物不完整。')
    values = profile(json.loads((folder / '邮件设置.json').read_text(encoding='utf-8')), require_to=True)
    message = BytesParser(policy=policy.default).parsebytes((folder / '邮件草稿.eml').read_bytes())
    if (message.defects or message.get_all('Bcc')
            or any([addr for _, addr in getaddresses(message.get_all(field, []))] != addresses(values[field]) for field in ('to', 'cc'))):
        raise ReportError('纯个股草稿地址与独立设置不一致。')
    plain, html = message.get_body(('plain',)), message.get_body(('html',))
    parts = [part for part in message.walk() if not part.is_multipart() and part.get_filename()]
    expected = {(name, 'inline'): (f'<{cid}>', 'image/png') for name, cid, _ in IMAGES}
    expected.update({(name, 'attachment'): (None, 'image/png') for name, _, _ in IMAGES})
    expected[XLSX_NAME, 'attachment'] = (None, 'application/' + XLSX_SUBTYPE)
    part_keys = [(part.get_filename(), part.get_content_disposition()) for part in parts]
    if (plain is None or html is None or message.get_content_type() != 'multipart/mixed'
            or len(parts) != len(expected) or set(part_keys) != expected.keys()
            or any(f'src="cid:{cid}"' not in html.get_content() for _, cid, _ in IMAGES)):
        raise ReportError('纯个股草稿正文或附件无效。')
    attachments = {}
    for part, key in zip(parts, part_keys):
        path = folder / key[0]
        raw = part.get_payload(decode=True)
        if (part.get('Content-ID'), part.get_content_type()) != expected[key] or raw != path.read_bytes():
            raise ReportError(f'草稿附件 {path.name} 与本地文件或内容标识不一致。')
        attachments[path.name] = {'path': str(path), 'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
    for name, cid, _ in IMAGES:
        attachments[name].update(content_id=cid, content_type='image/png', also_attach=True)
    return {'delivery_key': hashlib.sha256(('swap-stocks|' + os.path.normcase(str(folder))).encode()).hexdigest(),
            'mail': {'to': addresses(values['to']), 'cc': addresses(values['cc']), 'bcc': [],
                     'subject': str(message['Subject']), 'body': plain.get_content(), 'html_body': html.get_content(),
                     'attachments': list(attachments.values())}}
