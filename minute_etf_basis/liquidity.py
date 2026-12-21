"""One observation per ETF and minute. Historical profiles exclude the current session."""
from datetime import timedelta
from decimal import Decimal

import numpy as np
import pandas as pd

from .signals import TIMES


def volume_profile(frame, volume_days=30):
    """Add lagged same-minute averages, restarting after breaks in the trading calendar."""
    data = frame.sort_values("minute_end", ignore_index=True).copy()
    if data.empty:
        return data.assign(mean3=np.nan, mean30=np.nan, expected=np.nan)
    if data.minute_end.duplicated().any():
        raise ValueError("请先选择单一组合及档位，不能重复累计 ETF 分钟量")
    dates = data.drop_duplicates("trade_date").set_index("trade_date").anchor_date
    segments = dates.ne(dates.index.to_series().shift()).cumsum()
    minute = data.minute_end.dt.strftime("%H:%M")
    volume = data.etf_volume_shares.where(data.etf_volume_shares.ge(0))
    matrix = pd.DataFrame({
        "day": data.trade_date, "time": minute, "volume": volume
    }).pivot(index="day", columns="time", values="volume").reindex(columns=TIMES)
    keys = pd.MultiIndex.from_arrays([data.trade_date, minute])
    shifted = matrix.groupby(segments).shift()
    # Sum historical shares before rounding the window cap. A missing slot
    # in any of the requested sessions invalidates that slot.
    totals = shifted.groupby(segments).rolling(volume_days).sum().droplevel(0)
    data[f"volume_sum_{volume_days}"] = totals.stack().reindex(keys).to_numpy()
    history = {}
    for window in (3, 30):
        mean = shifted.groupby(segments).rolling(window).mean().droplevel(0)
        history[window] = mean
        data[f"mean{window}"] = mean.stack().reindex(keys).to_numpy()
    # Keep the raw same-minute chart series. Estimate each half independently.
    estimates = []
    split = TIMES.index("13:01")
    for columns in (TIMES[:split], TIMES[split:]):
        long = history[30].loc[:, list(columns)]
        short = history[3].loc[:, list(columns)]
        local = long.T.rolling(11, center=True, min_periods=1).mean().T
        baseline = long.mean(axis=1, skipna=False)
        recent = short.mean(axis=1, skipna=False)
        factor = recent.div(baseline.where(baseline.gt(0)))
        estimates.append(local.mul(factor, axis=0))
    data["expected"] = pd.concat(estimates, axis=1).stack().reindex(keys).to_numpy()
    return data


def history_start(first, window=30):
    return first - timedelta(days=max(window, 30)*3 + 15)


def participation_cap(volume, rate):
    """Round down without adding tolerance across an executable unit boundary."""
    return int(Decimal(str(volume)) * Decimal(str(rate)))


def estimate(profile, start, shares, rate, fallback=10):
    """Start is a zero-based trading minute. Return inclusive end and explanation."""
    end = len(TIMES) - 1
    if not 0 <= start <= end:
        raise ValueError("起始分钟不在交易时段")
    if shares == 0:
        return min(end, start+fallback-1), "仅期货"
    remaining = shares
    for i in range(start, end+1):
        value = profile[i]
        if pd.isna(value) or not np.isfinite(value) or value < 0:
            return min(end, start+fallback-1), "同期量不足，使用备用时长"
        remaining -= participation_cap(value, rate) // 100 * 100
        if remaining <= 0:
            return i, "历史同期量"
    return end, "预计量不足，截至收盘"


def chart_data(root, first, last, series, field):
    from .range_history import select_series
    data = select_series(root, history_start(first), last, series, field, details=True)
    profile = volume_profile(data)
    return profile.loc[profile.trade_date.ge(str(first))].reset_index(drop=True)
