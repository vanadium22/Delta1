"""Bounded, read-only queries. Connection and price/volume normalization are shared."""
from datetime import date, time, timedelta
import math

import numpy as np
import pandas as pd

from dashboard.marketdata.contract_reference import contract_coverage
from index_strategy.history.catalog import route

from .basis import PRODUCTS, TIMEZONE, align, minute_labels


CALENDAR = 'loadTable("dfs://ods_tsdb_wind","cfuturescalendar")'
DESCRIPTION = 'loadTable("dfs://ods_tsdb_wind","cfuturesdescription")'
NAV_SOURCE = "dfs://ods_pkey_hash100_wind/chinamutualfundnav"
NAV = 'loadTable("dfs://ods_pkey_hash100_wind","chinamutualfundnav")'


def last_closed_date(now):
    local_now = pd.Timestamp(now).tz_convert(TIMEZONE)
    latest = local_now.date()
    if local_now.time() < time(15):
        latest -= timedelta(days=1)
    return latest


def calendar_days(session, first, last):
    session.upload({"basisFrom": np.datetime64(first - timedelta(days=30), "D"),
                    "basisThrough": np.datetime64(last, "D")})
    rows = session.run(f"select distinct TRADE_DAYS from {CALENDAR} where "
                       'S_INFO_EXCHMARKET="CFFEX", TRADE_DAYS between basisFrom:basisThrough')
    return sorted({pd.Timestamp(d).date() for d in rows.TRADE_DAYS.dropna()})


def dates(session, now, requested=None, *, calendar=None):
    latest = last_closed_date(now)
    end = requested or latest
    if end > latest:
        raise ValueError("请求日期尚未收盘")
    available = calendar_days(session, end, end if calendar is None else end + timedelta(days=35))
    if calendar is not None:
        calendar.update({str(a): str(b) for a, b in zip(available, available[1:])})
        available = [d for d in available if d <= end]
    if len(available) < 2 or (requested and available[-1] != requested):
        raise ValueError("中金所交易日历缺少样本日或上一交易日")
    return available[-1], available[-2]


def date_pairs(session, now, start, end, *, calendar=None):
    latest = last_closed_date(now)
    if end > latest:
        raise ValueError("请求日期尚未收盘")
    available = calendar_days(session, start, end if calendar is None else end + timedelta(days=35))
    if calendar is not None:
        calendar.update({str(a): str(b) for a, b in zip(available, available[1:])})
    selected = [(day, available[i-1]) for i, day in enumerate(available) if i and start <= day <= end]
    if not selected:
        raise ValueError("所选范围没有已收盘交易日")
    if available[0] >= start:
        raise ValueError("中金所交易日历缺少上一交易日")
    return selected


def listed(session, day):
    codes = [f"{product}{year % 100:02d}{month:02d}.CFE"
             for product in PRODUCTS for year in (day.year, day.year + 1) for month in range(1, 13)]
    session.upload({"basisContracts": codes, "basisDate": np.datetime64(day, "D")})
    rows = session.run(f"select S_INFO_WINDCODE,S_INFO_LISTDATE,S_INFO_DELISTDATE,FS_INFO_LTDLDATE,OPDATE,OPMODE "
                       f"from {DESCRIPTION} where S_INFO_WINDCODE in basisContracts, "
                       "S_INFO_LISTDATE<=basisDate, S_INFO_DELISTDATE>=basisDate")
    return parse_listed(rows, day)


def parse_listed(rows, day):
    metadata = {}
    for code, group in rows.groupby("S_INFO_WINDCODE"):
        updates = group.OPDATE
        latest = group.loc[updates.eq(updates.max())] if updates.notna().any() else group
        live = latest.loc[~latest.OPMODE.isin(["D", "DELETE"])]
        if live.empty:
            continue
        expiries = live.FS_INFO_LTDLDATE.fillna(live.S_INFO_DELISTDATE)
        spans = {(str(pd.Timestamp(a).date()), str(pd.Timestamp(b).date()))
                 for a, b in zip(live.S_INFO_LISTDATE, expiries, strict=True)}
        if len(spans) != 1:
            raise ValueError(f"{code} 存在同版到期日冲突")
        listing, expiry = spans.pop()
        if not listing <= expiry or expiry[2:4] + expiry[5:7] != code[2:6]:
            raise ValueError(f"{code} 的挂牌或到期日无效")
        metadata[code] = {"listing_date": listing, "expiry_date": expiry}
    coverage = contract_coverage(metadata, day)
    incomplete = [root for root, row in coverage.items() if not row["complete"]]
    if incomplete:
        raise ValueError(f"未查到四个有效挂牌期限：{', '.join(incomplete)}")
    return {root: [(code, date.fromisoformat(metadata[code]["expiry_date"]))
                   for code in coverage[root]["contracts"]] for root in PRODUCTS}


def fetch(client, code, day, frequency, labels=None):
    asset, table = route(code, frequency)
    request = {
        "asset": asset["asset"], "depth": 0, "oi": asset["asset"] == "future",
        "mode": "native", "frequency": frequency,
    }
    if labels is not None:
        request["minute_labels"] = labels.tz_localize(None).to_numpy(dtype="datetime64[ms]")
    data, info = client.fetch(table, code, day, request)
    return data, {"source": f"{table['db']}/{table['table']}", **info}


def unit_nav(session, previous, day, etfs):
    aliases = [f"{code[:6]}{suffix}" for code in etfs for suffix in (".SH", ".OF", "")]
    session.upload({"basisEtfs": aliases, "basisAnchor": np.datetime64(previous, "D"),
                    "basisDate": np.datetime64(day, "D")})
    rows = session.run(f"select F_INFO_WINDCODE,S_INFO_ASHARECODE,F_NAV_UNIT,ANN_DATE,OPDATE from {NAV} "
                       "where PRICE_DATE=basisAnchor, ANN_DATE<=basisDate, "
                       'OPMODE!="D", (F_INFO_WINDCODE in basisEtfs or S_INFO_ASHARECODE in basisEtfs)')
    return parse_nav(rows, etfs)


def parse_nav(rows, etfs):
    values = {}
    for etf in etfs:
        codes = {etf, etf[:6] + ".OF", etf[:6]}
        matching = rows.loc[rows.F_INFO_WINDCODE.isin(codes) | rows.S_INFO_ASHARECODE.isin(codes)]
        latest = matching.loc[matching.ANN_DATE.eq(matching.ANN_DATE.max())]
        values_on_day = {float(v) for v in latest.F_NAV_UNIT.dropna() if float(v) > 0 and math.isfinite(float(v))}
        if len(values_on_day) > 1:
            raise ValueError(f"{etf} 前一交易日单位净值冲突")
        if values_on_day:
            values[etf] = (values_on_day.pop(), pd.Timestamp(latest.ANN_DATE.max()).date().isoformat())
    return values


def anchors(client, previous, day, existing=None, previous_closes=None, *, prefetched=None):
    existing = existing or {}
    previous_closes = previous_closes or {}
    for_economic_date = {root: row for root, row in existing.items()
                         if row.get("anchor_date") == previous.isoformat()}
    needed = [etf for root, (_, etf) in PRODUCTS.items()
              if pd.isna(for_economic_date.get(root, {}).get("etf_unit_nav"))]
    nav = prefetched if prefetched is not None else (unit_nav(client.session, previous, day, needed) if needed else {})
    result = {}
    close_label = minute_labels(previous)[-1:]
    for product, (index, etf) in PRODUCTS.items():
        row = for_economic_date.get(product, {})
        price, source = row.get("index_anchor_close"), row.get("index_anchor_source")
        if pd.isna(price):
            price, source = previous_closes.get(index, (None, None))
        if pd.isna(price) and prefetched is None:
            frame, info = fetch(client, index, previous, "1m", labels=close_label)
            aligned, _ = align(frame, close_label, info)
            price, source = aligned["close"].iloc[0], info["source"]
        close = float(price) if pd.notna(price) else None
        nav_value, announced = row.get("etf_unit_nav"), row.get("etf_nav_ann_date")
        if pd.isna(nav_value):
            nav_value, announced = nav.get(etf, (None, None))
        result[product] = {
            "anchor_date": previous.isoformat(), "index_anchor_close": close,
            "index_anchor_minute": close_label[0].isoformat(),
            "index_anchor_source": source, "etf_unit_nav": nav_value,
            "etf_nav_ann_date": announced, "etf_nav_source": NAV_SOURCE if nav_value else None,
            "etf_scale": close / nav_value if close and nav_value else np.nan,
        }
    return result
