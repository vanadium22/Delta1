"""Isolated workers for authorized data sources. The web server never starts Wind."""

from datetime import datetime, timedelta, timezone
from contextlib import nullcontext
import json
from math import isfinite
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import subprocess
import sys
from threading import Thread
from time import monotonic


ROOT = Path(__file__).resolve().parents[1]
CHINA = timezone(timedelta(hours=8))
CODE = re.compile(r"\d{6}\.(SH|SZ|CSI)")
DDB_SESSION_BATCH = 30
DDB_NO_PROGRESS_SECONDS = 90


class DDBSyncPaused(ValueError):
    pass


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


def stream_worker(process, arguments, on_batch, timeout, *, query_idle=DDB_NO_PROGRESS_SECONDS, cancel=None):
    messages = SimpleQueue()

    def read_output():
        try:
            for line in process.stdout:
                if line.startswith(("TRACK_QUERY ", "TRACK_BATCH ", "TRACK_RESULT ")):
                    messages.put(line)
        finally:
            messages.put(None)

    deadline = monotonic() + timeout
    query_deadline = monotonic() + query_idle if cancel is not None else None
    reader = Thread(target=read_output, daemon=True)
    reader.start()
    try:
        process.stdin.write(json.dumps({**arguments, "stream_batches": True}))
        process.stdin.close()
        while True:
            next_deadline = min(deadline, query_deadline) if query_deadline is not None else deadline
            wait = next_deadline - monotonic()
            if wait <= 0:
                raise Empty
            if cancel is not None and cancel.is_set():
                raise DDBSyncPaused("已停止 Wind 补数")
            try:
                line = messages.get(timeout=min(wait, .25) if cancel is not None else wait)
            except Empty:
                if cancel is not None:
                    continue
                raise
            if line is None:
                raise StopIteration
            marker, data = line.split(" ", 1)
            if marker == "TRACK_QUERY":
                query_deadline = monotonic() + query_idle
                continue
            payload = json.loads(data)
            if marker == "TRACK_RESULT":
                return payload
            if on_batch(payload):
                query_deadline = monotonic() + query_idle
    except Empty:
        if cancel is not None and monotonic() >= deadline:
            raise DDBSyncPaused("Wind 补数达到总时限，已保留进度，请再次补齐剩余日期。") from None
        if cancel is not None:
            raise DDBSyncPaused(f"Wind 超时（单次等待上限 {query_idle:g} 秒），请检查终端登录、权限或网络。") from None
        if query_deadline is not None and query_deadline <= deadline:
            raise DDBSyncPaused(f"连续 {query_idle:g} 秒未收到新的有效日线，已保留本次下载。可手动用 Wind 补齐或下次继续同步。") from None
        raise subprocess.TimeoutExpired(process.args, timeout) from None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=2)
        reader.join(timeout=2)


def run_worker(python, mode, arguments, *, timeout=150, owner=None, on_batch=None, cancel=None):
    interpreter = local_path(python)
    if mode == "ddb":
        ranges = arguments.get("requests", [{"symbols": [arguments["benchmark"], *arguments["stocks"]],
                                             "days": arguments["days"]}])
        queries = sum(((len(request["days"]) + DDB_SESSION_BATCH - 1) // DDB_SESSION_BATCH + 1)
                      * ((len(request["symbols"]) + 99) // 100 + 1) for request in ranges)
        timeout = max(timeout, min(900, 45 + 8 * queries))
        if arguments.get("vpn_profile"):
            timeout += 170
    try:
        with subprocess.Popen(
            [str(interpreter), "-X", "utf8", "-m", "index_tracking_error.market", mode],
            cwd=ROOT, text=True, encoding="utf8", errors="replace", stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            with owner.market_worker(process) if owner else nullcontext():
                if on_batch is not None:
                    if mode == "history":
                        payload = stream_worker(process, arguments, on_batch, 1800, query_idle=45, cancel=cancel)
                    else:
                        payload = stream_worker(process, arguments, on_batch, timeout)
                else:
                    try:
                        output, _ = process.communicate(json.dumps(arguments), timeout=timeout)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                        raise
                    line = next(line for line in reversed(output.splitlines()) if line.startswith("TRACK_RESULT "))
                    payload = json.loads(line.removeprefix("TRACK_RESULT "))
    except DDBSyncPaused:
        raise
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


def ddb_requests(benchmark, stocks, days, requests):
    if requests is None:
        requests = [{"asset": "index", "symbols": [benchmark], "days": days},
                    {"asset": "stock", "symbols": stocks, "days": days}]
    calendar, securities = set(days), set(stocks)
    for request in requests:
        asset, symbols, sessions = request["asset"], request["symbols"], request["days"]
        if not sessions or not set(sessions) <= calendar:
            raise ValueError("DDB 分批日期超出同步范围")
        if asset == "index" and symbols == [benchmark]:
            yield asset, symbols, sessions
        elif asset == "stock" and set(symbols) <= securities:
            for kind in ("stock", "etf"):
                selected = [code for code in symbols if instrument_type(code) == kind]
                if selected:
                    yield kind, selected, sessions
        else:
            raise ValueError("DDB 分批证券超出同步范围")


def listing_day(value):
    raw = str(value).strip().split(" ")[0].split("T")[0].removesuffix(".0")
    try:
        day = datetime.strptime(raw, "%Y%m%d").date() if len(raw) == 8 else datetime.fromisoformat(raw).date()
    except ValueError:
        return None
    return day.isoformat() if 1990 <= day.year and day <= china_now().date() and day.weekday() < 5 else None


def ddb_listings(session, codes):
    # Description tables are optional on company mirrors. Unknown dates remain ordinary gaps.
    if not codes:
        return {}
    try:
        session.upload({"trackingListingCodes": codes})
    except Exception:
        return {}
    for database in ("dfs://ods_pkey_y_wind", "dfs://ods_tsdb_m_wind"):
        try:
            frame = session.run(
                f'select S_INFO_WINDCODE,S_INFO_LISTDATE from loadTable("{database}", "asharedescription") '
                'where S_INFO_WINDCODE in trackingListingCodes')
            dates = {}
            for code, value in zip(frame["S_INFO_WINDCODE"], frame["S_INFO_LISTDATE"], strict=True):
                if code in codes and (day := listing_day(value)):
                    dates.setdefault(str(code), set()).add(day)
            if dates:
                return {code: next(iter(values)) for code, values in dates.items() if len(values) == 1}
        except Exception:
            continue
    return {}


def wind_listings(w, codes):
    dates = {}
    for offset in range(0, len(codes), 100):
        batch = codes[offset:offset + 100]
        for field in ("ipo_date", "listdate"):
            try:
                result = w.wss(",".join(batch), field, "")
                if result.ErrorCode or not result.Data:
                    continue
                for code, value in zip(result.Codes, result.Data[0], strict=True):
                    if code in batch and (day := listing_day(value)):
                        dates[code] = day
                if all(code in dates for code in batch):
                    break
            except Exception:
                continue
    return dates


def execution_prices(client, benchmark, day, times):
    """Require exact labels. Never look forward to the end of an unfinished bar."""
    from index_strategy.history.catalog import route

    wanted = {datetime.fromisoformat(day + "T" + t) for t in times}
    for frequency, field in (("tick", "last"), ("1m", "close")):
        if frequency == "1m" and any(t.second or t.microsecond for t in wanted):
            continue
        try:
            _, table = route(benchmark, frequency)
        except ValueError:
            continue
        data, _ = client.fetch(table, benchmark, datetime.fromisoformat(day).date(),
                               dict(asset="index", depth=0, oi=False, mode="native", frequency=frequency))
        prices = {}
        for row in data.itertuples(index=False):
            stamp = row.timestamp
            if stamp not in wanted:
                continue
            price = positive(getattr(row, field))
            if not price or prices.get(stamp, price) != price:
                return {}
            prices[stamp] = price
        if prices.keys() == wanted:
            return {t.time().isoformat(): prices[t] for t in wanted}
    return {}


def ddb_rows(profile, benchmark, stocks, days, *, profile_endpoint=False, vpn_profile=None, requests=None,
             on_batch=None, on_connected=None, calendar_only=False, lookup=None, execution_times=None):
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
        if on_connected is not None:
            on_connected()
        if execution_times:
            return execution_prices(client, benchmark, days[0], execution_times)
        if calendar_only:
            first, last = (datetime.fromisoformat(day).strftime("%Y.%m.%d") for day in (days[0], days[-1]))
            try:
                dates = client.session.run(f'getMarketCalendar("XSHG", {first}, {last})')
                return [str(value)[:10] for value in dates]
            except Exception:
                raise ValueError("DDB 未返回沪市交易日历，请手动用 Wind 补指数或核对日历权限") from None
        if lookup and on_batch:
            listings = ddb_listings(client.session, [code for code in lookup if code in stocks])
            if listings:
                on_batch({"listings": listings})
                filtered = []
                for request in requests:
                    groups = {}
                    for code in request["symbols"]:
                        first = listings.get(code, "") if request["asset"] == "stock" else ""
                        groups.setdefault(max(request["days"][0], first), []).append(code)
                    for first, symbols in groups.items():
                        sessions = [day for day in request["days"] if day >= first]
                        if sessions:
                            filtered.append({"asset": request["asset"], "symbols": symbols, "days": sessions})
                requests = filtered
        for asset, symbols, requested_days in ddb_requests(benchmark, stocks, days, requests):
            for source, sessions in grouped_dates(asset, symbols[0], requested_days):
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
                        rows = [{"asset": "stock" if asset == "etf" else asset, "symbol": code, "day": day,
                                 "source": f"DDB {source['db']}/{source['table']}",
                                 "open": opened, "close": closed, "reference": reference}
                                for code, day, (opened, closed, reference) in verified_daily_rows(
                                    frame.to_dict("records"), codes, batch_days)]
                        if on_batch is None:
                            output.extend(rows)
                        else:
                            on_batch(rows)
    except CredentialsUnavailable:
        raise ValueError("DDB 连接配置或登录凭据不可用") from None
    except DDBConnectionError as error:
        status = "TCP 端口不可达或超时" if str(error) == "tcp" else "登录会话建立失败"
        raise ValueError("DDB " + status) from None
    finally:
        if client is not None:
            client.close()
    return output


def wind_rows(mode, benchmark, stocks, days, requests=None, on_batch=None, lookup=None):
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
        if mode == "calendar":
            result = w.tdays(days[0], days[-1], "TradingCalendar=SSE")
            if result.ErrorCode or not result.Data:
                raise ValueError(f"Wind 交易日历查询失败，错误码 {result.ErrorCode}")
            return [str(value)[:10] for value in result.Data[0]]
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
        if requests is not None:
            listings = {}
            if lookup:
                on_batch({"current": "正在查询证券上市日期"})
                listings = wind_listings(w, [code for code in lookup if code in stocks])
                if listings:
                    on_batch({"listings": listings})
            allowed = {(asset, code) for code, asset in instruments}
            calendar = set(days)
            for item in requests:
                asset, code, dates = item["asset"], item["symbol"], item["days"]
                if (asset, code) not in allowed or not dates or not set(dates) <= calendar:
                    raise ValueError("Wind 补数范围无效")
                if asset == "stock" and code in listings:
                    dates = [day for day in dates if day >= listings[code]]
                    if not dates:
                        on_batch({"current": f"{code} · 尚未上市", "last": item["last"]})
                        continue
                current = f"{code} · {dates[0]} 至 {dates[-1]}"
                on_batch({"current": current})
                try:
                    batch = wind_history_batch(w, asset, code, dates)
                    error = "" if len(batch) == len(dates) else f"{current} 未返回 {len(dates)-len(batch)} 条有效收盘"
                except ValueError as exc:
                    batch, error = [], f"{current} {exc}"
                on_batch({"current": current, "rows": batch, "error": error, "last": item["last"]})
            return []
        for code, asset in instruments:
            try:
                rows.extend(wind_history_batch(w, asset, code, days))
            except ValueError:
                if asset == "index":
                    raise
        return rows
    finally:
        w.stop()


def wind_history_batch(w, asset, code, days):
    result = w.wsd(code, "close,pre_close", days[0], days[-1], "Period=D;Days=Trading;Fill=Blank;PriceAdj=U")
    if result.ErrorCode != 0:
        raise ValueError(f"Wind 查询失败，错误码 {result.ErrorCode}")
    fields = {field.casefold(): values for field, values in zip(result.Fields, result.Data)}
    if "close" not in fields:
        raise ValueError("Wind 未返回收盘价字段")
    wanted = set(days)
    prior = fields.get("pre_close", [None] * len(result.Times))
    return [{"asset": asset, "symbol": code, "day": day, "source": "Wind 日终",
             "close": close, "reference": positive(reference)}
            for when, value, reference in zip(result.Times, fields["close"], prior, strict=True)
            if (day := str(when)[:10]) in wanted and (close := positive(value))]


def main():
    try:
        mode = sys.argv[1]
        request = json.load(sys.stdin)
        if mode == "ddb":
            if request.get("vpn_profile"):
                request["vpn_profile"] = local_path(request["vpn_profile"])
            if request.pop("stream_batches", False):
                def send_batch(rows):
                    print("TRACK_BATCH " + json.dumps(rows, ensure_ascii=False, allow_nan=False), flush=True)
                request["on_batch"] = send_batch
                request["on_connected"] = lambda: print("TRACK_QUERY {}", flush=True)
            rows = ddb_rows(local_path(request.pop("profile")), **request)
        else:
            if request.pop("stream_batches", False):
                request["on_batch"] = lambda data: print("TRACK_BATCH " + json.dumps(data, allow_nan=False), flush=True)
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
