"""Isolated workers for authorized data sources. The web server never starts Wind."""

from datetime import datetime, timedelta, timezone
from contextlib import nullcontext
import json
from math import isfinite
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
CHINA = timezone(timedelta(hours=8))
CODE = re.compile(r"\d{6}\.(SH|SZ|CSI)")
DDB_SESSION_BATCH = 30


def china_now():
    return datetime.now(CHINA)


def local_path(path):
    path = Path(path)
    if path.drive.upper() == "Z:" or path.drive.startswith("\\\\"):
        raise ValueError("请选择授权的本机文件路径")
    resolved = path.resolve()
    if resolved.drive.upper() == "Z:" or resolved.drive.startswith("\\\\"):
        raise ValueError("请选择授权的本机文件路径")
    return resolved


def console_python():
    interpreter = Path(sys.executable)
    if interpreter.name.lower() == "pythonw.exe":
        sibling = interpreter.with_name("python.exe")
        if sibling.is_file():
            return str(sibling)
    return str(interpreter)


def connection_defaults():
    shared = ROOT.parents[1] / "project/dolphindb_data"
    connection = shared / "config/connection.local.json"
    sdk = shared / ".venv/Scripts/python.exe"
    company = ROOT / "dashboard/localsetting/ddb.connection.local.json"
    return (connection if connection.is_file() else company, str(sdk) if sdk.is_file() else console_python())


def run_worker(python, mode, arguments, *, timeout=150, owner=None):
    interpreter = local_path(python)
    if mode == "ddb":
        date_batches = (len(arguments["days"]) + DDB_SESSION_BATCH - 1) // DDB_SESSION_BATCH + 1
        symbol_batches = (len(arguments["stocks"]) + 99) // 100 + 1
        timeout = max(timeout, min(900, 45 + 8 * date_batches * symbol_batches))
        if arguments.get("vpn_profile"):
            timeout += 170
    try:
        with subprocess.Popen(
            [str(interpreter), "-X", "utf8", "-m", "index_tracking_error.market", mode],
            cwd=ROOT, text=True, encoding="utf8", stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            with owner.market_worker(process) if owner else nullcontext():
                try:
                    output, _ = process.communicate(json.dumps(arguments), timeout=timeout)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    raise
        # A vendor SDK can write startup banners to stdout.
        line = next(line for line in reversed(output.splitlines()) if line.startswith("TRACK_RESULT "))
        payload = json.loads(line.removeprefix("TRACK_RESULT "))
    except subprocess.TimeoutExpired:
        raise ValueError("行情请求超时，已保留既有行情") from None
    except (OSError, ValueError, StopIteration):
        raise ValueError("无法运行指定的行情 Python 环境") from None
    if "error" in payload:
        raise ValueError(payload["error"])
    return payload["rows"]


def positive(value):
    try:
        decimal = float(value)
    except (TypeError, ValueError):
        return None
    return decimal if isfinite(decimal) and decimal > 0 else None


def grouped_dates(asset, sample, days):
    from dashboard.marketdata.overview_daily import PKEY_DAILY_START, daily_source

    result = {}
    if asset in ("stock", "etf") and not sample.endswith((".SH", ".SZ")):
        raise ValueError("股票行情仅支持深沪证券代码")
    for day in days:
        source = daily_source(sample, asset, day)
        if asset == "stock" and day >= PKEY_DAILY_START:
            # The legacy stock copy has gaps after the PKEY routing cutover.
            source = {**source, "db": "dfs://ods_pkey_y_wind"}
        result.setdefault((source["db"], source["table"]), (source, []))[1].append(day)
    return result.values()


def verified_daily_rows(records, codes, dates):
    latest = {}
    ambiguous = set()
    allowed = set(codes)
    sessions = set(dates)
    for row in records:
        code, day = str(row["symbol"]), str(row["trade_date"])[:10]
        key = code, day
        if code not in allowed or day not in sessions:
            raise ValueError("DDB 返回了请求范围之外的行情")
        revision = str(row.get("revision", ""))
        revision = revision if revision[:1].isdigit() else ""
        removed = str(row.get("operation", "")).strip().upper() in {"D", "DELETE"}
        prices = tuple(positive(row.get(field)) for field in ("open", "close", "reference"))
        payload = (removed, None if removed else prices)
        current = latest.get(key)
        if current is None or revision > current[0]:
            latest[key] = (revision, payload)
            ambiguous.discard(key)
        elif revision == current[0] and payload != current[1]:
            ambiguous.add(key)
    if ambiguous:
        code, day = min(ambiguous)
        raise ValueError(f"DDB {day} {code} 同一行情修订有冲突")
    return [(code, day, prices) for (code, day), (_, (removed, prices)) in latest.items()
            if not removed and prices[1] is not None]


def connect_ddb(profile, endpoint, vpn_profile=None):
    from dashboard.marketdata.ddb_connection import with_endpoint
    from dashboard.marketdata.ddb_vpn import VPNError, ensure_connected, message, reachable
    from dashboard.marketdata.history_maintenance import DDBConnectionError, open_direct
    from index_strategy.history.credentials import load_config

    try:
        return open_direct(profile, endpoint=endpoint)
    except DDBConnectionError as error:
        if vpn_profile is None:
            raise
        value = load_config(profile)
        try:
            connection = with_endpoint(value, endpoint) if endpoint else value
            target = {"host": connection["host"], "port": int(connection["port"]),
                      "enable_ssl": connection.get("enable_ssl", True)}
        finally:
            value.clear()
        if str(error) != "tcp" and reachable(target["host"], target["port"], target["enable_ssl"]):
            raise
        if not vpn_profile.is_file():
            raise ValueError("DDB 网络不可达。请先在连接设置保存公司数据 VPN 账号密码。") from None
        try:
            ensure_connected(target, vpn_profile, vpn_profile)
        except VPNError as vpn_error:
            if vpn_error.code == "configuration":
                raise ValueError("公司数据 VPN 配置无法使用，请在连接设置核对网关并重新保存账号密码。") from None
            raise ValueError(message(vpn_error)) from None
    return open_direct(profile, endpoint=endpoint)


def instrument_type(code):
    if (code.endswith(".SH") and code.startswith("5") or
            code.endswith(".SZ") and code.startswith(("15", "16"))):
        return "etf"
    return "stock"


def ddb_rows(profile, benchmark, stocks, days, *, profile_endpoint=False, vpn_profile=None):
    import numpy as np
    from dashboard.marketdata.ddb_connection import app_endpoint
    from dashboard.marketdata.history_maintenance import CredentialsUnavailable, DDBConnectionError

    codes = [benchmark, *stocks]
    if not days or any(not CODE.fullmatch(code) for code in codes):
        raise ValueError("行情请求的证券或日期无效")
    if not profile.is_file():
        raise ValueError("DDB 连接配置不可用，请指定已授权的本机连接配置")
    if any(day >= china_now().date().isoformat() for day in days):
        raise ValueError("DDB 同步只处理已核验的历史交易日")
    client = None
    output = []
    try:
        client = connect_ddb(profile, None if profile_endpoint else app_endpoint({}), vpn_profile)
        instruments = (("index", [benchmark]), *((kind, [code for code in stocks if instrument_type(code) == kind])
                                                 for kind in ("stock", "etf")))
        for asset, symbols in instruments:
            if not symbols:
                continue
            for source, sessions in grouped_dates(asset, symbols[0], days):
                client.bind(source, symbols[0])
                columns = {column["name"] for column in source["columns"]}
                fields = "S_INFO_WINDCODE as symbol,TRADE_DT as trade_date,S_DQ_OPEN as open,S_DQ_CLOSE as close"
                if "S_DQ_PRECLOSE" in columns:
                    fields += ",S_DQ_PRECLOSE as reference"
                if "OPDATE" in columns:
                    fields += ",OPDATE as revision"
                if "OPMODE" in columns:
                    fields += ",OPMODE as operation"
                for start in range(0, len(sessions), DDB_SESSION_BATCH):
                    batch_days = sessions[start:start + DDB_SESSION_BATCH]
                    client.session.upload({"trackingDays": np.array(batch_days, dtype="datetime64[D]"),
                                           "trackingStart": np.datetime64(batch_days[0], "D"),
                                           "trackingEnd": np.datetime64(batch_days[-1], "D")})
                    for offset in range(0, len(symbols), 100):
                        codes = symbols[offset:offset + 100]
                        maximum = len(codes) * len(batch_days) * 4
                        client.session.upload({"trackingSymbols": codes})
                        frame = client.session.run(
                            f"select top {maximum + 1} {fields} from downloadSource "
                            "where TRADE_DT between trackingStart:trackingEnd, TRADE_DT in trackingDays, "
                            "S_INFO_WINDCODE in trackingSymbols"
                        )
                        if not hasattr(frame, "columns"):
                            raise ValueError(f"DDB {source['table']} 在 {batch_days[0]} 至 {batch_days[-1]} "
                                             "未返回日线表，请重试该区间")
                        if len(frame) > maximum:
                            raise ValueError("DDB 返回的行情修订超出批次上限，请缩短同步区间")
                        for code, day, (opened, closed, reference) in verified_daily_rows(
                            frame.to_dict("records"), codes, batch_days
                        ):
                            output.append({"asset": "stock" if asset == "etf" else asset, "symbol": code, "day": day,
                                           "source": f"DDB {source['db']}/{source['table']}",
                                           "open": opened, "close": closed, "reference": reference})
    except CredentialsUnavailable:
        raise ValueError("DDB 连接配置或登录凭据不可用") from None
    except DDBConnectionError as error:
        status = "TCP 端口不可达或超时" if str(error) == "tcp" else "登录会话建立失败"
        raise ValueError("DDB " + status) from None
    finally:
        if client is not None:
            client.close()
    return output


def wind_rows(mode, benchmark, stocks, days):
    try:
        from WindPy import w
    except ImportError:
        raise ValueError("此行情 Python 环境未找到 WindPy") from None
    if not days or any(not CODE.fullmatch(code) for code in [benchmark, *stocks]):
        raise ValueError("Wind 请求的证券或日期无效")
    response = w.start()
    if response.ErrorCode != 0:
        raise ValueError("Wind 登录失败，请在本机确认终端已登录")
    instruments = [(benchmark, "index"), *((code, "stock") for code in stocks)]
    rows = []
    try:
        if mode == "live":
            day = days[-1]
            if day != china_now().date().isoformat():
                raise ValueError("实时行情仅请求当天交易日")
            assets = {code: kind for code, kind in instruments}
            for offset in range(0, len(instruments), 100):
                codes = [code for code, _ in instruments[offset:offset + 100]]
                result = w.wsq(",".join(codes), "rt_last,rt_date")
                if result.ErrorCode != 0 or len(result.Data) != 2:
                    raise ValueError("Wind 实时报价返回异常")
                fields = {field.casefold(): values for field, values in zip(result.Fields, result.Data)}
                if not {"rt_last", "rt_date"} <= fields.keys():
                    raise ValueError("Wind 实时报价缺少报价日期")
                for code, price, quote_date in zip(result.Codes, fields["rt_last"], fields["rt_date"], strict=True):
                    actual = str(quote_date).split(" ")[0].replace("-", "").replace("/", "").removesuffix(".0")
                    close = positive(price)
                    if close and code in codes and actual == day.replace("-", ""):
                        rows.append({"asset": assets[code], "symbol": code, "day": day,
                                     "source": "Wind 实时", "close": close})
            return rows
        for code, asset in instruments:
            result = w.wsd(code, "close,pre_close", days[0], days[-1], "Period=D;Days=Trading;Fill=Blank;PriceAdj=U")
            if result.ErrorCode != 0:
                if asset == "index":
                    raise ValueError("Wind 指数日线查询失败，请核对权限、指数代码及日期")
                continue
            fields = {field.casefold(): values for field, values in zip(result.Fields, result.Data)}
            if not result.Times:
                continue
            if "close" not in fields:
                if asset == "index":
                    raise ValueError("Wind 指数日线缺收盘价字段")
                continue
            prior_closes = fields.get("pre_close", [None] * len(result.Times))
            for when, closed, reference in zip(result.Times, fields["close"], prior_closes, strict=True):
                day = str(when)[:10]
                close = positive(closed)
                if close and day in days:
                    rows.append({"asset": asset, "symbol": code, "day": day, "source": "Wind 日终",
                                 "close": close, "reference": positive(reference)})
        return rows
    finally:
        w.stop()


def main():
    try:
        mode = sys.argv[1]
        request = json.load(sys.stdin)
        if mode == "ddb":
            if request.get("vpn_profile"):
                request["vpn_profile"] = local_path(request["vpn_profile"])
            rows = ddb_rows(local_path(request.pop("profile")), **request)
        else:
            rows = wind_rows(mode, **request)
        payload = {"rows": rows}
    except ImportError:
        payload = {"error": "DDB 行情 Python 环境缺少公司 SDK 或依赖"}
    except ValueError as error:
        payload = {"error": str(error)}
    except Exception as error:
        payload = {"error": f"行情返回异常（{type(error).__name__}）"}
    print("TRACK_RESULT " + json.dumps(payload, ensure_ascii=False, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
