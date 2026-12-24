"""Local on-exchange ETF cash distributions. Keep raw records outside Git."""
from datetime import date
from hashlib import sha256
import json
from math import isfinite

from .app_settings import DEFAULT_OUTPUT, local_path
from .signals import ETF


def load(path):
    data = json.loads(local_path(path).read_text(encoding="utf-8-sig"))
    first, last = data["first"], data["last"]
    if date.fromisoformat(first) > date.fromisoformat(last):
        raise ValueError("分红覆盖区间错误")
    events, seen = [], set()
    for ex, record, code, rate in data["events"]:
        if (code not in ETF or (ex, code) in seen or not first <= ex <= last
                or date.fromisoformat(record) >= date.fromisoformat(ex)
                or type(rate) not in (float, int) or not isfinite(rate) or rate <= 0):
            raise ValueError("分红日期、代码或每份金额异常，或存在重复记录")
        seen.add((ex, code))
        events.append((ex, record, code, rate))
    if not events:
        raise ValueError("分红记录为空")
    return first, last, events


PATH = local_path(DEFAULT_OUTPUT / "etf_dividends.json")
try:
    FIRST, LAST, DISTRIBUTIONS = load(PATH)
    VERSION = "cash-v1-"+sha256(repr(DISTRIBUTIONS).encode()).hexdigest()[:12]
    STATUS = f"现金分红覆盖 {FIRST} 至 {LAST}"
except FileNotFoundError:
    FIRST, LAST, DISTRIBUTIONS = "", "", []
    STATUS = VERSION = "缺少 etf_dividends.json，未计分红"
except (ValueError, TypeError, KeyError, OSError) as exc:
    FIRST, LAST, DISTRIBUTIONS = "", "", []
    STATUS = VERSION = f"分红文件无效（{type(exc).__name__}），未计分红"


def for_root(root):
    """Prefer the selected market's own corporate actions. Never replace another run's data."""
    from types import SimpleNamespace
    path = local_path(root / "etf_dividends.json")
    if not path.is_file():
        return SimpleNamespace(FIRST=FIRST,LAST=LAST,DISTRIBUTIONS=DISTRIBUTIONS,
                               VERSION=VERSION,STATUS=STATUS,PATH=PATH)
    first,last,events = load(path)
    if any(not first <= ex <= last for ex,_,_,_ in events):
        raise ValueError("分红事件超出声明覆盖期")
    return SimpleNamespace(FIRST=first,LAST=last,DISTRIBUTIONS=events,PATH=path,
                           VERSION="cash-v1-"+sha256(repr(events).encode()).hexdigest()[:12],
                           STATUS=f"现金分红覆盖 {first} 至 {last}")
