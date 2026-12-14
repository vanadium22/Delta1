"""Read data-only portfolio inputs from explicitly uploaded Excel files."""

from contextlib import contextmanager
from datetime import date, datetime
from io import BytesIO, StringIO
from math import fsum, isfinite
from pathlib import PurePosixPath
import re
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook


KINDS = {
    "weights": ("symbol", "weight"),
    "blacklist": ("symbol",),
    "holdings": ("symbol", "quantity"),
    "trades": ("symbol", "date", "trade_id", "side", "quantity"),
}
LABELS = {
    "symbol": "证券代码", "weight": "权重", "name": "证券简称", "date": "业务日期",
    "index": "指数代码", "quantity": "股数", "price": "成交价", "fee": "费用",
    "side": "方向", "trade_id": "成交编号", "reason": "原因",
    "booking_date": "发生日期", "ledger_id": "流水号", "operation": "发生业务", "status": "流水状态",
    "amount": "成交金额", "cash_amount": "发生金额", "market": "交易市场", "entity": "组合编号",
}
ALIASES = {
    "symbol": ("证券代码", "标的代码", "股票代码", "成分券代码", "成分股代码", "成份券代码",
               "成份股代码", "代码", "wind代码", "windcode", "symbol", "constituentcode",
               "成分券代码constituentcode", "成分股代码constituentcode", "sinfowindcode"),
    "name": ("证券简称", "标的名称", "股票简称", "证券名称", "简称", "成分券名称",
             "成分券简称", "成分股名称", "成分券名称constituentname", "name", "constituentname"),
    "weight": ("权重", "权重weight", "指数权重", "成分权重", "weight", "weightpct", "i_weight"),
    "index": ("指数代码", "指数代码indexcode", "indexcode", "index"),
    "date": ("日期", "日期date", "权重日期", "生效日期", "持仓日期", "快照日期",
             "交易日期", "成交日期", "成交时间", "业务日期", "date", "tradedate"),
    "quantity": ("建仓股数", "持仓股数", "当前持仓", "持仓数量", "建仓数量", "持仓", "股份余额",
                 "证券数量", "成交数量", "成交股数", "发生数量", "数量", "股数", "quantity", "qty"),
    "price": ("成交价", "成交价格", "成交均价", "建仓价", "建仓价格", "开仓价", "价格", "price"),
    "side": ("买卖方向", "成交方向", "委托方向", "操作", "买卖", "方向", "side"),
    "trade_id": ("成交编号", "成交序号", "成交单号", "成交合同号", "tradeid", "dealid"),
    "fee": ("费用", "手续费合计", "交易费用", "手续费", "fee"),
    "reason": ("限买原因", "确认原因", "风控说明", "原因", "备注", "reason"),
    "booking_date": ("发生日期",), "ledger_id": ("流水号",), "operation": ("发生业务",),
    "status": ("流水状态",), "amount": ("成交金额",), "cash_amount": ("发生金额",),
    "market": ("交易市场",), "entity": ("组合编号",),
}
SHEET_LIMIT = 30_000
COLUMN_LIMIT = 512
BUY_SELL_OPERATIONS = {"证券买入", "证券卖出", "股票买入", "股票卖出", "基金买入", "基金卖出",
                       "ETF买入", "ETF卖出"}
NATIVE_FEES = ("实际交易费", "交易费", "印花税", "过户费", "佣金", "经手费", "证管费",
               "其他费", "结算费", "交割费", "结算风险金", "全额过户费")
HEAD_LABELS = {"合计", "总计", "total", "小计"}
EXCHANGES = {"上交所A": "SH", "沪A": "SH", "上海A股": "SH", "上海": "SH", "上交所": "SH", "上海证券交易所": "SH",
             "SH": "SH", "深交所A": "SZ", "深A": "SZ", "深圳A股": "SZ", "深圳": "SZ", "深交所": "SZ",
             "深圳证券交易所": "SZ", "SZ": "SZ"}


def normalize_header(value):
    return re.sub(r"[\s_./%％()（）【】\[\]-]", "", str(value or "").casefold())


HEADERS = {
    normalize_header(alias): key for key, aliases in ALIASES.items() for alias in aliases
}
HEADERS.update({"建仓股数股": "quantity", "股数股": "quantity", "持仓股数股": "quantity",
                "成交股数股": "quantity", "成交数量股": "quantity", "持仓数量股": "quantity"})
HEADERS.update({normalize_header(name): name for name in NATIVE_FEES})
LABELS.update({name: name for name in NATIVE_FEES})


def symbol(value, *, benchmark=False):
    if isinstance(value, bool) or value is None:
        raise ValueError("证券代码为空或无效")
    if isinstance(value, (float, int)):
        if not isfinite(value) or value < 0 or not float(value).is_integer():
            raise ValueError("证券代码必须是整数或证券代码文本")
        value = str(int(value))
    code = re.sub(r"\s+", "", str(value)).upper()
    prefix = re.fullmatch(r"(SH|SZ)(\d{6})", code)
    if prefix:
        code = f"{prefix[2]}.{prefix[1]}"
    code = code.replace(".XSHG", ".SH").replace(".XSHE", ".SZ")
    if re.fullmatch(r"\d{1,6}", code):
        code = code.zfill(6)
        if code.startswith(("5", "6", "9")) or (benchmark and code.startswith("000")):
            return f"{code}.SH"
        if code.startswith(("0", "1", "2", "3")):
            return f"{code}.SZ"
        raise ValueError("无法识别交易所，请使用代码后缀 .SH 或 .SZ")
    if benchmark and code == "000300.CSI":
        return "000300.SH"
    if not re.fullmatch(r"\d{6}\.(SH|SZ" + (r"|CSI" if benchmark else "") + r")", code):
        raise ValueError("证券代码格式应为 600000.SH 或 000001.SZ")
    return code


def iso_day(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value or "").strip().replace("/", "-").replace(".", "-")
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}(?:[T ]\d{1,2}:\d{2}.*)?", text):
        parts = re.split(r"[-T ]", text)[:3]
        return date(*map(int, parts)).isoformat()
    raise ValueError("日期应为有效的 YYYY-MM-DD 或 YYYYMMDD")


def number(value, label, *, integer=False, positive=False):
    if isinstance(value, bool):
        raise ValueError(f"{label}应为数字")
    try:
        parsed = float(str(value).strip().replace(",", ""))
    except (TypeError, ValueError):
        raise ValueError(f"{label}应为数字") from None
    if not isfinite(parsed) or parsed < 0 or parsed > 1e15 or positive and parsed <= 0:
        raise ValueError(f"{label}超出有效范围")
    if integer and not parsed.is_integer():
        raise ValueError(f"{label}必须是整股")
    return int(parsed) if integer else parsed


def side(value):
    direction = str(value or "").strip().upper()
    if direction in ("买", "买入", "证券买入", "股票买入", "基金买入", "ETF买入", "B", "BUY"):
        return "buy"
    if direction in ("卖", "卖出", "证券卖出", "股票卖出", "基金卖出", "ETF卖出", "S", "SELL"):
        return "sell"
    raise ValueError("方向应为买入或卖出")


@contextmanager
def workbook(data, name):
    suffix = PurePosixPath(name.replace("\\", "/")).suffix.lower()
    if suffix == ".xlsx":
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 2500 or sum(entry.file_size for entry in members) > 80 * 1024 * 1024:
                raise ValueError("Excel 解压体积过大，请只保留需要的工作表")
        book = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            yield book.sheetnames, lambda name: xlsx_rows(book[name])
        finally:
            book.close()
    elif suffix == ".xls":
        try:
            import xlrd
        except ImportError:
            raise ValueError("读取 .xls 需要 xlrd。也可另存为 .xlsx 后导入。") from None
        book = xlrd.open_workbook(file_contents=data, on_demand=True, logfile=StringIO())
        try:
            yield book.sheet_names(), lambda name: xls_rows(book, name, xlrd)
        finally:
            book.release_resources()
    else:
        raise ValueError("请选择 .xlsx 或 .xls 文件")


def xlsx_rows(sheet):
    if (sheet.max_row or 0) > SHEET_LIMIT or (sheet.max_column or 0) > COLUMN_LIMIT:
        raise ValueError("工作表尺寸过大，请只保留所需数据区域")
    for i, row in enumerate(sheet.iter_rows(max_col=min(sheet.max_column or COLUMN_LIMIT, COLUMN_LIMIT)), 1):
        if i > SHEET_LIMIT:
            raise ValueError("工作表超出 30,000 行")
        yield tuple((cell.value, cell.number_format and "%" in cell.number_format, cell.data_type == "f")
                    for cell in row)


def xls_rows(book, name, xlrd):
    sheet = book.sheet_by_name(name)
    if sheet.nrows > SHEET_LIMIT or sheet.ncols > COLUMN_LIMIT:
        raise ValueError("工作表尺寸过大，请只保留所需数据区域")
    for row in sheet.get_rows():
        yield tuple((xlrd.xldate_as_datetime(c.value, book.datemode) if c.ctype == xlrd.XL_CELL_DATE
                     else c.value, False, False) for c in row)


def column_map(row):
    columns = {}
    for i, (value, _, _) in enumerate(row):
        label = normalize_header(value)
        key = HEADERS.get(label)
        if key:
            columns.setdefault(key, i)
    return columns


def inspect_sheet(rows, kind, opening=False):
    required = set(KINDS[kind])
    recognized = set()
    for i, header in enumerate(rows, 1):
        columns = column_map(header)
        if opening:
            for column, (value, _, _) in enumerate(header):
                label = normalize_header(value)
                if label == "3亿市值对应股数":
                    columns["quantity"] = column
                elif label == "1亿市值对应股数":
                    columns["plan_base"] = column
        found = set(columns)
        if "booking_date" in found:
            found.add("date")
        if "ledger_id" in found:
            found.add("trade_id")
        if "operation" in found:
            found.add("side")
        table = None
        if set(KINDS["trades"]) <= found:
            table = "trades"
        elif {"symbol", "quantity", "entity", "market", "date"} <= found:
            table = "holdings"
        if table and kind != table:
            recognized.add(table)
            continue
        if required <= found:
            return (i, header, columns), recognized
    return None, recognized


def weight_value(value, formatted):
    percent = isinstance(value, str) and value.strip().endswith(("%", "％"))
    raw = number(value.strip()[:-1] if percent else value, "权重", positive=True)
    return (raw / 100, "fraction") if percent else (raw, "fraction" if formatted else None)


def normalize_weights(rows, selected, percent_header):
    if selected not in ("auto", "percent", "fraction"):
        raise ValueError("权重单位无效")
    total_raw = sum(row["weight_raw"] for row in rows)
    if selected == "auto":
        selected = "fraction" if 0.98 <= total_raw <= 1.02 else "percent"
        if percent_header and not any(row["weight_format"] for row in rows):
            selected = "percent"
    for row in rows:
        mode = row.pop("weight_format") or selected
        row["weight"] = row.pop("weight_raw") / (100 if mode == "percent" else 1)
    total = sum(row["weight"] for row in rows)
    if not 0.98 <= total <= 1.02 or any(row["weight"] > 1 for row in rows):
        raise ValueError(f"权重合计为 {total:.4%}，应接近 100%。请核对单位并导入完整权重表。")
    return total


def row_values(kind, columns, row, *, line=0):
    def get(key, default=None):
        i = columns.get(key)
        if i is None or i >= len(row):
            return default
        value, _, formula = row[i]
        if formula:
            base = columns.get("plan_base")
            if key == "quantity" and base is not None and base < len(row):
                from openpyxl.utils import get_column_letter
                reference = get_column_letter(base + 1)
                base_value, _, base_formula = row[base]
                if value == f"={reference}{line}*3" and not base_formula:
                    return number(base_value, "1亿市值对应股数", integer=True) * 3
            raise ValueError(f"{LABELS[key]}为 Excel 公式，请粘贴为值后导入")
        return default if value is None or isinstance(value, str) and not value.strip() else value

    native_trade = kind == "trades" and "operation" in columns
    native_holding = kind == "holdings" and {"entity", "market"} <= columns.keys()
    code = get("symbol")
    day = get("date") or (get("booking_date") if kind == "trades" else None)
    if isinstance(code, str) and code.strip().casefold() in HEAD_LABELS:
        return None
    if not code and not day and (native_trade or native_holding):
        return None
    if native_trade:
        operation = str(get("operation", "")).strip().upper()
        if operation and operation not in BUY_SELL_OPERATIONS:
            return {"skip": "非证券成交"}
        if get("status") and str(get("status")).strip() not in {"正常", "有效", "已成交", "已复核", "已确认"}:
            return {"skip": "非有效状态"}
    if code is None:
        if any(i < len(row) and row[i][0] not in (None, "") for i in columns.values()):
            raise ValueError("存在业务字段但证券代码为空")
        return None
    market = str(get("market", "")).strip().upper()
    exchange = EXCHANGES.get(market)
    if market and (native_trade or native_holding) and not exchange:
        return {"skip": "非沪深 A 股市场"}
    result = {"symbol": symbol(code)}
    if exchange and result["symbol"].split(".")[-1] != exchange:
        raise ValueError("证券代码与交易市场不一致")
    name = get("name")
    if name:
        result["name"] = str(name).strip()[:60]
    if day is not None:
        result["date"] = iso_day(day)
    if kind == "weights":
        result["weight_raw"], result["weight_format"] = weight_value(
            get("weight"), row[columns["weight"]][1] if columns["weight"] < len(row) else False)
        code = get("index")
        if code is not None:
            result["index"] = symbol(code, benchmark=True)
    elif kind in ("holdings", "trades"):
        shares = get("quantity")
        if native_trade and isinstance(shares, (str, int, float)) and str(shares).strip().startswith("-"):
            shares = str(shares).strip()[1:]
        result["quantity"] = number(shares, "股数", integer=True, positive=kind == "trades")
        if (native_trade or native_holding) and get("entity") is not None:
            result["_entity"] = str(get("entity")).strip()
        price = get("price")
        if price is not None:
            parsed_price = number(price, "成交价", positive=kind != "trades")
            if parsed_price > 0:
                result["price"] = parsed_price
        if kind == "trades":
            trade_id = get("trade_id") or get("ledger_id")
            if not day or trade_id is None:
                raise ValueError("成交日期及成交编号不能为空")
            result["trade_id"] = str(int(trade_id) if isinstance(trade_id, float) and trade_id.is_integer()
                                     else trade_id).strip()[:100]
            if not result["trade_id"]:
                raise ValueError("成交编号不能为空")
            result["side"] = side(get("side") or get("operation"))
            if native_trade:
                if operation and side(operation) != result["side"]:
                    raise ValueError("发生业务与委托方向不一致")
                result.update(native_trade_facts(get, result["side"], result["quantity"]))
            else:
                result["fee"] = number(get("fee", 0), "费用")
    elif kind == "blacklist":
        result["reason"] = str(get("reason", ""))[:120]
    return result


def native_trade_facts(get, direction, shares):
    def magnitude(value, label):
        return number(str(value or 0).strip().removeprefix("-"), label)

    gross = magnitude(get("amount"), "成交金额")
    net = get("cash_amount")
    if gross and net not in (None, "", 0):
        cash = magnitude(net, "发生金额")
        implied_fee = gross - cash if direction == "sell" else cash - gross
        if implied_fee >= -0.015:
            return {"price": gross / shares, "fee": round(max(0, implied_fee), 8)}
    components = fsum(magnitude(get(name), name) for name in NATIVE_FEES
                      if name not in {"实际交易费", "交易费", "全额过户费"})
    explicit = get("fee")
    fee = magnitude(explicit, "费用") if explicit is not None else max(
        components, magnitude(get("实际交易费"), "实际交易费"), magnitude(get("交易费"), "交易费")
    )
    return {"price": gross / shares, "fee": fee} if gross else {"fee": fee}


def preview(data, filename, kind, sheet="", unit="auto", *, opening=False):
    if kind not in KINDS:
        raise ValueError("请选择导入类型")
    with workbook(data, filename) as (names, read):
        matches = []
        recognized, unreadable = set(), []
        for name in names[:60]:
            try:
                result, detected = inspect_sheet(read(name), kind, opening)
            except ValueError as error:
                if name == sheet:
                    raise
                unreadable.append(error)
                continue
            recognized.update(detected)
            if result:
                matches.append((name, result))
        if not matches:
            if len(unreadable) == len(names[:60]) and unreadable:
                raise unreadable[0]
            if recognized == {"holdings"}:
                raise ValueError("这份表是实盘持仓，请用「导入持仓」上传。")
            if recognized == {"trades"}:
                raise ValueError("这份表是实盘流水，请用「导入流水」上传。")
            required = "、".join(LABELS[key] for key in KINDS[kind])
            raise ValueError(f"找不到当前导入类型的表头。请核对工作表是否包含 {required}。")
        selected = next((entry for entry in matches if entry[0] == sheet), None) if sheet else matches[0]
        if selected is None:
            raise ValueError("所选工作表的表头不符合此导入类型")
        name, (header_line, header, columns) = selected
        records, warnings, errors = [], [], []
        seen, entities, skipped = {}, set(), {}
        duplicates = rows_read = failed = 0
        for line, row in enumerate(read(name), 1):
            if line <= header_line:
                continue
            try:
                item = row_values(kind, columns, row, line=line)
                if item is None:
                    continue
                if "skip" in item:
                    reason = item["skip"]
                    skipped[reason] = skipped.get(reason, 0) + 1
                    continue
                entity = item.pop("_entity", None)
                if entity:
                    entities.add(entity)
                rows_read += 1
                key = ((item["date"], item["trade_id"]) if kind == "trades" else item["symbol"])
                if key in seen:
                    duplicates += 1
                    if kind == "trades" and "operation" in columns and item == seen[key]:
                        skipped["重复成交"] = skipped.get("重复成交", 0) + 1
                        continue
                    if kind == "holdings" and {"entity", "market"} <= columns.keys() and item["date"] == seen[key]["date"]:
                        seen[key]["quantity"] += item["quantity"]
                        seen[key].pop("price", None)
                        continue
                    if kind != "blacklist":
                        raise ValueError("业务主键重复，请先核对")
                    continue
                seen[key] = item
                records.append(item)
            except ValueError as error:
                failed += 1
                if len(errors) < 12:
                    errors.append(f"第 {line} 行：{error}")
        if duplicates and kind == "blacklist":
            warnings.append(f"{duplicates} 条重复证券代码已合并")
        if duplicates and kind == "holdings" and {"entity", "market"} <= columns.keys():
            warnings.append(f"{duplicates} 条同券分账户持仓已按股数合并")
        if len(entities) > 1:
            errors.append("一个篮子只导入一个组合，请按组合分别导出")
        if skipped:
            warnings.append("已跳过" + "、".join(f"{count} 行{reason}" for reason, count in skipped.items()))
        if not records and not failed and kind not in ("blacklist", "trades"):
            errors.append("没有读到有效数据")
        if not records and not failed and kind == "blacklist":
            warnings.append("这是空黑名单，生效日期起会解除本项目此前的限买名单")
        if not records and not failed and kind == "trades":
            warnings.append("本表没有证券成交，当日按无交易处理")
        dates = sorted({row["date"] for row in records if "date" in row})
        indices = sorted({row["index"] for row in records if "index" in row})
        if kind in ("weights", "holdings") and len(dates) > 1:
            errors.append("同一批权重或持仓应对应单一业务日期")
        if len(indices) > 1:
            errors.append("同一批权重只能包含一个指数")
        total = None
        if kind == "weights" and records and not errors:
            try:
                total = normalize_weights(records, unit, any(mark in str(header[columns["weight"]][0]) for mark in "%％"))
            except ValueError as error:
                errors.append(str(error))
        if kind == "trades":
            missing = sum("price" not in row for row in records)
            if missing:
                warnings.append(f"{missing} 笔缺成交价，将采用可用收盘价计算")
        return {"records": records, "sheet": name, "sheets": [item[0] for item in matches], "header_line": header_line,
                "headers": {LABELS[k]: str(header[v][0]) for k, v in columns.items() if k != "plan_base"},
                "errors": errors, "warnings": warnings, "failed": failed, "rows_read": rows_read,
                "date": dates[0] if len(dates) == 1 else "", "index": indices[0] if len(indices) == 1 else "",
                "weight_total": total}


def template(kind):
    headers = {
        "weights": ["指数代码", "权重日期", "证券代码", "证券简称", "权重(%)"],
        "blacklist": ["证券代码", "证券简称", "限买原因"],
        "holdings": ["持仓日期", "证券代码", "证券简称", "持仓股数"],
        "trades": ["成交日期", "成交编号", "证券代码", "方向", "成交股数", "成交价", "费用"],
    }
    if kind not in headers:
        raise ValueError("没有对应模板")
    book = Workbook()
    sheet = book.active
    sheet.title = "导入"
    sheet.append(headers[kind])
    buffer = BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()
