"""V0.1 offline worker. Only stdlib, synthetic events and local static file reads."""
import configparser
import json
import os
from pathlib import Path
import struct
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).absolute().parent))
    from local_paths import local_path
else:
    from .local_paths import local_path


# V0.2 contract: named queries only. No user-defined function numbers or payloads.
QUERIES = {
    "login": (10001, "登录", "user_token version_no"),
    "heartbeat": (10000, "心跳", ""),
    "account": (30001, "账户", "account_code"),
    "asset": (30002, "资产单元", "asset_no"),
    "portfolio": (30003, "组合", "combi_no"),
    "holder": (30004, "交易股东", "stockholder_id"),
    "etf": (30011, "证券信息", "stock_code market_no"),
    "contract": (30010, "期货合约", "stock_code multiple last_trade_date price_interval"),
    "cash": (34001, "证券资金", "enable_balance_t0 enable_balance_t1"),
    "margin": (34003, "期货保证金", "enable_deposit_balance cffe_futures_balance_enable"),
    "shares": (31001, "ETF 持仓", "current_amount enable_amount"),
    "sellable": (31017, "ETF 可卖", "enable_amount"),
    "lots": (31003, "期货持仓", "position_flag current_amount"),
    "closable": (31018, "期货可平", "enable_share"),
    "orders": (32001, "证券委托", "entrust_no entrust_state"),
    "futures_orders": (32003, "期货委托", "entrust_no entrust_state"),
    "fills": (33001, "证券成交", "deal_no deal_amount deal_price"),
    "futures_fills": (33003, "期货成交", "deal_no deal_amount deal_price"),
}
LOCAL = {"host": "主程序环境", "sdk": "SDK 二进制", "runtime": "候选 Python 3.7",
         "business": "业务配置", "subscriber": "订阅配置"}
SCENARIOS = {"push": "重复及乱序成交", "disconnect": "断线与迟到回调",
             "errors": "超时、权限与缺字段"}
STEPS = {**LOCAL, **{k: v[1] for k, v in QUERIES.items()}, **SCENARIOS}
# Only these constants and generated missing-key codes may leave the worker.
MESSAGES = {
    "ok": ("通过", "静态检查通过，实际加载与通信仍待公司验证。"),
    "sample": ("模拟通过", "合成数据验证通过，未调用真实接口。"),
    "skip": ("未验证", "没有指定目录。可先反馈报告，请 IT 提供对应文件。"),
    "path": ("失败", "请填写本机实体目录的绝对路径，避开网络盘、链接和映射盘。"),
    "host": ("失败", "请使用 Windows 64 位公司研究环境，Python 至少 3.10。"),
    "read": ("失败", "文件无法读取或过大，请核对本机读权限和官方文件。"),
    "pe": ("失败", "PE 文件结构或架构不符，请核对原厂 AMD64 文件。"),
    "abi": ("失败", "未找到预期的 CPython 3.7 与 T2SDK 依赖，请确认 SDK 版本。"),
    "vc": ("未验证", "候选 Python 目录及系统目录未找到完整 x64 VC 运行库，请 IT 核对 MSVCP140、VCRUNTIME140 和 UCRT。"),
    "ini": ("失败", "配置编码或格式异常，请 IT 核实 UTF-8/GBK 及重复字段。"),
    "replace": ("提示", "订阅替换已开启或取值未知。请 IT 确认独立订阅标识及替换策略。"),
    "filters": ("提示", "过滤项数量或名称偏离单操作员模板，请 IT 确认订阅范围。"),
    "worker": ("失败", "离线进程或协议异常，请检查公司 Python 及子进程权限。"),
    "timeout": ("超时", "离线进程超时，请检查磁盘、终端防护与子进程权限。"),
    "stopped": ("已停止", "本次检查已取消，可重新执行。"),
    "mock": ("失败", "离线回报校验异常，请反馈脱敏摘要。"),
}
PYD = "py_t2sdk.cp37-win_amd64.pyd"
BINARY = (PYD, "t2sdk.dll", "python.exe", "python37.dll")
INI = {"business": "t2sdk.ini", "subscriber": "subscriber.ini"}
BASE_KEYS = ("servers", "license_file")
SUB_KEYS = ("biz_name", "topic_name", "filter_count", "filter_name1", "filter_value1",
            "is_rebulid", "is_replace", "send_interval")
for item in (*BINARY, *INI.values(), "license.dat", *BASE_KEYS, *SUB_KEYS):
    MESSAGES["missing_" + item] = ("缺少", "请 IT 核实文件或非空配置项 " + item)


def imports(data):
    """Read AMD64 PE32+ normal import table without mapping the image."""
    def num(pos, fmt="<I"):
        return struct.unpack_from(fmt, data, pos)[0]

    h = num(60)
    if (data[:2] != b"MZ" or data[h:h+4] != b"PE\0\0" or num(h+4, "<H") != 0x8664
            or num(h+24, "<H") != 0x20B or not 1 <= num(h+6, "<H") <= 96):
        raise ValueError
    start = h + 24 + num(h+20, "<H")

    def offset(rva):
        for i in range(start, start + 40 * num(h+6, "<H"), 40):
            delta = rva - num(i+12)
            if 0 <= delta < num(i+16):
                return num(i+20) + delta
        raise ValueError

    table = offset(num(h+144))
    names = set()
    for pos in range(table, table + 256 * 20, 20):
        if not num(pos+12):
            if not names:
                raise ValueError
            return names
        p = offset(num(pos+12))
        names.add(data[p:data.index(b"\0", p, p+256)].lower())
    raise ValueError


def runtime_present(root):
    # Presence and architecture only. Never resolve DLLs using PATH or INI values.
    dirs = [root]
    if os.name == "nt" and os.environ.get("SystemRoot"):
        dirs.append(local_path(Path(os.environ["SystemRoot"]) / "System32"))
    for name in ("MSVCP140.dll", "VCRUNTIME140.dll", "ucrtbase.dll"):
        for directory in dirs:
            candidate = local_path(directory / name)
            if candidate.is_file():
                with candidate.open("rb") as stream:
                    header = stream.read(4096)
                if len(header) < 64 or header[:2] != b"MZ":
                    return False
                h = struct.unpack_from("<I", header, 60)[0]
                if header[h:h+6] != b"PE\0\0\x64\x86":
                    return False
                break
        else:
            return False
    return True


def static_check(key, folder, *, separate_license=False):
    if key == "host":
        return "ok" if os.name == "nt" and sys.maxsize > 2**32 and sys.version_info >= (3, 10) else "host"
    if not folder:
        return "skip"
    try:
        root = local_path(folder)
        if not root.is_dir():
            return "path"
        names = {"sdk": (*BINARY[:2], "license.dat"), "runtime": BINARY[2:]}.get(key)
        if key == "sdk" and separate_license:
            names = BINARY[:2]
        for name in names or (INI[key],):
            path = local_path(root / name)
            if not path.is_file() or not path.stat().st_size:
                return "missing_" + name
            if name == "license.dat":
                continue
            with path.open("rb") as source:
                limit = 64 * 1024**2 if names else 256 * 1024
                data = source.read(limit + 1)
            if len(data) > limit:
                return "read"
            if names:
                try:
                    deps = imports(data)
                except (ValueError, struct.error, OverflowError):
                    return "pe"
                if name == PYD and not {b"python37.dll", b"t2sdk.dll"} <= deps:
                    return "abi"
                if name == "python.exe" and b"python37.dll" not in deps:
                    return "abi"
            else:
                return check_ini(data, key == "subscriber")
        if key == "runtime" and not runtime_present(root):
            return "vc"
        return "ok"
    except ValueError:
        return "path"
    except OSError:
        return "read"


def check_ini(data, sub):
    parser = configparser.ConfigParser(interpolation=None)
    try:
        try:
            raw = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raw = data.decode("gb18030")
        parser.read_string(raw)
        for section, keys in [("t2sdk", BASE_KEYS), ("subscribe", SUB_KEYS if sub else ())]:
            for field in keys:
                if not parser.get(section, field, fallback="").strip():
                    return "missing_" + field
        if sub:
            cfg = parser["subscribe"]
            if cfg["is_replace"] != "0":
                return "replace"
            if cfg["filter_count"] != "1" or cfg["filter_name1"] != "operator_no":
                return "filters"
            if cfg["is_rebulid"] not in ("0", "1") or int(cfg["send_interval"]) < 0:
                return "ini"
        return "ok"
    except (configparser.Error, ValueError):
        return "ini"


def parse_response(key, header, rows):
    """Classify a decoded reply. Ambiguous codes never imply success."""
    code = header.get("ErrorCode")
    if type(code) is not int:
        return "schema"
    if code:
        return {1000: "expired", 1500: "permission", 4003: "permission",
                2001: "unknown"}.get(abs(code), "review")
    if key == "heartbeat":
        return "ok"
    if not rows:
        return "schema" if key == "login" else "empty"
    fields = QUERIES[key][2].split()
    return "ok" if all(isinstance(row, dict) and all(row.get(f) not in (None, "") for f in fields)
                       for row in rows) else "schema"


class Replay:
    """One synthetic order and one connection generation, never account state."""
    def __init__(self):
        self.connected = True
        self.deals = {}

    def receive(self, event):
        if not self.connected:
            return "frozen"
        ident, qty = event["deal_no"], event["deal_amount"]
        if ident in self.deals:
            return "duplicate" if self.deals[ident] == qty else "conflict"
        self.deals[ident] = qty
        return "accepted"


# Independent fixtures. No real identifiers, account data or terminal credentials.
SAMPLES = {
    "login": {"user_token": "synthetic", "version_no": "test"},
    "account": {"account_code": "A"}, "asset": {"asset_no": "B"},
    "portfolio": {"combi_no": "C"}, "holder": {"stockholder_id": "D"},
    "etf": {"stock_code": "ETF", "market_no": "1"},
    "contract": {"stock_code": "FUT", "multiple": 300, "last_trade_date": 20300101,
                 "price_interval": 0.2},
    "cash": {"enable_balance_t0": 0, "enable_balance_t1": 1},
    "margin": {"enable_deposit_balance": 1, "cffe_futures_balance_enable": 0},
    "shares": {"current_amount": 100, "enable_amount": 0},
    "sellable": {"enable_amount": 0}, "closable": {"enable_share": 1},
    "lots": {"position_flag": "2", "current_amount": 1},
    "orders": {"entrust_no": 1, "entrust_state": "6"},
    "futures_orders": {"entrust_no": 2, "entrust_state": "7"},
    "fills": {"deal_no": "A", "deal_amount": 100, "deal_price": 4.0},
    "futures_fills": {"deal_no": "B", "deal_amount": 1, "deal_price": 4000.0},
}


def simulate(key):
    if key in QUERIES:
        rows = [SAMPLES[key]] if key != "heartbeat" else []
        return parse_response(key, {"ErrorCode": 0}, rows) == "ok"
    replay = Replay()
    first = {"deal_no": "A", "deal_amount": 1}
    if key == "push":
        second = {"deal_no": "B", "deal_amount": 2}
        return ([replay.receive(e) for e in (second, first, second)] ==
                ["accepted", "accepted", "duplicate"] and sum(replay.deals.values()) == 3)
    if key == "disconnect":
        replay.connected = False
        return replay.receive(first) == "frozen" and not replay.deals
    if key == "errors":
        return all(parse_response("login", {"ErrorCode": code}, [{}]) == expected
                   for code, expected in [(2001, "unknown"), (-1500, "permission"), (0, "schema")])
    return False


def dispatch(request):
    if not isinstance(request, dict) or set(request) != {"version", "step", "folder"}:
        return "worker"
    key = request["step"]
    if (request["version"] != "offline-1" or not isinstance(key, str) or key not in STEPS
            or not isinstance(request["folder"], str)):
        return "worker"
    if key in LOCAL:
        return static_check(key, request["folder"])
    return "sample" if simulate(key) else "mock"


if __name__ == "__main__":
    try:
        result = dispatch(json.loads(sys.stdin.buffer.read(65536)))
    except Exception:
        result = "worker"
    print(json.dumps({"result": result}))
