"""Read-only account snapshots. Only the fixed corporate report location is automatic."""
from collections import Counter
from datetime import datetime, time as clock_time
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite, fsum
from pathlib import Path
from tempfile import NamedTemporaryFile
import time

from openpyxl import load_workbook

from . import workbooks

ROOT = Path(r"\\192.168.91.230\FTPServer\jrcx\for_jrcx\OTC-Quant\pybct\mtc\output")
CACHE = Path(__file__).resolve().parent / "runtime/oci-reports"


def amount(value):
    if type(value) not in (float, int) or not isfinite(value):
        raise ValueError("金额或数量为空、非数字或公式没有缓存值")
    return value


def reconcile(a, b, label):
    if abs(a - b) > .011:
        raise ValueError(f"{label}不一致")


def execution_time(day, value):
    """Accept only a time of day, never an order time or duration in minutes."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value) if len(value) > 15 and "-" in value else clock_time.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        if value.date().isoformat() != day or value.tzinfo:
            return None
        value = value.time()
    if not isinstance(value, clock_time) or value.tzinfo:
        return None
    if not (clock_time(9, 25) <= value <= clock_time(11, 30) or clock_time(13) <= value <= clock_time(15)):
        return None
    return value.isoformat()


def execution_amounts(wb, day, book):
    if day != book["day"] or "交易流水" not in wb.sheetnames:
        return {}
    rows = wb["交易流水"].iter_rows(max_row=50000, max_col=32, values_only=True)
    positions, amounts = Counter(), Counter()
    try:
        next(rows)
        header = next(rows)
        cols = [header.index(k) for k in ("代码", "成交数量", "成交金额", "买卖", "成交时间")]
        for row in rows:
            code, size, value, side, stamp = (row[i] for i in cols)
            if not code and not size and not value:
                continue
            when = execution_time(day, stamp)
            if not when or side not in ("BUYER", "买入", "BUY"):
                return {}
            positions[workbooks.symbol(code)] += workbooks.number(size, "数量", integer=True, positive=True)
            amounts[when] += workbooks.number(value, "金额", positive=True)
        if positions == book["positions"] and abs(fsum(amounts.values()) - book["cost"]) < .005:
            return dict(amounts)
    except (ValueError, StopIteration, TypeError):
        pass
    return {}


def parse(data, day, book):
    wb = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        executions = execution_amounts(wb, day, book)
        summary = list(wb["总表"].iter_rows(max_row=17, max_col=9, values_only=True))
        sheet = wb["盈亏统计"]
        if sheet.max_row and sheet.max_row > 50000:
            raise ValueError("盈亏统计超过行数限制")
        rows = list(sheet.iter_rows(max_col=21, values_only=True))
    finally:
        wb.close()
    if workbooks.iso_day(summary[4][8]) != day:
        raise ValueError("总表日期与目录不一致")
    if [row[3] for row in summary[10:15]] != ["持仓盈亏", "红利", "出借分成", "净资金成本", "总计"]:
        raise ValueError("总表项目变化")
    if summary[9][4] != "当日盈亏":
        raise ValueError("总表当日盈亏列变化")
    pnl, dividend, lending, funding, total = [amount(r[4]) for r in summary[10:15]]
    # I16 includes asset movements and net funding. Never substitute daily P&L.
    cumulative = None
    if len(summary) >= 16 and summary[15][3] == "累计总盈亏" and summary[9][8] == "总盈亏":
        value = summary[15][8]
        if type(value) in (float, int) and isfinite(value):
            cumulative = value
    reconcile(pnl + dividend + lending - funding, total, "总表净盈亏")
    header = rows[5]
    indices = {key: header.index(key) for key in
               "标的代码 持仓 持仓成本 持仓市值 当日盈亏 当日费用 收盘价".split()}
    details = []
    for row in rows[6:]:
        if row[indices["标的代码"]] not in (None, ""):
            details.append(row)
        elif any(row[indices[key]] not in (None, "", 0) for key in ("持仓", "持仓市值", "当日盈亏")):
            raise ValueError("持仓明细缺少标的代码")
    if not details:
        raise ValueError("缺少盈亏明细")
    totals = {}
    for key in ("持仓", "持仓成本", "持仓市值", "当日盈亏", "当日费用"):
        col = indices[key]
        totals[key] = round(fsum(amount(row[col]) for row in details), 2)
        if rows[4][col] is not None:
            reconcile(totals[key], amount(rows[4][col]), key)
    reconcile(totals["当日盈亏"], pnl, "逐股盈亏与总表持仓盈亏")
    positions, prices, seen = {}, {}, set()
    for row in details:
        code = workbooks.symbol(row[indices["标的代码"]])
        if code in seen:
            raise ValueError("盈亏明细标的重复")
        seen.add(code)
        qty = workbooks.number(row[indices["持仓"]], "股数", integer=True)
        value = amount(row[indices["持仓市值"]])
        if not qty:
            reconcile(value, 0, "零持仓市值")
            continue
        if value <= 0:
            raise ValueError("正持仓缺少有效市值")
        positions[code] = qty
        close = row[indices["收盘价"]]
        if close is not None and close != 0:
            prices[code] = amount(close)
            reconcile(qty * close, value, "股数乘收盘价与市值")
    if day == book["day"]:
        if positions != book["positions"]:
            raise ValueError("建仓日逐股数量与已登记流水不符")
        reconcile(totals["持仓成本"], book["cost"], "建仓成本")
        reconcile(totals["持仓市值"] - book["cost"], pnl, "建仓持仓盈亏")
    return dict(day=day, positions=positions, prices=prices, executions=executions, value=totals["持仓市值"],
                cost=totals["持仓成本"], pnl=pnl, dividend=dividend, lending=lending,
                funding=funding, total=total, cumulative_total=cumulative, fees=totals["当日费用"], sha256=sha256(data).hexdigest())


def read_day(day, book, root=ROOT, *, settle=1):
    path = root / day / f"OCI账户日报_{day}.xlsx"
    before = path.stat()
    if not 0 < before.st_size <= 32 * 1024**2:
        raise ValueError("文件大小异常")
    time.sleep(settle)
    data = path.read_bytes()
    after = path.stat()
    if (before.st_mtime_ns != after.st_mtime_ns or before.st_size != len(data)
            or after.st_size != len(data)):
        raise ValueError("文件正在更新")
    try:
        return parse(data, day, book)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"账户日报格式或工作表异常（{type(exc).__name__}）") from exc


def collect(book, days, root=ROOT, cache=CACHE, *, intervals=(20, 40), settle=1, refresh=False):
    cache.mkdir(parents=True, exist_ok=True)
    snapshots, warnings = {}, []
    for day in days:
        if day < book["day"]:
            continue
        path = cache / (day + ".json")
        if path.is_file():
            try:
                old = json.loads(path.read_text(encoding="utf8"))
                if old["account"]["day"] == day and old["opening"] == book:
                    snapshots[day] = old["account"]
            except (OSError, ValueError, TypeError, KeyError):
                pass
        if (not refresh and day in snapshots and day != days[-1]
                and (day != book["day"] or "executions" in snapshots[day])):
            continue
        waits = intervals if day == days[-1] else ()
        for pause in (0, *waits):
            time.sleep(pause)
            try:
                account = read_day(day, book, root, settle=settle)
            except (OSError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                continue
            if account != snapshots.get(day):
                with NamedTemporaryFile(mode="w", encoding="utf8", dir=cache, delete=False) as tmp:
                    json.dump(dict(opening=book, account=account), tmp)
                Path(tmp.name).replace(path)
            snapshots[day] = account
            break
        else:
            status = "使用同日已核验缓存" if day in snapshots else "待补"
            warnings.append(f"{day} 账户日报{status}（{reason}）")
    return snapshots, warnings


def returns(days, accounts, indexed, benchmark, cost):
    # Use reported investment P&L rather than changes in gross market value.
    result = []
    wealth = cost
    prior = prior_index = None
    for i, day in enumerate(days):
        current = accounts.get(day)
        close = indexed.get(("index", benchmark, day), {}).get("close")
        capital = cost if i == 0 else prior and prior["value"]
        # Day one starts at execution cost. Later changes in shares are not P&L.
        change = current["pnl"] / capital if current and capital else None
        wealth = wealth * (1 + change) if wealth is not None and change is not None else None
        index = close / prior_index - 1 if close and prior_index else None
        active = change - index if change is not None and index is not None else None
        result.append(dict(day=day, equity=wealth, index_close=close, portfolio=change,
                           benchmark=index, active=active, quality="正式", issues=[]))
        prior, prior_index = current, close
    return result


def describe(account, prior, *, verification=False):
    cumulative = account.get("cumulative_total")
    metric = "累计总盈亏 " + (f"{cumulative:+,.2f}" if cumulative is not None else "待更新")
    if verification:
        metric = f"持仓盈亏 {account['pnl']:+,.2f}"
    lines = [f"账户经营（元） {account['day']} ｜ 持仓市值 {account['value']:,.2f} ｜ {metric}",
             f"红利 {account['dividend']:,.2f} ｜ 出借分成 {account['lending']:,.2f} ｜ 净资金成本 {account['funding']:,.2f}",
             f"当日总盈亏 {account['total']:+,.2f} ｜ 费用另列 {account['fees']:,.2f}（按总表，不重复扣减）"]
    if prior is not None:
        old, new = prior["positions"], account["positions"]
        up = sum(new[k] > old[k] for k in old.keys() & new.keys())
        down = sum(new[k] < old[k] for k in old.keys() & new.keys())
        lines.append(f"持仓变化（只） 新增 {len(new.keys()-old.keys())} ｜ 增仓 {up} ｜ 减仓 {down} ｜ 清仓 {len(old.keys()-new.keys())}")
    return lines


def cards(account):
    fields = [("持仓市值", "value"), ("累计总盈亏", "cumulative_total"), ("净资金成本", "funding"),
              ("当日总盈亏", "total"), ("红利", "dividend"), ("出借分成", "lending"),
              ("当日费用（另列）", "fees"), ("持仓成本", "cost")]
    def display(key):
        return f"{account[key]:,.2f}" if account.get(key) is not None else "待更新"

    cells = [f'<td width="25%" bgcolor="#F3F7FA" style="padding:8px;font-size:13px">{label}'
             f'<br><strong style="font-size:15px">{display(key)}</strong></td>'
             for label, key in fields]
    return (f'<p><strong>账户经营（元）　{account["day"]}</strong></p>'
            '<table role="presentation" width="100%" cellspacing="4"><tr>' +
            "".join(cells[:4]) + "</tr><tr>" + "".join(cells[4:]) + "</tr></table>")
