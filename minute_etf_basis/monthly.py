"""Bounded monthly queries. Group only identical date/label sets to avoid overfetch."""
from collections import defaultdict

import numpy as np
import pandas as pd

from index_strategy.history.catalog import field_map, route
from index_strategy.history.contracts import source_query_identity
from index_strategy.history.transforms import normalize_units

from .basis import PRODUCTS, align, calculate, minute_labels
from .ddb import DESCRIPTION, NAV, anchors, parse_listed, parse_nav
from .local_history import Partition, sources
from .range_history import Daily, closing_points, retained
from .sample import contract_map, merge_quotes

SPOT = [symbol for pair in PRODUCTS.values() for symbol in pair]
INDEX = {index for index, _ in PRODUCTS.values()}


def listings(session, days):
    first, last = min(days), max(days)
    codes = [f"{product}{year % 100:02d}{month:02d}.CFE"
             for product in PRODUCTS for year in (first.year, first.year + 1) for month in range(1, 13)]
    session.upload(dict(basisContracts=codes, basisStart=np.datetime64(first), basisEnd=np.datetime64(last)))
    rows = session.run(f"select S_INFO_WINDCODE,S_INFO_LISTDATE,S_INFO_DELISTDATE,FS_INFO_LTDLDATE,OPDATE,OPMODE "
                       f"from {DESCRIPTION} where S_INFO_WINDCODE in basisContracts, "
                       "S_INFO_LISTDATE<=basisEnd, S_INFO_DELISTDATE>=basisStart")
    start, end = rows.S_INFO_LISTDATE.dt.date, rows.S_INFO_DELISTDATE.dt.date
    return {day: parse_listed(rows.loc[(start <= day) & (end >= day)], day) for day in days}


def navs(session, needs, progress):
    result = defaultdict(dict)
    groups = defaultdict(list)
    for (previous, day), etfs in needs.items():
        if etfs:
            groups[tuple(etfs)].append((previous, day))
    for etfs, pairs in groups.items():
        progress("查询缺失净值")
        aliases = [etf[:6] + suffix for etf in etfs for suffix in (".SH", ".OF", "")]
        session.upload(dict(basisEtfs=aliases, basisDates=np.array([p for p, _ in pairs], dtype="datetime64[D]"),
                            basisEnd=np.datetime64(max(d for _, d in pairs))))
        rows = session.run(f"select PRICE_DATE,F_INFO_WINDCODE,S_INFO_ASHARECODE,F_NAV_UNIT,ANN_DATE,OPDATE "
                           f'from {NAV} where PRICE_DATE in basisDates, ANN_DATE<=basisEnd, OPMODE!="D", '
                           '(F_INFO_WINDCODE in basisEtfs or S_INFO_ASHARECODE in basisEtfs)')
        for previous, day in pairs:
            valid = rows.PRICE_DATE.dt.date.eq(previous) & rows.ANN_DATE.dt.date.le(day)
            result[day] = parse_nav(rows.loc[valid], etfs)
    return result


def batches(requests):
    by_symbol = defaultdict(dict)
    for (day, code), labels in requests.items():
        by_symbol[code][day] = labels
    groups = defaultdict(dict)
    for code, dates in by_symbol.items():
        info, table = route(code, "1m")
        literal = source_query_identity(table, code, min(dates))["source_query_code"]
        mapping, _ = field_map(table, asset=info["asset"], depth=0, oi=False)
        fields = tuple((key, mapping[key]) for key in ("close", "volume") if key in mapping)
        for whole in (True, False):
            selected = tuple(sorted(d for d, labels in dates.items() if (labels is None) == whole))
            if selected:
                times = tuple(t for d in selected for t in dates[d]) if not whole else ()
                groups[table["db"], table["table"], fields, selected, times][literal] = code
    return groups


def query(client, key, symbols):
    db, table, fields, dates, times = key
    info, source = route(next(iter(symbols.values())), "1m")
    client.bind(source, next(iter(symbols)))
    params = dict(basisDays=np.array(dates, dtype="datetime64[D]"), basisSymbols=list(symbols))
    where = "TradingDate in basisDays, Symbol in basisSymbols"
    if times:
        params["basisTimes"] = pd.DatetimeIndex(times).tz_localize(None).to_numpy(dtype="datetime64[ms]")
        where += ", TradingTime in basisTimes"
    client.session.upload(params)
    columns = ", ".join(f"{column} as {name}" for name, column in fields)
    raw = client.session.run("select TradingDate as trading_date, TradingTime as timestamp, "
                             f"Symbol as basisSymbol, {columns} from downloadSource where {where}")
    if raw.empty:
        return {}
    if times and not raw.timestamp.isin(params["basisTimes"]).all():
        raise ValueError("DDB 分钟标签与补缺请求不符")
    raw, _ = normalize_units(raw, info, "1m")
    result = {}
    for (day, literal), rows in raw.groupby([raw.trading_date.dt.date, "basisSymbol"], observed=True):
        if day not in dates or literal not in symbols:
            raise ValueError("DDB 分钟标签或标的与请求不符")
        data = rows.drop(columns="basisSymbol").drop_duplicates()
        if data.timestamp.duplicated().any():
            raise ValueError("DDB 分钟标签重复且数据冲突")
        result[day, symbols[literal]] = data, dict(source=f"{db}/{table}", duplicates_removed=len(rows)-len(data))
    return result


def plan(records, pairs, session, progress):
    states, missing = {}, []
    for day, previous in pairs:
        progress(f"核对 {day} 缺项")
        items = records.get(day, [])
        if items and isinstance(items[0], Partition):
            item = items[0]
            frame = item.basis()
            try:
                mapping = Daily.parse_contracts(contract_map(frame), day)
            except ValueError:
                mapping = None
            quotes, reference = sources(frame, item.quality()), item.anchors()
        else:
            quotes, mapping, reference = retained(items, previous)
        states[day] = quotes, mapping, reference
        if not mapping:
            missing.append(day)
    if missing:
        progress("查询挂牌合约")
        for day, mapping in listings(session().session, missing).items():
            quotes, _, reference = states[day]
            states[day] = quotes, mapping, reference
    requests, needs, closes = {}, {}, {}
    for day, previous in pairs:
        quotes, mapping, reference = states[day]
        labels = minute_labels(day)
        for code in SPOT + [c for chain in mapping.values() for c, _ in chain]:
            cached = quotes.get(code)
            if cached is None or cached.empty:
                requests[day, code] = None
                continue
            data, _ = align(cached, labels, dict(source_rows=len(cached)))
            required = data.close.isna()
            if code not in INDEX:
                required |= data.volume.isna()
            if required.any():
                requests[day, code] = labels[required]
        needs[previous, day] = []
        closes[previous] = {}
        for product, (index, etf) in PRODUCTS.items():
            anchor = reference.get(product, {})
            if anchor.get("anchor_date") != str(previous):
                anchor = {}
            if pd.isna(anchor.get("etf_unit_nav")):
                needs[previous, day].append(etf)
            if pd.isna(anchor.get("index_anchor_close")) and previous not in states:
                if previous in records and not closes[previous]:
                    closes[previous] = closing_points(records[previous])
                if index not in closes[previous]:
                    requests[previous, index] = minute_labels(previous)[-1:]
    return states, requests, needs, closes


def collect(session, pairs, records, progress):
    states, requests, needs, closes = plan(records, pairs, session, progress)
    progress("核对前收与净值")
    nav = navs(session().session, needs, progress) if any(needs.values()) else defaultdict(dict)
    groups = batches(requests)
    received = {}
    failure = None
    for i, (key, symbols) in enumerate(groups.items(), 1):
        try:
            progress(f"查询行情 {i}/{len(groups)}，{len(symbols)} 个标的")
            received.update(query(session(), key, symbols))
        except Exception as error:
            if not received:
                raise
            failure = error
            break
    # Drain successful queries even when a later request was cancelled or failed.
    for day, previous in pairs:
        quotes, contracts, reference = states[day]
        labels = minute_labels(day)
        aligned, audit, raw = {}, {}, []
        for code in SPOT + [c for chain in contracts.values() for c, _ in chain]:
            cached = quotes.get(code, pd.DataFrame())
            incoming, info = received.get((day, code), (pd.DataFrame(), {}))
            frame = merge_quotes(cached, incoming)
            info.setdefault("source", cached.source.iloc[0] if "source" in cached and len(cached) else None)
            info["source_rows"] = len(frame) + info.get("duplicates_removed", 0)
            aligned[code], audit[code] = align(frame, labels, info)
            audit[code].update(downloaded_rows=len(incoming), retained_rows=len(cached))
            prior = records.get(day, [])
            if prior and isinstance(prior[0], Partition):
                old = prior[0].quality().get(code, {})
                audit[code]["excluded_labels"] = sorted(set(audit[code]["excluded_labels"])
                                                        | set(old.get("excluded_labels", [])))
                audit[code]["identical_duplicates_removed"] += old.get("identical_duplicates_removed", 0)
            raw.append(frame)
            if code in INDEX:
                value = aligned[code].close.iloc[-1]
                if pd.notna(value):
                    closes.setdefault(day, {})[code] = (value, info["source"])
                if (previous, code) in received and previous not in states:
                    bars, meta = received[previous, code]
                    close, _ = align(bars, minute_labels(previous)[-1:], dict(source_rows=len(bars)))
                    closes[previous][code] = (close.close.iloc[0], meta["source"])
        if failure and not any(a["downloaded_rows"] for a in audit.values()):
            continue
        anchor = anchors(None, previous, day, reference, closes[previous], prefetched=nav[day])
        basis = calculate(day, aligned, contracts, anchor)
        yield day, previous, pd.concat(raw, ignore_index=True), audit, basis, anchor
    if failure:
        raise failure
