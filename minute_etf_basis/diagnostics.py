"""Local, bounded diagnostics. Never serialize user input, credentials or frames."""
from collections import deque
from datetime import datetime
import json
from pathlib import Path
import threading
import traceback
import zipfile

from .app_settings import local_path, output_directory

_records = deque(maxlen=2000)
_lock = threading.Lock()
_home = None
_debug = False


def configure(settings):
    global _home, _debug
    _home = local_path(settings.home/"diagnostics")
    _debug = settings.data.get("debug", False)


def log(area, event, *, error=None, detail=False, **counts):
    if detail and not _debug:
        return
    record = dict(时间=datetime.now().isoformat(timespec="seconds"), 模块=area,
                  级别="ERROR" if error else "DEBUG" if detail else "INFO", 事件=event)
    record.update(counts)
    if error:
        # Only known categories, never raw exceptions from SDKs, files or databases.
        causes = ("交易日链不连续", "分钟网格", "四档行情", "区间无交易日", "没有本地分区",
                  "预热", "日期", "估值", "到期未清", "缺报价", "可用份额", "持仓",
                  "未找到", "复算", "模型权限", "超时", "缺少 CodeBuddy SDK", "行情已有变化")
        record["原因类别"] = next((v for v in causes if v in str(error)), "请结合界面提示和调用位置核对")
        record.update(类型=type(error).__name__, 调用位置=[
            f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(error.__traceback__)[-10:]])
    with _lock:
        _records.append(record)
        if _home is None:
            return
        try:
            folder = local_path(_home)
            folder.mkdir(parents=True, exist_ok=True)
            path = local_path(folder/"events.jsonl")
            if path.exists() and path.stat().st_size >= 2_000_000:
                path.replace(local_path(folder/"previous.jsonl"))
            with path.open("a", encoding="utf8") as fp:
                fp.write(json.dumps(record, ensure_ascii=False)+"\n")
        except (OSError, ValueError):
            pass


def read(area="", level=""):
    with _lock:
        return [r for r in _records if (not area or area == r["模块"]) and (not level or level == r["级别"])]


def export(path, items):
    path = local_path(path)
    output_directory(path.parent)
    if path.suffix.lower() != ".zip":
        raise ValueError("请选择 zip 文件")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("events.json", json.dumps(items, ensure_ascii=False, indent=2).encode("utf8"))
        z.write(Path(__file__).with_name("APP_RELEASE.json"), "APP_RELEASE.json")


def inspect_indexes(payloads):
    """Inspect monthly summaries only. Never treat an index as actual price data."""
    from datetime import date
    from .basis import PRODUCTS
    days = {}
    for payload in payloads:
        for day, row in payload["days"].items():
            date.fromisoformat(day)
            date.fromisoformat(row["anchor_date"])
            if day in days:
                raise ValueError(f"月度索引交易日重复 {day}")
            days[day] = row
    if not days:
        raise ValueError("没有可核对的月度索引")
    dates = sorted(days)
    gaps = [b for a, b in zip(dates, dates[1:]) if days[b]["anchor_date"] != a]
    missing = {}
    for day in dates:
        refs = days[day].get("reference", {})
        absent = [p for p in PRODUCTS if not (float(refs.get(p, {}).get("etf_unit_nav") or 0) > 0)]
        if absent:
            missing[day] = absent
    stats = dict(首日=dates[0], 末日=dates[-1], 交易日数=len(days),
                 完整日=sum(r.get("complete") is True for r in days.values()),
                 日期断点=gaps, 缺净值或无记录=missing,
                 指数基差有效行=sum(r["valid_basis_rows"]["index_basis_points"] for r in days.values()),
                 ETF基差有效行=sum(r["valid_basis_rows"]["etf_basis_points"] for r in days.values()))
    log("行情", "月度索引摘要，未经 Parquet 明细复核", **stats)
    return stats
