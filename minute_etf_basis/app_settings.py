"""Local App configuration, DPAPI credentials and output-directory boundaries."""
import json
from pathlib import Path
import re

from dashboard.marketdata.bars import _atomic_bytes, _json_bytes, _writer_lock
from dashboard.marketdata.ddb_connection import validate_endpoint
from dashboard.vpn_profile_settings import prepare
from index_strategy.history.protected_config import load_config, save_config

from .local_paths import OUTPUT_ERROR, local_path
from .sample import REPO


LOCAL_ARTIFACTS = REPO / "local_artifacts"
DEFAULT_OUTPUT = LOCAL_ARTIFACTS / "minute_etf_basis"
DEFAULT_HOME = Path(__file__).parent / "localsetting"


def output_directory(value):
    path = local_path(value)
    if path.is_relative_to(REPO) and not path.is_relative_to(LOCAL_ARTIFACTS):
        raise ValueError("仓库内请选择 local_artifacts 下的目录，行情文件保留在 Git 忽略区。")
    if path.exists() and not path.is_dir():
        raise ValueError("保存位置必须是目录。")
    return path


class Settings:
    def __init__(self, home=DEFAULT_HOME):
        self.home = local_path(home)
        self.data = self.read()

    def read(self):
        path = local_path(self.home / "app.local.json")
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        if not isinstance(value, dict):
            raise ValueError("本机 App 设置格式无效。")
        return value

    def update(self, **changes):
        path = local_path(self.home / "app.local.json")
        local_path(self.home / "writer.lock")
        with _writer_lock(self.home):
            data = {**self.read(), **changes}
            _atomic_bytes(path, _json_bytes(data))
        self.data = data

    @property
    def ddb(self):
        return local_path(self.home / "ddb.connection.local.json")

    def vpn_files(self):
        identifier = self.data.get("vpn_profile", "")
        if identifier and (not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier)):
            raise ValueError("本机 JC VPN 配置引用无效。")
        base = local_path(self.home / "vpn_profiles")
        name = "ddb-vpn-" + identifier
        return local_path(base / f"{name}.local.json"), local_path(base / f"{name}.trust.local.json")

    def save_ddb(self, host, port, username, password, ssl):
        target = self.ddb
        endpoint = validate_endpoint(host, port)
        if not username.strip():
            raise ValueError("请输入 DDB 账号。")
        save_credentials(target, {**endpoint, "enable_ssl": bool(ssl), "username": username.strip()}, password)

    def save_vpn(self, gateway, fingerprint, username, password):
        connection, _ = self.vpn_files()
        if not username.strip():
            raise ValueError("请输入 JC VPN 账号。")
        secret = password or stored_password(connection)
        saved = prepare(self.home, gateway, fingerprint, username.strip(), secret)
        name = Path(saved["history_vpn_config"]).name
        self.update(vpn_profile=name.removeprefix("ddb-vpn-").removesuffix(".local.json"))


def stored_password(path):
    saved = load_config(path) if path.is_file() else {}
    password = saved.get("password", "")
    saved.clear()
    if not password:
        raise ValueError("首次配置时请输入密码。")
    return password


def save_credentials(path, nonsecret, password):
    save_config(path, {**nonsecret, "password": password or stored_password(path)})


def credential_fields(path, keys):
    if not path.is_file():
        return {}
    values = load_config(path)
    try:
        return {key: values.get(key) for key in keys}
    finally:
        values.clear()
