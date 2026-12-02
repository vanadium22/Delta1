"""Linear OTC option exposure joined to its own daily P&L."""
from collections import defaultdict
from decimal import Decimal

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .downloads import OPTION_SHEETS
from .query import normalized
from .statistics import decimal_value, normalize_code
from .storage import ReportError

THRESHOLD = Decimal("500000")
HEADERS = ("标的代码", "标的", "总盈亏", "当日总盈亏", "总Delta", "Delta风险敞口")
RISK_FIELDS = ("标的代码", "标的", "交易簿", "Delta风险敞口", "总Delta")
PNL_FIELDS = ("标的", "交易簿", "总盈亏", "当日总盈亏")
TITLE = "场外期权 · Linear 敞口"
XLSX_NAME = "option_exposure.xlsx"
PNG_NAME = "option_exposure.png"
XLSX_SUBTYPE = "vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def report_rows(sheet, fields):
    rows = sheet.iter_rows(min_row=6, values_only=True)
    headers = tuple(str(value).strip() if value is not None else "" for value in next(rows, ()))
    for field in fields:
        if headers.count(field) != 1:
            raise ReportError(f"场外期权「{sheet.title}」缺少唯一的「{field}」列。")
    positions = [headers.index(field) for field in fields]
    for line, row in enumerate(rows, 7):
        values = [row[index] for index in positions]
        if any(value not in (None, "") for value in values):
            yield line, values


def read_exposure(path, day):
    workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        risk_sheet, pnl_sheet = OPTION_SHEETS
        if not all(sheet in workbook.sheetnames for sheet in OPTION_SHEETS):
            raise ReportError("场外期权日报缺少「风险监控」或「盈亏统计」。")
        pnl_by_label = defaultdict(list)
        for line, (name, book, total, daily) in report_rows(workbook[pnl_sheet], PNL_FIELDS):
            if normalized(name):
                pnl_by_label[normalized(name), normalized(book)].append((line, total, daily))

        selected, codes = [], set()
        for line, (raw_code, name, book, raw_exposure, raw_delta) in report_rows(workbook[risk_sheet], RISK_FIELDS):
            exposure = decimal_value(raw_exposure, f"场外期权风险监控第 {line} 行 Delta风险敞口")
            if abs(exposure) <= THRESHOLD:
                continue
            delta = decimal_value(raw_delta, f"场外期权风险监控第 {line} 行总Delta")
            if delta == 0:
                continue
            code = normalize_code(raw_code)
            if not code or not normalized(name) or code in codes:
                raise ReportError(f"场外期权风险监控第 {line} 行标的代码重复或标识缺失。")
            codes.add(code)
            matches = pnl_by_label.get((normalized(name), normalized(book)), ())
            if len(matches) != 1:
                raise ReportError(f"场外期权风险监控第 {line} 行 {code} 在盈亏统计中找到 {len(matches)} 个同标的同交易簿行。")
            pnl_line, raw_total, raw_daily = matches[0]
            total = decimal_value(raw_total, f"场外期权盈亏统计第 {pnl_line} 行总盈亏")
            daily = decimal_value(raw_daily, f"场外期权盈亏统计第 {pnl_line} 行当日总盈亏")
            selected.append((code, str(name).strip(), total, daily, delta, exposure))
    finally:
        workbook.close()

    selected.sort(key=lambda row: (-abs(row[5]), row[0]))
    return {
        "date": day, "count": len(selected), "threshold": str(THRESHOLD),
        "rows": [[*row[:2], *map(str, row[2:])] for row in selected],
        **{field: str(sum((row[index] for row in selected), Decimal(0)))
           for field, index in (("total", 2), ("daily", 3), ("net", 5))},
    }


def save_exposure_table(exposure, path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "场外期权敞口"
    sheet.merge_cells("A1:F1")
    sheet["A1"] = f"{TITLE}   {exposure['date']}"
    sheet["A1"].font = Font(bold=True, size=15, color="FFFFFF")
    sheet["A1"].fill = PatternFill("solid", fgColor="185B59")
    sheet.row_dimensions[1].height = 25
    sheet.merge_cells("A2:F2")
    sheet["A2"] = f"|Delta风险敞口| > {THRESHOLD:,.0f} 元，且总Delta ≠ 0。总Delta 沿用源单位。"
    sheet.append(HEADERS)
    for row in exposure["rows"]:
        sheet.append([*row[:2], *(Decimal(value) for value in row[2:])])
        for cell in sheet[sheet.max_row][:2]:
            cell.data_type = "s"
    sheet.auto_filter.ref = f"A3:F{sheet.max_row}"
    sheet.append(["观察项合计", f"{exposure['count']} 项",
                  Decimal(exposure["total"]), Decimal(exposure["daily"]), "—", Decimal(exposure["net"])])
    for cells in sheet.iter_rows(min_row=4, min_col=3, max_col=6):
        for cell in cells:
            cell.number_format = "#,##0.00;[Red]-#,##0.00;0.00"
            cell.alignment = Alignment(horizontal="right")
    for line, color in ((3, "E8EEF5"), (sheet.max_row, "FFE4A3")):
        for cell in sheet[line]:
            cell.fill = PatternFill("solid", fgColor=color)
            cell.font = Font(bold=True, color="18324C")
    for col, width in enumerate((18, 32, 19, 19, 20, 22), 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.freeze_panes = "C4"
    workbook.save(path)
