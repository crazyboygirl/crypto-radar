#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""币安 Alpha 空投活动表（MySQL `crypto_radar`.`alpha_airdrop`）。

数据来源：`POST https://www.binance.com/bapi/defi/v1/friendly/wallet-direct/buw/growth/query-alpha-airdrop`
（空请求体即可，无需登录；分页用 `{"page":N,"rows":M}`，rows 上限 20）

写库入口：
1. `collect(incremental=True)` —— 页面【采集】按钮走这条：增量，只补库里没有的期号
2. `collect()`                —— 全量，整表替换（清理下架活动 / 补更早期号时用）
3. `import_csv()`             —— 一次性：把 `data/alpha_airdrop_contracts.csv` 这份历史快照灌进库

**MySQL 是唯一真相，采集过程不写任何文件**。CSV 只在手动 `export` 时才生成。

设计要点：
- **普通空投（airdrop）一期一行；盲盒（box）一币一行**。同一个代币会发多期空投，每期门槛/
  数量/时间都不同，必须各留一行。
- **唯一键是 `(config_sequence, contract_address)`**。
  ⚠️ 别拿 `alpha_id` 当唯一键：它是**项目编号不是期号**，同一个项目多期共用一个
  （如 AriaAI 的 `ALPHA_332` 有 2025-08-21 和 2026-12-11 两期；`ALPHA_199` 的 SOON 发了 4 期）。
  ⚠️ 也不能只用 `config_sequence`：盲盒一期含 2~3 个币种，按币拆行后同一期号有多行，单列唯一会冲突。
- **盲盒的奖励藏在 `boxConfigInfo` 里**：这类配置顶层 `contractAddress` / `tokenSymbol` / `alphaId`
  全是 null，只有 `activityType="box"`；真实期号在 `boxConfigInfo.baseInfo.configSequence`。
  `rewardGroupInfos[i]` 对应一个币种，组内 `unitInfos` 是 level0 / level1 / level2 三个档位
  （每档一个 unit），早期盲盒只有一档且 `level` 为空串。
  落库时「一组一币一行」：`tier_amounts` 存三档数量（JSON），`airdrop_amount` 取 level0，
  `total_quota` 取该组 `rewardQuantity`（三档配额合计），`config_name` 加「（盲盒）」后缀。
- **幂等**：`import_csv()` 默认 `replace=True`，先 DELETE 全表再灌，所以重复执行结果一致。
  想改成增量 upsert 传 `replace=False`，走 `ON DUPLICATE KEY UPDATE`（只对期号非空的行生效）。
- 时间统一存**北京时间**（接口给的是毫秒时间戳，直接按本地时区转 DATETIME，不做时区换算）。
"""

import csv
import datetime
import decimal
import json
import math
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import watchlist  # 复用同一套 MySQL 连接与凭证回退逻辑

DB_NAME = watchlist.DB_NAME          # crypto_radar
TABLE = "alpha_airdrop"
CSV_PATH = Path(__file__).resolve().parent / "data" / "alpha_airdrop_contracts.csv"

API_URL = ("https://www.binance.com/bapi/defi/v1/friendly/wallet-direct/"
           "buw/growth/query-alpha-airdrop")
API_PAGE_ROWS = 20                   # 接口单页上限就是 20，传更大也会被截断
API_MAX_PAGES = 300                  # 兜底，防止接口 total 异常导致死循环

# binanceChainId → 页面展示的链名；没收录的原样透出（不猜，避免张冠李戴）
CHAIN_MAP = {
    "56": "BSC", "1": "Ethereum", "8453": "Base", "42161": "Arbitrum",
    "59144": "Linea", "146": "Sonic", "10": "Optimism", "137": "Polygon",
    "CT_501": "Sui", "CT_784": "Sui", "CT_1": "Sui",
}

_EVM_RE = re.compile(r"0x[0-9a-fA-F]{40}")


class AlphaError(Exception):
    """采集 / 写库失败。server 层会翻成 502，前端 toast 里能看到原文。"""

# 列顺序 = CSV 列顺序，导入时按位置对齐，避免 CSV 表头改动导致错位
COLUMNS = [
    "activity_type",
    "config_sequence", "config_name", "token_symbol", "alpha_id", "chain", "chain_id",
    "addr_type", "contract_address", "points_threshold", "deduct_points", "airdrop_amount",
    "total_quota", "tier_amounts", "claim_start", "claim_end", "status", "project_type",
]

ACTIVITY_AIRDROP = "airdrop"
ACTIVITY_BOX = "box"          # 盲盒：一条活动含多个币种，按「一个币种一行」展开

_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键，自增',
  activity_type     VARCHAR(16)     NOT NULL DEFAULT 'airdrop' COMMENT '活动类型：airdrop=普通空投（单币种），box=盲盒（一盒多币，按币种拆成多行）',
  config_sequence   INT             NULL     COMMENT '币安活动期号 configSequence（越大越新；盲盒取 boxConfigInfo.baseInfo.configSequence）',
  config_name       VARCHAR(128)    NOT NULL DEFAULT '' COMMENT '项目名（如 AriaAI）；盲盒行填「币种（盲盒）」，如 ELSA（盲盒）',
  token_symbol      VARCHAR(32)     NOT NULL DEFAULT '' COMMENT '代币符号（如 ARIA）；盲盒行填该奖励币种',
  alpha_id          VARCHAR(32)     NULL     COMMENT '币安 Alpha 项目编号（如 ALPHA_332；是项目级不是期级，同一项目多期相同；盲盒取该币的 alphaId）',
  chain             VARCHAR(16)     NOT NULL DEFAULT '' COMMENT '链名称（BSC/Base/Sui/Ethereum/Arbitrum/Linea/Sonic）',
  chain_id          VARCHAR(16)     NOT NULL DEFAULT '' COMMENT '币安链标识（56=BSC，8453=Base，1=Ethereum，42161=Arbitrum，59144=Linea，146=Sonic，CT_501/CT_784=Sui）',
  addr_type         VARCHAR(8)      NOT NULL DEFAULT '' COMMENT '地址类型：EVM=0x+40位十六进制；非EVM=Sui 对象id(0x…::module::SYMBOL)；无地址=缺字段',
  contract_address  VARCHAR(128)    NOT NULL DEFAULT '' COMMENT '项目代币合约地址（不是空投发放方地址；EVM 为 0x+40，Sui 为对象id）',
  points_threshold  DECIMAL(10,2)   NULL     COMMENT '领取所需 Alpha 积分门槛',
  deduct_points     DECIMAL(10,2)   NULL     COMMENT '领取时扣除的积分',
  airdrop_amount    DECIMAL(20,4)   NULL     COMMENT '每人可获得代币数量（盲盒取 level0 基础档数量）',
  total_quota       INT             NULL     COMMENT '空投总额度（份数）；盲盒取该币种 rewardQuantity（各档配额合计）',
  tier_amounts      JSON            NULL     COMMENT '档位明细（仅盲盒）：各档位单份数量，如 {{"level0":466,"level1":583,"level2":1666}}；非盲盒为 NULL',
  claim_start       DATETIME        NULL     COMMENT '领取开始时间（北京时间，由接口毫秒时间戳转换）',
  claim_end         DATETIME        NULL     COMMENT '领取结束时间（北京时间）',
  status            VARCHAR(16)     NOT NULL DEFAULT '' COMMENT '活动状态（接口返回值，当前全部 ended）',
  project_type      VARCHAR(32)     NOT NULL DEFAULT '' COMMENT '项目类型（circulating=已流通 / initial=首发）',
  imported_at       DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '入库时间',
  updated_at        DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间（行内字段变化时自动刷新）',
  PRIMARY KEY (id),
  UNIQUE KEY uk_seq_addr (config_sequence, contract_address),
  KEY idx_activity_type (activity_type),
  KEY idx_alpha_id (alpha_id),
  KEY idx_chain_id (chain_id),
  KEY idx_contract_address (contract_address),
  KEY idx_claim_start (claim_start)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='币安 Alpha 空投活动清单（来源 query-alpha-airdrop 接口；普通空投一期一行，盲盒按币种拆行）'
"""

# 老库补列：activity_type 与 tier_amounts 是 2026-12-13 加盲盒支持时新增的。
# 新机器走上面的完整 DDL；老库靠这里逐列补齐，不手工跑 SQL。
_ADD_COLUMNS = {
    "activity_type": ("ALTER TABLE {t} ADD COLUMN activity_type VARCHAR(16) NOT NULL "
                      "DEFAULT 'airdrop' COMMENT '活动类型：airdrop=普通空投（单币种），"
                      "box=盲盒（一盒多币，按币种拆成多行）' AFTER id"),
    "tier_amounts": ("ALTER TABLE {t} ADD COLUMN tier_amounts JSON NULL "
                     "COMMENT '档位明细（仅盲盒）：各档位单份数量，如 "
                     "{{\"level0\":466,\"level1\":583,\"level2\":1666}}；非盲盒为 NULL' "
                     "AFTER total_quota"),
}


def _connect():
    return watchlist._connect()


def _migrate_columns(cur):
    """老库补缺失列（幂等：已存在就跳过）。"""
    cur.execute("SELECT COLUMN_NAME AS n FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (DB_NAME, TABLE))
    have = {r["n"] for r in cur.fetchall()}
    for col, sql in _ADD_COLUMNS.items():
        if col not in have:
            cur.execute(sql.format(t=TABLE))


def _migrate_indexes(cur):
    """唯一键从 `uk_config_sequence` 迁到 `uk_seq_addr`。

    盲盒按币种拆行后，同一个 config_sequence 会有 2~3 行（ELSA、TAKE…），
    原来「期号唯一」的约束会把它们顶掉，必须改成 (期号, 合约地址) 联合唯一。
    """
    cur.execute("SELECT DISTINCT INDEX_NAME AS n FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND INDEX_NAME IN "
                "('uk_config_sequence','uk_seq_addr')", (DB_NAME, TABLE))
    have = {r["n"] for r in cur.fetchall()}
    if "uk_seq_addr" in have:
        if "uk_config_sequence" in have:          # 两个都在：只删旧的，别重复建
            cur.execute(f"ALTER TABLE {TABLE} DROP INDEX uk_config_sequence")
        return
    if "uk_config_sequence" in have:
        cur.execute(f"ALTER TABLE {TABLE} DROP INDEX uk_config_sequence, "
                    f"ADD UNIQUE KEY uk_seq_addr (config_sequence, contract_address)")
    else:
        cur.execute(f"ALTER TABLE {TABLE} ADD UNIQUE KEY uk_seq_addr "
                    f"(config_sequence, contract_address)")


def ensure_schema():
    """建表 + 补列 + 迁移唯一键（全部幂等）。返回表是否本次新建。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (DB_NAME, TABLE))
            existed = cur.fetchone()["n"] > 0
            cur.execute(_DDL)
            if existed:                            # 老表才需要补列 / 改索引
                _migrate_columns(cur)
                _migrate_indexes(cur)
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


def _json_col(v):
    """JSON 列：空串 → None；已转好的 dict → json 串；非法 JSON 原样存（让 MySQL 报错）。"""
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False) if v else None
    s = (v or "").strip()
    if not s:
        return None
    try:
        obj = json.loads(s)
    except ValueError:
        return s
    return json.dumps(obj, ensure_ascii=False) if obj else None


def load_csv(path=None):
    """读 CSV，返回按 COLUMNS 顺序的元组列表。"""
    path = Path(path or CSV_PATH)
    if not path.exists():
        raise FileNotFoundError(f"找不到 CSV：{path}")
    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append((
                _str(r.get("activityType"), 16) or ACTIVITY_AIRDROP,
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
                _json_col(r.get("tierAmounts")),
                _dt(r.get("claimStart")),
                _dt(r.get("claimEnd")),
                _str(r.get("status"), 16),
                _str(r.get("projectType"), 32),
            ))
    return rows


# ---------------------------------------------------------------- 接口采集
def _api_s(v, maxlen=None):
    v = "" if v is None else str(v).strip()
    return v[:maxlen] if maxlen else v


def _api_num(v):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def _api_int(v):
    try:
        return None if v in (None, "") else int(float(v))
    except (TypeError, ValueError):
        return None


def _ms_dt(ms):
    """接口给的是毫秒时间戳，按本机时区（北京时间）转 DATETIME。"""
    try:
        return None if ms in (None, "") else datetime.datetime.fromtimestamp(int(ms) / 1000)
    except (TypeError, ValueError, OSError):
        return None


def chain_name(chain_id):
    cid = _api_s(chain_id, 16)
    return CHAIN_MAP.get(cid, cid) if cid else "未知"   # 无链标识的早期活动记「未知」，与历史快照一致


def address_kind(addr):
    a = (addr or "").strip()
    if not a:
        return "无地址"
    return "EVM" if _EVM_RE.fullmatch(a) else "非EVM"


def _level_key(level):
    """档位名：接口给 level0/level1/level2；早期盲盒没有 level，归到 default。"""
    return _api_s(level, 16) or "default"


def _tier_amounts(units):
    """盲盒一个奖励组内各档位的单份数量 → {"level0":466,"level1":583,"level2":1666}。"""
    out = {}
    for u in units:
        for r in (u.get("rewardInfos") or []):
            out[_level_key(r.get("level"))] = _api_num(r.get("rewardAmount"))
    return out or None


def _first_reward(units):
    for u in units:
        for r in (u.get("rewardInfos") or []):
            return r
    return None


def _row_of(activity_type, seq, name, symbol, alpha_id, cid, addr,
            threshold, deduct, amount, quota, tiers, start, end, status, project_type):
    """按 COLUMNS 顺序拼一行（顺序必须与 COLUMNS 完全一致）。"""
    return (
        activity_type, seq, name, symbol, alpha_id,
        chain_name(cid), cid, address_kind(addr), addr,
        threshold, deduct, amount, quota,
        json.dumps(tiers, ensure_ascii=False) if tiers else None,
        start, end, status, project_type,
    )


def _expand_box(c):
    """盲盒展开：`boxConfigInfo.rewardGroupInfos` 里一组 = 一个币种 = 一行。

    为什么一组一行而不是一档一行：一档一个 unit（level0/1/2 各一个 unit），
    按档拆会让同一个币重复出现三次；按组拆则一币一行，三档数量收进 `tier_amounts`。
    """
    b = c.get("boxConfigInfo") or {}
    bi = b.get("baseInfo") or {}
    seq = _api_int(bi.get("configSequence")) or _api_int(c.get("configSequence"))
    threshold = _api_num(bi.get("pointsThreshold"))
    if threshold is None:
        threshold = _api_num(c.get("pointsThreshold"))
    deduct = _api_num(bi.get("deductPoints"))
    if deduct is None:
        deduct = _api_num(c.get("deductPoints"))
    start = _ms_dt(bi.get("claimStartTime") or c.get("claimStartTime"))
    end = _ms_dt(bi.get("claimEndTime") or c.get("claimEndTime"))
    status = _api_s(c.get("status") or bi.get("status"), 16)

    rows = []
    for g in (b.get("rewardGroupInfos") or []):
        units = g.get("unitInfos") or []
        r0 = _first_reward(units)          # 取该组第一个奖励币作代表（一组只有一个币种）
        if not r0:
            continue
        sym = _api_s(r0.get("rewardSymbol") or r0.get("tokenSymbol"), 32)
        tiers = _tier_amounts(units)
        amount = None
        if tiers:
            amount = tiers.get("level0")
            if amount is None:              # 早期盲盒没有 level0，取唯一一档
                amount = next(iter(tiers.values()))
        rows.append(_row_of(
            ACTIVITY_BOX, seq,
            f"{sym}（盲盒）" if sym else "盲盒活动",
            sym,
            _api_s(r0.get("alphaId"), 32) or None,
            _api_s(r0.get("binanceChainId"), 16),
            _api_s(r0.get("contractAddress"), 128),
            threshold, deduct, amount,
            _api_int(g.get("rewardQuantity")),
            tiers,
            start, end, status,
            _api_s(r0.get("projectType"), 32),
        ))
    return rows


def api_config_to_rows(c):
    """接口单条配置 → 若干行：普通空投 1 行，盲盒按币种展开成多行。"""
    kind = (_api_s(c.get("activityType"), 16) or ACTIVITY_AIRDROP).lower()
    if kind == ACTIVITY_BOX:
        rows = _expand_box(c)
        if rows:
            return rows
        kind = ACTIVITY_BOX      # boxConfigInfo 为空时仍按 box 落一行，至少不丢期号与时间
    addr = _api_s(c.get("contractAddress"), 128)
    cid = _api_s(c.get("binanceChainId"), 16)
    return [_row_of(
        kind,
        _api_int(c.get("configSequence")),
        _api_s(c.get("configName"), 128),
        _api_s(c.get("tokenSymbol"), 32),
        _api_s(c.get("alphaId"), 32) or None,
        cid, addr,
        _api_num(c.get("pointsThreshold")),
        _api_num(c.get("deductPoints")),
        _api_num(c.get("airdropAmount")),
        _api_int(c.get("totalQuota")),
        None,
        _ms_dt(c.get("claimStartTime")),
        _ms_dt(c.get("claimEndTime")),
        _api_s(c.get("status"), 16),
        _api_s(c.get("projectType"), 32),
    )]


def _fetch_page(opener, page, timeout=25):
    """拉一页，返回 (configs, total)。任何异常都包成 AlphaError。"""
    body = json.dumps({"page": page, "rows": API_PAGE_ROWS}).encode()
    req = urllib.request.Request(API_URL, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "clienttype": "web",
    })
    try:
        with opener.open(req, timeout=timeout) as resp:
            d = json.loads(resp.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        raise AlphaError(f"第 {page} 页请求失败：{e}") from None
    if d.get("code") != "000000":
        raise AlphaError(f"第 {page} 页返回异常：{d.get('code')} {d.get('message') or ''}".strip())
    data = d.get("data") or {}
    return (data.get("configs") or []), (data.get("pageInfo") or {}).get("total")


def fetch_all(timeout=25, workers=6, on_page=None):
    """拉全量配置，返回接口原始 dict 列表（顺序＝期号从新到旧）。

    ⚠️ 接口每页固定返回 6 条（`rows` / `pageSize` 传多大都没用），383 期就是 64 页。
    串行拉要 24 秒，所以先取第 1 页拿到 total，剩下的页用线程池并发拉（默认 6 路，
    约 4~6 秒）。`on_page({"page","pages","fetched","total"})` 用来推进度。
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def report(page, pages, fetched, total):
        if on_page:
            on_page({"page": page, "pages": pages, "fetched": fetched, "total": total})

    first, total = _fetch_page(opener, 1, timeout)
    if not first:
        return []
    out = list(first)
    per = len(first)                       # 实测 6，别写死
    if not total:                          # 没给 total 就老实串行往后翻，翻到空页为止
        page = 2
        while page <= API_MAX_PAGES:
            cfgs, _ = _fetch_page(opener, page, timeout)
            if not cfgs:
                break
            out += cfgs
            report(page, page, len(out), None)
            page += 1
        return out

    pages = min(API_MAX_PAGES, max(1, math.ceil(total / per)))
    report(1, pages, len(out), total)
    if pages == 1:
        return out

    got, done, lock = {}, 1, threading.Lock()
    with ThreadPoolExecutor(max_workers=max(1, min(workers, pages - 1))) as ex:
        futs = {ex.submit(_fetch_page, opener, p, timeout): p for p in range(2, pages + 1)}
        for fut in as_completed(futs):
            p = futs[fut]
            try:
                cfgs, _ = fut.result()
            except Exception as e:  # noqa: BLE001
                raise AlphaError(f"第 {p} 页采集失败：{e}") from None
            got[p] = cfgs
            with lock:
                done += 1
                report(done, pages, len(out) + sum(len(v) for v in got.values()), total)

    for p in range(2, pages + 1):
        out += got.get(p) or []
    return out


CSV_HEADER = ["activityType", "configSequence", "configName", "tokenSymbol", "alphaId",
              "chain", "chainId", "addrType", "contractAddress", "pointsThreshold",
              "deductPoints", "airdropAmount", "totalQuota", "tierAmounts",
              "claimStart", "claimEnd", "status", "projectType"]


def _csv_cell(v):
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    # 从库里导出时 DECIMAL 会带回 4 位小数（245.00 / 172.0000），而接口给的是 float。
    # 统一走 float 再 str，才能保证「从库重建的 CSV」和「接口快照的 CSV」逐字节一致。
    if isinstance(v, decimal.Decimal):
        return str(float(v))
    # 数值沿用 str(float)（245.0 而不是 245），与历史快照写法保持一致性
    return str(v)


def write_csv(rows, path=None):
    """把内存里的行回写成 CSV，保持「文件 = 库 = 接口」三者一致。"""
    path = Path(path or CSV_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for r in rows:
            w.writerow([_csv_cell(v) for v in r])
    tmp.replace(path)      # 原子替换：写到一半失败也不会留下半截文件
    return path


_COLLECT_LOCK = threading.Lock()


def _norm_tiers(v):
    """JSON 列归一化：pymysql 读回来可能是 str/bytes，统一成 sort_keys 的 json 串才好比对。"""
    if v is None or v == "":
        return None
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    if isinstance(v, str):
        try:
            return json.dumps(json.loads(v), ensure_ascii=False, sort_keys=True)
        except ValueError:
            return v
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def _sig_of(name, symbol, addr, threshold, deduct, amount, quota, tiers,
            start, end, status, project_type):
    return (name, symbol, addr, threshold, deduct, amount, quota,
            _norm_tiers(tiers), start, end, status, project_type)


def _sig(row):
    """行指纹：比对两次采集之间「同一期同一币」哪几个字段变了。"""
    return _sig_of(row[2], row[3], row[8], row[9], row[10], row[11], row[12],
                   row[13], row[14], row[15], row[16], row[17])


def _cfg_seq(c):
    """接口单条配置的「真实期号」。盲盒顶层 configSequence 常是 0/null，
    真期号在 boxConfigInfo.baseInfo.configSequence 里（与 _expand_box 口径一致）。"""
    seq = _api_int(c.get("configSequence"))
    if seq:
        return seq
    bi = ((c.get("boxConfigInfo") or {}).get("baseInfo") or {})
    return _api_int(bi.get("configSequence"))


def fetch_new(known_seqs, known_max, timeout=25, max_pages=API_MAX_PAGES, on_page=None):
    """按期号倒序翻页，只翻到「这一页没有新期号且最老期号已不高于库内最大期号」为止。

    接口每页固定 6 条、顺序大致从新到旧，所以增量只要翻前几页：正常情况下第 1 页就有新期，
    第 2 页开始全是已知期号，一次增量通常 1~2 次请求（约 0.3~0.8 秒），比全量 64 页快两个数量级。

    返回 (新配置列表, 统计)。判定「新」的规则：
    - 期号不在 `known_seqs` 里 → 新；
    - 期号取不到（极少数脏数据）→ 不算新，记到 skipped，避免用 NULL 唯一键插出重复行。
    停止条件用「双保险」：这一页没有任何新期号 **且** 这页最大期号 <= 库内最大期号。
    只判断前者时，若接口顺序偶尔乱序、把一个新期号排到后面，会误判为「没有新的」提前收工。
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    out, pages_read, fetched, total, skipped = [], 0, 0, None, 0
    per = None
    page = 1
    while page <= max_pages:
        cfgs, t = _fetch_page(opener, page, timeout)
        if t and total is None:
            total = t
        if not cfgs:
            break
        pages_read += 1
        fetched += len(cfgs)
        per = per or len(cfgs)
        pages_est = min(max_pages, max(1, math.ceil((total or fetched) / per)))
        seqs = []
        for c in cfgs:
            s = _cfg_seq(c)
            if not s:
                skipped += 1                  # 期号都取不到，没法判断新旧，不插
                continue
            seqs.append(s)
            if s not in known_seqs:
                out.append(c)
        if on_page:                           # 扫完这一页再报，进度里的「新 N 期」才是累计准数
            on_page({"page": page, "pages": pages_est, "fetched": fetched, "total": total,
                     "new": len(out)})
        if all(s in known_seqs for s in seqs) and max(seqs or [0]) <= (known_max or 0):
            break                              # 整页已知、且不比库内新 → 到头了
        page += 1
    return out, {"pages": pages_read, "fetched": fetched, "total": total,
                 "new": len(out), "skipped": skipped}


def db_seqs():
    """库内已有期号：返回 (期号集合, 最大期号)。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT DISTINCT config_sequence AS s FROM {TABLE} "
                        f"WHERE config_sequence IS NOT NULL")
            seqs = {int(r["s"]) for r in cur.fetchall()}
    finally:
        conn.close()
    return seqs, (max(seqs) if seqs else 0)


def export_rows():
    """把整表按 CSV 列顺序取出来（只给 `export` 手动导出用，采集流程不再碰 CSV）。"""
    cols = ", ".join(COLUMNS)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT {cols} FROM {TABLE} "
                        f"ORDER BY (config_sequence IS NULL), config_sequence DESC, contract_address")
            return [tuple(r[c] for c in COLUMNS) for r in cur.fetchall()]
    finally:
        conn.close()


def collect_new(on_page=None, timeout=25, update_csv=False):
    """**增量采集**：只把库里没有的期号插进来，不整表替换、不删任何行。

    为什么能快：接口每页固定 6 条、大致按「新 → 旧」排，库内最新 401 期时第 1 页就是
    401/400/399…，翻到「整页都是已知期号」就该收工，通常 1~2 次请求（0.3~0.8 秒），
    而全量要翻 64 页（3~6 秒）。

    已知的取舍（都靠全量 `python3 alphaairdrop.py collect` 兜底）：
    - 下架/消失的活动不会被删（增量只增不减）；
    - 期号比库内最大期号更小的「历史补录」抓不到（分页看过头就停）；
    - 已知期号的字段变化只有落在翻到的那几页里才会顺手刷新（upsert）。
    """
    if not _COLLECT_LOCK.acquire(blocking=False):
        raise AlphaError("上一轮采集还没跑完")
    try:
        known, known_max = db_seqs()
        cfgs, stat = fetch_new(known, known_max, timeout=timeout, on_page=on_page)

        rows, seen, dupes, new_seqs = [], set(), [], set()
        for c in cfgs:
            for row in api_config_to_rows(c):      # 盲盒一条会出多行
                key = (row[1], row[8])             # (期号, 合约地址) —— 与唯一键 uk_seq_addr 对齐
                if key[0] is not None:
                    new_seqs.add(key[0])
                    if key in seen:
                        dupes.append(key[0])
                        continue
                    seen.add(key)
                rows.append(row)
        # 期号大的在前、无期号沉底，同期内按合约地址 —— 与全量采集的落库顺序一致
        rows.sort(key=lambda r: (r[1] is None, -(r[1] or 0), r[8]))

        ensure_schema()
        conn = _connect()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE}")
                before = cur.fetchone()["n"]
                if rows:
                    upd = ", ".join(f"{c}=VALUES({c})" for c in COLUMNS
                                    if c not in ("config_sequence", "contract_address"))
                    sql = (f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) "
                           f"VALUES ({', '.join(['%s'] * len(COLUMNS))}) "
                           f"ON DUPLICATE KEY UPDATE {upd}")
                    conn.begin()
                    for i in range(0, len(rows), 200):
                        cur.executemany(sql, rows[i:i + 200])
                    conn.commit()
                cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE}")
                after = cur.fetchone()["n"]
                cur.execute(f"SELECT COUNT(DISTINCT config_sequence) AS p, "
                            f"MAX(config_sequence) AS m FROM {TABLE}")
                agg = cur.fetchone()
        except Exception:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            conn.close()

        csv_note = ""
        if update_csv and rows:
            try:
                # 只在显式要求时导出（落库才是唯一真相，CSV 已退出采集流程）
                write_csv(export_rows())
            except Exception as e:  # noqa: BLE001
                csv_note = f"CSV 导出失败：{e}"

        added = sorted(new_seqs, reverse=True)
        return {"mode": "incremental", "fetched": stat["fetched"], "pages": stat["pages"],
                "skipped": stat["skipped"], "rows": len(rows),
                "periods": agg["p"] or 0, "latestSeq": agg["m"] or 0,
                "added": len(added), "addedSeqs": added[:10],
                "changed": 0, "removed": 0, "before": before, "after": after,
                "dupes": sorted(set(dupes)), "csvNote": csv_note, "at": time.time()}
    finally:
        _COLLECT_LOCK.release()


def collect(on_page=None, timeout=25, workers=6, update_csv=False, incremental=False):
    """从币安接口拉全量 → 整表替换写库（`incremental=True` 时改走增量，只补新期号）。

    为什么默认是整表替换而不是 upsert：接口本来就返回全量历史，而早期 19 条活动没有
    `config_sequence`，唯一键命中不了，upsert 会越插越多。整表替换保证「库 == 接口快照」，
    点多少次结果都一样，也不会留下上一版才有的下架活动。

    落库即终点，**不再回写 CSV**（`update_csv=True` 才会写，正常流程用不到；
    想拿一份文件就跑 `python3 alphaairdrop.py export`）。
    """
    if incremental:
        return collect_new(on_page=on_page, timeout=timeout, update_csv=update_csv)
    if not _COLLECT_LOCK.acquire(blocking=False):
        raise AlphaError("上一轮采集还没跑完")
    try:
        cfgs = fetch_all(timeout=timeout, workers=workers, on_page=on_page)
        if not cfgs:
            raise AlphaError("接口返回 0 条配置，已放弃写库（不清空现有数据）")

        rows, seen, dupes, newmap = [], set(), [], {}
        for c in cfgs:
            for row in api_config_to_rows(c):      # 盲盒一条会出多行
                key = (row[1], row[8])             # (期号, 合约地址) —— 与唯一键 uk_seq_addr 对齐
                if key[0] is not None:
                    if key in seen:                # 接口内重复出现时保留最先出现的那条
                        dupes.append(key[0])
                        continue
                    seen.add(key)
                    newmap[key] = _sig(row)
                rows.append(row)

        # 接口返回顺序不是严格按 configSequence 倒序，这里统一排序：期号大的在前、
        # 无期号的沉底；同一期（盲盒多币）内按合约地址排，保证多次采集顺序完全一致。
        rows.sort(key=lambda r: (r[1] is None, -(r[1] or 0), r[8]))

        ensure_schema()
        insert = (f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) "
                  f"VALUES ({', '.join(['%s'] * len(COLUMNS))})")

        conn = _connect()
        try:
            with conn.cursor() as cur:
                # 采集前先记下旧快照，用来算「新增 / 变更 / 消失」
                cur.execute(f"SELECT config_sequence, config_name, token_symbol, contract_address,"
                            f" points_threshold, deduct_points, airdrop_amount, total_quota,"
                            f" tier_amounts, claim_start, claim_end, status, project_type"
                            f" FROM {TABLE}")
                old = {(r["config_sequence"], r["contract_address"] or ""): _sig_of(
                    r["config_name"], r["token_symbol"], r["contract_address"] or "",
                    r["points_threshold"], r["deduct_points"], r["airdrop_amount"],
                    r["total_quota"], r["tier_amounts"], r["claim_start"], r["claim_end"],
                    r["status"], r["project_type"])
                    for r in cur.fetchall() if r["config_sequence"] is not None}
                cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE}")
                before = cur.fetchone()["n"]

                conn.begin()                     # DELETE + INSERT 同一个事务，失败不留半截数据
                cur.execute(f"DELETE FROM {TABLE}")
                for i in range(0, len(rows), 200):
                    cur.executemany(insert, rows[i:i + 200])
                conn.commit()

                cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE}")
                after = cur.fetchone()["n"]
        except Exception:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            conn.close()

        # 统计口径按「期号」给人看（盲盒一期多行会重复，去重后才是期数）
        def _seq_list(keys):
            return sorted({k[0] for k in keys if k[0] is not None}, reverse=True)

        added = _seq_list(k for k in newmap if k not in old)
        removed = _seq_list(k for k in old if k not in newmap)
        changed = _seq_list(k for k, sig in newmap.items() if k in old and old[k] != sig)
        all_seqs = _seq_list(newmap)          # 期号降序：盲盒一期多行，这里已去重

        csv_note = ""
        if update_csv:
            try:
                write_csv(rows)
            except Exception as e:  # noqa: BLE001
                csv_note = f"CSV 导出失败：{e}"     # 只是附带存档，写不进去不影响库

        return {"fetched": len(cfgs), "rows": len(rows), "periods": len(all_seqs),
                "latestSeq": all_seqs[0] if all_seqs else 0,
                "before": before, "after": after,
                "added": len(added), "removed": len(removed), "changed": len(changed),
                "addedSeqs": added[:10], "removedSeqs": removed[:10], "changedSeqs": changed[:10],
                "dupes": sorted(set(dupes)), "csvNote": csv_note, "at": time.time()}
    finally:
        _COLLECT_LOCK.release()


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
                                if c not in ("config_sequence", "contract_address"))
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
            # 期数按期号去重：盲盒展开的多行只算 1 期
            cur.execute(
                f"SELECT COUNT(DISTINCT config_sequence) AS p, MAX(config_sequence) AS m,"
                f" COUNT(DISTINCT CASE WHEN activity_type=%s THEN config_sequence END) AS b"
                f" FROM {TABLE}", (ACTIVITY_BOX,))
            pr = cur.fetchone()
            cur.execute(f"SELECT chain, COUNT(*) AS n FROM {TABLE} GROUP BY chain ORDER BY n DESC")
            by_chain = [(r["chain"] or "(空)", r["n"]) for r in cur.fetchall()]
            cur.execute(f"SELECT addr_type, COUNT(*) AS n FROM {TABLE} GROUP BY addr_type ORDER BY n DESC")
            by_type = [(r["addr_type"] or "(空)", r["n"]) for r in cur.fetchall()]
            cur.execute(f"SELECT MIN(claim_start) AS a, MAX(claim_start) AS b FROM {TABLE}")
            rng = cur.fetchone()
        return {"total": total, "periods": pr["p"] or 0, "latest_seq": pr["m"] or 0,
                "box_periods": pr["b"] or 0,
                "by_chain": by_chain, "by_addr_type": by_type,
                "earliest": rng["a"], "latest": rng["b"]}
    finally:
        conn.close()


# ---------------------------------------------------------------- 前端查询层
def db_label():
    d = watchlist.db_label()
    d["table"] = TABLE
    return d


def _tiers_out(v):
    """JSON 列 → dict（pymysql 可能给 str/bytes，也可能已经解析好）。"""
    if not v:
        return None
    if isinstance(v, (bytes, bytearray)):
        v = v.decode("utf-8", "replace")
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _row(r):
    """转成前端用的 camelCase，None 统一透出（前端渲染成 —）。"""
    def f(v):
        return float(v) if v is not None else None
    return {
        "id": int(r["id"]),
        "activityType": r["activity_type"] or ACTIVITY_AIRDROP,
        "isBox": (r["activity_type"] or "") == ACTIVITY_BOX,
        "tierAmounts": _tiers_out(r["tier_amounts"]),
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
        # 纯数字额外按期号精确命中：盲盒按币拆行后，「查 399 这一期有哪几个币」是常见诉求，
        # 而 399 只出现在地址/alphaId 里时会误命中一堆无关行（ALPHA_399 之类）。
        seq_hit = " OR config_sequence = %s" if kw.isdigit() else ""
        conds.append("(config_name LIKE %s ESCAPE '!' OR token_symbol LIKE %s ESCAPE '!' "
                     "OR contract_address LIKE %s ESCAPE '!' OR alpha_id LIKE %s ESCAPE '!'"
                     + seq_hit + ")")
        args += [watchlist._like(kw)] * 4
        if kw.isdigit():
            args.append(int(kw))
    if chain:
        conds.append("chain=%s")
        args.append(chain)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""

    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(_DDL)          # 幂等，表被删了也能自愈
            _migrate_columns(cur)      # 老库缺 activity_type / tier_amounts 时先补上，否则 SELECT 报错
            cur.execute(
                f"SELECT id, activity_type, tier_amounts, config_sequence, config_name,"
                f" token_symbol, alpha_id, chain, chain_id,"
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
    # rows 是「行」不是「期」：盲盒会按币种拆成多行，所以单独给出去重后的期数。
    # 期 = 一个 configSequence，盲盒无论展开几行都只算 1 期（跟币安「第 N 期」的
    # 口径一致）；latestSeq 是期号上界，periods 恒 <= latestSeq，两者不能相加。
    seqs = [r["seq"] for r in rows if r["seq"] is not None]
    periods = len(set(seqs))
    box_seqs = {r["seq"] for r in rows if r.get("isBox") and r["seq"] is not None}
    box_rows = sum(1 for r in rows if r.get("isBox"))
    starts = [r["claimStart"] for r in rows if r["claimStart"]]
    return {
        "total": len(rows),
        "periods": periods,
        "latestSeq": max(seqs) if seqs else 0,
        "boxRows": box_rows,
        "boxPeriods": len(box_seqs),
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
    action = sys.argv[1] if len(sys.argv) > 1 else "import"
    if action == "drop":
        drop_table()
        print(f"已删除 {DB_NAME}.{TABLE}")
        sys.exit(0)
    if action == "export":
        # 手动导出：采集已不再自动写 CSV，需要文件时跑这一条
        rows = export_rows()
        p = write_csv(rows, sys.argv[2] if len(sys.argv) > 2 else None)
        print(f"已导出 {len(rows)} 行 → {p}")
        sys.exit(0)
    if action in ("collect", "collect-new"):
        inc = action == "collect-new"
        def _prog(p):
            # 增量是「翻到就知道停」，接口总页数（64）没意义，只报第几页和新发现
            if inc:
                print(f"  第 {p['page']} 页 · 累计 {p['fetched']} 条 · 新 {p.get('new') or 0} 期",
                      flush=True)
            else:
                print(f"  第 {p['page']}/{p['pages']} 页 · 累计 {p['fetched']} 条", flush=True)
        try:
            r = collect(on_page=_prog, incremental=inc)
        except AlphaError as e:
            print(f"采集失败：{e}")
            sys.exit(1)
        if inc:
            print(f"\n增量采集：翻了 {r['pages']} 页 / {r['fetched']} 条配置，"
                  f"新增 {r['added']} 期 → 入库 {r['rows']} 行"
                  f"（表内 {r['before']} → {r['after']} 行）")
            print(f"当前共 {r['periods']} 期 · 最新期号 {r['latestSeq']}")
        else:
            print(f"\n接口 {r['fetched']} 条配置 → {r['periods']} 期 / {r['rows']} 行"
                  f"（表内 {r['before']} → {r['after']} 行，最新期号 {r['latestSeq']}）")
            print(f"新增 {r['added']} 期 · 变更 {r['changed']} 期 · 消失 {r['removed']} 期")
        if r["addedSeqs"]:
            print("新增期号：", ", ".join(str(s) for s in r["addedSeqs"]))
        if r["dupes"]:
            print("接口内重复期号：", ", ".join(str(s) for s in r["dupes"]))
        if r.get("skipped"):
            print(f"跳过 {r['skipped']} 条取不到期号的配置（没法判断新旧）")
        if r["csvNote"]:
            print(r["csvNote"])
        sys.exit(0)
    if action == "import":
        created = ensure_schema()
        print(f"表 {DB_NAME}.{TABLE} {'已新建' if created else '已存在'}")
        r = import_csv(path=sys.argv[2] if len(sys.argv) > 2 else None)
        print(f"CSV 解析 {r['parsed']} 行，导入后表内 {r['in_table']} 行")
    st = stats()
    print(f"\n总行数：{st['total']} 行")
    print(f"总期数：{st['periods']} 期（最新期号 {st['latest_seq']}，"
          f"其中盲盒 {st['box_periods']} 期按 1 期计）")
    print(f"时间跨度：{st['earliest']} → {st['latest']}")
    print("按链：", ", ".join(f"{k}={v}" for k, v in st["by_chain"]))
    print("按地址类型：", ", ".join(f"{k}={v}" for k, v in st["by_addr_type"]))
