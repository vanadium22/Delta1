"""Shared one-session download and export for the CLI and desktop App."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from .basis import PRODUCTS, TIMEZONE, align, calculate, minute_labels
from .ddb import anchors, dates, fetch, listed


REPO = Path(__file__).resolve().parents[1]
MAP_COLUMNS = ["trade_date", "series", "product", "slot", "contract", "expiry", "remaining_days", "index", "etf"]


def download(client, now, requested=None, report=None):
    if report:
        report("正在核对交易日和实际合约")
    day, previous = dates(client.session, now, requested)
    return download_day(client, day, previous, report)


def source_timestamps(values):
    times = pd.to_datetime(values, errors="raise")
    return times if times.dt.tz is None else times.dt.tz_convert(TIMEZONE).dt.tz_localize(None)


def merge_quotes(retained, incoming):
    """Fill absent fields only, preserving previously observed data."""
    if retained.empty:
        return incoming
    if incoming.empty:
        return retained
    old = retained.assign(timestamp=source_timestamps(retained.timestamp)).set_index("timestamp")
    new = incoming.assign(timestamp=source_timestamps(incoming.timestamp)).set_index("timestamp")
    old = old.assign(close=pd.to_numeric(old.close, errors="coerce").where(
        lambda value: value.gt(0) & value.lt(float("inf"))))
    if "volume" in old:
        old["volume"] = pd.to_numeric(old.volume, errors="coerce").where(
            lambda value: value.ge(0) & value.lt(float("inf")))
    return old.combine_first(new).reset_index()


def download_day(client, day, previous, report=None, *, quotes=None, contracts=None,
                 reference=None, previous_closes=None):
    contracts = contracts or listed(client.session, day)
    quotes = quotes or {}
    labels = minute_labels(day)
    symbols = [code for pair in PRODUCTS.values() for code in pair]
    symbols += [code for group in contracts.values() for code, _ in group]
    aligned, audit, raw = {}, {}, []
    for position, code in enumerate(symbols, 1):
        cached = quotes.get(code, pd.DataFrame())
        source = cached.source.iloc[0] if "source" in cached and not cached.empty else None
        info = {"source": source, "source_rows": len(cached)}
        cached_values, _ = align(cached, labels, info)
        required = cached_values.close.isna()
        if code.endswith(".CFE") or code in {etf for _, etf in PRODUCTS.values()}:
            required |= cached_values.volume.isna()
        incoming = pd.DataFrame()
        if required.any():
            if report:
                report(f"{day}  {position}/{len(symbols)}  {code}  缺 {required.sum()} 分钟")
            incoming, incoming_info = fetch(client, code, day, "1m", labels=None if cached.empty else labels[required])
            info = {**incoming_info, "source_rows": len(cached)}
        frame = merge_quotes(cached, incoming)
        info["source_rows"] = len(frame) + info.get("duplicates_removed", 0)
        aligned[code], audit[code] = align(frame, labels, info)
        audit[code]["downloaded_rows"] = len(incoming)
        audit[code]["retained_rows"] = len(cached)
        raw.append(frame.assign(symbol=code, source=info["source"]))
    if report:
        report("正在对齐分钟并计算两套基差")
    reference = anchors(client, previous, day, reference, previous_closes)
    basis = calculate(day, aligned, contracts, reference)
    return day, previous, pd.concat(raw, ignore_index=True), audit, basis, reference


def contract_map(basis):
    return basis[MAP_COLUMNS].drop_duplicates().sort_values(["trade_date", "product", "slot"])


def summarize(day, previous, raw, audit, basis, reference):
    coverage = pd.DataFrame([
        {"symbol": code, "source": record["source"], "source_rows": record["source_rows"],
         "identical_duplicates_removed": record["identical_duplicates_removed"],
         "regular_rows": record["regular_rows"], "expected_rows": record["expected_rows"],
         "missing_rows": len(record["missing_labels"]), "invalid_closes": len(record["invalid_close_labels"]),
         "missing_volume_rows": len(record["missing_volume_labels"]),
         "excluded_rows": len(record["excluded_labels"]), "first_minute": record["regular_start"],
         "last_minute": record["regular_end"]}
        for code, record in audit.items()
    ])
    value_columns = ["index_basis_points", "etf_basis_points", "index_annualized_pct", "etf_annualized_pct"]
    counts = {col: int(basis[col].notna().sum()) for col in value_columns}
    missing_anchors = [root for root, row in reference.items() if pd.isna(row["etf_scale"])]
    annual_expected = int(basis.remaining_days.gt(0).sum())
    summary = {
        "trade_date": str(day), "anchor_date": str(previous), "symbols": len(audit),
        "expected_minutes_per_symbol": len(minute_labels(day)), "raw_rows": len(raw),
        "basis_rows": len(basis), "valid_basis_rows": counts, "expected_annualized_rows": annual_expected,
        "missing_anchors": missing_anchors,
        "missing_minute_rows": int(coverage.missing_rows.sum()),
        "invalid_closes": int(coverage.invalid_closes.sum()),
        "future_missing_volume_rows": int(coverage.loc[
            coverage.symbol.str.endswith(".CFE"), "missing_volume_rows"].sum()),
        "etf_missing_volume_rows": int(coverage.loc[
            coverage.symbol.isin([etf for _, etf in PRODUCTS.values()]), "missing_volume_rows"].sum()),
    }
    summary["complete"] = not any([
        summary["missing_anchors"], summary["missing_minute_rows"],
        summary["invalid_closes"], summary["etf_missing_volume_rows"], summary["future_missing_volume_rows"],
        any(counts[col] != len(basis) for col in value_columns[:2]),
        any(counts[col] != annual_expected for col in value_columns[2:]),
    ])
    return summary, coverage


def write_sample(destination, day, previous, raw, audit, basis, reference):
    summary, coverage = summarize(day, previous, raw, audit, basis, reference)
    destination.mkdir(parents=True, exist_ok=False)
    raw.to_csv(destination / "ddb_minutes.csv", index=False, encoding="utf-8-sig")
    coverage.to_csv(destination / "coverage.csv", index=False, encoding="utf-8-sig")
    basis.to_csv(destination / "minute_basis.csv", index=False, encoding="utf-8-sig")
    contract_map(basis).to_csv(destination / "contract_map.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame.from_dict(reference, orient="index").rename_axis("product").to_csv(
        destination / "anchors.csv", encoding="utf-8-sig")
    (destination / "quality.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (destination / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return summary


def export_sample(destination, sample):
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Publish the batch only after every file, including its summary, is written.
    with TemporaryDirectory(prefix=".pending-", dir=destination.parent) as directory:
        staged = Path(directory) / "sample"
        summary = write_sample(staged, *sample)
        staged.rename(destination)
    return summary
