"""Single-sided business scale in yuan. Missing inputs never become a zero position."""

from datetime import date, timedelta
from xml.etree.ElementTree import ParseError

from openpyxl import load_workbook

from script_making.downloads import archive_path, discover_dated, file_date, source_path, validate_report
from script_making.storage import Settings
from shared_data.io import sha256
from .index_positions import decimal_value
from .ledger import ZERO, total


def gross(values):
    return total([abs(v) if v is not None else None for v in values])


def scale(otc, exchange):
    value = total([otc, exchange])
    return value / 2 if value is not None else None


def futures_gross(positions):
    from .position_reconciliation import exchange_by_index
    grouped = exchange_by_index(positions)
    return gross(row[2] for row in grouped.values()) if grouped is not None else None


def option_scales(path, day, desks):
    """Expired trades can retain their full original notional, even on a flat book."""
    validate_report(path, "option", day)
    checksum = sha256(path)
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    trades = {desk: {} for desk in desks}
    seen, invalid = set(), set()
    try:
        sheet = book["场外期权合约信息"]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(min_row=2, values_only=True)
        header = [str(v or "").strip() for v in next(rows, ())]
        names = ("交易簿", "合约存续状态", "协议编号", "标的", "方向", "名义金额")
        if any(header.count(name) != 1 for name in names):
            raise ValueError("场外期权合约信息缺列或列名重复")
        indexes = [header.index(name) for name in names]
        for row in rows:
            desk, status, ident, code, side, raw = (row[i] if i < len(row) else None for i in indexes)
            if desk not in trades:
                continue
            seen.add(desk)
            if status == "到期":
                continue
            value = decimal_value(raw)
            if status != "存续" or not ident or not code or side not in ("买", "卖") or value is None:
                invalid.add(desk)
                continue
            key = ident, code
            if trades[desk].setdefault(key, (side, value)) != (side, value):
                invalid.add(desk)
    finally:
        book.close()
    if sha256(path) != checksum:
        raise ValueError("读取期权合约期间日报发生变化")
    return {desk: scale(gross(v for _, v in trades[desk].values()), ZERO)
            if desk in seen and desk not in invalid else None for desk in desks}


def desk_scales(repo, stamp, *, local_only):
    from .desk_pnl import DESKS
    from .strategy_pnl import WORKBOOK_ERRORS
    day = date.fromisoformat(stamp)
    try:
        settings = Settings(repo / "script_making")
        name = f"场外期权业务日报({stamp})_D1_linear_real.xlsx"
        path = archive_path(settings, "option") / stamp / name
        if not path.is_file() and not local_only:
            root = source_path(settings.get(), "option")
            found, errors = discover_dated(root, day, day + timedelta(days=1),
                                           lambda n: file_date(n, "option"), required_dates={day})
            files = found.get(day, [])
            if not files:
                raise ValueError(next(iter(errors), f"缺 {name}"))
            versions = [(f.stat().st_mtime_ns, f) for f in files]
            newest = max(t for t, _ in versions)
            candidates = [f for t, f in versions if t == newest]
            if len(candidates) > 1 and len({sha256(f) for f in candidates}) != 1:
                raise ValueError("同日期期权日报版本冲突")
            path = candidates[0]
        result = option_scales(path, day, DESKS)
        print(f"交易台规模来源 {path}，存续合约名义金额绝对值合计除以二（元）{result}", flush=True)
        return result
    except (*WORKBOOK_ERRORS, ParseError, TypeError, IndexError) as exc:
        print(f"{stamp} 交易台规模待核，收益继续生成：{exc}", flush=True)
        return dict.fromkeys(DESKS)
