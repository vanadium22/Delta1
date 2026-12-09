"""Local, current-user protected connection settings for the tracking app."""

import json
from pathlib import Path
import re

from dashboard.marketdata.ddb_connection import app_endpoint, validate_endpoint
from dashboard.vpn_profile_settings import DEFAULT_FINGERPRINT, DEFAULT_GATEWAY, metadata
from index_strategy.history.protected_config import CredentialError, save_config

from .market import ROOT, local_path
from . import store


PROFILE_FILENAMES = {"ddb": "ddb.connection.local.json", "vpn": "vpn.connection.local.json"}
PROTECTED_SCHEME = "windows-dpapi-current-user-v1"


def profile_path(config, kind):
    return local_path(Path(config["DATABASE"]).parent / "connections" / PROFILE_FILENAMES[kind])


def active_ddb(config):
    """Preserve deliberate CLI overrides and use the webpage profile by default."""
    if config["DDB_PROFILE_EXPLICIT"]:
        return config["DDB_PROFILE"], config["PROFILE_ENDPOINT"], "explicit"
    saved = profile_path(config, "ddb")
    if saved.is_file():
        return saved, True, "saved"
    return config["DDB_PROFILE"], config["PROFILE_ENDPOINT"], "default"


def read_profile(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def protected(value):
    if isinstance(value, dict):
        return value.get("scheme") == PROTECTED_SCHEME and bool(value.get("data"))
    return False


def vpn_metadata(config):
    saved = profile_path(config, "vpn")
    selected = metadata(saved, saved)
    if selected:
        return selected
    shared = ROOT.parent.parent / "project/dolphindb_data/localsetting"
    dashboard = ROOT / "dashboard/localsetting/app"
    for profile, trust in (
        (shared / "sslvpn.json", shared / "sslvpn.trust.local.json"),
        (dashboard / "ddb_vpn.local.json", dashboard / "ddb_vpn.trust.local.json"),
    ):
        try:
            selected = metadata(local_path(profile), local_path(trust))
        except ValueError:
            continue
        if selected:
            return selected
    return {"gateway": DEFAULT_GATEWAY, "fingerprint": DEFAULT_FINGERPRINT}


def status(config):
    path, own_endpoint, source = active_ddb(config)
    selected = read_profile(path)
    local_ddb = read_profile(profile_path(config, "ddb"))
    endpoint = app_endpoint({})
    editing = local_ddb or (selected if own_endpoint else {})
    if editing:
        try:
            endpoint = validate_endpoint(editing.get("host"), editing.get("port"))
        except (TypeError, ValueError):
            pass
    vpn_path = profile_path(config, "vpn")
    return {
        "ddb": {
            "configured": bool(selected),
            "saved": protected(local_ddb.get("protected_credentials")),
            "source": source, "host": endpoint["host"], "port": endpoint["port"],
        },
        "vpn": {
            "saved": protected(read_profile(vpn_path).get("protected_credentials")),
            "gateway": vpn_metadata(config)["gateway"],
        },
        "wind": {
            "python": wind_python(config),
            "saved": bool(store.get_preference(config["DATABASE"], "wind_python")),
            "explicit": config.get("WIND_PYTHON_EXPLICIT", False),
        },
    }


def wind_python(config):
    if config.get("WIND_PYTHON_EXPLICIT"):
        return config["WIND_PYTHON"]
    return store.get_preference(config["DATABASE"], "wind_python") or config["WIND_PYTHON"]


def save(config, kind, payload):
    if not isinstance(payload, dict):
        raise ValueError("连接设置格式无效")
    if kind == "wind":
        selection = payload.get("python")
        if not isinstance(selection, str) or len(selection) > 1000:
            raise ValueError("请填写包含 WindPy 的 Python 完整路径")
        selection = selection.strip().strip('"')
        if selection:
            selected = Path(selection)
            if not selected.is_absolute() or not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?\.exe", selected.name, re.I):
                raise ValueError("请填写包含 WindPy 的 python.exe 完整路径")
            selected = local_path(selected)
            if not selected.is_file():
                raise ValueError("未找到该 Python，请核对文件路径")
            selection = str(selected)
        store.set_preference(config["DATABASE"], "wind_python", selection)
        return
    account = payload.get("account")
    password = payload.get("password")
    if (not isinstance(account, str) or not account.strip() or len(account) > 256
            or not isinstance(password, str) or not password or len(password) > 1024
            or "\0" in account or "\0" in password):
        raise ValueError("请填写有效的账号和密码")
    if kind == "ddb":
        host = payload.get("host")
        if not isinstance(host, str) or len(host) > 253:
            raise ValueError("请核对 DDB 主机地址和端口")
        try:
            endpoint = validate_endpoint(host, payload.get("port"))
        except (TypeError, ValueError):
            raise ValueError("请核对 DDB 主机地址和端口") from None
        new_profile = {**endpoint, "enable_ssl": True, "username": account.strip(), "password": password}
    elif kind == "vpn":
        approved = vpn_metadata(config)
        gateway = approved["gateway"]
        # The existing manual helper can open the same protected file for its
        # configuration and trust inputs, keeping the pair atomic.
        new_profile = {"url": gateway, "endpoint": gateway, "certificate_sha256": approved["fingerprint"],
                       "id": account.strip(), "password": password}
    else:
        raise ValueError("连接类型无效")
    try:
        save_config(profile_path(config, kind), new_profile)
    except (CredentialError, OSError, UnicodeError):
        raise ValueError("本机加密保存失败，请检查当前 Windows 用户和项目目录权限") from None
