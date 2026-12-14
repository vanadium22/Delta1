"""Read previously published daily batches and assemble a continuous date range."""
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

import pandas as pd

from .app_settings import local_path
from .basis import PRODUCTS, TIMEZONE, minute_labels
from .research import read_minutes, validate_day
from .sample import contract_map, merge_quotes, source_timestamps


BASIS_FIELDS = ("index_basis_points", "etf_basis_points", "index_annualized_pct", "etf_annualized_pct")
BASIS_COLUMNS = (
    "minute_end", "trade_date", "product", "slot", "series", "contract", "expiry", "remaining_days",
    "index", "etf", "index_close", "etf_close", "etf_volume_shares", "anchor_date", "index_anchor_close",
    "etf_unit_nav", "etf_scale", "etf_spot_points", "future_close", "future_volume", *BASIS_FIELDS,
)
DAILY_FILES = ("ddb_minutes.csv", "anchors.csv", "coverage.csv", "quality.json")


@dataclass(frozen=True)
class Daily:
    path: Path
    day: date
    previous: date
    summary: dict
    updated_at: int = 0

    def basis(self):
        frame = pd.read_csv(local_path(self.path / "minute_basis.csv"), dtype={"slot": str})
        if not frame.trade_date.eq(self.day.isoformat()).all():
            raise ValueError("保存的分钟基差与交易日不符")
        frame["slot"] = frame.slot.str.zfill(2)
        frame["series"] = frame["product"] + frame.slot
        if "future_volume" not in frame:
            raw = pd.read_csv(local_path(self.path / "ddb_minutes.csv"))
            futures = raw.loc[raw.symbol.isin(frame.contract)].copy()
            futures["timestamp"] = source_timestamps(futures.timestamp)
            keys = pd.MultiIndex.from_arrays([
                frame.contract, pd.to_datetime(frame.minute_end, utc=True).dt.tz_convert(TIMEZONE).dt.tz_localize(None)
            ])
            volume = futures.set_index(["symbol", "timestamp"]).get("volume", pd.Series(dtype=float))
            frame["future_volume"] = volume.reindex(keys).to_numpy()
        return frame.loc[:, list(BASIS_COLUMNS)]

    def contracts(self):
        path = local_path(self.path / "contract_map.csv")
        frame = pd.read_csv(path, dtype={"slot": str}) if path.is_file() else contract_map(self.basis())
        if not frame.trade_date.eq(self.day.isoformat()).all():
            raise ValueError("保存的合约映射与交易日不符")
        return self.parse_contracts(frame, self.day)

    @staticmethod
    def parse_contracts(frame, day):
        mapping = {}
        for root, (index, etf) in PRODUCTS.items():
            rows = frame.loc[frame["product"].eq(root)].sort_values("slot")
            if (list(rows.slot.str.zfill(2)) != ["00", "01", "02", "03"]
                or not rows.contract.str.fullmatch(root + r"[0-9]{4}\.CFE").all()
                or rows.contract.nunique() != 4 or not rows["index"].eq(index).all()
                or not rows["etf"].eq(etf).all()):
                raise ValueError("保存的合约映射不完整")
            expiries = [date.fromisoformat(day) for day in rows.expiry]
            if expiries != sorted(set(expiries)) or min(expiries) < day:
                raise ValueError("保存的合约到期日无效")
            mapping[root] = list(zip(rows.contract, expiries, strict=True))
        return mapping

    def quotes(self):
        raw = pd.read_csv(local_path(self.path / "ddb_minutes.csv"), dtype={"symbol": str})
        if not raw.trading_date.eq(self.day.isoformat()).all():
            raise ValueError("保存的分钟行情与交易日不符")
        return {code: group for code, group in raw.groupby("symbol", sort=False)}

    def anchors(self):
        return pd.read_csv(local_path(self.path / "anchors.csv")).set_index("product").to_dict("index")

    def quality(self):
        return json.loads(local_path(self.path / "quality.json").read_text(encoding="utf-8"))

    def complete(self):
        if not self.summary.get("complete"):
            return False
        try:
            if not all(local_path(self.path / file).is_file() for file in DAILY_FILES):
                return False
            frame = self.basis()
            expected = {f"{root}{slot:02d}" for root in PRODUCTS for slot in range(4)}
            grid = minute_labels(self.day)
            times = pd.to_datetime(frame.minute_end, utc=True)
            annual = frame.loc[frame.remaining_days.gt(0), list(BASIS_FIELDS[2:])]
            return (
                set(frame.series) == expected and len(frame) == len(grid) * len(expected)
                and times.isin(grid).all() and not frame.assign(minute_end=times).duplicated(["series", "minute_end"]).any()
                and frame[list(BASIS_FIELDS[:2])].notna().all().all()
                and frame[["future_volume", "etf_volume_shares"]].apply(
                    lambda v: v.ge(0) & v.lt(float("inf"))).all().all()
                and annual.notna().all().all()
                and set(self.contracts()) == set(PRODUCTS)
            )
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            return False


def catalog(root, start="", end="9999-12", indexed=None):
    result = {}
    if not root.is_dir():
        return result
    for item in sorted(root.iterdir(), reverse=True):
        if not re.match(r"^\d{4}-\d{2}-\d{2}_", item.name):
            continue
        if not start <= item.name[:7] <= end:
            continue
        try:
            key = date.fromisoformat(item.name[:10])
            if indexed and key in indexed and indexed[key][0].summary["complete"]:
                continue
            folder = local_path(item)
            if not local_path(folder / "ddb_minutes.csv").is_file():
                continue
            summary_path = local_path(folder / "summary.json")
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            day = date.fromisoformat(summary["trade_date"])
            previous = date.fromisoformat(summary["anchor_date"])
            if folder.name[:10] != day.isoformat() or previous >= day:
                continue
            updated_at = summary_path.stat().st_mtime_ns
        except (OSError, KeyError, ValueError, TypeError):
            continue
        result.setdefault(day, []).append(Daily(folder, day, previous, summary, updated_at))
    for candidates in result.values():
        candidates.sort(key=lambda record: (record.updated_at, record.path.name), reverse=True)
    return result


def known_pairs(records, first, last):
    """Adjacent cache summaries prove the range only if both endpoints are known."""
    if first not in records or last not in records:
        return None
    result = []
    day = last
    while day >= first:
        previous = {record.previous for record in records.get(day, ())}
        if len(previous) != 1:
            return None
        preceding = previous.pop()
        result.append((day, preceding))
        day = preceding
    return list(reversed(result)) if result[-1][0] == first else None


def retained(records, previous):
    """Combine valid local minutes, without replacing already available values."""
    quotes, contracts, reference = {}, None, {}
    for record in records:
        if record.previous != previous:
            continue
        try:
            raw = record.quotes()
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            continue
        try:
            mapping = record.contracts()
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            mapping = None
        if mapping:
            if contracts is not None and contracts != mapping:
                raise ValueError("同日已有批次的合约映射冲突，请核对本机批次")
            contracts = mapping
        for code, frame in raw.items():
            quotes[code] = merge_quotes(quotes.get(code, pd.DataFrame()), frame)
        try:
            anchors = record.anchors()
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            continue
        for root, row in anchors.items():
            merged = reference.setdefault(root, {})
            for field, value in row.items():
                if pd.notna(value) and field not in merged:
                    merged[field] = value
    return quotes, contracts, reference


def closing_points(records):
    closes = {}
    for candidate in records:
        try:
            raw = candidate.quotes()
        except (OSError, KeyError, AttributeError, TypeError, ValueError):
            continue
        for code, _ in PRODUCTS.values():
            if code in closes or code not in raw:
                continue
            rows = raw[code]
            mask = source_timestamps(rows.timestamp).eq(pd.Timestamp(f"{candidate.day} 15:00"))
            valid = rows.loc[mask & rows.close.gt(0) & rows.close.lt(float("inf"))]
            if len(valid) == 1:
                row = valid.iloc[0]
                closes[code] = (float(row.close), row.source)
        if len(closes) == len(PRODUCTS):
            break
    return closes


def export_range(root, days, requested, reused, now, report):
    parent = local_path(root / "ranges")
    parent.mkdir(parents=True, exist_ok=True)
    name = f"{days[0].day}_to_{days[-1].day}_{now.strftime('%H%M%S')}_{uuid4().hex[:8]}"
    destination = parent / name
    basis_rows = 0
    usable = 0
    with TemporaryDirectory(prefix=".pending-", dir=parent) as directory:
        staged = Path(directory) / "range"
        staged.mkdir()
        with (
            (staged / "continuous_basis.csv").open("w", encoding="utf-8-sig", newline="") as data,
            (staged / "contract_map.csv").open("w", encoding="utf-8-sig", newline="") as mapping,
        ):
            for position, daily in enumerate(days):
                report(f"正在汇总连续档位 {position + 1}/{len(days)}")
                frame = daily.basis().sort_values(["minute_end", "series"], kind="stable")
                frame["minute_end"] = pd.to_datetime(frame.minute_end, utc=True).dt.tz_convert(TIMEZONE)
                validate_day(frame, daily.day, daily.contracts())
                usable += int(frame[["index_basis_points", "etf_basis_points", "etf_volume_shares",
                                     "future_volume"]].notna().all(axis=1).sum())
                frame.to_csv(data, index=False, header=position == 0)
                contract_map(frame).to_csv(mapping, index=False, header=position == 0)
                basis_rows += len(frame)
        summary = {
            "requested_from": str(requested[0] or days[0].day),
            "requested_to": str(requested[1] or days[-1].day),
            "first_session": str(days[0].day), "last_session": str(days[-1].day),
            "trading_days": len(days), "reused_days": reused, "processed_days": len(days) - reused,
            "usable_rows": usable, "complete_pct": round(100 * usable / basis_rows, 4),
            "basis_rows": basis_rows, "missing_minute_rows": sum(d.summary["missing_minute_rows"] for d in days),
            "incomplete_sessions": [str(d.day) for d in days if not d.summary.get("complete")],
            "daily_batches": [d.path.name for d in days],
        }
        (staged / "range_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        staged.rename(destination)
    return destination, summary


def select_series(root, first, last, series, field):
    parts, covered = [], set()
    columns = ["minute_end", "contract", field]
    try:
        cached = read_minutes(root, series[:2], first, last, series[2:])
    except FileNotFoundError:
        pass
    else:
        covered.update(cached.trade_date)
        parts.append(cached[columns])
    for day, records in sorted(catalog(root, str(first)[:7], str(last)[:7]).items()):
        if not first <= day <= last or day.isoformat() in covered:
            continue
        candidates = sorted(records, key=lambda record: bool(record.summary.get("complete")), reverse=True)
        for record in candidates:
            try:
                frame = pd.read_csv(local_path(record.path / "minute_basis.csv"), dtype={"slot": str},
                                    usecols=["minute_end", "trade_date", "product", "slot", "contract", field])
                mask = frame.trade_date.eq(day.isoformat()) & (frame["product"] + frame.slot.str.zfill(2)).eq(series)
                selected = frame.loc[mask, ["minute_end", "contract", field]]
            except (OSError, KeyError, AttributeError, TypeError, ValueError):
                continue
            if not selected.empty:
                selected = selected.assign(minute_end=pd.to_datetime(selected.minute_end, utc=True).dt.tz_convert(TIMEZONE))
                parts.append(selected)
                break
    if not parts:
        return pd.DataFrame(columns=columns)
    return pd.concat(parts, ignore_index=True).sort_values("minute_end", ignore_index=True)
