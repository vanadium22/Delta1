"""Download, align and audit one completed trading session."""
import argparse
from datetime import date
import json
from pathlib import Path

import pandas as pd

from dashboard.marketdata.history_maintenance import open_direct
from index_strategy.history.downloader import DEFAULT_CONFIG

from .basis import TIMEZONE
from .sample import REPO, download, export_sample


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
    summary = export_sample(destination, sample)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"输出目录 {destination}")
    return 0 if summary["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
