#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""地址资金流的存储与聚合层（MySQL `crypto_radar`）。

三张表：
- `wallet_transfer`     每笔转账一行。唯一键 (chain_id, address, tx_hash, log_index, token_addr)
                        —— 同一笔转账可能同时命中多个被监控地址（A→B 时 A 和 B 都在监控），
                        所以 address 必须进唯一键，否则两个地址只有一个能落库。
- `wallet_watch_config` 每个「地址 × 链」的扫描配置：间隔、游标、上次状态。
- `wallet_switch`       采集总开关（单行）。关掉等于「全部地址都不采集」：不只是停后台
                        轮转，「立即扫描」和首次打开自动抓一轮也一起拦掉。

## 关键取舍

**为什么不在库里存「买入/卖出」结论**：判定依赖窗口（24h/7d），同一笔转账在不同窗口里
角色不同。表里只存原子事实（方向、金额、美元值、对手方、行为），结论每次按窗口现算，
这样改判定规则（阈值、五档）不用重刷历史。

**为什么 usd_value 要落库**：价格 5 分钟就变，「砸盘/积累」要看金额，不能每次查询都
重新拉行情（一个地址 24h 内可能几百笔）。入账时按当时价定格美元值，聚合直接 SUM。
"""

import time
from datetime import datetime

from watchlist import WatchError, _connect   # 复用连接与错误类型，保持单一数据源

TABLE = "wallet_transfer"
TABLE_CFG = "wallet_watch_config"
TABLE_SWITCH = "wallet_switch"

MIN_INTERVAL = 60            # 最短 1 分钟，防止把公共 RPC 打爆
MAX_INTERVAL = 86400         # 最长 1 天
DEFAULT_INTERVAL = 300       # 默认 5 分钟，与需求一致
FIRST_DAYS = 3               # 首次查询只回看 3 天（用户明确要求）

_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键',
  chain_id     INT             NOT NULL            COMMENT '链 ID：1=ETH 56=BSC 137=Polygon 42161=Arbitrum 8453=Base',
  address      VARCHAR(64)     NOT NULL            COMMENT '被监控地址（小写）',
  tx_hash      VARCHAR(80)     NOT NULL DEFAULT '' COMMENT '交易哈希',
  log_index    INT             NOT NULL DEFAULT -1 COMMENT '日志序号；原生币转账固定 -1',
  block_no     BIGINT          NOT NULL DEFAULT 0  COMMENT '区块号',
  ts           DATETIME        NULL                COMMENT '链上时间',
  from_addr    VARCHAR(64)     NOT NULL DEFAULT '' COMMENT '转出地址',
  to_addr      VARCHAR(64)     NOT NULL DEFAULT '' COMMENT '转入地址',
  direction    VARCHAR(4)      NOT NULL DEFAULT '' COMMENT 'in=转入 / out=转出',
  token_addr   VARCHAR(64)     NOT NULL DEFAULT '' COMMENT '代币合约；空=原生币',
  symbol       VARCHAR(32)     NOT NULL DEFAULT '' COMMENT '代币符号',
  decimals     TINYINT         NOT NULL DEFAULT 18 COMMENT '精度',
  amount       DECIMAL(65,18)  NOT NULL DEFAULT 0  COMMENT '数量（已按精度折算）',
  price_usd    DECIMAL(30,12)  NOT NULL DEFAULT 0  COMMENT '入账时单价（0=未估值）',
  usd_value    DECIMAL(24,6)   NOT NULL DEFAULT 0  COMMENT '入账时的美元价值',
  counterparty VARCHAR(64)     NOT NULL DEFAULT '' COMMENT '对手方地址',
  cp_type      VARCHAR(12)     NOT NULL DEFAULT '' COMMENT 'cex/dex/contract/eoa/self',
  action       VARCHAR(20)     NOT NULL DEFAULT '' COMMENT 'buy_dex/sell_dex/cex_deposit/cex_withdraw/transfer_in/transfer_out/self',
  created_at   DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_tx (chain_id, address, tx_hash, log_index, token_addr),
  KEY k_addr_ts (address, chain_id, ts),
  KEY k_addr_cp (address, chain_id, counterparty),
  KEY k_scan (address, chain_id, block_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='地址转账流水'
"""

_DDL_CFG = f"""
CREATE TABLE IF NOT EXISTS {TABLE_CFG} (
  address      VARCHAR(64) NOT NULL            COMMENT '被监控地址（小写）',
  chain_id     INT         NOT NULL            COMMENT '链 ID',
  interval_sec INT         NOT NULL DEFAULT 300 COMMENT '扫描间隔（秒）',
  enabled      TINYINT     NOT NULL DEFAULT 1  COMMENT '1=参与后台定时扫描',
  pages        INT         NOT NULL DEFAULT 3  COMMENT '首次扫描翻页数（Blockscout 模式生效）',
  last_block   BIGINT      NOT NULL DEFAULT 0  COMMENT '增量游标：已处理到哪个块',
  last_scan_at DATETIME    NULL                COMMENT '上次扫描时间',
  last_status  VARCHAR(255) NOT NULL DEFAULT '' COMMENT '上次扫描结果/数据源说明',
  created_at   DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at   DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (address, chain_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='地址扫描配置'
"""

_DDL_SWITCH = f"""
CREATE TABLE IF NOT EXISTS {TABLE_SWITCH} (
  id         TINYINT      NOT NULL DEFAULT 1  COMMENT '固定 1，单行表',
  enabled    TINYINT      NOT NULL DEFAULT 1  COMMENT '1=允许采集 0=全部停下',
  updated_by VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '谁改的（本机/局域网/脚本）',
  updated_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='采集总开关'
"""


class ScanDisabled(Exception):
    """采集总开关关闭时抛出。服务端据此回「开关关着」而不是当成报错。"""


def ensure_schema():
    """建表（幂等）。首次访问新地址时顺带建，不需要手工跑 SQL。"""
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(_DDL)
            cur.execute(_DDL_CFG)
            cur.execute(_DDL_SWITCH)
            cur.execute(f"INSERT IGNORE INTO {TABLE_SWITCH} (id, enabled) VALUES (1, 1)")
    finally:
        con.close()


# ---------------------------------------------------------------- 采集总开关

_switch_ready = False


def _ensure_switch():
    """只建一次表。总开关要被 worker 每几秒读一次，不能每次读都跑一遍 DDL。"""
    global _switch_ready
    if _switch_ready:
        return
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(_DDL_SWITCH)
            cur.execute(f"INSERT IGNORE INTO {TABLE_SWITCH} (id, enabled) VALUES (1, 1)")
    finally:
        con.close()
    _switch_ready = True


def get_switch():
    """读总开关。返回 {enabled, updatedAt, updatedBy}；读不到一律当「开」处理。

    为什么失败时当「开」：读失败通常是 MySQL 抖一下，此时按「关」会让采集悄悄停掉
    而页面上还显示开着 —— 那比多抓几笔糟得多。
    """
    try:
        _ensure_switch()
        con = _connect()
        try:
            with con.cursor() as cur:
                cur.execute(f"SELECT enabled, updated_by, updated_at FROM {TABLE_SWITCH} WHERE id=1")
                r = cur.fetchone()
        finally:
            con.close()
        if not r:
            return {"enabled": True, "updatedAt": "", "updatedBy": ""}
        return {"enabled": bool(r["enabled"]),
                "updatedAt": r["updated_at"].strftime("%Y-%m-%d %H:%M:%S") if r["updated_at"] else "",
                "updatedBy": r["updated_by"] or ""}
    except Exception:                    # noqa: BLE001
        return {"enabled": True, "updatedAt": "", "updatedBy": ""}


def set_switch(enabled, by=""):
    """写总开关。返回写后的状态。"""
    global _switch_ready
    _ensure_switch()
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(f"INSERT INTO {TABLE_SWITCH} (id, enabled, updated_by) VALUES (1, %s, %s) "
                        "ON DUPLICATE KEY UPDATE enabled=VALUES(enabled), updated_by=VALUES(updated_by)",
                        (1 if enabled else 0, str(by)[:64]))
            cur.execute(f"SELECT enabled, updated_by, updated_at FROM {TABLE_SWITCH} WHERE id=1")
            r = cur.fetchone()
    finally:
        con.close()
    _switch_ready = True
    return {"enabled": bool(r["enabled"]),
            "updatedAt": r["updated_at"].strftime("%Y-%m-%d %H:%M:%S") if r["updated_at"] else "",
            "updatedBy": r["updated_by"] or ""}


# ---------------------------------------------------------------- 入库

def upsert_transfers(rows):
    """批量写入。重复的（同一 tx/log/token/地址）只更新金额与分类，不重复计数。

    用 ON DUPLICATE KEY UPDATE 而不是先删后插：5 分钟一轮，删插会让同一时间点
    并发查询看到空表，而且 DELETE 打的是全表。
    """
    if not rows:
        return 0
    sql = (f"INSERT INTO {TABLE} "
           "(chain_id,address,tx_hash,log_index,block_no,ts,from_addr,to_addr,direction,"
           " token_addr,symbol,decimals,amount,price_usd,usd_value,counterparty,cp_type,action) "
           "VALUES (%s,%s,%s,%s,%s,FROM_UNIXTIME(%s),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
           "ON DUPLICATE KEY UPDATE usd_value=VALUES(usd_value),price_usd=VALUES(price_usd),"
           "cp_type=VALUES(cp_type),action=VALUES(action),counterparty=VALUES(counterparty)")
    params = []
    for r in rows:
        ts = int(r.get("ts") or 0)
        if ts <= 0:                    # 时间拿不到就写当前时间，总比 1970 好
            ts = int(time.time())
        params.append((
            int(r["chain_id"]), r["address"] if r.get("address") else "",
            r.get("tx_hash") or "", int(r.get("log_index") or -1),
            int(r.get("block_no") or 0), ts,
            r.get("from") or "", r.get("to") or "",
            r.get("direction") or "", r.get("token_addr") or "",
            (r.get("symbol") or "")[:32], int(r.get("decimals") or 18),
            str(r.get("amount") or "0"), float(r.get("price") or 0),
            float(r.get("usd") or 0), r.get("counterparty") or "",
            r.get("cp_type") or "", r.get("action") or "",
        ))
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.executemany(sql, params)
    finally:
        con.close()
    return len(params)


# ---------------------------------------------------------------- 查询

def _hours(hours, default=24):
    try:
        h = int(hours)
    except (TypeError, ValueError):
        h = default
    return max(1, min(h, 24 * 30))     # 1 小时 ~ 30 天


def by_token(address, chain_id, hours=24):
    """按币种汇总买入/卖出。这是页面上那张「币种」表的来源。"""
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(
                f"SELECT symbol, token_addr, "
                "SUM(CASE WHEN direction='in'  THEN usd_value ELSE 0 END) AS in_usd, "
                "SUM(CASE WHEN direction='out' THEN usd_value ELSE 0 END) AS out_usd, "
                "SUM(usd_value) AS total_usd, "
                "SUM(CASE WHEN direction='in'  THEN 1 ELSE 0 END) AS in_n, "
                "SUM(CASE WHEN direction='out' THEN 1 ELSE 0 END) AS out_n, "
                "MAX(ts) AS last_ts "
                f"FROM {TABLE} WHERE address=%s AND chain_id=%s "
                "AND ts >= NOW() - INTERVAL %s HOUR "
                "GROUP BY symbol, token_addr ORDER BY total_usd DESC LIMIT 200",
                (address, int(chain_id), _hours(hours)))
            out = []
            for r in cur.fetchall():
                out.append({
                    "symbol": r["symbol"] or "?",
                    "tokenAddr": r["token_addr"] or "",
                    "inUsd": float(r["in_usd"] or 0),
                    "outUsd": float(r["out_usd"] or 0),
                    "totalUsd": float(r["total_usd"] or 0),
                    "netUsd": float((r["in_usd"] or 0) - (r["out_usd"] or 0)),
                    "inCount": int(r["in_n"] or 0),
                    "outCount": int(r["out_n"] or 0),
                    "lastAt": r["last_ts"].strftime("%Y-%m-%d %H:%M:%S") if r["last_ts"] else "",
                })
            return out
    finally:
        con.close()


def counterparties(address, chain_id, hours=24, min_usd=0, limit=50):
    """对手方排行 —— 「谁给它打过钱 / 它把钱打给了谁」。

    inUsd 就是需求里说的「逆向反查：给该地址大额转账过的地址」，
    按金额倒序即可看到资金来源；outUsd 则是它往外付给了谁。
    """
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(
                f"SELECT counterparty, cp_type, "
                "SUM(CASE WHEN direction='in'  THEN usd_value ELSE 0 END) AS in_usd, "
                "SUM(CASE WHEN direction='out' THEN usd_value ELSE 0 END) AS out_usd, "
                "COUNT(*) AS n, MIN(ts) AS first_ts, MAX(ts) AS last_ts "
                f"FROM {TABLE} WHERE address=%s AND chain_id=%s "
                "AND ts >= NOW() - INTERVAL %s HOUR AND counterparty<>'' "
                "GROUP BY counterparty, cp_type "
                "HAVING (in_usd + out_usd) >= %s "
                "ORDER BY (in_usd + out_usd) DESC LIMIT %s",
                (address, int(chain_id), _hours(hours), float(min_usd), int(limit)))
            out = []
            for r in cur.fetchall():
                out.append({
                    "address": r["counterparty"], "type": r["cp_type"] or "",
                    "inUsd": float(r["in_usd"] or 0), "outUsd": float(r["out_usd"] or 0),
                    "totalUsd": float((r["in_usd"] or 0) + (r["out_usd"] or 0)),
                    "count": int(r["n"] or 0),
                    "firstAt": r["first_ts"].strftime("%Y-%m-%d %H:%M") if r["first_ts"] else "",
                    "lastAt": r["last_ts"].strftime("%Y-%m-%d %H:%M") if r["last_ts"] else "",
                })
            return out
    finally:
        con.close()


def transfers(address, chain_id, hours=24, limit=100, offset=0, only_valued=False):
    """明细（按时间倒序，分页）。"""
    con = _connect()
    try:
        where = (f"WHERE address=%s AND chain_id=%s AND ts >= NOW() - INTERVAL %s HOUR")
        if only_valued:
            where += " AND usd_value > 0"
        with con.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS c FROM {TABLE} {where}",
                        (address, int(chain_id), _hours(hours)))
            total = int(cur.fetchone()["c"] or 0)
            cur.execute(
                f"SELECT tx_hash,block_no,ts,direction,symbol,token_addr,amount,usd_value,"
                f"price_usd,counterparty,cp_type,action FROM {TABLE} {where} "
                "ORDER BY ts DESC, id DESC LIMIT %s OFFSET %s",
                (address, int(chain_id), _hours(hours), int(limit), int(offset)))
            out = []
            for r in cur.fetchall():
                out.append({
                    "txHash": r["tx_hash"], "block": int(r["block_no"] or 0),
                    "at": r["ts"].strftime("%Y-%m-%d %H:%M:%S") if r["ts"] else "",
                    "direction": r["direction"], "symbol": r["symbol"],
                    "tokenAddr": r["token_addr"], "amount": float(r["amount"] or 0),
                    "usd": float(r["usd_value"] or 0), "price": float(r["price_usd"] or 0),
                    "counterparty": r["counterparty"], "cpType": r["cp_type"],
                    "action": r["action"],
                })
            return {"total": total, "rows": out}
    finally:
        con.close()


def window_rows(address, chain_id, hours=24, limit=3000):
    """把窗口内的行取出来喂给判定引擎。

    判定要看「对手方类型 + 行为」的组合，SQL 里逐条 WHERE 太绕，
    直接在 Python 里算更清楚，代价是多搬一点数据（24h 通常不到 2000 行）。
    """
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(
                f"SELECT direction,symbol,token_addr,usd_value,cp_type,action FROM {TABLE} "
                "WHERE address=%s AND chain_id=%s AND ts >= NOW() - INTERVAL %s HOUR "
                "ORDER BY ts DESC LIMIT %s",
                (address, int(chain_id), _hours(hours), int(limit)))
            out = []
            for r in cur.fetchall():
                out.append({
                    "direction": r["direction"], "symbol": r["symbol"],
                    "token_addr": r["token_addr"], "usd": float(r["usd_value"] or 0),
                    "cp_type": r["cp_type"], "action": r["action"],
                    "chain_id": int(chain_id),
                })
            return out
    finally:
        con.close()


def last_seen(address, chain_id):
    """这个地址在库里最早/最晚一条的时间，用来告诉用户「数据覆盖到哪」。"""
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(f"SELECT MIN(ts) AS a, MAX(ts) AS b, COUNT(*) AS c FROM {TABLE} "
                        "WHERE address=%s AND chain_id=%s", (address, int(chain_id)))
            r = cur.fetchone() or {}
            fmt = "%Y-%m-%d %H:%M"
            return {
                "firstAt": r["a"].strftime(fmt) if r.get("a") else "",
                "lastAt": r["b"].strftime(fmt) if r.get("b") else "",
                "stored": int(r.get("c") or 0),
            }
    finally:
        con.close()


# ---------------------------------------------------------------- 配置

def _row_cfg(r):
    return {
        "address": r["address"], "chainId": int(r["chain_id"]),
        "intervalSec": int(r["interval_sec"] or DEFAULT_INTERVAL),
        "enabled": int(r["enabled"] or 0), "pages": int(r["pages"] or 3),
        "lastBlock": int(r["last_block"] or 0),
        "lastScanAt": r["last_scan_at"].strftime("%Y-%m-%d %H:%M:%S") if r["last_scan_at"] else "",
        "status": r["last_status"] or "",
    }


def get_config(address, chain_id):
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(f"SELECT * FROM {TABLE_CFG} WHERE address=%s AND chain_id=%s",
                        (address, int(chain_id)))
            r = cur.fetchone()
            return _row_cfg(r) if r else None
    finally:
        con.close()


def _clamp_interval(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise WatchError("间隔必须是整数秒")
    return max(MIN_INTERVAL, min(v, MAX_INTERVAL))


def _cfg_by_cur(cur, address, chain_id):
    cur.execute(f"SELECT * FROM {TABLE_CFG} WHERE address=%s AND chain_id=%s",
                (address, int(chain_id)))
    r = cur.fetchone()
    return _row_cfg(r) if r else None


def ensure_config(address, chain_id, interval_sec=None):
    """地址首次被打开时自动登记，默认 5 分钟一轮 —— 用户不用先去点「开始监控」。

    必须用 INSERT IGNORE：早先用 ON DUPLICATE KEY UPDATE interval_sec=COALESCE(...)
    写法，每次打开页面都会把用户改过的间隔悄悄重置回默认值。
    """
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(
                f"INSERT IGNORE INTO {TABLE_CFG} (address,chain_id,interval_sec) VALUES (%s,%s,%s)",
                (address, int(chain_id),
                 _clamp_interval(interval_sec) if interval_sec else DEFAULT_INTERVAL))
            return _cfg_by_cur(cur, address, chain_id)
    finally:
        con.close()


def set_config(address, chain_id, interval_sec=None, enabled=None, pages=None):
    """改间隔 / 开关。先保证行存在，再只更新明确传了的字段。"""
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(
                f"INSERT IGNORE INTO {TABLE_CFG} (address,chain_id,interval_sec) VALUES (%s,%s,%s)",
                (address, int(chain_id), DEFAULT_INTERVAL))
            sets, args = [], []
            if interval_sec is not None:
                sets.append("interval_sec=%s")
                args.append(_clamp_interval(interval_sec))
            if enabled is not None:
                sets.append("enabled=%s")
                args.append(1 if enabled else 0)
            if pages is not None:
                sets.append("pages=%s")
                args.append(max(1, min(int(pages), 10)))
            if sets:
                cur.execute(f"UPDATE {TABLE_CFG} SET " + ",".join(sets)
                            + " WHERE address=%s AND chain_id=%s",
                            (*args, address, int(chain_id)))
            return _cfg_by_cur(cur, address, chain_id)
    finally:
        con.close()


def mark_scan(address, chain_id, last_block=0, status=""):
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(
                f"UPDATE {TABLE_CFG} SET last_scan_at=NOW(), last_block=GREATEST(last_block,%s), "
                "last_status=%s WHERE address=%s AND chain_id=%s",
                (int(last_block or 0), (status or "")[:255], address, int(chain_id)))
    finally:
        con.close()


def list_due(limit=3):
    """后台线程用：挑出「启用中且已经到点」的地址。"""
    con = _connect()
    try:
        with con.cursor() as cur:
            cur.execute(
                f"SELECT * FROM {TABLE_CFG} WHERE enabled=1 AND (last_scan_at IS NULL "
                "OR TIMESTAMPDIFF(SECOND, last_scan_at, NOW()) >= interval_sec) "
                "ORDER BY last_scan_at IS NULL DESC, last_scan_at ASC LIMIT %s", (int(limit),))
            return [_row_cfg(r) for r in cur.fetchall()]
    finally:
        con.close()


# ---------------------------------------------------------------- 扫描编排

def scan(address, chain_id, force_full=False, pages=None, days=None, ignore_switch=False):
    """扫一次：抓 → 估值/分类 → 入库 → 推进游标。

    force_full=True 会忽略游标重新抓最近一段（用户点「立即刷新」或数据源失败的兜底）。
    首次（游标为 0）默认只回看 `FIRST_DAYS` 天 —— 用户明确要求「第一次只查最近 3 天」，
    再往前翻意义不大：越老的价格越难估准，而且公共 RPC 的块范围上限也撑不住。

    总开关关着时直接抛 `ScanDisabled`，一个请求都不发。`ignore_switch=True` 只给
    排查问题用（比如怀疑开关读错了），页面上没有这个入口。
    """
    import onchain                                          # 延迟导入，避免 DB 层依赖网络层

    ensure_schema()
    if not ignore_switch and not get_switch()["enabled"]:
        raise ScanDisabled("采集总开关已关闭，这次不抓链上数据")
    cfg = ensure_config(address, chain_id) or {}
    since = 0 if force_full else int(cfg.get("lastBlock") or 0)
    pg = pages or int(cfg.get("pages") or 3)
    d = days or FIRST_DAYS

    rows, max_block, note = onchain.fetch_transfers(chain_id, address, since, pg, days=d)
    if rows:
        onchain.enrich(chain_id, address, rows)
        for r in rows:
            r["address"] = address
    n = upsert_transfers(rows)
    mark_scan(address, chain_id, max_block, note)
    return {"fetched": len(rows), "written": n, "maxBlock": int(max_block or 0),
            "note": note, "sinceBlock": int(since or 0), "days": d}
