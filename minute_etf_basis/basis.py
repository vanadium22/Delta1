"""Align published DDB minute labels and calculate two spot representations."""
from datetime import date

import numpy as np
import pandas as pd


TIMEZONE = "Asia/Shanghai"
PRODUCTS = {
    "IF": ("000300.SH", "510300.SH"),
    "IC": ("000905.SH", "510500.SH"),
    "IM": ("000852.SH", "512100.SH"),
    "IH": ("000016.SH", "510050.SH"),
}


def minute_labels(day: date) -> pd.DatetimeIndex:
    am = pd.date_range(f"{day} 09:31", f"{day} 11:30", freq="min", tz=TIMEZONE)
    pm = pd.date_range(f"{day} 13:01", f"{day} 15:00", freq="min", tz=TIMEZONE)
    return am.append(pm).rename("minute_end")


def align(frame: pd.DataFrame, labels: pd.DatetimeIndex, info: dict):
    """Use exact minute labels. Keep a separate audit for out-of-session rows."""
    frame = frame.reindex(columns=list(dict.fromkeys([*frame.columns, "timestamp", "close", "volume"])))
    timestamps = pd.DatetimeIndex(pd.to_datetime(frame["timestamp"], errors="raise"))
    timestamps = timestamps.tz_localize(TIMEZONE) if timestamps.tz is None else timestamps.tz_convert(TIMEZONE)
    observed = frame.set_index(timestamps)
    if timestamps.hasnans or timestamps.has_duplicates:
        raise ValueError("DDB 分钟标签缺失或重复，无法唯一对齐")
    in_session = timestamps.isin(labels)
    regular = observed.loc[in_session, ["close", "volume"]]
    close = pd.to_numeric(regular["close"], errors="coerce")
    valid = np.isfinite(close) & close.gt(0)
    missing = labels.difference(regular.index)
    invalid = regular.index[~valid]
    volume = pd.to_numeric(regular["volume"], errors="coerce")
    volume = volume.where(np.isfinite(volume) & volume.ge(0))
    aligned = regular.assign(close=close.where(valid), volume=volume).reindex(labels)
    audit = {
        "source": info.get("source"),
        "source_rows": info["source_rows"],
        "identical_duplicates_removed": info.get("duplicates_removed", 0),
        "regular_rows": len(regular),
        "valid_closes": int(valid.sum()),
        "expected_rows": len(labels),
        "regular_start": regular.index.min().isoformat() if len(regular) else None,
        "regular_end": regular.index.max().isoformat() if len(regular) else None,
        "excluded_labels": [t.isoformat() for t in observed.index[~in_session]],
        "missing_labels": [t.isoformat() for t in missing],
        "invalid_close_labels": [t.isoformat() for t in invalid],
        "missing_volume_labels": [t.isoformat() for t in regular.index[volume.isna()]],
    }
    return aligned, audit


def calculate(day, aligned, contracts, anchors):
    parts = []
    for product, (index_code, etf_code) in PRODUCTS.items():
        index = aligned[index_code]
        etf = aligned[etf_code]
        anchor = anchors[product]
        etf_spot = etf["close"] * anchor["etf_scale"]
        for slot, (contract, expiry) in enumerate(contracts[product]):
            days = (expiry - day).days
            future = aligned[contract]["close"]
            index_basis = future - index["close"]
            etf_basis = future - etf_spot
            factor = 365 / days * 100 if days > 0 else np.nan
            parts.append(pd.DataFrame({
                "trade_date": day.isoformat(), "product": product, "slot": f"{slot:02d}",
                "series": f"{product}{slot:02d}",
                "contract": contract, "expiry": expiry.isoformat(), "remaining_days": days,
                "index": index_code, "etf": etf_code, "index_close": index["close"],
                "etf_close": etf["close"], "etf_volume_shares": etf["volume"],
                "anchor_date": anchor["anchor_date"], "index_anchor_close": anchor["index_anchor_close"],
                "etf_unit_nav": anchor["etf_unit_nav"], "etf_scale": anchor["etf_scale"],
                "etf_spot_points": etf_spot, "future_close": future,
                "future_volume": aligned[contract].get("volume", np.nan),
                "index_basis_points": index_basis, "etf_basis_points": etf_basis,
                "index_annualized_pct": index_basis / index["close"] * factor,
                "etf_annualized_pct": etf_basis / etf_spot * factor,
            }).reset_index())
    return pd.concat(parts, ignore_index=True)
