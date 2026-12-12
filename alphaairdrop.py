#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""币安 Alpha 空投活动表（MySQL `crypto_radar`.`alpha_airdrop`）。

数据来源：`POST https://www.binance.com/bapi/defi/v1/friendly/wallet-direct/buw/growth/query-alpha-airdrop`
（空请求体即可，无需登录；分页用 `{"page":N,"rows":M}`，rows 上限 20）
抓取后落成 `data/alpha_airdrop_contracts.csv`，本模块负责把这份 CSV 灌进 MySQL。

设计要点：
- **一期一行**，不做项目聚合。同一个代币会发多期空投（344 条 EVM 地址去重后只有 301 个，
  43 个地址重复出现），每期门槛/数量/时间都不同，必须各留一行。
- **唯一键只能是 `config_sequence`（每期一个号，364 条非空且零重复）**。
  ⚠️ 别拿 `alpha_id` 当唯一键：它是**项目编号不是期号**，同一个项目多期共用一个
  （如 AriaAI 的 `ALPHA_332` 有 2025-08-21 和 2026-12-11 两期；`ALPHA_199` 的 SOON 发了 4 期）。
- **`contract_address` 同样不能唯一**：同一项目的多期指向同一个代币合约。
- 早期 19 条活动没有 configSequence、没有项目名、没有合约地址，只有门槛与时间；
  这些列存 NULL —— MySQL 唯一索引允许多个 NULL，不会互相顶掉。
- **幂等**：`import_csv()` 默认 `replace=True`，先 DELETE 全表再灌，所以重复执行结果一致。
  想改成增量 upsert 传 `replace=False`，走 `ON DUPLICATE KEY UPDATE`（只对 alpha_id 非空的行生效）。
- 时间统一存**北京时间**（接口给的是毫秒时间戳，直接按本地时区转 DATETIME，不做时区换算）。
"""

import csv
import datetime
from pathlib import Path

import watchlist  # 复用同一套 MySQL 连接与凭证回退逻辑

DB_NAME = watchlist.DB_NAME          # crypto_radar
TABLE = "alpha_airdrop"
CSV_PATH = Path(__file__).resolve().parent / "data" / "alpha_airdrop_contracts.csv"

# 列顺序 = CSV 列顺序，导入时按位置对齐，避免 CSV 表头改动导致错位
COLUMNS = [
    "config_sequence", "config_name", "token_symbol", "alpha_id", "chain", "chain_id",
    "addr_type", "contract_address", "points_threshold", "deduct_points", "airdrop_amount",
    "total_quota", "claim_start", "claim_end", "status", "project_type",
]

_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键，自增',
  config_sequence   INT             NULL     COMMENT '币安活动期号 configSequence（每期唯一，越大越新；早期活动为空）',
  config_name       VARCHAR(128)    NOT NULL DEFAULT '' COMMENT '项目名（如 AriaAI；早期活动为空）',
  token_symbol      VARCHAR(32)     NOT NULL DEFAULT '' COMMENT '代币符号（如 ARIA）',
  alpha_id          VARCHAR(32)     NULL     COMMENT '币安 Alpha 项目编号（如 ALPHA_332；注意是项目级不是期级，同一项目多期相同；早期活动为空）',
  chain             VARCHAR(16)     NOT NULL DEFAULT '' COMMENT '链名称（BSC/Base/Sui/Ethereum/Arbitrum/Linea/Sonic）',
  chain_id          VARCHAR(16)     NOT NULL DEFAULT '' COMMENT '币安链标识（56=BSC，8453=Base，1=Ethereum，42161=Arbitrum，59144=Linea，146=Sonic，CT_501/CT_784=Sui）',
  addr_type         VARCHAR(8)      NOT NULL DEFAULT '' COMMENT '地址类型：EVM=0x+40位十六进制；非EVM=Sui 对象id(0x…::module::SYMBOL)；无地址=早期活动缺字段',
  contract_address  VARCHAR(128)    NOT NULL DEFAULT '' COMMENT '项目代币合约地址（不是空投发放方地址；EVM 为 0x+40，Sui 为对象id，早期活动为空）',
  points_threshold  DECIMAL(10,2)   NULL     COMMENT '领取所需 Alpha 积分门槛',
  deduct_points     DECIMAL(10,2)   NULL     COMMENT '领取时扣除的积分',
  airdrop_amount    DECIMAL(20,4)   NULL     COMMENT '每人可获得代币数量',
  total_quota       INT             NULL     COMMENT '空投总额度（份数）',
  claim_start       DATETIME        NULL     COMMENT '领取开始时间（北京时间，由接口毫秒时间戳转换）',
  claim_end         DATETIME        NULL     COMMENT '领取结束时间（北京时间）',
  status            VARCHAR(16)     NOT NULL DEFAULT '' COMMENT '活动状态（接口返回值，当前全部 ended）',
  project_type      VARCHAR(32)     NOT NULL DEFAULT '' COMMENT '项目类型（circulating=已流通 / initial=首发）',
  imported_at       DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '入库时间',
  updated_at        DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间（行内字段变化时自动刷新）',
  PRIMARY KEY (id),
  UNIQUE KEY uk_config_sequence (config_sequence),
  KEY idx_alpha_id (alpha_id),
  KEY idx_chain_id (chain_id),
  KEY idx_contract_address (contract_address),
  KEY idx_claim_start (claim_start)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='币安 Alpha 空投活动清单（来源 query-alpha-airdrop 接口，一期一行）'
"""


def _connect():
    return watchlist._connect()


def ensure_schema():
    """建表（已存在则跳过）。返回表是否本次新建。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (DB_NAME, TABLE))
            existed = cur.fetchone()["n"] > 0
            cur.execute(_DDL)
            return not existed
    finally:
        conn.close()


def drop_table():
    """删表重建用（改了表结构时手工调用）。会丢数据，慎用。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP TABLE IF EXISTS {TABLE}")
    finally:
        conn.close()


# ---------------------------------------------------------------- CSV 解析
def _num(v):
    """空串 → None；数字 → float；其余原样（交给 MySQL 自己报错，不静默吞掉）。"""
    v = (v or "").strip()
    if v == "":
        return None
    return float(v)


def _int(v):
    v = (v or "").strip()
    return None if v == "" else int(float(v))


def _str(v, maxlen=None):
    v = (v or "").strip()
    if maxlen and len(v) > maxlen:
        v = v[:maxlen]
    return v


def _nullable_str(v):
    """alpha_id 这类「要么有值要么空」的列：空串存 NULL，才能让唯一索引放过全部空值。"""
    v = (v or "").strip()
    return v or None


def _dt(v):
    v = (v or "").strip()
    if not v:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(v, fmt)
        except ValueError:
            continue
    raise ValueError(f"无法识别的时间格式：{v!r}")


def load_csv(path=None):
    """读 CSV，返回按 COLUMNS 顺序的元组列表。"""
    path = Path(path or CSV_PATH)
    if not path.exists():
        raise FileNotFoundError(f"找不到 CSV：{path}")
    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append((
                _int(r.get("configSequence")),
                _str(r.get("configName"), 128),
                _str(r.get("tokenSymbol"), 32),
                _nullable_str(r.get("alphaId")),
                _str(r.get("chain"), 16),
                _str(r.get("chainId"), 16),
                _str(r.get("addrType"), 8),
                _str(r.get("contractAddress"), 128),
                _num(r.get("pointsThreshold")),
                _num(r.get("deductPoints")),
                _num(r.get("airdropAmount")),
                _int(r.get("totalQuota")),
                _dt(r.get("claimStart")),
                _dt(r.get("claimEnd")),
                _str(r.get("status"), 16),
                _str(r.get("projectType"), 32),
            ))
    return rows


# ---------------------------------------------------------------- 导入
def import_csv(path=None, replace=True, batch=200):
    """把 CSV 灌进 alpha_airdrop。

    replace=True ：先 DELETE 全表再整批插入（默认，保证库里 == CSV）
    replace=False：走 ON DUPLICATE KEY UPDATE，按 config_sequence 增量更新
                   （早期 19 条 config_sequence 为 NULL，不会命中唯一键，会重复插入——
                    增量模式只适合只同步「有期号」的新数据）
    """
    rows = load_csv(path)
    if not rows:
        raise ValueError("CSV 里没有数据行")

    ensure_schema()
    cols = ", ".join(COLUMNS)
    ph = ", ".join(["%s"] * len(COLUMNS))

    conn = _connect()
    try:
        with conn.cursor() as cur:
            conn.begin()
            if replace:
                cur.execute(f"DELETE FROM {TABLE}")
                sql = f"INSERT INTO {TABLE} ({cols}) VALUES ({ph})"
            else:
                upd = ", ".join(f"{c}=VALUES({c})" for c in COLUMNS
                                if c != "config_sequence")
                sql = (f"INSERT INTO {TABLE} ({cols}) VALUES ({ph}) "
                       f"ON DUPLICATE KEY UPDATE {upd}")
            for i in range(0, len(rows), batch):
                cur.executemany(sql, rows[i:i + batch])
            conn.commit()
            cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE}")
            total = cur.fetchone()["n"]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"parsed": len(rows), "in_table": total, "replaced": replace}


def stats():
    """给命令行/接口看的概览。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE}")
            total = cur.fetchone()["n"]
            cur.execute(f"SELECT chain, COUNT(*) AS n FROM {TABLE} GROUP BY chain ORDER BY n DESC")
            by_chain = [(r["chain"] or "(空)", r["n"]) for r in cur.fetchall()]
            cur.execute(f"SELECT addr_type, COUNT(*) AS n FROM {TABLE} GROUP BY addr_type ORDER BY n DESC")
            by_type = [(r["addr_type"] or "(空)", r["n"]) for r in cur.fetchall()]
            cur.execute(f"SELECT MIN(claim_start) AS a, MAX(claim_start) AS b FROM {TABLE}")
            rng = cur.fetchone()
        return {"total": total, "by_chain": by_chain, "by_addr_type": by_type,
                "earliest": rng["a"], "latest": rng["b"]}
    finally:
        conn.close()


# ---------------------------------------------------------------- 前端查询层
def db_label():
    d = watchlist.db_label()
    d["table"] = TABLE
    return d


def _row(r):
    """转成前端用的 camelCase，None 统一透出（前端渲染成 —）。"""
    def f(v):
        return float(v) if v is not None else None
    return {
        "id": int(r["id"]),
        "seq": r["config_sequence"],
        "name": r["config_name"] or "",
        "symbol": r["token_symbol"] or "",
        "alphaId": r["alpha_id"] or "",
        "chain": r["chain"] or "",
        "chainId": r["chain_id"] or "",
        "addrType": r["addr_type"] or "",
        "address": r["contract_address"] or "",
        "threshold": f(r["points_threshold"]),
        "deduct": f(r["deduct_points"]),
        "amount": f(r["airdrop_amount"]),
        "quota": r["total_quota"],
        "claimStart": watchlist._iso(r["claim_start"]),
        "claimEnd": watchlist._iso(r["claim_end"]),
        "status": r["status"] or "",
        "projectType": r["project_type"] or "",
    }


def list_rows(q="", chain="", limit=2000):
    """按条件取全部活动行。

    q      ：项目名 / 代币符号 / 合约地址 / alphaId 任一模糊命中（大小写不敏感，
             `%` `_` 按字面量转义，复用 watchlist 的 `!` 转义规则）
    chain  ：精确匹配链名（BSC / Base / Sui …）
    limit  ：兜底上限，当前全表 383 行，给 2000 足够
    """
    kw = watchlist.normalize_query(q)
    conds, args = [], []
    if kw:
        conds.append("(config_name LIKE %s ESCAPE '!' OR token_symbol LIKE %s ESCAPE '!' "
                     "OR contract_address LIKE %s ESCAPE '!' OR alpha_id LIKE %s ESCAPE '!')")
        args += [watchlist._like(kw)] * 4
    if chain:
        conds.append("chain=%s")
        args.append(chain)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""

    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(_DDL)          # 幂等，表被删了也能自愈
            cur.execute(
                f"SELECT id, config_sequence, config_name, token_symbol, alpha_id, chain, chain_id,"
                f" addr_type, contract_address, points_threshold, deduct_points, airdrop_amount,"
                f" total_quota, claim_start, claim_end, status, project_type"
                f" FROM {TABLE}{where}"
                # NULL 期号排最后（MySQL 里 NULL 当最小值，DESC 自然沉底）
                f" ORDER BY config_sequence DESC, claim_start DESC LIMIT %s",
                tuple(args) + (int(limit),))
            return [_row(r) for r in cur.fetchall()]
    finally:
        conn.close()


def summary(rows=None):
    """概览统计。rows 传进来就基于它算（前端筛选后也能复用），否则查全表。"""
    if rows is None:
        rows = list_rows()
    by_chain = {}
    for r in rows:
        k = r["chain"] or "未知"
        by_chain[k] = by_chain.get(k, 0) + 1
    projects = {r["alphaId"] for r in rows if r["alphaId"]}
    evm = sum(1 for r in rows if r["addrType"] == "EVM")
    starts = [r["claimStart"] for r in rows if r["claimStart"]]
    return {
        "total": len(rows),
        "projects": len(projects),
        "evm": evm,
        "byChain": sorted(by_chain.items(), key=lambda kv: -kv[1]),
        "earliest": min(starts) if starts else "",
        "latest": max(starts) if starts else "",
    }


def chains():
    """有数据的链名列表，给前端下拉框用。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT chain, COUNT(*) AS n FROM {TABLE} "
                        f"WHERE chain<>'' GROUP BY chain ORDER BY n DESC")
            return [(r["chain"], r["n"]) for r in cur.fetchall()]
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    action = sys.argv[1] if len(sys.argv) > 1 else "import"
    if action == "drop":
        drop_table()
        print(f"已删除 {DB_NAME}.{TABLE}")
        sys.exit(0)
    if action == "import":
        created = ensure_schema()
        print(f"表 {DB_NAME}.{TABLE} {'已新建' if created else '已存在'}")
        r = import_csv(path=sys.argv[2] if len(sys.argv) > 2 else None)
        print(f"CSV 解析 {r['parsed']} 行，导入后表内 {r['in_table']} 行")
    st = stats()
    print(f"\n总行数：{st['total']}")
    print(f"时间跨度：{st['earliest']} → {st['latest']}")
    print("按链：", ", ".join(f"{k}={v}" for k, v in st["by_chain"]))
    print("按地址类型：", ", ".join(f"{k}={v}" for k, v in st["by_addr_type"]))
