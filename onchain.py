#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""链上转账抓取层：把「某个地址在链上的转入/转出」统一成一种结构，并算出美元价值。

## 为什么长这样（都是实测逼出来的，别随手改）

本轮实测了 20+ 个公共端点（publicnode / llamarpc / 1rpc / drpc / blastapi / nodies /
flashbots / 各链官方 dataseed），结论只有一条能用：

**没有任何免费端点允许「不带合约地址」的 eth_getLogs。**
- publicnode 系列：报 `-32701 Please specify an address`；
- 静默型（flashbots、quiknode）：SUCCESS 但返回空数组，看起来能查其实查不到；
- BSC dataseed：`-32005 limit exceeded`，哪怕只查 10 个块也拒；
- llamarpc / 1rpc / drpc / blockpi：全部 HTTP 403（Cloudflare）；
- Arbitrum publicnode：`Archive requests require a personal token`。

而「某地址收到过哪些代币」这件事本质上必须查全 token 的 Transfer 事件（一笔 ERC20
转账里 tx.to 是代币合约，收款地址根本不出现在 tx 里，所以逐块扫区块拿不到转入）。

于是分两条腿走：
1. **Ethereum → Blockscout v2**（免费、无 key、不挑合约地址）。一个地址的全部 ERC20
   转账和普通交易都能翻页取到，长尾山寨币也覆盖。实测 2.2s/页、50 条/页、连发 8 次不限速。
2. **BSC / Polygon / Arbitrum / Base → 内置代币白名单 + 按合约地址 getLogs**。
   只能覆盖 WBNB/WETH/USDT/USDC/DAI/BTCB/CAKE 这类主流币（资金价值占绝大多数），
   长尾 meme 币抓不到 —— 这是无 key 的硬边界，页面必须如实标注，不能装作全量。

补充：原生币（ETH/BNB/MATIC）转账无法用 getLogs 查，ETH 从 Blockscout 的
`/transactions` 里直接拿（还带 historic_exchange_rate）；其余四链的原生币**不计入**，
BSC 大额一般走 USDT/WBNB，漏掉的概率不高，但要在页面上写清楚。

## 结构

    fetch_transfers(chain_id, addr, since_block, pages)
        ├─ 1 → _fetch_blockscout()      全量，含原生币
        └─ * → _fetch_whitelist()       白名单合约 getLogs（两向），仅 ERC20
    统一返回 transfer dict：方向、代币、数量、美元价值、对手方类型、行为语义
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

# ============================================================ 链定义

# dexscreener 用链名（不是 chainId），coingecko 用 platform 名
CHAINS = {
    1: {
        "name": "Ethereum", "native": "ETH", "native_price": "ETHUSDT",
        "blockscout": "https://eth.blockscout.com",
        "explorer": "https://etherscan.io",
        "dexscreener": "ethereum", "gecko": "ethereum",
        "rpc": ["https://ethereum-rpc.publicnode.com"],
        "full": True,          # Blockscout 全量覆盖
        # 全量模式下这份表不用于查询，只用于「币种类型」识别和估值加速
        "whitelist": [
            ("USDT", "0xdac17f958d2ee523a2206206994597c13d831ec7", 6, "stable"),
            ("USDC", "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", 6, "stable"),
            ("DAI", "0x6b175474e89094c44da98b954eedeac495271d0f", 18, "stable"),
            ("WETH", "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2", 18, "major"),
            ("WBTC", "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599", 8, "major"),
        ],
    },
    56: {
        "name": "BSC", "native": "BNB", "native_price": "BNBUSDT",
        "blockscout": "",
        "explorer": "https://bscscan.com",
        "dexscreener": "bsc", "gecko": "binance-smart-chain",
        "rpc": ["https://bsc-rpc.publicnode.com", "https://bsc-dataseed.binance.org"],
        "full": False,
        "whitelist": [
            ("USDT", "0x55d398326f99059ff775485246999027b3197955", 18, "stable"),
            ("USDC", "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d", 18, "stable"),
            ("BUSD", "0xe9e7cea3dedca5984780bafc599bd69add087d56", 18, "stable"),
            ("FDUSD", "0xc5f0f7b66764f6ec8c8dff7ba683102295e16409", 18, "stable"),
            ("WBNB", "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c", 18, "major"),
            ("BTCB", "0x7130d2a12b9bcbfae4f2634d864a1ee1ce3ead9c", 18, "major"),
            ("ETH", "0x2170ed0880ac9a755fd29b2688956bd959f933f8", 18, "major"),
            ("CAKE", "0x0e09fabb73bd3ade0a17ecc321fd13a19e81ce82", 18, "alt"),
            ("LINK", "0xf8a0bf9cf54bb92f17374d9e9a321e6a111a51bd", 18, "alt"),
            ("SHIB", "0x2859e4544c4bb03966803b044a93563bd2d0dd4d", 18, "alt"),
            ("DOT", "0x7083609fce4d1d8dc0c979aab8c869ea2c873402", 18, "alt"),
            ("XRP", "0x1d2f0da169ceb9fc7b3144628db156f3f6c60dbe", 18, "alt"),
            ("ADA", "0x3ee2200efb3400fabb9aacf31297cbdd1d435d47", 18, "alt"),
            ("BCH", "0x8ff795a6f4d97e7887c79bea79aba5cc76444adf", 18, "alt"),
            ("FLOKI", "0xfb5b838b6cfeedc2873ab27866079ac55363d37e", 18, "alt"),
        ],
    },
    137: {
        "name": "Polygon", "native": "POL", "native_price": "POLUSDT",
        "blockscout": "",
        "explorer": "https://polygonscan.com",
        "dexscreener": "polygon", "gecko": "polygon-pos",
        "rpc": ["https://polygon-bor-rpc.publicnode.com"],
        "full": False,
        "whitelist": [
            ("USDT", "0xc2132d05d31c914a87c6611c10748aeb04b58e8f", 6, "stable"),
            ("USDC", "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359", 6, "stable"),
            ("USDC.e", "0x2791bca1f2de4661ed88a30c99a7a9449aa84174", 6, "stable"),
            ("DAI", "0x8f3cf7ad23cd3cadbd9735aff958023239c6a063", 18, "stable"),
            ("WMATIC", "0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270", 18, "major"),
            ("WETH", "0x7ceb23fd6bc0add59e62ac25578270cff1b9f619", 18, "major"),
            ("WBTC", "0x1bfd67037b42cf73acf2047067bd4f2c47d9bfd6", 8, "major"),
            ("LINK", "0x53e0bca35ec356bd5dddfebbd1fc0fd03fabad39", 18, "alt"),
        ],
    },
    42161: {
        "name": "Arbitrum", "native": "ETH", "native_price": "ETHUSDT",
        "blockscout": "",
        "explorer": "https://arbiscan.io",
        "dexscreener": "arbitrum", "gecko": "arbitrum-one",
        "rpc": ["https://arbitrum-one-rpc.publicnode.com"],
        "full": False,
        "whitelist": [
            ("USDT", "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9", 6, "stable"),
            ("USDC", "0xaf88d065e77c8cc2239327c5edb3a432268e5831", 6, "stable"),
            ("USDC.e", "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8", 6, "stable"),
            ("DAI", "0xda10009cbd5d07dd0cecc66161fc93d7c9000da1", 18, "stable"),
            ("WETH", "0x82af49447d8a07e3bd95bd0d56f35241523fbab1", 18, "major"),
            ("WBTC", "0x2f2a2543b76a4166549f7aab2e75bef0aefc5b0f", 8, "major"),
            ("ARB", "0x912ce59144191c1204e64559fe8253a0e49e6548", 18, "alt"),
            ("LINK", "0xf97f4df75117a78c1a5a0dbb814af92458539fb4", 18, "alt"),
        ],
    },
    8453: {
        "name": "Base", "native": "ETH", "native_price": "ETHUSDT",
        "blockscout": "",
        "explorer": "https://basescan.org",
        "dexscreener": "base", "gecko": "base",
        "rpc": ["https://base-rpc.publicnode.com"],
        "full": False,
        "whitelist": [
            ("USDC", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", 6, "stable"),
            ("USDbC", "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca", 6, "stable"),
            ("DAI", "0x50c5725949a6f0c72e6c4a641f24049a917db0cb", 18, "stable"),
            ("WETH", "0x4200000000000000000000000000000000000006", 18, "major"),
            ("cbBTC", "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf", 8, "major"),
            ("AERO", "0x940181a94a35a4569e4529a3cdfb74e38fd98631", 18, "alt"),
            ("DEGEN", "0x4ed4e862860bed51a9570b96d89af5e1b0efefed", 18, "alt"),
            ("BRETT", "0x532f27101965dd16442e59d40670faf5ebb142e4", 18, "alt"),
        ],
    },
}

DEFAULT_CHAIN = 1
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
_EVM_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
BLOCK_SECONDS = {1: 12, 56: 3, 137: 2, 42161: 1, 8453: 2}   # 用于估算块跨度

# ============================================================ 启用的链
# 当前只开 BSC。其余四条链的定义、白名单、适配器都留着，扩链时改这一行即可
# （ETH 还能直接吃 Blockscout 全量，是这几条里覆盖最完整的）。
ENABLED_CHAINS = (56,)
DEFAULT_ENABLED = 56


def enabled_chains():
    """给前端列链用。顺序按 ENABLED_CHAINS 来，别用 dict 顺序。"""
    return [{"id": cid, "name": CHAINS[cid]["name"], "native": CHAINS[cid]["native"],
             "full": CHAINS[cid]["full"], "tokens": len(CHAINS[cid]["whitelist"])}
            for cid in ENABLED_CHAINS if cid in CHAINS]


def is_enabled(chain_id):
    try:
        return int(chain_id) in ENABLED_CHAINS
    except (TypeError, ValueError):
        return False


WHITELIST_SEG = 10000       # publicnode 允许的最大块范围（再大直接报错）
WHITELIST_PROBE = 2500      # 先探最新 2500 块：活跃地址一步到 cap，实测 4 秒
WHITELIST_BUDGET = 45       # 单次抓取的时间预算（秒），超了就收手并如实标注覆盖到哪儿
WHITELIST_FIRST_DAYS = 3    # 首次查询只回看 3 天
CP_LOOKUP_LIMIT = 150       # 最多给多少个「大额对手方」查 eth_getCode
MAX_ROWS_PER_SCAN = 5000    # 单次扫描入库上限，超出只留最近的

# 稳定币按 1 美元算，不走行情接口（省配额、避免脱锚噪音）
STABLE_SYMBOLS = {"USDT", "USDT0", "USD₮0", "USD₮", "USDC", "USDC.E", "USDC.E ",
                  "USDB", "USDBC", "DAI", "BUSD", "FDUSD",
                  "TUSD", "USDD", "FRAX", "PYUSD", "LUSD", "USDE"}


def normalize_addr(a):
    return (a or "").strip().lower()


def is_evm(a):
    return bool(_EVM_RE.match((a or "").strip()))


def chain_info(chain_id):
    """拿链配置，未知链回落到 Ethereum 并给出提示（不要让前端 500）。"""
    try:
        cid = int(chain_id or DEFAULT_CHAIN)
    except (TypeError, ValueError):
        cid = DEFAULT_CHAIN
    return cid, CHAINS.get(cid) or CHAINS[DEFAULT_CHAIN]


# ============================================================ HTTP 基座

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _get_json(url, timeout=25, retries=2):
    """GET 取 JSON。失败抛异常，由上层决定降级。"""
    last = None
    for i in range(retries + 1):
        req = urllib.request.Request(url, headers={
            "User-Agent": _UA, "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (429, 502, 503, 504):     # 限速/网关错误值得重试
                time.sleep(1.2 * (i + 1))
                continue
            raise
        except Exception as e:                      # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
            time.sleep(0.8 * (i + 1))
    raise RuntimeError(last or "请求失败")


def _rpc(chain_id, method, params, timeout=20):
    """JSON-RPC 单次调用，多端点轮换。返回 result，出错抛 RuntimeError。"""
    _, info = chain_info(chain_id)
    errs = []
    for url in info["rpc"]:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                           "params": params}).encode()
        req = urllib.request.Request(url, data=body,
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            if "error" in d:
                errs.append(f"{url}: {d['error'].get('message', '')[:80]}")
                continue
            return d.get("result")
        except Exception as e:                      # noqa: BLE001
            errs.append(f"{url}: {type(e).__name__}")
    raise RuntimeError("；".join(errs) or "RPC 无可用端点")


def _rpc_batch(chain_id, calls, timeout=30):
    """JSON-RPC 批量。calls = [(method, params), ...]，返回按顺序的 result 列表。

    批量是为了省请求数：单批次 20 个调用在一次 HTTP 里发完，
    比逐个发快一个数量级，也更容易避开节点的速率限制。
    """
    if not calls:
        return []
    _, info = chain_info(chain_id)
    payload = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p}
               for i, (m, p) in enumerate(calls)]
    last = None
    for url in info["rpc"]:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            if isinstance(d, dict):            # 有的节点不支持 batch，直接报错
                last = str(d.get("error", "batch 不支持"))[:80]
                continue
            out = [None] * len(calls)
            for item in d:
                i = item.get("id")
                if isinstance(i, int) and 0 <= i < len(calls):
                    out[i] = item.get("result")
            return out
        except Exception as e:                 # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
    raise RuntimeError(last or "batch 失败")


# ============================================================ 代币元数据

_META_CACHE = {}          # (chain_id, token_addr) -> (symbol, decimals)
_META_LOCK_AT = {}        # 简单节流，避免刷不存在的合约


def token_meta(chain_id, token_addr, hint_symbol=None, hint_decimals=None):
    """取代币 symbol/decimals。优先用数据源自带值，再查白名单，最后 eth_call。"""
    key = (int(chain_id), normalize_addr(token_addr))
    if key in _META_CACHE:
        return _META_CACHE[key]

    # 白名单里的直接命中，省两次 RPC
    if hint_symbol and hint_decimals is not None:
        _META_CACHE[key] = (hint_symbol, int(hint_decimals))
        return _META_CACHE[key]

    _, info = chain_info(chain_id)
    for sym, addr, dec, _kind in info["whitelist"]:
        if normalize_addr(addr) == key[1]:
            _META_CACHE[key] = (sym, dec)
            return _META_CACHE[key]

    sym, dec = "", 18
    try:
        # symbol() 返回 ABI 编码的 string：offset(32) + length(32) + data。
        # 早期版本直接 decode 整段，会拿到 '\x04USDT' 这种带长度前缀的脏值，
        # 于是稳定币识别失效、被当成山寨币去查 DEX 价，判定也跟着歪。
        # 老币（MKR 等）返回 bytes32，没有 offset/length，要单独兜。
        raw = _rpc(chain_id, "eth_call", [{"to": key[1], "data": "0x95d89b41"}, "latest"])
        if raw and raw != "0x":
            b = bytes.fromhex(raw[2:])
            sym = ""
            if len(b) >= 64:
                ln = int.from_bytes(b[32:64], "big")
                if 0 < ln <= 128 and 64 + ln <= len(b):
                    cand = b[64:64 + ln].decode("utf-8", "ignore").strip()
                    if cand and cand.isprintable():
                        sym = cand
            if not sym:                                  # bytes32 形态
                cand = b.decode("utf-8", "ignore").replace("\x00", "").strip()
                if cand.isprintable() and len(cand) <= 32:
                    sym = cand
    except Exception:                                  # noqa: BLE001
        pass
    try:
        raw = _rpc(chain_id, "eth_call", [{"to": key[1], "data": "0x313ce567"}, "latest"])
        if raw and raw != "0x":
            dec = int(raw, 16)
            if not (0 <= dec <= 36):
                dec = 18
    except Exception:                                  # noqa: BLE001
        pass

    _META_CACHE[key] = (sym or (key[1][:8] + "…"), dec)
    return _META_CACHE[key]


# ============================================================ 数据源 A：Blockscout（Eth 全量）

def _bs_ts(s):
    """Blockscout 时间是 '2026-12-09T05:03:23.000000Z'，转 unix 秒。"""
    from datetime import datetime, timezone
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:                                  # noqa: BLE001
        return 0


def _bs_token_transfers(base, addr_l, chain_id, since_block, pages):
    """ERC20 转账流。"""
    rows, max_block = [], since_block
    qs = ""
    for _page in range(max(1, pages)):
        url = f"{base}/api/v2/addresses/{addr_l}/token-transfers?type=ERC-20"
        if qs:
            url += "&" + qs
        d = _get_json(url, timeout=25)
        items = d.get("items") or []
        if not items:
            break
        stop = False
        for it in items:
            bn = int(it.get("block_number") or 0)
            if bn > max_block:
                max_block = bn
            if since_block and bn <= since_block:
                stop = True
                continue
            tok = it.get("token") or {}
            total = it.get("total") or {}
            try:
                dec = int(total.get("decimals") or tok.get("decimals") or 18)
            except (TypeError, ValueError):
                dec = 18
            try:
                amt = Decimal(str(total.get("value") or "0")) / (Decimal(10) ** dec)
            except (InvalidOperation, ValueError):
                amt = Decimal(0)
            frm = normalize_addr((it.get("from") or {}).get("hash"))
            to = normalize_addr((it.get("to") or {}).get("hash"))
            if not frm or not to:
                continue
            rows.append({
                "chain_id": chain_id,
                "tx_hash": it.get("transaction_hash") or "",
                "log_index": int(it.get("log_index") or 0),
                "block_no": bn,
                "ts": _bs_ts(it.get("timestamp") or ""),
                "from": frm, "to": to,
                "direction": "in" if to == addr_l else "out",
                "token_addr": normalize_addr(tok.get("address_hash")),
                "symbol": (tok.get("symbol") or "").strip(),
                "decimals": dec,
                "amount": str(amt),
                "price_hint": tok.get("exchange_rate"),
                "native": False,
            })
        if stop:
            break
        qs = "&".join(f"{k}={v}" for k, v in (d.get("next_page_params") or {}).items())
        if not qs:
            break
    return rows, max_block


def _bs_native_txs(base, addr_l, chain_id, since_block, pages):
    """原生币转账流：普通交易里 value > 0 的那些。"""
    rows, max_block = [], since_block
    qs = ""
    for _page in range(max(1, pages)):
        url = f"{base}/api/v2/addresses/{addr_l}/transactions"
        if qs:
            url += "?" + qs
        d = _get_json(url, timeout=25)
        items = d.get("items") or []
        if not items:
            break
        stop = False
        for it in items:
            bn = int(it.get("block_number") or 0)
            if bn > max_block:
                max_block = bn
            if since_block and bn <= since_block:
                stop = True
                continue
            val = it.get("value") or "0"
            if val in ("0", 0, None):
                continue
            frm = normalize_addr((it.get("from") or {}).get("hash"))
            to = normalize_addr((it.get("to") or {}).get("hash"))
            if not frm or not to:
                continue
            try:
                amt = Decimal(str(val)) / Decimal(10) ** 18
            except (InvalidOperation, ValueError):
                continue
            rows.append({
                "chain_id": chain_id,
                "tx_hash": it.get("hash") or "",
                "log_index": -1,             # 原生币没有 log，用 -1 占位
                "block_no": bn,
                "ts": _bs_ts(it.get("timestamp") or ""),
                "from": frm, "to": to,
                "direction": "in" if to == addr_l else "out",
                "token_addr": "",             # 空 = 原生币
                "symbol": CHAINS[chain_id]["native"],
                "decimals": 18,
                "amount": str(amt),
                "price_hint": it.get("exchange_rate") or it.get("historic_exchange_rate"),
                "native": True,
            })
        if stop:
            break
        qs = "&".join(f"{k}={v}" for k, v in (d.get("next_page_params") or {}).items())
        if not qs:
            break
    return rows, max_block


def _fetch_blockscout(chain_id, addr, since_block, pages, want_native=True):
    """并发抓「ERC20 转账」和「原生币转账」两条流。

    串行时一段两页 + 原生币两页要 19 秒，并发后压到 10 秒左右。
    Blockscout 每页约 2.2 秒，两个并发流不会被限速（实测连发 8 次不出 429）。
    """
    _, info = chain_info(chain_id)
    base = info["blockscout"]
    addr_l = normalize_addr(addr)
    if not base:
        return [], since_block
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_tok = ex.submit(_bs_token_transfers, base, addr_l, chain_id, since_block, pages)
            f_nat = (ex.submit(_bs_native_txs, base, addr_l, chain_id, since_block,
                               max(1, min(pages, 2))) if want_native else None)
            tok_rows, tok_mb = f_tok.result()
            nat_rows, nat_mb = f_nat.result() if f_nat else ([], since_block)
    except Exception as e:                              # noqa: BLE001
        raise RuntimeError(str(e))
    return tok_rows + nat_rows, max(tok_mb, nat_mb)


# ============================================================ 数据源 B：白名单 getLogs

def _decode_transfer_log(log, addr_l, chain_id, meta):
    """把一条 Transfer log 解成统一结构；不是该地址的转出/转入则返回 None。"""
    topics = log.get("topics") or []
    if len(topics) < 3:
        return None
    frm = normalize_addr("0x" + topics[1][-40:])
    to = normalize_addr("0x" + topics[2][-40:])
    if frm != addr_l and to != addr_l:
        return None
    token = normalize_addr(log.get("address"))
    sym, dec = meta
    data = log.get("data") or "0x0"
    try:
        amt = Decimal(int(data, 16)) / (Decimal(10) ** dec)
    except (ValueError, InvalidOperation):
        return None

    def _int(x):
        try:
            return int(x, 16)
        except (TypeError, ValueError):
            return 0

    return {
        "chain_id": chain_id,
        "tx_hash": log.get("transactionHash") or "",
        "log_index": _int(log.get("logIndex")),
        "block_no": _int(log.get("blockNumber")),
        "ts": 0,                                  # 由上层按块补时间
        "from": frm, "to": to,
        "direction": "in" if to == addr_l else "out",
        "token_addr": token,
        "symbol": sym,
        "decimals": dec,
        "amount": str(amt),
        "price_hint": None,
        "native": False,
    }


def _fetch_whitelist(chain_id, addr, since_block, days=None, cap=None):
    """按白名单里的代币合约逐个查 Transfer，两向一起查。

    四个实测出来的硬约束：
    ① publicnode 单次查询「结果数 > 20000」或「块范围 > 10000」会直接报错，
       所以段长取 10000（正好是上限）。按 10000 切，BSC 3 天 = 86400 块 = 9 段。
    ② 每个 batch 只放 5 个币（10 个调用）。早先一塞 30 个，单批响应体太大，
       9 段要 73 秒。
    ③ **从最新往前抓、够了就停**：PancakeSwap 路由这种地址 3 天有 11 万笔，
       先抓完再截断等于白抓 11 万条，光传输就一两分钟；按段从新往旧、累计到
       cap 就 break，极活跃地址只需 1 批（3 段）就够。
    ④ 并发 3 路（不是 4）。4 路时同 IP 的并发 getLogs 会被限速，
       表现是全部批次失败、抓到 0 条，而且看起来像「这个地址没有转账」。
    """
    _, info = chain_info(chain_id)
    addr_l = normalize_addr(addr)
    cap = cap or MAX_ROWS_PER_SCAN
    latest = int(_rpc(chain_id, "eth_blockNumber", []), 16)

    if since_block:
        from_block = since_block + 1
    else:
        d = days or WHITELIST_FIRST_DAYS
        sec = BLOCK_SECONDS.get(int(chain_id), 3)
        span_blocks = int(d * 86400 / max(sec, 1))
        from_block = max(0, latest - span_blocks)
    if from_block > latest:
        return [], latest, []

    topic = "0x" + "0" * 24 + addr_l[2:]
    seg = WHITELIST_SEG

    # 两段式：先探最新 WHITELIST_PROBE 块（PancakeSwap 路由这类地址一段就够 cap，
    # 实测 2500 块 = 5102 行 / 4 秒），剩下的老范围再按 10000 块大段从新往旧搬
    # （安静地址靠大段少跑往返）。顺序始终是「新的在前」，够数就停。
    probe = min(WHITELIST_PROBE, latest - from_block + 1)
    segs = [(latest - probe + 1, latest)] if probe > 0 else []
    rest_hi = latest - probe
    tail = []
    b = from_block
    while b <= rest_hi:
        e = min(b + seg - 1, rest_hi)
        tail.append((b, e))
        b = e + 1
    tail.reverse()                       # 老段也从新往旧
    segs.extend(tail)

    def _build(b, e):
        pairs = []
        coins = info["whitelist"]
        for i in range(0, len(coins), 5):     # 每批 5 个币 = 10 个调用
            calls, metas = [], []
            for sym, token, dec, _kind in coins[i:i + 5]:
                t = normalize_addr(token)
                calls.append(("eth_getLogs", [{"fromBlock": hex(b), "toBlock": hex(e),
                                               "address": t,
                                               "topics": [TRANSFER_TOPIC, None, topic]}]))
                metas.append((sym, dec))
                calls.append(("eth_getLogs", [{"fromBlock": hex(b), "toBlock": hex(e),
                                               "address": t,
                                               "topics": [TRANSFER_TOPIC, topic]}]))
                metas.append((sym, dec))
            pairs.append((calls, metas))
        return pairs

    errors = []

    def _run_batch(pair):
        calls, metas = pair
        try:
            results = _rpc_batch(chain_id, calls, timeout=35)
        except RuntimeError as e:
            # 不要静默吞掉：所有批次都失败时返回空数组，页面会显示「无数据」，
            # 看着像这个地址真没转账，实际是公共节点在限速。
            errors.append(str(e)[:80])
            return []
        out = []
        for res, meta in zip(results, metas):
            for log in (res or []):
                r = _decode_transfer_log(log, addr_l, chain_id, meta)
                if r:
                    out.append(r)
        return out

    from concurrent.futures import ThreadPoolExecutor

    def _run_seg(rng):
        pairs = _build(*rng)
        try:
            with ThreadPoolExecutor(max_workers=3) as ex:
                return [r for part in ex.map(_run_batch, pairs) for r in part]
        except Exception:                # noqa: BLE001
            out = []
            for pair in pairs:
                out.extend(_run_batch(pair))
            return out

    # 段间串行、段内 3 批并发：既不会像 4 路那样被限速，又能「一到 cap 立刻停」，
    # 不会先抓几万条再截断（早先 PancakeSwap 3 天抓 11.7 万条、90 秒跑不完）。
    rows = []
    covered_from = latest
    timed_out = False
    started = time.time()
    for rng in segs:
        rows.extend(_run_seg(rng))
        covered_from = rng[0]
        if len(rows) >= cap:
            break
        if time.time() - started > WHITELIST_BUDGET:
            # 公共节点的延迟波动极大（同一个请求形状实测 1.2~13.9 秒），
            # 一个「15 个币都没转账」的地址要跑 9~10 段空查询，能拖到 90 秒以上。
            # 与其让页面一直卡在「正在抓」，不如到点就收，并把「只覆盖到哪儿」写到提示里。
            timed_out = True
            break

    # 空结果也要把游标推到链头，否则下次又从头扫 3 天：
    # 一个「3 天内没有白名单币转账」的地址每次都要花 40 秒扫一堆空区间，
    # 后台定时线程还会因此长期占着扫描锁。
    max_block = max([r["block_no"] for r in rows], default=latest)

    # 去重：自转账会被「转入」和「转出」两个 query 同时命中
    seen, uniq = set(), []
    for r in rows:
        k = (r["tx_hash"], r["log_index"], r["token_addr"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    # 第 4 项：时间预算用完时「实际回看到哪一块」，0 表示要的范围全扫过了。
    # 调用方要把它写进提示里 —— 只覆盖了 1 小时却装作「回看 3 天」就是骗人。
    return uniq, max_block, errors, (covered_from if timed_out else 0)


# ============================================================ 统一入口

def fetch_transfers(chain_id, addr, since_block=0, pages=3, max_rows=None, days=None):
    """抓一个地址的链上转账。返回 (rows, max_block, note)。

    note 里写清楚这次用了哪条数据源、覆盖到什么程度，前端要如实展示
    —— 「白名单模式」和「全量」的差别必须让用户看见，不能装作一样。
    """
    cid, info = chain_info(chain_id)
    addr = normalize_addr(addr)
    if not is_evm(addr):
        return [], since_block, "只支持 0x 开头的 EVM 地址"
    if not is_enabled(cid):
        return [], since_block, f"{info['name']} 暂未启用（当前只开了 BSC）"
    cap = max_rows or MAX_ROWS_PER_SCAN

    if info["full"]:
        try:
            rows, mb = _fetch_blockscout(cid, addr, since_block, pages)
            note = "Blockscout 全量（含长尾代币与原生币）"
        except Exception as e:                          # noqa: BLE001
            return [], since_block, f"Blockscout 失败：{e}"
        if not rows:
            # 同白名单模式：没数据也要把游标推到链头，不然每次都重扫一遍同样的区间
            try:
                mb = max(int(mb or 0), int(_rpc(cid, "eth_blockNumber", []), 16))
            except Exception:                           # noqa: BLE001
                pass
    else:
        rows, mb, errs, part_from = _fetch_whitelist(cid, addr, since_block, days=days)
        if rows:
            note = f"白名单模式（仅 {len(info['whitelist'])} 个主流币，长尾代币与原生币不计）"
        elif errs:
            note = (f"抓取失败 {len(errs)}/{len(errs)} 批：{errs[0][:70]}"
                    f"（公共 RPC 限速，稍后会自动重试）")
        else:
            # 增量扫到 0 条 ≠「这个地址没有数据」：库里可能已经存了几十笔，
            # 只是这段时间没有新转账。状态栏直接写「无数据」会让人以为表坏了。
            note = (f"白名单模式增量扫描：这段时间没有新转账"
                    f"（仅覆盖 {len(info['whitelist'])} 个主流币）" if since_block
                    else f"白名单模式无数据（仅覆盖 {len(info['whitelist'])} 个主流币）")
        if errs and rows:
            note += f"；{len(errs)} 批失败"
        if part_from:
            # 时间预算到点了：说清楚这次实际只回看到几个小时前
            sec = BLOCK_SECONDS.get(int(cid), 3)
            span_h = max(0.1, (int(mb or 0) - part_from) * sec / 3600.0)
            note += (f"；公共节点太慢，本次只覆盖最近约 {span_h:.1f} 小时"
                     f"（下次增量继续）")
        if errs and not rows:
            mb = since_block          # 全批失败不能推游标，否则这几天的数据永久漏掉

    if len(rows) > cap:
        rows.sort(key=lambda r: r.get("block_no") or 0, reverse=True)
        rows = rows[:cap]
        note += f"；本次只保留最近 {cap} 笔"
    return rows, mb, note


# ============================================================ 区块时间补全

_BLOCK_TS = {}          # (chain_id, block) -> unix 秒


def fill_block_ts(chain_id, rows):
    """白名单模式只拿到 blockNumber，没有时间戳。

    早期版本按块批量查（20 个/次），遇到 PancakeSwap 这种地址，一次扫描涉及
    几千个块就是 150 多个请求，光这一步 60 秒。改成**线性估算**：
    取最新块的出块时间做基准，按「块差 × 平均出块时间」倒推。
    BSC 3s/块，3000 块（约 2.5 小时）内的误差在分钟级，对按小时聚合的资金流分析足够。
    """
    need = [r for r in rows if not r.get("ts") and r.get("block_no")]
    if not need:
        return rows
    _, info = chain_info(chain_id)
    sec = BLOCK_SECONDS.get(int(chain_id), 12)
    try:
        latest = int(_rpc(chain_id, "eth_blockNumber", []), 16)
        blk = _rpc(chain_id, "eth_getBlockByNumber", [hex(latest), False])
        base_ts = int(blk["timestamp"], 16)
    except Exception:                                   # noqa: BLE001
        # 拿不到基准就退化成精确查（会慢，但至少有时间）
        need_blocks = sorted({r["block_no"] for r in need})[:200]
        for i in range(0, len(need_blocks), 20):
            chunk = need_blocks[i:i + 20]
            try:
                res = _rpc_batch(chain_id,
                                 [("eth_getBlockByNumber", [hex(b), False]) for b in chunk])
                for b, d in zip(chunk, res):
                    _BLOCK_TS[(chain_id, b)] = int(d["timestamp"], 16) if d else 0
            except RuntimeError:
                continue
        for r in need:
            r["ts"] = _BLOCK_TS.get((chain_id, r["block_no"]), 0)
        return rows

    for r in need:
        r["ts"] = max(0, base_ts - (latest - r["block_no"]) * sec)
    return rows


# ============================================================ 价格

_PRICE_CACHE = {}       # (chain_id, token) -> (price, expire_at)
_PRICE_TTL = 300        # 5 分钟，与默认轮询间隔对齐


def _binance_price(pair):
    """现货价。主域名失败切官方镜像（这两个都无 key）。"""
    import config                                          # 延迟导入，避免循环
    for base in (config.SPOT, config.SPOT_FALLBACK):
        try:
            d = _get_json(f"{base}/api/v3/ticker/price?symbol={pair}", timeout=10, retries=0)
            p = float(d.get("price") or 0)
            if p > 0:
                return p
        except Exception:                                   # noqa: BLE001
            continue
    return 0.0


def _dexscreener_price(chain_id, token_addr):
    """DEX 池子实时价，取流动性最大的那个 pair。免费无 key，覆盖长尾币。"""
    _, info = chain_info(chain_id)
    try:
        d = _get_json(f"https://api.dexscreener.com/tokens/v1/"
                      f"{info['dexscreener']}/{normalize_addr(token_addr)}",
                      timeout=12, retries=1)
    except Exception:                                       # noqa: BLE001
        return 0.0
    best_p, best_liq = 0.0, -1.0
    for p in (d if isinstance(d, list) else []):
        try:
            price = float(p.get("priceUsd") or 0)
            liq = float((p.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            continue
        if price > 0 and liq > best_liq:
            best_p, best_liq = price, liq
    return best_p


def _gecko_price(chain_id, token_addr):
    """CoinGecko 兜底。免费额度 30 次/分，只在 DexScreener 拿不到时用。"""
    import config
    _, info = chain_info(chain_id)
    try:
        d = _get_json(f"{config.GECKO}/simple/token_price/{info['gecko']}"
                      f"?contract_addresses={normalize_addr(token_addr)}&vs_currencies=usd",
                      timeout=12, retries=0)
        return float((d.get(normalize_addr(token_addr)) or {}).get("usd") or 0)
    except Exception:                                       # noqa: BLE001
        return 0.0


def price_usd(chain_id, token_addr, symbol, native=False, hint=None):
    """一个代币的美元价。优先级：稳定币 > 数据源自带价 > 原生币行情 > DEX 池 > Gecko。

    hint 是 Blockscout 自带的 exchange_rate，它比实时价更贴近转账当时，
    有就用（这样 ETH 主网的历史转账估值不会因为币价波动而漂移）。
    """
    key = (int(chain_id), normalize_addr(token_addr) or "__native__")
    hit = _PRICE_CACHE.get(key)
    if hit and hit[1] > time.time():
        return hit[0]

    sym_up = (symbol or "").upper()
    price = 0.0
    if sym_up in STABLE_SYMBOLS or (not native and sym_up in STABLE_SYMBOLS):
        price = 1.0
    elif hint:
        try:
            price = float(hint)
        except (TypeError, ValueError):
            price = 0.0

    if price <= 0 and native:
        _, info = chain_info(chain_id)
        price = _binance_price(info["native_price"])

    if price <= 0 and not native and normalize_addr(token_addr):
        price = _dexscreener_price(chain_id, token_addr)
        if price <= 0:
            price = _gecko_price(chain_id, token_addr)

    # 查不到也缓存（TTL 更短）。否则每轮扫描都会把所有垃圾空投币重查一遍，
    # 实测 64 条转账里十几个没有流动性的币，光等超时就要 15 秒。
    _PRICE_CACHE[key] = (price, time.time() + (_PRICE_TTL if price > 0 else 120))
    return price


# ============================================================ 对手方识别

# 交易所热钱包（精简库）。没收录的交易所会被认成普通钱包，
# 所以页面上「对手方类型」是**启发式**结论，不是权威归属。
CEX_ADDRESSES = {
    "0x28c6c06298d514db089934071355e5743bf21d60": "Binance",
    "0x21a31ee1afc51d94c2efccaa2092ad1028285549": "Binance",
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": "Binance",
    "0xf977814e90da44bfa03b6295a0616a897441acec": "Binance(Cold)",
    "0x5a52e96bacdabb82fd05763e25335261b270efcb": "Binance",
    "0x8894e0a0c962cb723c1976a4421c95949be2d4e3": "Binance(BSC)",
    "0x6cc5f688a315f3dc28a7781717a9a798a59fda7b": "OKX",
    "0x503828976d22510aad0201ac7ec88293211d23da": "Coinbase",
    "0xddfabcdc4d8ffc6d5beaf154f18b778f892a0740": "Coinbase",
    "0x2910543af39aba0cd09dbb2d50200b3e800a63d2": "Kraken",
    "0xf89d7b9c864f589bbf53a82105107622b35eaa40": "Bybit",
    "0x742d35cc6634c0532925a3b844bc454e4438f44e": "Bitfinex",
    "0x07ee55aa48bb72dcc6e9d78256648910de513eca": "Gemini",
}

# DEX 路由/聚合器。转给它们基本都是「在链上换成另一种币」，
# 是判断「扫货」还是「砸盘」最直接的证据。
DEX_ADDRESSES = {
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d": "Uniswap V2",
    "0xe592427a0aece92de3edee1f18e0157c05861564": "Uniswap V3",
    "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45": "Uniswap V3",
    "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad": "Uniswap Universal",
    "0x2626664c2603336e57b271c5c0b26f421741e481": "Uniswap V3(Base)",
    "0xd9e1ce17f2641f24ae83637ab66a2cca9c378b9f": "SushiSwap",
    "0x1111111254eeb25477b68fb85ed929f73a960582": "1inch",
    "0xdef1c0ded9bec7f1a1670819833240f027b25eff": "0x Exchange",
    "0x10ed43c718714eb63d5aa57b78b54704e256024e": "PancakeSwap V2",
    "0x13f4ea83d0bd40e75c8222255bc855a974568dd4": "PancakeSwap V3",
    "0xa5e0829caced8ffdd4de3c43696c57f7d7a678ff": "QuickSwap",
    "0xc873fecbd354f5a56e00e710b90ef4201db2448d": "Camelot",
    "0xcf77a3ba9a5ca399b7c97c74d54e5b1beb874e43": "Aerodrome",
}

_CODE_CACHE = {}        # (chain_id, addr) -> bool


def _contract_flags(chain_id, addrs):
    """批量判断地址是不是合约（eth_getCode）。结果进内存缓存，避免重复查。"""
    todo = [a for a in addrs if (chain_id, a) not in _CODE_CACHE]
    for i in range(0, len(todo), 20):
        chunk = todo[i:i + 20]
        calls = [("eth_getCode", [a, "latest"]) for a in chunk]
        try:
            results = _rpc_batch(chain_id, calls, timeout=25)
        except RuntimeError:
            for a in chunk:
                _CODE_CACHE.setdefault((chain_id, a), False)
            continue
        for a, code in zip(chunk, results):
            _CODE_CACHE[(chain_id, a)] = bool(code and code not in ("0x", "0x0"))


def classify_counterparties(chain_id, self_addr, counterparts):
    """给对手方打类型。返回 {addr: (cp_type, 显示名)}。

    cp_type: self / cex / dex / contract / eoa
    注意：CEX 与 DEX 是内置地址库匹配，未收录的交易所会落到 contract/eoa。
    """
    self_addr = normalize_addr(self_addr)
    unknown = []
    for a in counterparts:
        a = normalize_addr(a)
        if a and a != self_addr and a not in CEX_ADDRESSES and a not in DEX_ADDRESSES:
            unknown.append(a)
    if unknown:
        _contract_flags(chain_id, sorted(set(unknown)))

    out = {}
    for a in counterparts:
        a = normalize_addr(a)
        if not a:
            continue
        if a == self_addr:
            out[a] = ("self", "自身")
        elif a in CEX_ADDRESSES:
            out[a] = ("cex", CEX_ADDRESSES[a])
        elif a in DEX_ADDRESSES:
            out[a] = ("dex", DEX_ADDRESSES[a])
        elif _CODE_CACHE.get((chain_id, a)):
            out[a] = ("contract", "合约")
        else:
            out[a] = ("eoa", "钱包")
    return out


def addr_kind(chain_id, addr, allow_rpc=True):
    """地址**自己**是什么：cex / dex / contract / wallet / unknown。

    用途是给判定加一句免责：交易所热钱包的进出是客户资金、DEX 路由的双向流水是撮合，
    这两类地址算出来的「买入压力比」跟单一主体的持仓选择没关系，页面必须说清楚。

    `allow_rpc=False` 时一个链上请求都不发：内置地址库和内存缓存命中就照常返回，
    否则回 `unknown`。采集总开关关掉时走这条路 —— 「完全不采集」不能留这种
    「只是查一下地址类型」的口子，那也是真金白银的 RPC 请求。
    """
    a = normalize_addr(addr)
    if a in CEX_ADDRESSES:
        return {"kind": "cex", "label": CEX_ADDRESSES[a]}
    if a in DEX_ADDRESSES:
        return {"kind": "dex", "label": DEX_ADDRESSES[a]}
    key = (int(chain_id), a)
    if key in _CODE_CACHE:
        return {"kind": "contract" if _CODE_CACHE[key] else "wallet", "label": ""}
    if not allow_rpc:
        return {"kind": "unknown", "label": "采集已暂停，未识别地址类型"}
    _contract_flags(int(chain_id), [a])
    return {"kind": "contract" if _CODE_CACHE.get(key) else "wallet", "label": ""}


# ============================================================ 行为语义与判定

MAJOR_SYMBOLS = {"WETH", "ETH", "WBNB", "BNB", "WMATIC", "MATIC", "POL", "WPOL",
                 "WBTC", "BTCB", "CBBTC", "BTC"}

# 按合约地址查币种类型。链上 symbol 不可靠：Polygon 的 WMATIC 已改名 WPOL、
# USDT 在新合约上返回 USDT0、Arbitrum 甚至返回带 ₮ 的 'USD₮0'，
# 靠 symbol 字符串猜会让稳定币被当成山寨币，直接改写判定结论。
_KIND_BY_ADDR = {}
for _cid, _info in CHAINS.items():
    for _sym, _addr, _dec, _kind in _info["whitelist"]:
        _KIND_BY_ADDR[(_cid, normalize_addr(_addr))] = _kind


def token_kind(chain_id, token_addr, symbol):
    """stable / major / alt。先按合约地址，命中白名单就以白名单为准。"""
    hit = _KIND_BY_ADDR.get((int(chain_id), normalize_addr(token_addr or "")))
    if hit:
        return hit
    s = (symbol or "").upper()
    if s in STABLE_SYMBOLS:
        return "stable"
    if s in MAJOR_SYMBOLS:
        return "major"
    return "alt"


def action_of(direction, cp_type, kind):
    """把「方向 + 对手方类型」翻成资金行为。这是砸盘/积累判定的原子单位。"""
    if cp_type == "self":
        return "self"
    if direction == "out":
        if cp_type == "dex":
            return "sell_dex"          # 币进了 DEX → 换成别的（砸盘）
        if cp_type == "cex":
            return "cex_deposit"       # 币进了交易所 → 最直接的抛售前兆
        return "transfer_out"
    if cp_type == "dex":
        return "buy_dex"               # 从 DEX 收到币 → 扫货
    if cp_type == "cex":
        return "cex_withdraw"          # 从交易所提币 → 提到自持（吸筹）
    return "transfer_in"


ACTION_LABEL = {
    "sell_dex": "DEX 卖出", "cex_deposit": "充值交易所", "transfer_out": "转出",
    "buy_dex": "DEX 买入", "cex_withdraw": "交易所提币", "transfer_in": "转入",
    "self": "自转",
}


def enrich(chain_id, self_addr, rows):
    """把原始转账补全成可以展示/聚合的形态：时间、价格、美元值、对手方、行为。

    顺序不能换：先算美元值 → 才能按金额挑出「值得查合约代码」的对手方。
    一个活跃地址一次可能涉及上千个对手方，全查 eth_getCode 要几百个请求；
    按累计金额取前 150 个足够覆盖全部有意义的大额流向，剩下的按普通钱包处理。
    """
    if not rows:
        return []
    fill_block_ts(chain_id, rows)

    # --- 价格（并发）---
    uniq, seen = [], set()
    for r in rows:
        k = (r["token_addr"], bool(r.get("native")))
        if k in seen:
            continue
        seen.add(k)
        r["_price"] = None
        uniq.append(r)
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(lambda r: r.__setitem__("_price", price_usd(
                chain_id, r["token_addr"], r["symbol"],
                native=bool(r.get("native")), hint=r.get("price_hint"))), uniq))
    except Exception:                                   # noqa: BLE001
        for r in uniq:
            if r.get("_price") is None:
                r["_price"] = price_usd(chain_id, r["token_addr"], r["symbol"],
                                        native=bool(r.get("native")),
                                        hint=r.get("price_hint"))

    # --- 先算美元值，用于挑重点对手方 ---
    # 价格是按「代币」查的，一张表里的同一个币价格相同。并发只给 uniq 里的首行赋了
    # _price，必须按 token key 回填给所有行 —— 早期版本直接读 r.get("_price")，
    # 非首行的价格就成了 0，整张表金额全归零（PancakeSwap 1500 笔只剩 1.38 美元）。
    price_by_token = {(r["token_addr"], bool(r.get("native"))): (r.get("_price") or 0.0)
                      for r in uniq}
    for r in rows:
        price = price_by_token.get((r["token_addr"], bool(r.get("native"))), 0.0)
        r["price"] = price
        try:
            r["usd"] = float(Decimal(str(r["amount"])) * Decimal(str(price)))
        except (InvalidOperation, ValueError):
            r["usd"] = 0.0

    # --- 对手方分类：按累计金额取前 150 ---
    # 对手方 = 钱从谁那儿来 / 到谁那儿去：
    #   转入（to == 自己）→ 对手方是 from；转出（from == 自己）→ 对手方是 to。
    # 这里写反过一次，结果所有行都被认成「自转」，DEX/CEX 语义全丢，
    # 判定退化成纯裸的进出比 —— 金额对、结论错，比报错更难发现。
    weight = {}
    for r in rows:
        cp = r["from"] if r["direction"] == "in" else r["to"]
        weight[cp] = weight.get(cp, 0.0) + abs(r["usd"])
    top_cp = [a for a, _ in sorted(weight.items(), key=lambda x: -x[1])[:CP_LOOKUP_LIMIT]]
    cp_map = classify_counterparties(chain_id, self_addr, top_cp)

    for r in rows:
        cp = r["from"] if r["direction"] == "in" else r["to"]
        cp_type, cp_label = cp_map.get(cp, ("eoa", "钱包"))
        r["counterparty"] = cp
        r["cp_type"] = cp_type
        r["cp_label"] = cp_label
        r["kind"] = token_kind(chain_id, r["token_addr"], r["symbol"])
        r["action"] = action_of(r["direction"], cp_type, r["kind"])
    return rows


def verdict(rows, min_usd=1000.0, min_count=3):
    """砸盘还是积累。只看资金行为，不掺价格走势。

    核心是「买入压力比」= 流入非稳定币的美元 / (流入 + 流出非稳定币)。
    为什么把稳定币排除在分子分母外：收到 USDT 不是买入，是把仓位变现的**结果**；
    真正代表方向的只有「币在不在手里」。稳定币的净流向单独作为辅证。
    """
    buy = sell = 0.0
    dex_buy = dex_sell = cex_in = cex_out = 0.0
    stable_in = stable_out = 0.0
    for r in rows:
        usd = float(r.get("usd") or 0)
        if usd <= 0:
            continue
        kind = r.get("kind") or token_kind(r.get("chain_id"), r.get("token_addr"), r.get("symbol"))
        act = r.get("action") or ""
        if kind == "stable":
            if r["direction"] == "in":
                stable_in += usd
            else:
                stable_out += usd
            continue
        if r["direction"] == "in":
            buy += usd
            if act == "buy_dex":
                dex_buy += usd
            elif act == "cex_withdraw":
                cex_in += usd
        else:
            sell += usd
            if act == "sell_dex":
                dex_sell += usd
            elif act == "cex_deposit":
                cex_out += usd
            elif r.get("cp_type") == "cex":
                cex_out += usd

    total = buy + sell
    ratio = (buy / total) if total > 0 else 0.5
    enough = total >= min_usd and len([r for r in rows if (r.get("usd") or 0) > 0]) >= min_count

    if not enough:
        label, level = "数据不足", 3
    elif ratio >= 0.70:
        label, level = "强烈积累", 5
    elif ratio >= 0.55:
        label, level = "偏积累", 4
    elif ratio >= 0.45:
        label, level = "中性", 3
    elif ratio >= 0.30:
        label, level = "偏派发", 2
    else:
        label, level = "强烈派发（砸盘）", 1

    reasons = []
    valued = [r for r in rows if (r.get("usd") or 0) > 0]
    if not enough:
        # 3 笔 0.04 美元的转账也算「样本」的话，任何地址都能凑出一个结论。
        # 门槛不够时先把话说在前面，别让标签显得像真的判出来了。
        reasons.append(
            f"有估值的只有 {len(valued)} 笔 / {total + stable_in + stable_out:,.0f} 美元，"
            f"不够下结论（门槛 {min_usd:,.0f} 美元且 ≥{min_count} 笔）")
    if cex_out >= 100:
        reasons.append(f"转进交易所 {cex_out:,.0f} 美元 —— 最直接的抛售前兆")
    if dex_sell >= 100:
        reasons.append(f"经 DEX 卖出 {dex_sell:,.0f} 美元")
    if cex_in >= 100:
        reasons.append(f"从交易所提币 {cex_in:,.0f} 美元 —— 币提到自持地址")
    if dex_buy >= 100:
        reasons.append(f"经 DEX 买入 {dex_buy:,.0f} 美元")
    if stable_in >= 100 and buy <= 0:
        reasons.append(f"净收稳定币 {stable_in:,.0f} 美元，币没回流 —— 更像落袋")
    if stable_out >= 100 and sell <= 0:
        reasons.append(f"净付稳定币 {stable_out:,.0f} 美元扫货")
    if not reasons:
        reasons.append("窗口内没有交易所/DEX 相关动作，只有普通钱包间转账")

    return {
        "label": label, "level": level, "ratio": round(ratio, 4),
        "buy_usd": round(buy, 2), "sell_usd": round(sell, 2),
        "net_usd": round(buy - sell, 2),
        "dex_buy_usd": round(dex_buy, 2), "dex_sell_usd": round(dex_sell, 2),
        "cex_in_usd": round(cex_in, 2), "cex_out_usd": round(cex_out, 2),
        "stable_in_usd": round(stable_in, 2), "stable_out_usd": round(stable_out, 2),
        "enough_sample": enough,
        "reasons": reasons,
    }
