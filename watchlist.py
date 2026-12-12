#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""币圈监控地址表的读写层（MySQL `crypto_radar`.`monitor_addresses`）。

设计约束：
- **pymysql 延迟导入**。本项目的雷达主功能是零第三方依赖的，只有这一块需要
  MySQL 驱动；没装 pymysql 时雷达照样跑，只有监控接口返回 503 + 明确原因。
- 凭证优先读环境变量，缺失时回退解析 `~/.zshrc_secrets`。原因是服务可能被
  cron / 非登录 shell 拉起，那时环境里没有 source 过的变量。
- 全部走参数化 SQL（pymysql 的 %s 占位），不做字符串拼接，杜绝注入。
- 表在首次使用时自动 CREATE TABLE IF NOT EXISTS，换台机器不用手工建表。
"""

import os
import re
from pathlib import Path

DB_NAME = "crypto_radar"
TABLE = "monitor_addresses"
SECRETS_FILE = Path.home() / ".zshrc_secrets"

# 连接参数用「监控专用变量 > 项目通用变量」两级覆盖，方便测试时指向临时库
HOST_KEYS = ("WATCH_MYSQL_HOST", "MYSQL_HOST")
PORT_KEYS = ("WATCH_MYSQL_PORT", "MYSQL_PORT")
USER_KEYS = ("WATCH_MYSQL_USER", "MYSQL_DEV_USER")
PASS_KEYS = ("WATCH_MYSQL_PASSWORD", "MYSQL_DEV_PASSWORD")

ADDR_MAX = 128      # 与表结构 VARCHAR(128) 对齐
REMARK_MAX = 255
TAG_MAX = 64        # 标签：一个地址一个标签，短名词，便于分类
QUERY_MAX = 128     # 查询词最长，防止有人拿超长串去扫库
_EVM_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


class WatchError(Exception):
    """业务/依赖错误。code 用来让上层区分状态码：
    nopymysql -> 503，duplicate -> 409，其余 -> 400/500。"""

    def __init__(self, msg, code="error"):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- 配置读取
def _secret(key):
    """先环境变量，再 `~/.zshrc_secrets` 里的 `export KEY=值`。"""
    val = os.environ.get(key)
    if val:
        return val.strip()
    try:
        text = SECRETS_FILE.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    for line in text.splitlines():
        m = re.match(rf"\s*(?:export\s+)?{key}\s*=\s*(.+?)\s*$", line)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    return ""


def _first(keys):
    for k in keys:
        v = _secret(k)
        if v:
            return v
    return ""


def db_label():
    """给前端显示的连接信息，**不含用户名密码**。"""
    return {"host": _first(HOST_KEYS) or "?", "database": DB_NAME, "table": TABLE}


def _connect():
    try:
        import pymysql  # noqa: PLC0415 - 故意延迟导入
    except ImportError as e:
        raise WatchError("服务端缺少 pymysql，先执行 pip3 install pymysql", "nopymysql") from e

    host = _first(HOST_KEYS)
    port = _first(PORT_KEYS) or "3306"
    user = _first(USER_KEYS)
    password = _first(PASS_KEYS)
    if not (host and user):
        raise WatchError("缺少 MySQL 连接配置（MYSQL_HOST / MYSQL_DEV_USER）", "noconfig")
    try:
        port = int(port)
    except ValueError:
        port = 3306
    try:
        return pymysql.connect(
            host=host, port=port, user=user, password=password, database=DB_NAME,
            charset="utf8mb4", autocommit=True, connect_timeout=5, read_timeout=10,
            cursorclass=pymysql.cursors.DictCursor,
        )
    except pymysql.MySQLError as e:
        # 不把密码带进错误信息
        raise WatchError(f"MySQL 连接失败：{e.__class__.__name__} {e.args[-1] if e.args else ''}".strip(),
                         "dbconn") from None


_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键，自增',
  address     VARCHAR({ADDR_MAX})  NOT NULL            COMMENT '监控地址（原样保存；0x 开头须为 0x + 40 位十六进制；唯一）',
  remark      VARCHAR({REMARK_MAX}) NOT NULL DEFAULT '' COMMENT '备注（人工填写，可留空）',
  tag         VARCHAR({TAG_MAX})    NOT NULL DEFAULT '' COMMENT '标签（人工分类，如 交易所/项目金库/巨鲸；可留空，可被查询命中）',
  status      TINYINT         NOT NULL DEFAULT 1      COMMENT '状态：1=启用（参与监控），0=停用',
  focused     TINYINT         NOT NULL DEFAULT 0      COMMENT '重点关注：1=是，0=否',
  created_at  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间（插入时自动写入）',
  updated_at  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '修改时间（行内字段变化时自动刷新）',
  PRIMARY KEY (id),
  UNIQUE KEY uk_address (address)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='币圈监控地址表'
"""

# 老库补列：status / focused / tag 都是建表之后陆续追加的。
# 新机器走上面的完整 DDL；老库靠这里逐列补齐，不手工跑 SQL。
# 注意 AFTER 的位置：tag 插在 remark 之后，所以最终列序与 _DDL 完全一致
# （id, address, remark, tag, status, focused, created_at, updated_at）。
_ADD_COLUMNS = {
    "status": ("ALTER TABLE {t} ADD COLUMN status TINYINT NOT NULL DEFAULT 1 "
               "COMMENT '状态：1=启用（参与监控），0=停用' AFTER remark"),
    "focused": ("ALTER TABLE {t} ADD COLUMN focused TINYINT NOT NULL DEFAULT 0 "
                "COMMENT '重点关注：1=是，0=否' AFTER status"),
    "tag": ("ALTER TABLE {t} ADD COLUMN tag VARCHAR(64) NOT NULL DEFAULT '' "
            "COMMENT '标签（人工分类，如 交易所/项目金库/巨鲸；可留空，可被查询命中）' AFTER remark"),
}


def _ensure_schema(cur):
    """建表 + 幂等补列。新机器、老库都能直接用。"""
    cur.execute(_DDL)
    cur.execute("SELECT COLUMN_NAME AS c FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (DB_NAME, TABLE))
    have = {r.get("c") for r in cur.fetchall()}
    for col, ddl in _ADD_COLUMNS.items():
        if col not in have:
            cur.execute(ddl.format(t=TABLE))


# ---------------------------------------------------------------- 校验
def normalize_status(value, default=None):
    """1=启用 / 0=停用。空值返回 default（None 表示「未指定、不改动」），非法值直接拒。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return 1 if value else 0
    s = str(value).strip().lower()
    if s in ("1", "true", "on", "yes", "active", "启用"):
        return 1
    if s in ("0", "false", "off", "no", "paused", "停用"):
        return 0
    raise WatchError("状态只接受 1（启用）或 0（停用）")


def normalize_focus(value, default=None):
    """重点关注：1=是 / 0=否。空值返回 default（None = 未指定、不改动），非法值直接拒。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return 1 if value else 0
    s = str(value).strip().lower()
    if s in ("1", "true", "on", "yes", "star", "重点", "重点关注"):
        return 1
    if s in ("0", "false", "off", "no", "normal", "普通"):
        return 0
    raise WatchError("重点关注字段只接受 1（是）或 0（否）")


def normalize(address, remark="", tag="", status=None):
    """清洗 + 校验，返回 (address, remark, tag, status)。不合法抛 WatchError。

    tag 传 None 表示「调用方没给这个字段，不要改动」；传空串表示「清空标签」。
    """
    addr = (address or "").strip()
    rmk = (remark or "").strip()
    tg = None if tag is None else (tag or "").strip()
    if not addr:
        raise WatchError("地址不能为空")
    if any(ch.isspace() for ch in addr):
        raise WatchError("地址里不能有空格或换行")
    if len(addr) > ADDR_MAX:
        raise WatchError(f"地址最长 {ADDR_MAX} 个字符")
    # 0x 开头的按 EVM 地址严格校验；其它链（BTC/Tron 等）只做长度与字符检查，不硬拦
    if addr[:2].lower() == "0x" and not _EVM_RE.match(addr):
        raise WatchError("0x 地址必须是 0x + 40 位十六进制")
    if len(rmk) > REMARK_MAX:
        raise WatchError(f"备注最长 {REMARK_MAX} 个字符")
    if tg is not None and len(tg) > TAG_MAX:
        raise WatchError(f"标签最长 {TAG_MAX} 个字符")
    return addr, rmk, tg, normalize_status(status)   # status=None 表示调用方没给


def _iso(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


def _row(r):
    return {
        "id": int(r["id"]),
        "address": r["address"],
        "remark": r["remark"] or "",
        "tag": r.get("tag") or "",
        "status": int(r.get("status") or 0),
        "focused": int(r.get("focused") or 0),
        "createdAt": _iso(r.get("created_at")),
        "updatedAt": _iso(r.get("updated_at")),
    }


# ---------------------------------------------------------------- 查询条件
def normalize_query(q):
    """查询词：去空白、截断到 QUERY_MAX。空串表示「不筛选」。"""
    return (q or "").strip()[:QUERY_MAX]


def _like(q):
    """把查询词包成 LIKE 模式。

    LIKE 里 `%` `_` 是通配符，用户直接搜 `0x_` 会变成「任意一个字符」，
    所以用 `!` 当转义符（配合 SQL 里的 `ESCAPE '!'`），比反斜杠少一层转义地狱。
    """
    t = q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{t}%"


def _filter(q, focus_only=False):
    """拼 WHERE：q 模糊匹配地址/备注/标签，focus_only 只看重点关注。返回 (sql 片段, 参数)。"""
    conds, args = [], []
    if q:
        conds.append("(address LIKE %s ESCAPE '!' OR remark LIKE %s ESCAPE '!' "
                     "OR tag LIKE %s ESCAPE '!')")
        args += [_like(q)] * 3
    if focus_only:
        conds.append("focused=1")
    return ((" WHERE " + " AND ".join(conds)) if conds else ""), tuple(args)


# ---------------------------------------------------------------- CRUD
def list_rows(limit=500, q="", focus_only=False):
    """按修改时间倒序取列表；q 非空时地址/备注/标签任一命中即返回。

    表是 utf8mb4_0900_ai_ci（大小写、重音不敏感），所以 LIKE 天然大小写无关，
    `0xAbC…` 能被 `0xabc…` 搜到。
    """
    q = normalize_query(q)
    where, args = _filter(q, focus_only)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            # 先保证表/列存在：新机器、加过字段的老库、空库都能直接用
            _ensure_schema(cur)
            cur.execute("SELECT id, address, remark, tag, status, focused, created_at, updated_at "
                        f"FROM {TABLE}{where} "
                        "ORDER BY focused DESC, updated_at DESC, id DESC LIMIT %s",
                        args + (int(limit),))
            return [_row(r) for r in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    finally:
        conn.close()


def count_rows(q="", focus_only=False):
    """筛选命中条数（都不传时＝全表条数）。用于「匹配 3 / 全表 20」。"""
    q = normalize_query(q)
    where, args = _filter(q, focus_only)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            _ensure_schema(cur)
            cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE}{where}", args)
            row = cur.fetchone() or {}
            return int(row.get("n") or 0)
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    finally:
        conn.close()


def create(address, remark="", tag="", status=1, focused=None):
    addr, rmk, tg, st = normalize(address, remark, tag, status)
    fc = normalize_focus(focused)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            _ensure_schema(cur)
            cur.execute(f"INSERT INTO {TABLE} (address, remark, tag, status, focused) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (addr, rmk, tg or "", 1 if st is None else st, 0 if fc is None else fc))
            return int(cur.lastrowid)
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    finally:
        conn.close()


def update(row_id, address, remark="", tag=None, status=None, focused=None):
    addr, rmk, tg, st = normalize(address, remark, tag, status)
    fc = normalize_focus(focused)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            _ensure_schema(cur)
            # 不手写 updated_at：表的 ON UPDATE CURRENT_TIMESTAMP 只在「值真的变了」时刷新，
            # 正好是我们要的语义（值没变就保留原修改时间）。
            # tag / status / focused 为 None 时不动该列，避免「只改备注」把停用的地址顺手启用、
            # 把重点标记抹掉，或者把标签清空。
            sets, args = ["address=%s", "remark=%s"], [addr, rmk]
            if tg is not None:
                sets.append("tag=%s"); args.append(tg)
            if st is not None:
                sets.append("status=%s"); args.append(st)
            if fc is not None:
                sets.append("focused=%s"); args.append(fc)
            args.append(int(row_id))
            cur.execute(f"UPDATE {TABLE} SET {', '.join(sets)} WHERE id=%s", tuple(args))
            return cur.rowcount
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    finally:
        conn.close()


def delete(row_id):
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"DELETE FROM {TABLE} WHERE id=%s", (int(row_id),))
            return cur.rowcount
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    finally:
        conn.close()


def _wrap(e):
    """把驱动异常翻成人话，别把 SQL 和栈丢给前端。"""
    if isinstance(e, WatchError):
        return e
    name = e.__class__.__name__
    args = getattr(e, "args", ())
    if name == "IntegrityError" and args and args[0] == 1062:
        return WatchError("该地址已在监控列表里，不能重复添加", "duplicate")
    if name in ("OperationalError", "InterfaceError"):
        return WatchError(f"MySQL 不可用：{args[-1] if args else name}", "dbconn")
    if name == "ProgrammingError":
        return WatchError(f"SQL 执行失败：{args[-1] if args else name}", "dbsql")
    return WatchError(f"数据库错误：{name} {args[-1] if args else ''}".strip(), "db")
