"""Run the desktop download away from the GUI thread."""
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pandas as pd

from dashboard.marketdata import ddb_vpn
from dashboard.marketdata.history_maintenance import CredentialsUnavailable, DDBConnectionError, open_direct
from index_strategy.history.protected_config import CredentialError, load_config

from .app_settings import local_path, output_directory
from .basis import TIMEZONE
from .sample import download, export_sample


@dataclass(frozen=True)
class Result:
    directory: Path
    summary: dict
    coverage: tuple
    latest_basis: pd.DataFrame


def run(settings, destination, requested, report, stopped):
    output = output_directory(destination)

    def progress(message):
        ddb_vpn.check_stop(stopped)
        report(message)

    progress("正在检查公司数据网络，必要时自动连接 JC VPN")
    connection = load_config(settings.ddb)
    try:
        vpn_config, trust = settings.vpn_files()
        route = ddb_vpn.ensure_connected(connection, vpn_config, trust, stop_file=stopped)
    finally:
        connection.clear()
    progress("已自动连接 JC VPN，正在登录 DDB" if route["mode"] == "native_login"
             else "DDB 网络已连通，正在登录")
    client = open_direct(settings.ddb)
    now = pd.Timestamp.now(tz=TIMEZONE)
    try:
        sample = download(client, now, requested, report=progress)
    finally:
        client.close()
    day, _, _, audit, basis, _ = sample
    progress("正在保存分钟行情、基差和覆盖检查")
    directory = local_path(output / f"{day}_{now.strftime('%H%M%S')}_{uuid4().hex[:8]}")
    summary = export_sample(directory, sample)
    latest = basis.loc[basis.minute_end.eq(basis.minute_end.max())]
    return Result(directory, summary, tuple(audit.items()), latest)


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
        return "读写失败。请检查所选目录的权限和剩余空间。"
    if isinstance(error, ValueError) and str(error).startswith((
        "请求日期尚未收盘", "中金所交易日历", "未查到四个有效挂牌期限",
        "请选择", "仓库内请选择", "保存位置", "本机 JC VPN 配置", "DDB 分钟标签",
    )):
        return str(error)
    return f"下载或处理未完成（{type(error).__name__}）。请重试，或记录发生错误时的阶段。"
