"""Versioned workbook inputs and dated quote cache."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import uuid


QUOTE_SCHEMA = """
    create table if not exists quotes (
        asset text not null, symbol text not null, day text not null, source text not null,
        open real, close real not null, reference real, refreshed text not null,
        primary key (asset, symbol, day, source)
    );
    create table if not exists preferences (
        name text primary key, value text not null
    );
"""


def utc_now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def initialize(path):
    db = connect(path)
    try:
        db.executescript(QUOTE_SCHEMA + """
            create table if not exists imports (
                id integer primary key, kind text not null, day text not null, benchmark text not null,
                filename text not null, digest text not null unique, saved_at text not null,
                cash real, rows text not null
            );
            create index if not exists imports_kind_day on imports(kind, day, benchmark, id);
            create table if not exists drafts (
                token text primary key, created text not null, base_version integer not null,
                kind text not null, filename text not null, document text not null
            );
            create table if not exists baskets (
                id text primary key, name text not null collate nocase unique, benchmark text not null
            );
            create table if not exists archived_baskets (
                id text primary key, name text not null, benchmark text not null, archived_at text not null
            );
            insert or ignore into baskets
                select 'default', '默认篮子', '000300.SH'
                where not exists (select 1 from archived_baskets where id='default');
        """)
        db.execute("begin immediate")
        if not any(row["name"] == "superseded_by" for row in db.execute("pragma table_info(imports)")):
            db.execute("alter table imports add column superseded_by integer")
            db.execute("""
                update imports as earlier
                set superseded_by = (select max(id) from imports where kind=earlier.kind
                    and day=earlier.day and benchmark=earlier.benchmark and id>earlier.id)
                where kind<>'trades'
            """)
        db.commit()
    finally:
        db.close()


def initialize_market_cache(path):
    with closing(connect(path)) as db:
        db.executescript(QUOTE_SCHEMA)


@contextmanager
def transaction(path, *, update=False):
    db = connect(path)
    try:
        db.execute("begin immediate" if update else "begin")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def version(db):
    return db.execute("select coalesce(max(id), 0) from imports").fetchone()[0]


def get_preference(path, name):
    with transaction(path) as db:
        row = db.execute("select value from preferences where name=?", (name,)).fetchone()
        return row["value"] if row else ""


def set_preference(path, name, value):
    with transaction(path, update=True) as db:
        db.execute("insert into preferences values (?,?) on conflict(name) do update set value=excluded.value",
                   (name, value))


# Verified exchange disclosures, including markets without metadata access.
PUBLIC_LISTINGS = {"001248.SZ": "2026-07-02", "001399.SZ": "2026-06-26"}


def listing_dates(shared):
    with transaction(shared) as db:
        rows = db.execute("select name, value from preferences where name like 'listing:%'")
        return {**{row["name"][8:]: row["value"] for row in rows}, **PUBLIC_LISTINGS}


def save_listings(shared, dates):
    with transaction(shared, update=True) as db:
        db.executemany("insert or replace into preferences(name,value) values (?,?)",
                       [("listing:" + code, day) for code, day in dates.items()])


def list_baskets(path):
    with transaction(path) as db:
        return [dict(row) for row in db.execute("select * from baskets order by rowid")]


def basket_cache_ids(path):
    with transaction(path) as db:
        return [row["id"] for row in db.execute(
            "select id from baskets union select id from archived_baskets order by id") if row["id"] != "default"]


def merge_legacy_ddb(shared, legacy, identifier):
    marker = "shared-ddb-cache-v1:" + identifier
    if get_preference(shared, marker) or not legacy.is_file():
        return
    with transaction(shared, update=True) as target, transaction(legacy) as source:
        if target.execute("select 1 from preferences where name=?", (marker,)).fetchone():
            return
        target.executemany("""
            insert into quotes values (?,?,?,?,?,?,?,?) on conflict (asset,symbol,day,source) do update
            set open=excluded.open,close=excluded.close,reference=excluded.reference,refreshed=excluded.refreshed
            where excluded.refreshed > quotes.refreshed
        """, source.execute("select asset,symbol,day,source,open,close,reference,refreshed from quotes "
                            "where source like 'DDB%' and close>0"))
        target.execute("insert into preferences values (?,?)", (marker, "1"))


def basket_info(path, identifier):
    with transaction(path) as db:
        if identifier:
            row = db.execute("select * from baskets where id=?", (identifier,)).fetchone()
        else:
            row = db.execute("select * from baskets order by rowid limit 1").fetchone()
    if row is None:
        raise ValueError("所选篮子不存在")
    return dict(row)


def basket_database(path, identifier):
    if identifier == "default":
        return path
    basket_info(path, identifier)
    return Path(path).parent / "baskets" / (identifier + ".sqlite3")


def create_basket(path, name, benchmark):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
        raise ValueError("请填写 1 至 60 字的篮子名称")
    name = name.strip()
    with transaction(path, update=True) as db:
        if db.execute("select 1 from baskets where name=?", (name,)).fetchone():
            raise ValueError("这个篮子名称已存在")
        return insert_basket(db, path, name, benchmark)


def insert_basket(db, path, name, benchmark):
    identifier = uuid.uuid4().hex
    initialize(Path(path).parent / "baskets" / (identifier + ".sqlite3"))
    db.execute("insert into baskets values (?,?,?)", (identifier, name, benchmark))
    return {"id": identifier, "name": name, "benchmark": benchmark}


def archive_basket(path, identifier):
    with transaction(path, update=True) as db:
        row = db.execute("select * from baskets where id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("该篮子不存在或已删除，请刷新页面")
        db.execute("insert into archived_baskets values (?,?,?,?)",
                   (row["id"], row["name"], row["benchmark"], utc_now()))
        db.execute("delete from baskets where id=?", (identifier,))
        next_basket = db.execute("select id from baskets order by rowid limit 1").fetchone()
        return next_basket["id"] if next_basket else insert_basket(db, path, "默认篮子", "000300.SH")["id"]


def set_basket_benchmark(path, identifier, benchmark):
    with transaction(path, update=True) as db:
        db.execute("update baskets set benchmark=? where id=?", (benchmark, identifier))


def replacement_row(db, identifier, kind):
    row = db.execute("select * from imports where id=? and kind=? and superseded_by is null",
                     (identifier, kind)).fetchone()
    if row is None:
        raise ValueError("这批导入已被修正或不在当前篮子，请刷新历史")
    return row


def plan_rows(db, identifier):
    if not db.execute("select 1 from sqlite_master where type='table' and name='opening_plans'").fetchone():
        return None
    row = db.execute("select original from opening_plans where import_id=?", (identifier,)).fetchone()
    return json.loads(row[0]) if row else None


def effective_list(db, day):
    return db.execute("select day, rows from imports where kind='blacklist' and superseded_by is null "
                      "and day<=? order by day desc,id desc limit 1", (day,)).fetchone()


def stage(path, kind, filename, document, replace_id=None):
    with transaction(path, update=True) as db:
        if replace_id and plan_rows(db, replace_id) and not document.get("opening"):
            raise ValueError("修正首仓计划须重新预览黑名单剔除结果")
        if opening := document.get("opening"):
            first = db.execute("select id,day from imports where kind='holdings' and superseded_by is null "
                               "order by day,id limit 2").fetchall()
            if kind != "holdings" or first and (first[0]["id"] != replace_id or
                                                len(first) > 1 and opening >= first[1]["day"]):
                raise ValueError("请在空篮子导入或修正首笔计划，日期须早于后续持仓")
            blacklist = effective_list(db, opening)
            if blacklist is None:
                raise ValueError("请先在同一篮子导入首仓日期已生效的黑名单")
            blocked = {row["symbol"] for row in json.loads(blacklist["rows"])}
            wanted = [row for row in document["records"] if row["quantity"] > 0]
            document["original"] = wanted
            excluded = [row["symbol"] for row in wanted if row["symbol"] in blocked]
            document["records"] = [row for row in wanted if row["symbol"] not in blocked]
            if not document["records"]:
                raise ValueError("剔除后没有可建仓的证券")
            document["date"] = opening
            document["warnings"].append(f"计划买入 {len(wanted)} 只，剔除 {len(excluded)} 只，余 {len(document['records'])} 只保留原股数")
            document["excluded"] = excluded
        if replace_id is not None:
            replacement_row(db, replace_id, kind)
        expires = (datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds")
        db.execute("delete from drafts where created < ?", (expires,))
        token = secrets.token_urlsafe(24)
        db.execute("insert into drafts values (?,?,?,?,?,?)",
                   (token, utc_now(), version(db), kind, filename,
                    json.dumps({**document, "replace_id": replace_id}, ensure_ascii=False)))
    return token


def existing_trades(db, exclude=None):
    trades = {}
    for result in db.execute("select rows from imports where kind='trades' and superseded_by is null "
                             "and id<>? order by id", (exclude or 0,)):
        for row in json.loads(result["rows"]):
            trades[row["date"], row["trade_id"]] = row
    return trades


def commit(path, token, day, benchmark, cash, expected_kind):
    with transaction(path, update=True) as db:
        draft = db.execute("select * from drafts where token=?", (token,)).fetchone()
        expires = (datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds")
        if draft is None or draft["created"] < expires:
            raise ValueError("预览已过期，请重新预览")
        document = json.loads(draft["document"])
        kind = draft["kind"]
        if kind != expected_kind:
            raise ValueError("导入类型已变化，请重新预览")
        if draft["base_version"] != version(db):
            raise ValueError("有其他导入已生效，请刷新预览后再确认")
        if document.get("opening") and day != document["opening"]:
            raise ValueError("首仓日期已变化，请重新预览")
        replace_id = document.get("replace_id")
        replaced = replacement_row(db, replace_id, kind) if replace_id is not None else None
        rows = document["records"]
        if kind == "trades":
            day = max((row["date"] for row in rows), default=replaced["day"] if replaced else "")
            existing = existing_trades(db, replace_id)
            new_rows = []
            for row in rows:
                key = row["date"], row["trade_id"]
                old = existing.get(key)
                if old is None:
                    new_rows.append(row)
                elif any(old.get(field) != row.get(field) for field in
                         ("symbol", "side", "quantity", "price", "fee")):
                    if old.get("price") is None and row.get("price") is not None and all(
                        old.get(field) == row.get(field) for field in ("symbol", "side", "quantity", "fee")
                    ):
                        new_rows.append(row)
                    else:
                        raise ValueError("已导入的成交编号有冲突，请核对原始流水")
            rows = new_rows
        elif document["date"] and day != document["date"] and kind == "holdings":
            raise ValueError("持仓表自带业务日期，请使用表内日期")
        if kind == "weights" and document["index"] and benchmark != document["index"]:
            raise ValueError("选定指数与 Excel 的指数代码不一致")
        basis = json.dumps(sorted(rows, key=lambda row: (row["symbol"], row.get("date", ""), row.get("trade_id", ""))),
                           ensure_ascii=False, sort_keys=True)
        signature = hashlib.sha256(json.dumps([kind, day, benchmark, cash, basis]).encode()).hexdigest()
        duplicate = db.execute("select id from imports where kind=? and day=? and benchmark=? and cash is ?"
                               " and rows=? and superseded_by is null", (kind, day, benchmark, cash, basis)).fetchone()
        if replace_id is None and (duplicate or kind == "trades" and not rows):
            db.execute("delete from drafts where token=?", (token,))
            return {"saved": False, "count": 0, "message": "相同数据已导入"}
        if db.execute("select id from imports where digest=?", (signature,)).fetchone():
            signature = hashlib.sha256(f"{signature}:{version(db)}".encode()).hexdigest()
        saved = db.execute("insert into imports(kind,day,benchmark,filename,digest,saved_at,cash,rows) "
                           "values (?,?,?,?,?,?,?,?)",
                           (kind, day, benchmark, draft["filename"], signature, utc_now(), cash, basis)).lastrowid
        if document.get("opening"):
            db.execute("create table if not exists opening_plans (import_id integer primary key, original text not null)")
            db.execute("insert into opening_plans values (?,?)", (saved, json.dumps(document["original"])))
        if kind != "trades":
            db.execute("update imports set superseded_by=? where id<>? and superseded_by is null "
                       "and kind=? and day=? and benchmark=?", (saved, saved, kind, day, benchmark))
        if replace_id is not None:
            db.execute("update imports set superseded_by=? where id=?", (saved, replace_id))
        db.execute("delete from drafts where token=?", (token,))
        verb = "已修正，录入" if replace_id is not None else "已导入"
        return {"saved": True, "count": len(rows), "message": f"{verb} {len(rows)} 条记录"}


def state(path, benchmark, day, *, include_quotes=True):
    with transaction(path) as db:
        recent = [dict(row) for row in db.execute(
            "select id,kind,day,benchmark,filename,saved_at,cash,superseded_by,json_array_length(rows) as count,"
            "json_extract(rows, '$[0].date') as row_date from imports order by id desc limit 24")]
        snapshots = []
        for row in db.execute("select * from imports where kind='holdings' and superseded_by is null "
                              "and day<=? order by day,id", (day,)):
            snap = {"id": row["id"], "day": row["day"], "cash": row["cash"], "rows": json.loads(row["rows"])}
            snapshots.append(snap)
        audit = None
        if snapshots:
            first = snapshots[0]
            original = plan_rows(db, first["id"])
            listing = effective_list(db, first["day"])
            source = original if original and listing else first["rows"]
            blocked = {item["symbol"] for item in json.loads(listing["rows"])} if listing else set()
            wanted = [item for item in source if item["quantity"] > 0]
            excluded = [item for item in wanted if item["symbol"] in blocked]
            kept = [item for item in wanted if item["symbol"] not in blocked]
            audit = {"id": first["id"], "day": first["day"], "plan": original is not None, "applied": bool(original and listing),
                     "effective": listing["day"] if listing else None, "original": len(wanted),
                     "excluded": excluded, "remaining": len(kept), "rows": kept}
            # Only an explicitly tagged plan can change the initial simulated ledger.
            if original is not None and listing:
                first["rows"] = kept
        selected = {}
        for kind in ("weights", "blacklist"):
            row = db.execute("select * from imports where kind=? and day<=? and benchmark=? and superseded_by is null "
                             "order by day desc,id desc limit 1",
                             (kind, day, benchmark if kind == "weights" else "")).fetchone()
            selected[kind] = {"day": row["day"], "rows": json.loads(row["rows"])} if row else None
        trades = [trade for trade in existing_trades(db).values() if trade["date"] <= day]
        quotes = [dict(row) for row in db.execute(
            "select * from quotes where day<=? and (asset='stock' or symbol=?)",
            (day, benchmark))] if include_quotes else []
        return {**selected, "opening": audit, "snapshots": snapshots, "trades": trades, "quotes": quotes, "recent": recent}


def market_quotes(path, benchmark, stocks, end, *, start="", ddb=None, prior=False):
    source = "and source like 'DDB%'" if ddb is True else "and source not like 'DDB%'" if ddb is False else ""
    with transaction(path) as db:
        # One indexed lookup per symbol preserves carry-in prices without loading years of old quotes.
        rows = []
        if prior and start:
            for code in stocks:
                rows.extend(dict(row) for row in db.execute(
                    "select * from quotes where asset='stock' and symbol=? and day=("
                    "select max(day) from quotes where asset='stock' and symbol=? and day<? "
                    f"and close>0 and source!='Wind 实时' {source}) and close>0 {source} "
                    "order by refreshed desc, source", (code, code, start)))
        return rows + [dict(row) for row in db.execute(
            f"select * from quotes where asset='index' and symbol=? and day between ? and ? and close>0 {source} "
            f"union all select * from quotes where asset='stock' and symbol in (select value from json_each(?)) "
            f"and day between ? and ? and close>0 {source} order by refreshed desc, source",
            (benchmark, start, end, json.dumps(stocks), start, end))]


def store_quotes(path, quotes):
    stamp = utc_now()
    with transaction(path, update=True) as db:
        db.executemany(
            "insert into quotes values (?,?,?,?,?,?,?,?) on conflict "
            "(asset,symbol,day,source) do update set open=excluded.open,close=excluded.close,"
            "reference=excluded.reference,refreshed=excluded.refreshed",
            ((row["asset"], row["symbol"], row["day"], row["source"], row.get("open"),
              row["close"], row.get("reference"), stamp) for row in quotes),
        )
