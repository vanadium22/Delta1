"""Single public signal contract for strategy producers and the desktop importer."""
from datetime import date, datetime, time
from pathlib import Path
import math
import re

import pandas as pd

from .app_settings import local_path, output_directory
from .basis import PRODUCTS, minute_labels

COLUMNS = "日期 交易组 标的 方向 数量 开始 结束 算法 参与率".split()
ETF = {pair[1][:6]: root for root, pair in PRODUCTS.items()}
TIMES = tuple(t.strftime("%H:%M") for t in minute_labels(date(2026, 1, 5)))
EXAMPLE = Path(__file__).with_name("signals_v1.csv")


def minute(value):
    if isinstance(value, (time, datetime)):
        if value.second or value.microsecond:
            raise ValueError("时间须为整分钟")
        value = value.strftime("%H:%M")
    if value not in TIMES:
        raise ValueError("开始和结束须为交易分钟 HH:MM")
    return value


def ratio(value):
    raw = str(value).strip()
    result = float(raw.removesuffix("%")) / (100 if raw.endswith("%") else 1)
    if not 0 <= result <= 1:
        raise ValueError("参与率应为 0% 至 100%")
    return result


def symbol(value):
    code = str(value).strip().upper()
    if code.removesuffix(".SH") in ETF:
        return code.removesuffix(".SH")
    code = code.removesuffix(".CFE")
    if not re.fullmatch(r"(IF|IC|IH|IM)(0[0-3]|[0-9]{2}(0[1-9]|1[0-2]))", code):
        raise ValueError("无效标的，请使用 ETF 代码、连续档位或实际合约")
    return code


def normalize_signals(source):
    """Return canonical text dates/times, padded group IDs and fractional rates."""
    if isinstance(source, pd.DataFrame):
        frame = source
    else:
        path = local_path(source)
        if path.suffix.lower() == ".xlsx":
            frame = pd.read_excel(path, dtype=object, engine="openpyxl")
        elif path.suffix.lower() == ".csv":
            frame = pd.read_csv(path, encoding="utf-8-sig", dtype=str)
        else:
            raise ValueError("请使用 .xlsx 或 UTF-8 CSV")
    if list(frame.columns) != COLUMNS or frame.empty:
        raise ValueError("请按模板填写至少一条指令，表头依次为 " + "、".join(COLUMNS))
    rows, seen = [], set()
    for line, row in enumerate(frame.itertuples(index=False, name=None), 2):
        day, group, code, side, qty, start, end, algo, rate = row
        try:
            if isinstance(day, datetime):
                day = day.date()
            day = date.fromisoformat(str(day)).isoformat()
            if isinstance(group, float) and group.is_integer():
                group = int(group)
            group = str(group).strip()
            if not re.fullmatch("[0-9]{1,3}", group):
                raise ValueError("交易组须为 000 至 999")
            group = group.zfill(3)
            code = symbol(code)
            if (day, group, code) in seen:
                raise ValueError("同日同组标的重复，请另分交易组")
            seen.add((day, group, code))
            valid = ("买入", "卖出") if code in ETF else ("买开", "卖开", "买平", "卖平")
            if side not in valid:
                raise ValueError("方向须为 " + "、".join(valid))
            qty = float(qty)
            if not math.isfinite(qty) or qty <= 0 or not qty.is_integer():
                raise ValueError("数量须为正整数，期货填手数，ETF 填份额")
            start, end = minute(start), minute(end)
            if end < start:
                raise ValueError("结束早于开始")
            if algo == "TWAP":
                if not pd.isna(rate) and rate not in ("", "—"):
                    raise ValueError("TWAP 的参与率请留空")
                rate = None
            elif algo == "GPercent":
                rate = ratio(rate)
            else:
                raise ValueError("算法须为 TWAP 或 GPercent")
            rows.append([day, group, code, side, int(qty), start, end, algo, rate])
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"指令第 {line} 行有误，{exc}") from exc
    return pd.DataFrame(rows, columns=COLUMNS).sort_values("日期", kind="stable", ignore_index=True)


def write_signals(frame, destination):
    """Default strategy output. Validate before writing, including duplicate checks."""
    path = local_path(destination)
    if path == EXAMPLE:
        raise ValueError("请选择其他位置保留标准模板")
    if path.suffix.lower() != ".csv":
        raise ValueError("标准信号输出使用 .csv")
    output_directory(path.parent)
    normalized = normalize_signals(frame)
    normalized.to_csv(path, index=False, encoding="utf-8-sig")
    return path
