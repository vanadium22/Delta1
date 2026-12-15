"""Run the desktop download away from the GUI thread."""
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date
from itertools import groupby
import json
from pathlib import Path
from time import monotonic

import pandas as pd

from dashboard.marketdata import ddb_vpn
from dashboard.marketdata.bars import _atomic_bytes, _writer_lock
from dashboard.marketdata.history_maintenance import CredentialsUnavailable, DDBConnectionError, open_direct
from index_strategy.history.protected_config import CredentialError, load_config

from .app_settings import local_path, output_directory
from .basis import TIMEZONE
from .ddb import date_pairs, dates, last_closed_date
from .local_history import Partition, describe, inventory, publish, usable
from .monthly import collect
from .range_history import Daily, known_pairs
from .research import validate_day
from .sample import contract_map


@dataclass(frozen=True)
class Result:
    directory: Path
    summary: dict
    coverage: tuple
    latest_basis: pd.DataFrame
    sessions: tuple


def connect(settings, progress, stopped):
    progress("正在检查公司数据网络，必要时自动连接 JC VPN")
    connection = load_config(settings.ddb)
    try:
        vpn_config, trust = settings.vpn_files()
        route = ddb_vpn.ensure_connected(connection, vpn_config, trust, stop_file=stopped)
    finally:
        connection.clear()
    progress("已自动连接 JC VPN，正在登录 DDB" if route["mode"] == "native_login"
             else "DDB 网络已连通，正在登录")
    return open_direct(settings.ddb)


def review(output, selected, reused=0):
    if not selected:
        return None
    total = sum(d.summary["basis_rows"] for d in selected)
    count = sum(d.summary["usable_rows"] for d in selected)
    summary = dict(first_session=str(selected[0].day), last_session=str(selected[-1].day),
                   trading_days=len(selected), reused_days=reused, processed_days=len(selected)-reused,
                   usable_rows=count, basis_rows=total, complete_pct=round(100 * count / total, 4),
                   missing_minute_rows=sum(d.summary["missing_minute_rows"] for d in selected),
                   incomplete_sessions=[str(d.day) for d in selected if not d.summary["complete"]])
    last = selected[-1]
    basis = last.basis()
    latest = basis.loc[basis.minute_end.eq(basis.minute_end.max())]
    return Result(output, summary, tuple(last.quality().items()), latest, tuple(selected))


def local_result(destination):
    output = output_directory(destination)
    selected = []
    for day, items in sorted(inventory(output).items()):
        for item in items:
            if isinstance(item, Partition):
                selected.append(item)
                break
            try:
                frame = item.basis()
                item.quality()
                item.summary.update(usable_rows=usable(frame), complete=item.complete())
            except (ValueError, KeyError, AttributeError, OSError):
                continue
            selected.append(item)
            break
    return review(output, selected)


def calendar_pairs(output, records, requested, session, now):
    first, last = requested
    pairs = known_pairs(records, first, last) if first else None
    if pairs:
        return pairs
    path = local_path(output / ".minute_etf_basis" / "calendar.json")
    windows = []
    if first and path.is_file():
        try:
            windows = json.loads(path.read_text(encoding="utf8"))
            for start, end, saved in windows:
                if start <= str(first) and str(last) <= end:
                    pairs = [(date.fromisoformat(d), date.fromisoformat(p))
                             for d, p in saved if str(first) <= d <= str(last)]
                    if pairs:
                        return pairs
        except (ValueError, TypeError):
            windows = []
    schedule_path = local_path(path.with_name("next_session.json"))
    try:
        schedule = json.loads(schedule_path.read_text(encoding="utf8"))
    except (FileNotFoundError, ValueError):
        schedule = {}
    if not first:
        pairs = [dates(session().session, now, calendar=schedule)]
        _atomic_bytes(schedule_path, json.dumps(schedule).encode())
        return pairs
    pairs = date_pairs(session().session, now, first, last, calendar=schedule)
    _atomic_bytes(schedule_path, json.dumps(schedule).encode())
    retained = [w for w in windows if w[0] < str(first) or w[1] > str(last)]
    _atomic_bytes(path, json.dumps([[first, last, pairs], *retained], default=str).encode())
    return pairs


def run(settings, destination, requested, report, stopped):
    output = output_directory(destination)
    first, last = requested
    now = pd.Timestamp.now(tz=TIMEZONE)
    if first and (first > last or last > last_closed_date(now)):
        raise ValueError("请选择已收盘的日期范围，开始日须早于或等于结束日")

    def progress(message):
        ddb_vpn.check_stop(stopped)
        report(message)

    lock_root = local_path(output / ".minute_etf_basis")
    local_path(lock_root / "writer.lock")
    with _writer_lock(lock_root), ExitStack() as cleanup:
        progress("正在核对保存目录中的已有批次")
        started = monotonic()
        records = inventory(output, cache=True, first=first, last=last)
        client = None

        def session():
            nonlocal client
            ddb_vpn.check_stop(stopped)
            if client is None:
                client = connect(settings, progress, stopped)
                cleanup.callback(client.close)
            return client

        pairs = calendar_pairs(output, records, requested, session, now)
        reused = done = 0
        for month, group in groupby(pairs, key=lambda pair: str(pair[0])[:7]):
            days = list(group)
            updates, pending = [], []

            def stage(message):
                elapsed = monotonic() - started
                eta = f"{elapsed * (len(pairs)-done)/done:.0f}s" if done else "估算中"
                progress(f"{month} · 已完成 {done}/{len(pairs)} 日 · 用时 {elapsed:.0f}s · 剩余 {eta} · {message}")

            try:
                stage("检查本地分区")
                for day, previous in days:
                    ddb_vpn.check_stop(stopped)
                    cached = next((item for item in records.get(day, ())
                                   if item.previous == previous and item.complete()), None)
                    if cached is None:
                        pending.append((day, previous))
                        continue
                    if not isinstance(cached, Partition):
                        frame = cached.basis()
                        frame["minute_end"] = pd.to_datetime(frame.minute_end, utc=True).dt.tz_convert(TIMEZONE)
                        validate_day(frame, day, cached.contracts())
                        updates.append((frame, dict(cached.summary, audit=cached.quality(),
                                                    reference=cached.anchors(), usable_rows=usable(frame))))
                    reused += 1
                    done += 1
                if pending:
                    for sample in collect(session, pending, records, stage):
                        frame = sample[4]
                        validate_day(frame, sample[0], Daily.parse_contracts(contract_map(frame), sample[0]))
                        updates.append((frame, describe(sample)))
                        done += 1
                        if not stopped():
                            stage(f"已处理 {sample[0]}")
            finally:
                publish(output, month, records, updates)
            stage("分区已保存" if updates else "完整分区已跳过")
        return review(output, [records[day][0] for day, _ in pairs], reused)


def error_message(error):
    if isinstance(error, ddb_vpn.VPNError):
        if error.code == "configuration":
            return "DDB 当前不可达。请在「账号设置」保存 JC VPN 网关、证书指纹和账号后重试。"
        return ddb_vpn.message(error)
    if isinstance(error, (CredentialError, CredentialsUnavailable)):
        return "DDB 凭据不可读或登录失败。请用当前 Windows 用户重新核对并保存账号设置。"
    if isinstance(error, DDBConnectionError):
        return "DDB 连接未建立。请检查已保存的 DDB 地址、端口和 JC VPN 状态。"
    if isinstance(error, OSError):
        if getattr(error, "lock_operation", "") == "acquire_byte_lock":
            return "当前保存目录已有下载任务在运行。"
        return "读写失败。请检查所选目录的权限和剩余空间。"
    if isinstance(error, ValueError) and str(error).startswith((
        "请求日期尚未收盘", "中金所交易日历", "未查到四个有效挂牌期限",
        "请选择", "仓库内请选择", "保存位置", "本机 JC VPN 配置", "DDB 分钟标签", "所选范围", "同日已有", "保存的分钟",
    )):
        return str(error)
    return f"下载或处理未完成（{type(error).__name__}）。请重试，或记录发生错误时的阶段。"
