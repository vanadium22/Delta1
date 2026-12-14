"""Run the desktop download away from the GUI thread."""
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pandas as pd

from dashboard.marketdata import ddb_vpn
from dashboard.marketdata.bars import _writer_lock
from dashboard.marketdata.history_maintenance import CredentialsUnavailable, DDBConnectionError, open_direct
from index_strategy.history.protected_config import CredentialError, load_config

from .app_settings import local_path, output_directory
from .basis import TIMEZONE
from .ddb import date_pairs, dates, last_closed_date
from .range_history import Daily, catalog, closing_points, export_range, known_pairs, retained
from .sample import download_day, export_sample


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
        records = catalog(output)
        pairs = known_pairs(records, first, last) if first else None
        client = None

        def session():
            nonlocal client
            if client is None:
                client = connect(settings, progress, stopped)
                cleanup.callback(client.close)
            return client

        if pairs is None:
            pairs = (date_pairs(session().session, now, first, last)
                     if first else [dates(session().session, now)])
        selected = []
        reused = 0
        for position, (day, previous) in enumerate(pairs, 1):
            progress(f"正在检查 {day}  ·  {position}/{len(pairs)}")
            current = records.get(day, ())
            cached = next((item for item in current if item.previous == previous and item.complete()), None)
            if cached is not None:
                selected.append(cached)
                reused += 1
                continue
            quotes, contracts, reference = retained(current, previous)
            previous_closes = closing_points(records.get(previous, ()))
            sample = download_day(session(), day, previous, progress, quotes=quotes, contracts=contracts,
                                  reference=reference, previous_closes=previous_closes)
            progress(f"正在保存 {day} 的分钟行情及基差")
            folder = local_path(output / f"{day}_{now.strftime('%H%M%S')}_{uuid4().hex[:8]}")
            summary = export_sample(folder, sample)
            new_day = Daily(folder, day, previous, summary)
            records.setdefault(day, []).insert(0, new_day)
            selected.append(new_day)
        directory, summary = export_range(output, selected, requested, reused, now, progress)
        basis = selected[-1].basis()
        latest = basis.loc[basis.minute_end.eq(basis.minute_end.max())]
        return Result(directory, summary, tuple(selected[-1].quality().items()), latest, tuple(selected))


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
