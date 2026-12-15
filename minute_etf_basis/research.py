"""Monthly research inputs built from audited daily batches."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from .app_settings import local_path, output_directory
from .basis import PRODUCTS, minute_labels
from .sample import contract_map


def _path(root, product, month):
    return local_path(root / "parquet" / product / month[:4] / month[5:7] / "minutes.parquet")


def validate_day(frame, day, contracts):
    """Reject ambiguous minute keys and inconsistent roll information before publishing."""
    expected = {f"{root}{i:02d}": (code, str(expiry), (expiry - day).days)
                for root, chain in contracts.items() for i, (code, expiry) in enumerate(chain)}
    mapping = contract_map(frame)
    grid = minute_labels(day)
    if (len(mapping) != len(expected) or set(mapping.series) != set(expected)
            or any(expected[r.series] != (r.contract, r.expiry, r.remaining_days)
                   or (r.index, r.etf) != PRODUCTS[r.product] for r in mapping.itertuples())
            or len(frame) != len(expected) * len(grid)
            or not frame.minute_end.isin(grid).all()
            or frame.duplicated(["minute_end", "series"]).any()):
        raise ValueError(f"保存的分钟网格或合约映射异常，交易日 {day}")


def save_month(root, parts):
    """Replace selected sessions only. Caller holds the output writer lock."""
    batch = pd.concat(parts, ignore_index=True)
    month = batch.trade_date.iloc[0][:7]
    if not batch.trade_date.str.startswith(month).all():
        raise ValueError("同一分区只能写入一个月")
    for product, rows in batch.groupby("product"):
        path = _path(root, product, month)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            old = pd.read_parquet(path, engine="pyarrow")
            replacing = old.trade_date.isin(rows.trade_date)
            if replacing.sum() == len(rows):
                before = old.loc[replacing].reset_index(drop=True)
                after = rows.sort_values(["minute_end", "series"]).reset_index(drop=True)
                if before.equals(after):
                    continue
            kept = old.loc[~replacing]
            rows = pd.concat([kept, rows], ignore_index=True)
        rows = rows.sort_values(["minute_end", "series"]).reset_index(drop=True)
        if rows.duplicated(["minute_end", "series"]).any():
            raise ValueError("保存的分钟数据存在重复键")
        with TemporaryDirectory(dir=path.parent) as directory:
            temp = Path(directory) / path.name
            rows.to_parquet(temp, engine="pyarrow", compression="zstd", index=False)
            temp.replace(path)


def volume_columns(frame):
    """Minute volume is already ETF shares or futures lots. No lot-size scaling."""
    for col in ("future_volume", "etf_volume_shares"):
        if col not in frame:
            frame[col] = float("nan")
    return frame


def read_minutes(root, product, first, last, slot=None, *, columns=None):
    """Read local sessions inclusively, with Shanghai timestamps and unadjusted contracts."""
    root = output_directory(root)
    first, last = date.fromisoformat(str(first)), date.fromisoformat(str(last))
    if product not in PRODUCTS or first > last or slot not in (None, "00", "01", "02", "03"):
        raise ValueError("请核对品种、起止日期和两位档位")
    filters = [("trade_date", ">=", str(first)), ("trade_date", "<=", str(last))]
    if slot is not None:
        filters.append(("slot", "=", slot))
    parts = []
    for period in pd.period_range(first, last, freq="M"):
        path = _path(root, product, str(period))
        if path.is_file():
            part = pd.read_parquet(path, engine="pyarrow", filters=filters, columns=columns)
            parts.append(volume_columns(part) if columns is None else part)
    if not parts:
        raise FileNotFoundError("所选范围没有本地分区，请先在 App 下载并处理")
    return pd.concat(parts, ignore_index=True)
