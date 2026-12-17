"""Trusted single-file strategies with static metadata and validated parameters."""
import ast
from datetime import date
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from ..app_settings import local_path, output_directory
from ..basis import PRODUCTS
from ..liquidity import history_start
from ..research import read_minutes
from ..signals import TIMES, normalize_intents, symbol
from ..strategy_runner import DIRECTORY, available, _key, _read, _write


def metadata(name):
    if name not in available():
        raise ValueError("请选择本目录策略")
    path = local_path(DIRECTORY / (name+".py"))
    source = path.read_bytes()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "SPEC" for t in node.targets):
            return ast.literal_eval(node.value)
    return None


def parameters(spec, values):
    fields = spec["参数"]
    if values.keys()-fields.keys():
        raise ValueError("策略参数版本不兼容")
    result = {}
    for key, rule in fields.items():
        default = rule["默认"]
        value = type(default)(values.get(key, default))
        if ("选项" in rule and value not in rule["选项"] or isinstance(value, (int, float))
                and (not isfinite(value) or not rule.get("最小", value) <= value <= rule.get("最大", value))):
            raise ValueError(f"{key} 不在允许范围内")
        result[key] = value
    return result


def codes(product, text):
    result = []
    for token in text.replace("，", ",").split(","):
        token = token.strip().upper()
        code = symbol(product+token if token.isdigit() else token)
        if not code.startswith(product) or code in result:
            raise ValueError("合约品种不符或重复")
        result.append(code)
    return result


def generate_plugin(root, name, product, first, last, values):
    root = output_directory(root)
    spec = metadata(name)
    if product not in spec["品种"]:
        raise ValueError("策略不适用于当前组合")
    params = parameters(spec, values)
    calc = codes(product, params["计算合约"])
    allowed = codes(product, params["允许交易合约"])
    start = date.fromisoformat(first)
    warmup = max(spec["预热"], params.get("窗口", 0))
    raw = read_minutes(root, product, history_start(start, warmup), last).sort_values(["minute_end", "series"])
    raw = raw.assign(actual=raw.contract.str.removesuffix(".CFE"))
    if set(spec["行情"])-set(raw):
        raise ValueError("策略所需行情字段缺失")
    grouped = raw.groupby("minute_end")
    if (raw.duplicated(["minute_end", "series"]).any() or not grouped.series.nunique().eq(4).all()
            or not grouped.actual.nunique().eq(4).all()
            or grouped[["etf_close", "etf_volume_shares", "index_close"]].nunique(dropna=False).gt(1).any().any()):
        raise ValueError("四档行情缺失、重复或共享价量不一致")
    front = raw.loc[raw.series.eq(product+"00")]
    grid = front.loc[front.trade_date.ge(first)]
    if {first, last}-set(grid.trade_date) or not grid.groupby("trade_date").size().eq(len(TIMES)).all():
        raise ValueError("起止日期或分钟网格缺行情")
    config = SimpleNamespace(product=product, etf=PRODUCTS[product][1][:6], calc=calc,
                             allowed=allowed, params=params, first=first, last=last)
    path = local_path(DIRECTORY / (name+".py"))
    source = path.read_bytes()
    digest = sha256(source+Path(__file__).read_bytes())
    for dep in spec.get("依赖", []):
        if Path(dep).name != dep or not dep.endswith(".py"):
            raise ValueError("依赖须为策略目录中的 Python 文件")
        digest.update(local_path(DIRECTORY/dep).read_bytes())
    key = _key(name, digest.digest(), first, last, config, raw)
    cache = local_path(root/".minute_etf_basis"/"signals"/name/(key+".csv"))
    checksum = local_path(cache.with_suffix(".sha256"))
    use_cache = spec.get("缓存", True)
    result = _read(cache, checksum) if use_cache else None
    hit = result is not None
    if not hit:
        namespace = {"__name__": name, "__file__": str(path)}
        exec(compile(source, str(path), "exec"), namespace)
        market = raw.loc[raw.series.isin(calc) | raw.actual.isin(calc)].copy()
        result = normalize_intents(namespace["generate"](market, config))
        result = result.loc[result.日期.between(first, last)].reset_index(drop=True)
        result["允许交易合约"] = ",".join(allowed)
    expected = set(zip(grid.trade_date, grid.minute_end.dt.strftime("%H:%M")))
    if set(zip(result.日期, result.时间)) != expected:
        raise ValueError("须覆盖完整交易分钟，无新信号留空")
    if not result.loc[result.信号.isin([-1, 1]), "期货"].isin(allowed).all():
        raise ValueError("策略输出超出允许交易合约")
    if "指标" in result:
        result["指标"] = pd.to_numeric(result["指标"], errors="coerce")
    if not hit and use_cache:
        _write(result, cache, checksum)
    result.attrs.update(策略=name, 策略参数=json.dumps(params, ensure_ascii=False), 信号缓存=key, 已复用=hit)
    return result
