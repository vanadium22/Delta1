"""Local-only monthly inventory. Indexes are disposable, Parquet is authoritative."""
from datetime import date
import json

import pandas as pd
from dashboard.marketdata.bars import _atomic_bytes

from .app_settings import local_path
from .basis import PRODUCTS, align, minute_labels
from .range_history import Daily, catalog
from .research import _path, save_month, validate_day, volume_columns
from .sample import contract_map, summarize


def usable(frame):
    return int(frame[["index_basis_points", "etf_basis_points", "etf_volume_shares",
                      "future_volume"]].notna().all(axis=1).sum())


def sources(frame, audit):
    """Undo the four-way spot broadcast for incremental repair."""
    quotes = {}
    for product, rows in frame.groupby("product"):
        index, etf = PRODUCTS[product]
        shared = rows.groupby("minute_end", sort=False)
        for col in ("index_close", "etf_close", "etf_volume_shares"):
            if shared[col].nunique().gt(1).any():
                raise ValueError(f"{product} 同一分钟四档的 {col} 数据冲突")
        spot = shared[["trade_date", "index_close", "etf_close", "etf_volume_shares"]].first().reset_index()
        legs = [(index, spot, "index_close", None), (etf, spot, "etf_close", "etf_volume_shares")]
        legs.extend((code, group, "future_close", "future_volume") for code, group in rows.groupby("contract"))
        for code, group, price, volume in legs:
            info = audit.get(code, {})
            raw = pd.DataFrame(dict(timestamp=group.minute_end.dt.tz_localize(None),
                                    trading_date=group.trade_date, close=group[price],
                                    volume=group[volume] if volume else float("nan"),
                                    source=info.get("source", "Parquet")))
            missing = info.get("missing_labels")
            if missing:
                raw = raw.loc[~group.minute_end.isin(pd.to_datetime(missing, utc=True))]
            elif not info:
                raw = raw.loc[raw.close.notna() | raw.volume.notna()]
            quotes[code] = raw.reset_index(drop=True)
    return quotes


class Partition(Daily):
    def basis(self):
        return pd.concat([volume_columns(pd.read_parquet(path, filters=[("trade_date", "=", str(self.day))]))
                          for path in files(self.path, str(self.day)[:7])], ignore_index=True)

    def complete(self):
        return self.summary["complete"]

    def contracts(self):
        return self.parse_contracts(contract_map(self.basis()), self.day)

    def quality(self):
        return self.summary["audit"]

    def quotes(self):
        return sources(self.basis(), self.quality())

    def anchors(self):
        return self.summary["reference"]


def files(root, month):
    for product in PRODUCTS:
        path = _path(root, product, month)
        if path.is_file():
            yield path


def fingerprint(root, month):
    return {p.parents[2].name: [p.stat().st_size, p.stat().st_mtime_ns] for p in files(root, month)}


def index_path(root, month):
    return local_path(root / "parquet" / (month + ".json"))


def describe(sample):
    summary, _ = summarize(*sample)
    summary.update(audit=sample[3], reference=sample[5], usable_rows=usable(sample[4]))
    return summary


def rebuild(root, month):
    parts = [volume_columns(pd.read_parquet(p)) for p in files(root, month)]
    entries = {}
    for key, frame in pd.concat(parts, ignore_index=True).groupby("trade_date"):
        day = date.fromisoformat(key)
        previous = date.fromisoformat(frame.anchor_date.iloc[0])
        quotes = sources(frame, {})
        audit = {code: align(raw, minute_labels(day), dict(source="Parquet", source_rows=len(raw)))[1]
                 for code, raw in quotes.items()}
        reference = frame.drop_duplicates("product").set_index("product")[
            ["anchor_date", "index_anchor_close", "etf_unit_nav", "etf_scale"]].to_dict("index")
        summary = describe((day, previous, pd.concat(quotes.values()), audit, frame, reference))
        if frame[["future_volume", "etf_volume_shares", "index_close", "etf_close"]].isna().any().any():
            summary["complete"] = False
        try:
            validate_day(frame, day, Daily.parse_contracts(contract_map(frame), day))
        except ValueError:
            summary["complete"] = False
        entries[key] = summary
    return entries


def write_index(root, month, entries):
    payload = dict(files=fingerprint(root, month), days=entries)
    _atomic_bytes(index_path(root, month), json.dumps(payload, ensure_ascii=False,
                  default=str).encode("utf8"))


def inventory(root, *, cache=False, first=None, last=None):
    # Include the preceding month for the first index close.
    start = str(pd.Period(first, freq="M") - 1) if first else ""
    end = str(last)[:7] if last else "9999-12"
    records = {}
    months = set()
    for product in PRODUCTS:
        parent = local_path(root / "parquet" / product)
        if parent.is_dir():
            for year in parent.iterdir():
                if len(year.name) == 4 and year.name.isdecimal() and local_path(year).is_dir():
                    months.update(f"{year.name}-{p.name}" for p in year.iterdir()
                                  if len(p.name) == 2 and p.name.isdecimal())
    for month in sorted(months):
        if not start <= month <= end:
            continue
        stamp = fingerprint(root, month)
        if not stamp:
            continue
        try:
            index = json.loads(index_path(root, month).read_text(encoding="utf8"))
            entries = index["days"] if index["files"] == stamp else None
        except (FileNotFoundError, KeyError, ValueError):
            entries = None
        if entries is None:
            entries = rebuild(root, month)
            if cache:
                write_index(root, month, entries)
        for key, summary in entries.items():
            day = date.fromisoformat(key)
            item = Partition(root, day, date.fromisoformat(summary["anchor_date"]), summary)
            records.setdefault(day, []).insert(0, item)
    for day, items in catalog(root, start, end, records).items():
        records.setdefault(day, []).extend(items)
    return records


def publish(root, month, records, updates):
    if not updates:
        return
    save_month(root, [frame for frame, _ in updates])
    for _, summary in updates:
        day = date.fromisoformat(summary["trade_date"])
        records[day] = [Partition(root, day, date.fromisoformat(summary["anchor_date"]), summary)]
    entries = {str(day): items[0].summary for day, items in records.items()
               if str(day).startswith(month) and isinstance(items[0], Partition)}
    write_index(root, month, entries)
