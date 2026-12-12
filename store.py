#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 存储。每次采集存一条完整快照，历史按天取最后一条。"""

import json
import sqlite3
from contextlib import contextmanager

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER NOT NULL,
    iso     TEXT,
    total   REAL,
    verdict TEXT,
    level   TEXT,
    price   REAL,
    payload TEXT NOT NULL,
    errors  TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_ts ON runs(ts);
CREATE TABLE IF NOT EXISTS stable_prices (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       INTEGER NOT NULL,
    payload  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stable_prices_ts ON stable_prices(ts);
"""


@contextmanager
def conn():
    c = sqlite3.connect(config.DB, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    config.DATA.mkdir(parents=True, exist_ok=True)
    with conn() as c:
        c.executescript(SCHEMA)


def save_run(result, errors=None):
    init()
    with conn() as c:
        cur = c.execute(
            "INSERT INTO runs (ts, iso, total, verdict, level, price, payload, errors)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                int(result.get("ts") or 0),
                result.get("iso"),
                result.get("total"),
                result.get("verdict"),
                result.get("verdict_level"),
                result.get("price"),
                json.dumps(result, ensure_ascii=False),
                json.dumps(errors or {}, ensure_ascii=False),
            ),
        )
        return cur.lastrowid


def latest():
    init()
    with conn() as c:
        row = c.execute("SELECT payload, errors, ts FROM runs ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    if not row:
        return None
    d = json.loads(row["payload"])
    d["errors"] = json.loads(row["errors"] or "{}")
    d["run_ts"] = row["ts"]
    return d


def history(days=90):
    """每天一条（当天最后一次），按时间升序。"""
    init()
    with conn() as c:
        rows = c.execute(
            "SELECT ts, total, verdict, level, price, payload FROM runs ORDER BY ts ASC"
        ).fetchall()
    by_day = {}
    for r in rows:
        day = r["ts"] // 86400
        by_day[day] = r  # 后来者覆盖，天然取每天最后一条
    out = []
    for day in sorted(by_day)[-days:]:
        r = by_day[day]
        try:
            layers = json.loads(r["payload"]).get("layers", [])
        except Exception:  # noqa: BLE001
            layers = []
        out.append({
            "ts": r["ts"],
            "total": r["total"],
            "verdict": r["verdict"],
            "level": r["level"],
            "price": r["price"],
            "layers": {l["key"]: l["pct"] for l in layers},
        })
    return out


def run_count():
    init()
    with conn() as c:
        return c.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"]


# ---------- 稳定币价格快照 ----------
def save_stable(snapshot):
    """存一轮稳定币价格快照。snapshot 是完整 dict（含 ts、rows、errors）。"""
    init()
    with conn() as c:
        cur = c.execute(
            "INSERT INTO stable_prices (ts, payload) VALUES (?,?)",
            (int(snapshot.get("ts") or 0), json.dumps(snapshot, ensure_ascii=False)),
        )
        return cur.lastrowid


def latest_stable():
    init()
    with conn() as c:
        row = c.execute(
            "SELECT payload, ts FROM stable_prices ORDER BY ts DESC, id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    d = json.loads(row["payload"])
    d["run_ts"] = row["ts"]
    return d


def stable_count():
    init()
    with conn() as c:
        return c.execute("SELECT COUNT(*) AS n FROM stable_prices").fetchone()["n"]
