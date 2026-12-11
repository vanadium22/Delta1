"""Download, align and audit one completed trading session."""
import argparse
from datetime import date
import json
from pathlib import Path

import pandas as pd

from dashboard.marketdata.history_maintenance import open_direct
from index_strategy.history.downloader import DEFAULT_CONFIG

from .basis import PRODUCTS, TIMEZONE, align, calculate, minute_labels
from .ddb import anchors, dates, fetch, listed


REPO = Path(__file__).resolve().parents[1]


def download(client, now, requested=None):
    day, previous = dates(client.session, now, requested)
    contracts = listed(client.session, day)
    labels = minute_labels(day)
    symbols = [code for pair in PRODUCTS.values() for code in pair]
    symbols += [code for group in contracts.values() for code, _ in group]
    aligned, audit, raw = {}, {}, []
    for code in symbols:
        frame, info = fetch(client, code, day, "1m")
        aligned[code], audit[code] = align(frame, labels, info)
        raw.append(frame.assign(symbol=code, source=info["source"]))
    reference = anchors(client, previous, day)
    basis = calculate(day, aligned, contracts, reference)
    return day, previous, pd.concat(raw, ignore_index=True), audit, basis, reference


def write_sample(destination, day, previous, raw, audit, basis, reference):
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
        "etf_missing_volume_rows": int(coverage.loc[
            coverage.symbol.isin([etf for _, etf in PRODUCTS.values()]), "missing_volume_rows"].sum()),
    }
    summary["complete"] = not any([
        summary["missing_anchors"], summary["missing_minute_rows"],
        summary["invalid_closes"], summary["etf_missing_volume_rows"],
        any(counts[col] != len(basis) for col in value_columns[:2]),
        any(counts[col] != annual_expected for col in value_columns[2:]),
    ])
    destination.mkdir(parents=True, exist_ok=False)
    raw.to_csv(destination / "ddb_minutes.csv", index=False, encoding="utf-8-sig")
    coverage.to_csv(destination / "coverage.csv", index=False, encoding="utf-8-sig")
    basis.to_csv(destination / "minute_basis.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame.from_dict(reference, orient="index").rename_axis("product").to_csv(
        destination / "anchors.csv", encoding="utf-8-sig")
    (destination / "quality.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (destination / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, help="指定已收盘的交易日，默认取最近一个")
    parser.add_argument("--ddb-config", type=Path, default=DEFAULT_CONFIG, help="公司 DDB 本机配置")
    args = parser.parse_args(argv)
    config = args.ddb_config.resolve()
    if config.drive.upper() == "Z:" or str(config).startswith(("\\\\", "//")):
        parser.error("DDB 配置须位于本机授权目录")
    now = pd.Timestamp.now(tz=TIMEZONE)
    client = open_direct(config)
    try:
        sample = download(client, now, args.date)
    finally:
        client.close()
    relative = Path("local_artifacts/validation") / now.date().isoformat() / "minute_etf_basis"
    destination = (REPO / relative / f"{sample[0]}_{now.strftime('%H%M%S_%f')}").resolve()
    if not destination.is_relative_to(REPO / relative):
        raise ValueError("验证目录指向项目目录之外")
    summary = write_sample(destination, *sample)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"输出目录 {destination}")
    return 0 if summary["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
