#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""稳定币行情采集层：抓 USDGO/USDT（Bitget）+ U/USDT、USDC/USDT、USD1/USDT（Binance）。

沿用项目约定：每个采集函数返回 (data, err)，拉不到返回 None + 原因，绝不抛给上层，
也绝不编造价格。所有请求带 UA、超时、失败重试一次，走系统代理（外网 API）。

四个标的都是锚定美元的稳定币，小数位多，统一按原样字符串转 float，展示时再格式化。
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import config

CST = timezone(timedelta(hours=8))


def _get(url, retries=1, timeout=None):
    """GET JSON，返回 (dict/list, err)。失败重试一次，401/403/400 不重试。"""
    timeout = timeout or config.HTTP_TIMEOUT
    h = {"User-Agent": config.UA, "Accept": "application/json"}
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace")), None
        except urllib.error.HTTPError as e:
            raw = ""
            try:
                raw = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            last = f"HTTP {e.code}: {raw}"
            if e.code in (400, 401, 403):
                break
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
        if attempt < retries:
            time.sleep(1.2)
    return None, last


def _bitget(symbol):
    """Bitget 现货 v2 单个 ticker。返回统一结构的 dict 或 (None, err)。"""
    url = f"{config.BITGET_SPOT}/api/v2/spot/market/tickers?symbol={symbol}"
    d, err = _get(url)
    if err:
        return None, err
    if not isinstance(d, dict) or d.get("code") != "00000" or not d.get("data"):
        return None, f"Bitget 返回异常: {d.get('code') if isinstance(d, dict) else d} {d.get('msg', '') if isinstance(d, dict) else ''}"
    t = d["data"][0]
    try:
        return {
            "symbol": symbol,
            "exchange": "Bitget",
            "last": float(t["lastPr"]),
            "chg": float(t.get("change24h") or 0) * 100,   # Bitget 给的是小数比率，统一成百分比
            "high": float(t.get("high24h") or 0),
            "low": float(t.get("low24h") or 0),
            "quote_vol": float(t.get("quoteVolume") or 0),
            "ts": int(t.get("ts") or 0) // 1000,
        }, None
    except (KeyError, ValueError, TypeError) as e:
        return None, f"Bitget 字段解析失败: {e}"


def _binance(symbols):
    """Binance 现货 24hr ticker，一次拿多个标的。返回 {symbol: row} 或 (None, err)。"""
    sym_param = urllib.parse.quote(json.dumps(symbols, separators=(",", ":")), safe="")
    url = f"{config.SPOT}/api/v3/ticker/24hr?symbols={sym_param}"
    d, err = _get(url)
    if err:
        # 主域失败切官方只读镜像
        url2 = f"{config.SPOT_FALLBACK}/api/v3/ticker/24hr?symbols={sym_param}"
        d2, err2 = _get(url2)
        if err2:
            return None, f"Binance 主备均失败: {err} / {err2}"
        d, err = d2, None
    if not isinstance(d, list):
        return None, f"Binance 返回异常: {d}"
    out = {}
    for t in d:
        try:
            out[t["symbol"]] = {
                "symbol": t["symbol"],
                "exchange": "Binance",
                "last": float(t["lastPrice"]),
                "chg": float(t.get("priceChangePercent") or 0),
                "high": float(t.get("highPrice") or 0),
                "low": float(t.get("lowPrice") or 0),
                "quote_vol": float(t.get("quoteVolume") or 0),
                "ts": int(t.get("closeTime") or 0) // 1000,
            }
        except (KeyError, ValueError, TypeError):
            continue
    return out, None


def collect():
    """抓全部标的。返回 (snapshot, errors)。

    snapshot = {ts, iso, rows: [{symbol,label,exchange,last,chg,high,low,quote_vol}], ...}
    errors   = {标的或来源: 原因}；单个标的失败不影响其余标的出数。
    """
    rows, errors = [], {}
    now = datetime.now(CST)

    # Bitget: USDGO
    bitget_rows = [s for s in config.STABLE_SYMBOLS if s["exchange"] == "Bitget"]
    for s in bitget_rows:
        r, err = _bitget(s["symbol"])
        if err:
            errors[s["label"]] = err
            continue
        r["label"] = s["label"]
        rows.append(r)

    # Binance: 其余一次批量拿
    bin_syms = [s["symbol"] for s in config.STABLE_SYMBOLS if s["exchange"] == "Binance"]
    if bin_syms:
        mp, err = _binance(bin_syms)
        if err:
            errors["Binance"] = err
        else:
            for s in config.STABLE_SYMBOLS:
                if s["exchange"] != "Binance":
                    continue
                r = mp.get(s["symbol"])
                if not r:
                    errors[s["label"]] = "行情里没有该标的"
                    continue
                r["label"] = s["label"]
                rows.append(r)

    # 按 config 里的顺序排，保证看板稳定
    order = {s["symbol"]: i for i, s in enumerate(config.STABLE_SYMBOLS)}
    rows.sort(key=lambda r: order.get(r["symbol"], 99))

    snapshot = {
        "ts": int(now.timestamp()),
        "iso": now.isoformat(),
        "rows": rows,
        "count": len(rows),
    }
    return snapshot, errors


if __name__ == "__main__":
    snap, errs = collect()
    print(f"抓到 {snap['count']}/{len(config.STABLE_SYMBOLS)} 个标的 · {snap['iso']}")
    for r in snap["rows"]:
        print(f"  {r['label']:<12} {r['exchange']:<8} {r['last']:.6f}  {r['chg']:+.3f}%")
    if errs:
        print("  异常:", errs)
