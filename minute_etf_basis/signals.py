"""Single public signal contract for strategy producers and the desktop importer."""
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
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
    try:
        result = float(Decimal(raw.removesuffix("%")) / (100 if raw.endswith("%") else 1))
    except InvalidOperation as exc:
        raise ValueError("参与率格式无效") from exc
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


def read_table(source):
    path = local_path(source)
    if path.suffix.lower() == ".xlsx":
        frame = pd.read_excel(path, keep_default_na=False, dtype=object, engine="openpyxl")
    elif path.suffix.lower() == ".csv":
        frame = pd.read_csv(path, keep_default_na=False, encoding="utf-8-sig", dtype=str)
    else:
        raise ValueError("请使用 .xlsx 或 UTF-8 CSV")

    return frame


def normalize_signals(source):
    """Return canonical text dates/times, padded group IDs and fractional rates."""
    if isinstance(source, pd.DataFrame):
        frame = source
    else:
        frame = read_table(source)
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


INTENT_COLUMNS = "日期 时间 期货 ETF 信号".split()


def normalize_intents(frame):
    if list(frame.columns[:5]) != INTENT_COLUMNS or frame.empty or not frame.columns.is_unique:
        raise ValueError("初步信号须含日期、时间、期货、ETF、信号五列及至少一行")
    data = frame.copy()
    data["日期"] = data.日期.map(lambda d: date.fromisoformat(str(
        d.date() if isinstance(d, datetime) else d)).isoformat())
    data["时间"] = data.时间.map(minute)
    pair = str(data.期货.iloc[0])
    if (pair[:2] not in PRODUCTS or not data.期货.astype(str).str.fullmatch(pair[:2]+r"(?:0[0-3]|[0-9]{2}(?:0[1-9]|1[0-2]))").all()
            or not data.ETF.astype(str).eq(PRODUCTS[pair[:2]][1][:6]).all()):
        raise ValueError("每次仅接受同品种 00–03 或实际合约与匹配的 ETF")
    data["期货"] = data.期货.astype(str)
    data["ETF"] = data.ETF.astype(str)
    raw = data.信号.replace({"": None, "NaN": None, "nan": None})
    values = pd.to_numeric(raw, errors="coerce")
    if (raw.notna() & ~values.isin([-1, 0, 1])).any():
        raise ValueError("初步信号只允许 -1、0、1 或空值")
    data["信号"] = values.astype(float)
    for col in ("目标仓位", "本次比例", "分配比例", "预期收益"):
        if col in data:
            data[col] = pd.to_numeric(data[col].replace("", None), errors="raise")
            if col != "预期收益" and not data[col].dropna().between(0, 1).all():
                raise ValueError(f"{col} 应为 0 至 1 的小数")
    if data.duplicated(["日期", "时间", "期货"]).any():
        raise ValueError("同一决策分钟合约不能重复")
    return data.sort_values(["日期", "时间"], ignore_index=True)


def replay_inputs(source):
    """Accept optional explicit cancellation times without changing the v1 producer."""
    frame = source if isinstance(source, pd.DataFrame) else read_table(source)
    if list(frame) != COLUMNS + ["撤单分钟"]:
        return normalize_signals(frame)
    data = normalize_signals(frame[COLUMNS])
    times = []
    for day, start, cancel in frame[["日期", "开始", "撤单分钟"]].itertuples(index=False, name=None):
        day = day.date() if isinstance(day, datetime) else date.fromisoformat(str(day))
        t = "" if pd.isna(cancel) or cancel == "" else minute(cancel)
        if t and t < minute(start):
            raise ValueError("撤单分钟早于委托开始")
        times.append((day, t))
    data["撤单分钟"] = [t for _, t in sorted(times, key=lambda pair: pair[0])]
    return data


def read_inputs(paths):
    frames = [read_table(p) for p in paths]
    columns = list(frames[0])
    if any(list(f) != columns or f.empty for f in frames):
        raise ValueError("请分别导入同一种格式的非空文件")
    data = pd.concat(frames, ignore_index=True)
    if columns[:5] == INTENT_COLUMNS:
        return "初步信号", normalize_intents(data)
    return "指令", replay_inputs(data)
