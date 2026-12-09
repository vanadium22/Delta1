"""Versioned workbook inputs and dated quote cache."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3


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
        db.executescript("""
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
            create table if not exists quotes (
                asset text not null, symbol text not null, day text not null, source text not null,
                open real, close real not null, reference real, refreshed text not null,
                primary key (asset, symbol, day, source)
            );
            create table if not exists preferences (
                name text primary key, value text not null
            );
        """)
    finally:
        db.close()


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


def stage(path, kind, filename, document):
    with transaction(path, update=True) as db:
        expires = (datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds")
        db.execute("delete from drafts where created < ?", (expires,))
        token = secrets.token_urlsafe(24)
        db.execute("insert into drafts values (?,?,?,?,?,?)",
                   (token, utc_now(), version(db), kind, filename, json.dumps(document, ensure_ascii=False)))
    return token


def existing_trades(db):
    trades = {}
    for result in db.execute("select rows from imports where kind='trades' order by id"):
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
        rows = document["records"]
        if kind == "trades":
            day = max(row["date"] for row in rows)
            existing = existing_trades(db)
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
        prior = db.execute("select id from imports where digest=?", (signature,)).fetchone()
        if prior or kind == "trades" and not rows:
            db.execute("delete from drafts where token=?", (token,))
            return {"saved": False, "count": 0, "message": "相同数据已导入"}
        if draft["base_version"] != version(db):
            raise ValueError("有其他导入已生效，请刷新预览后再确认")
        db.execute("insert into imports(kind,day,benchmark,filename,digest,saved_at,cash,rows) values (?,?,?,?,?,?,?,?)",
                   (kind, day, benchmark, draft["filename"], signature, utc_now(), cash, basis))
        db.execute("delete from drafts where token=?", (token,))
        return {"saved": True, "count": len(rows), "message": f"已导入 {len(rows)} 条记录"}


def state(path, benchmark, day):
    with transaction(path) as db:
        recent = [dict(row) for row in db.execute(
            "select id,kind,day,benchmark,filename,saved_at,json_array_length(rows) as count,"
            "json_extract(rows, '$[0].date') as row_date from imports order by id desc limit 24")]
        snapshots = []
        for row in db.execute("select * from imports where kind='holdings' and day<=? order by day,id", (day,)):
            snap = {"day": row["day"], "cash": row["cash"], "rows": json.loads(row["rows"])}
            if snapshots and snapshots[-1]["day"] == snap["day"]:
                snapshots[-1] = snap
            else:
                snapshots.append(snap)
        selected = {}
        for kind in ("weights", "blacklist"):
            row = db.execute("select * from imports where kind=? and day<=? and benchmark=? "
                             "order by day desc,id desc limit 1",
                             (kind, day, benchmark if kind == "weights" else "")).fetchone()
            selected[kind] = {"day": row["day"], "rows": json.loads(row["rows"])} if row else None
        trades = [trade for trade in existing_trades(db).values() if trade["date"] <= day]
        quotes = [dict(row) for row in db.execute(
            "select * from quotes where day<=? and (asset='stock' or symbol=?)",
            (day, benchmark))]
        return {**selected, "snapshots": snapshots, "trades": trades, "quotes": quotes, "recent": recent}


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
