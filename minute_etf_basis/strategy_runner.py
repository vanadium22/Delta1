"""Trusted, self-contained local strategies. Only five-column intentions are cached."""
from datetime import date
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

import numpy as np
import pandas as pd

from .app_settings import local_path, output_directory
from .liquidity import history_start
from .research import read_minutes
from .signals import TIMES, normalize_intents
from .strategy import BatchStrategy, run_intents
from .sessions import interval_info, resolve
from .diagnostics import log


DIRECTORY = Path(__file__).with_name("strategy")
BATCH = {"04_双向分位_分批"}


def available():
    folder = local_path(DIRECTORY)
    return sorted(p.stem for p in folder.glob("*.py")
                  if not p.name.startswith("_") and local_path(p).is_file())


def _generate(path, source, front, config):
    # Compile the exact bytes fingerprinted below, even after same-second edits.
    module = ModuleType(path.stem)
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    if not callable(getattr(module, "generate", None)):
        raise ValueError("策略须提供 generate(front, config)")
    return normalize_intents(module.generate(front, config))


def _key(name, source, first, last, config, front):
    spec = [name, str(first), str(last), vars(config), pd.__version__, np.__version__,
            list(front), list(map(str, front.dtypes))]
    digest = sha256(json.dumps(spec, sort_keys=True).encode())
    digest.update(sha256(source).digest())
    for shared in ("strategy_runner.py", "strategy.py", "signals.py", "basis.py", "liquidity.py", "research.py"):
        digest.update(sha256(local_path(Path(__file__).with_name(shared)).read_bytes()).digest())
    digest.update(pd.util.hash_pandas_object(front, index=True).values.tobytes())
    return digest.hexdigest()


def _read(path, checksum):
    try:
        payload = path.read_bytes()
        if sha256(payload).hexdigest() == checksum.read_text(encoding="ascii"):
            return normalize_intents(pd.read_csv(BytesIO(payload), dtype=str, keep_default_na=False,
                                                 encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        pass
    return None


def _write(data, path, checksum):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        csv, digest = Path(tmp)/"data.csv", Path(tmp)/"digest"
        data.to_csv(csv, index=False, encoding="utf-8-sig")
        digest.write_text(sha256(csv.read_bytes()).hexdigest(), encoding="ascii")
        csv.replace(path)
        digest.replace(checksum)


def saved_intents(root, name, first, last, config):
    root = output_directory(root)
    if name in BATCH and not isinstance(config, BatchStrategy):
        raise ValueError("所选策略与分批参数不一致")
    if name not in available():
        raise ValueError("请选择 strategy 目录中的现有策略")
    path = local_path(DIRECTORY / (name+".py"))
    log("策略", "准备旧版策略", 策略=name, 品种=config.product, 窗口=config.window)
    source = path.read_bytes()
    first, last = date.fromisoformat(first), date.fromisoformat(last)
    if first > last:
        raise ValueError("起始日不能晚于结束日")
    front = read_minutes(root, config.product, history_start(first, config.window), last, "00")
    front = front.sort_values("minute_end", ignore_index=True)
    requested = first, last
    first, last = resolve(front, first, last, config.product, config.window)
    days = front.loc[front.trade_date.ge(str(first)), "trade_date"].unique()
    key = _key(name, source, first, last, config, front)
    csv = local_path(root / ".minute_etf_basis" / "signals" / name / (key+".csv"))
    checksum = local_path(csv.with_suffix(".sha256"))
    data = _read(csv, checksum)
    hit = data is not None
    log("策略", "旧版策略", 策略=name, 复用=hit)
    if not hit:
        data = _generate(path, source, front, config)
        data = data.loc[data.日期.between(str(first), str(last))].reset_index(drop=True)
    if (data.empty or data.期货.iloc[0] != config.product+"00"
            or data.日期.unique().tolist() != list(days)
            or len(data) != len(days)*len(TIMES)):
        raise ValueError("策略须为所选组合每个交易日输出全部分钟，无信号留空")
    if not hit:
        _write(data, csv, checksum)
    if name in ("01_指数低分位开多","02_ETF低分位开多","03_指数高分位开空"):
        data.attrs["分位配置"] = dict(vars(config),spot="etf" if name.startswith("02_") else "index")
        data.attrs["反向分位"] = name.startswith("03_")
    data.attrs.update(interval_info(*requested, first, last))
    return data, hit, key


def run_saved(root, name, first, last, config, policy, settings, through=None, progress=None):
    if progress:
        progress("核对策略与历史行情")
    data, hit, key = saved_intents(root, name, first, last, config)
    sell = None
    if name in BATCH:
        sell, reused, sell_key = saved_intents(root, name, first, last, replace(config, sell_stream=True))
        hit = hit and reused
    if progress:
        progress("已复用初步信号" if hit else "已生成并保存初步信号")
    if name in BATCH:
        policy = replace(policy, batch_by_base=True, open_start=config.open_start,
                         open_end=config.open_end)
    out = run_intents(root, data, policy, settings, through=through, progress=progress, sell_signals=sell)
    out["参数"] = out["参数"].assign(策略=name, 信号缓存=key, 已复用=hit, 信号结束日=data.日期.iloc[-1],
                                  窗口=config.window, 低分位=min(config.entry, config.exit),
                                  高分位=max(config.entry, config.exit))
    if name in BATCH:
        out["参数"] = out["参数"].assign(买开分位=config.entry, 买平分位=config.exit, 卖侧缓存=sell_key,
                                      卖开分位=config.sell_entry, 卖平分位=config.sell_exit,
                                      分位口径="指数减期货年化", 每批开仓占底仓=policy.fraction,
                                      每批减仓占余仓=policy.reduce, 初始底仓份额=out["组合"].ETF底仓.iloc[0])
    return out
