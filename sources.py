#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据采集层。每个函数都返回 (data, err)，永不抛异常给上层。

设计原则：
  1. 拉不到就返回 None + 原因，绝不编造数值。上层据此把该指标标成 na，
     分数分母自动缩减，不会因为缺数据把总分拉低。
  2. 所有请求带 UA、超时、失败重试一次。
  3. 大响应（稳定币全量 1.3MB）按天缓存到 data/cache/。
"""

import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import config

CACHE_DIR = config.DATA / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _post(url, payload, headers=None, retries=1, timeout=None):
    """POST JSON，返回 (dict, err)。Sorsa 的 /v3/* 端点全用 POST + ApiKey 头。"""
    timeout = timeout or config.HTTP_TIMEOUT
    h = {"User-Agent": config.UA, "Accept": "application/json",
         "Content-Type": "application/json"}
    if headers:
        h.update(headers)
    body = json.dumps(payload).encode("utf-8")
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=body, headers=h, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read()), None
        except urllib.error.HTTPError as e:
            raw = ""
            try:
                raw = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            last = f"HTTP {e.code}: {raw}"
            # 401/403/400 重试没意义，配额问题重试只会浪费额度
            if e.code in (400, 401, 403):
                break
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
        if attempt < retries:
            time.sleep(1.2)
    return None, last


def _get(url, headers=None, retries=1, timeout=None):
    timeout = timeout or config.HTTP_TIMEOUT
    h = {"User-Agent": config.UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            return json.loads(raw), None
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
            if attempt < retries:
                time.sleep(1.2)
    return None, last


def _spot_get(path):
    """现货接口：主域名失败自动切 data-api.binance.vision 镜像。

    api.binance.com 偶发 SSL EOF / 502，镜像是币安官方公开行情域名，
    数据口径相同且无需鉴权。只在主域名失败时才走镜像，正常不额外增加请求。
    """
    d, err = _get(f"{config.SPOT}{path}")
    if d is not None:
        return d, None
    d2, err2 = _get(f"{config.SPOT_FALLBACK}{path}")
    if d2 is not None:
        return d2, None
    return None, f"{err}; fallback: {err2}"


def _cached(url, name, ttl_sec, headers=None):
    """按 ttl 缓存 JSON。稳定币那类大文件用。"""
    path = CACHE_DIR / name
    if path.exists() and (time.time() - path.stat().st_mtime) < ttl_sec:
        try:
            return json.loads(path.read_text()), None
        except Exception:  # noqa: BLE001
            pass
    data, err = _get(url, headers=headers)
    if data is not None:
        try:
            path.write_text(json.dumps(data))
        except Exception:  # noqa: BLE001
            pass
    return data, err


# ---------------- 现货 ----------------

def ticker_24h(symbol=None):
    symbol = symbol or config.SYMBOL
    d, err = _spot_get(f"/api/v3/ticker/24hr?symbol={symbol}")
    if not d:
        return None, err
    return {
        "symbol": symbol,
        "price": float(d["lastPrice"]),
        "chg24": float(d["priceChangePercent"]),
        "high": float(d["highPrice"]),
        "low": float(d["lowPrice"]),
        "open": float(d["openPrice"]),
        "quote_volume": float(d["quoteVolume"]),
    }, None


def klines(symbol=None, interval="1w", limit=200):
    symbol = symbol or config.SYMBOL
    d, err = _spot_get(f"/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}")
    if not d:
        return None, err
    # [开盘时间, 开, 高, 低, 收, 成交量, 成交额]
    return [[int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]),
             float(k[5]), float(k[7])] for k in d], None


def all_time_high(symbol=None):
    d, err = klines(symbol, "1M", 500)
    if not d:
        return None, err
    hi = max(d, key=lambda k: k[2])
    return {"price": hi[2], "when": hi[0]}, None


# ---------------- 合约 ----------------

def funding_now(symbol=None):
    symbol = symbol or config.SYMBOL
    d, err = _get(f"{config.FAPI}/fapi/v1/premiumIndex?symbol={symbol}")
    if not d:
        return None, err
    mark, index = float(d["markPrice"]), float(d["indexPrice"])
    return {
        "rate": float(d["lastFundingRate"]),
        "mark": mark,
        "basis": (mark / index - 1) if index else None,
    }, None


def funding_history(symbol=None, limit=12):
    symbol = symbol or config.SYMBOL
    d, err = _get(f"{config.FAPI}/fapi/v1/fundingRate?symbol={symbol}&limit={limit}")
    if not d:
        return None, err
    return [float(x["fundingRate"]) for x in d], None


def oi_hist(symbol=None, period="1d", limit=None):
    symbol = symbol or config.SYMBOL
    limit = limit or config.OI_HIST_LIMIT
    d, err = _get(f"{config.FAPI}/futures/data/openInterestHist"
                  f"?symbol={symbol}&period={period}&limit={limit}")
    if not d:
        return None, err
    return [{
        "ts": int(x["timestamp"]),
        "oi": float(x["sumOpenInterest"]),
        "oi_usd": float(x["sumOpenInterestValue"]),
    } for x in d], None


def long_short_ratio(symbol=None, period="1d", limit=7):
    symbol = symbol or config.SYMBOL
    d, err = _get(f"{config.FAPI}/futures/data/globalLongShortAccountRatio"
                  f"?symbol={symbol}&period={period}&limit={limit}")
    if not d:
        return None, err
    return [{
        "ts": int(x["timestamp"]),
        "ratio": float(x["longShortRatio"]),
        "long_pct": float(x["longAccount"]) * 100,
        "short_pct": float(x["shortAccount"]) * 100,
    } for x in d], None


def taker_ratio(symbol=None, period="1d", limit=7):
    symbol = symbol or config.SYMBOL
    d, err = _get(f"{config.FAPI}/futures/data/takerlongshortRatio"
                  f"?symbol={symbol}&period={period}&limit={limit}")
    if not d:
        return None, err
    return [{
        "ts": int(x["timestamp"]),
        "buy_sell": float(x["buySellRatio"]),
    } for x in d], None


# ---------------- 情绪 ----------------

def fear_greed(limit=40):
    d, err = _get(f"{config.FNG}?limit={limit}")
    if not d or "data" not in d:
        return None, err or "no data field"
    out = []
    for x in d["data"]:
        out.append({
            "ts": int(x["timestamp"]),
            "value": int(x["value"]),
            "label": x.get("value_classification", ""),
        })
    out.sort(key=lambda r: r["ts"])
    return out, None


def stablecoin_total():
    """稳定币总市值历史（美元），返回按时间升序的 [(date, usd)]。"""
    d, err = _cached(f"{config.LLAMA}/stablecoincharts/all", "stablecoins.json", 6 * 3600)
    if not d:
        return None, err
    rows = []
    for x in d:
        try:
            total = sum(float(v) for v in x["totalCirculatingUSD"].values())
        except Exception:  # noqa: BLE001
            continue
        rows.append((int(x["date"]), total))
    rows.sort()
    return rows[-config.STABLE_HIST_DAYS:], None


# ---------------- 全局 ----------------

def gecko_global():
    d, err = _cached(f"{config.GECKO}/global", "gecko_global.json", 1800)
    if not d or "data" not in d:
        return None, err or "no data field"
    g = d["data"]
    return {
        "total_mcap": float(g["total_market_cap"]["usd"]),
        "mcap_chg24": float(g.get("market_cap_change_percentage_24h_usd") or 0),
        "btc_dominance": float(g["market_cap_percentage"]["btc"]),
    }, None


def dxy_index():
    """美元指数 DXY：CNBC 主源 + TradingView 备源交叉校验。

    2026-12-09 实测只有这两个免费无 key 接口可用且读数一致（104.695 / 104.697）。
    任一成功即出数，两个都在则核对偏差（>0.5% 记 note 但仍以 CNBC 为主，因为字段更全）。
    返回统一结构 + err，永不抛异常。
    """
    if not config.DXY_ENABLED:
        return None, "disabled"
    results, errs = {}, []

    # 主源 CNBC：字段全，含 52 周高低
    d, err = _get(config.DXY_CNBC)
    try:
        q = d["FormattedQuoteResult"]["FormattedQuote"][0]
        results["cnbc"] = {
            "value": float(q["last"]),
            "prev": float(q["previous_day_closing"]),
            "change_pct": float(str(q.get("change_pct", "0")).rstrip("%")),
            "yr_hi": float(q.get("yrhiprice") or 0),
            "yr_lo": float(q.get("yrloprice") or 0),
            "ts": q.get("last_time") or "",
        }
    except Exception:  # noqa: BLE001
        errs.append(f"cnbc: {err or 'bad json'}")

    # 备源 TradingView：只取 close，用于交叉校验
    payload = {
        "symbols": {"tickers": ["TVC:DXY"], "query": {"types": []}},
        "columns": ["close", "change"],
    }
    d2, err2 = _post(config.DXY_TV, payload)
    try:
        row = d2["data"][0]["d"]
        results["tv"] = {
            "value": float(row[0]),
            "change_pct": float(row[1] or 0),
            "prev": float(row[0]) / (1 + float(row[1]) / 100) if row[1] is not None else None,
            "yr_hi": 0, "yr_lo": 0, "ts": "",
        }
    except Exception:  # noqa: BLE001
        errs.append(f"tv: {err2 or 'bad json'}")

    if not results:
        return None, "; ".join(errs)

    # 以 CNBC 为主（字段全），只有 TV 时降级用 TV
    primary = "cnbc" if "cnbc" in results else "tv"
    out = dict(results[primary])
    out["source"] = primary
    out["sources"] = {k: round(v["value"], 3) for k, v in results.items()}

    spread = None
    agree = None
    if len(results) == 2:
        a, b = results["cnbc"]["value"], results["tv"]["value"]
        spread = round(abs(a - b), 3)
        agree = (spread / a * 100) < 0.5
        out["spread"] = spread
        out["agree"] = agree
    else:
        out["spread"] = None
        out["agree"] = None

    return out, ("; ".join(errs) if errs else None)


def etf_flows():
    """BTC/ETH 现货 ETF 每日净流，单位百万美元。

    Coinucation 免费无 key。返回 {asset: [(day_str, total_usd_m), ...]}，
    按日期升序。两个资产各自拉，任一失败只标记该资产，另一个照常出数。
    """
    out, errs = {}, []
    # 可选补录：Coinucation T+1 有时比 CoinGlass 晚一天，data/etf_coinglass.json
    # 用来合并 CoinGlass 网页已披露、但 Coinucation 还没有的日期。
    # 格式 {"bitcoin":[{"day":"2026-12-07","total_usd":214000000}], "ethereum":[...]}
    # total_usd 单位是美元；同日以补录值为准，Coinucation 之后更新会自动去重覆盖。
    override = {}
    try:
        p = config.DATA / "etf_coinglass.json"
        if p.exists():
            override = json.loads(p.read_text())
    except Exception:  # noqa: BLE001
        override = {}
    for asset in ("bitcoin", "ethereum"):
        d, err = _cached(f"{config.COINUCATION}/api/etf/flows?asset={asset}",
                         f"etf_{asset}.json", 3600,
                         headers={"Referer": "https://coinucation.com/"})
        if not d or not isinstance(d.get("days"), list):
            errs.append(f"{asset}: {err or 'no days'}")
            continue
        rows = []
        for x in d["days"]:
            try:
                rows.append((str(x["day"]), float(x["total_usd"]) / 1e6))
            except Exception:  # noqa: BLE001
                continue
        for x in (override.get(asset) or []):
            try:
                day, usd_m = str(x["day"]), float(x["total_usd"]) / 1e6
            except Exception:  # noqa: BLE001
                continue
            rows = [r for r in rows if r[0] != day]
            rows.append((day, usd_m))
        rows.sort(key=lambda r: r[0])
        if rows:
            out[asset] = rows[-60:]   # 只留 60 天，够算 5 日窗口和趋势
        else:
            errs.append(f"{asset}: empty")
    return (out or None), ("; ".join(errs) if errs else None)


def stablecoin_pegs():
    """稳定币相对 USDT 的价格，用于脱锚否决闸门。"""
    out = {}
    errs = []
    for sym in ("USDCUSDT", "FDUSDUSDT", "TUSDUSDT"):
        d, err = _spot_get(f"/api/v3/ticker/price?symbol={sym}")
        if d:
            try:
                out[sym[:-4]] = float(d["price"])
            except Exception:  # noqa: BLE001
                errs.append(sym)
        else:
            errs.append(sym)
    return (out or None), (", ".join(errs) if errs else None)


# ---------------- 舆情（可选）----------------

PANIC_WORDS = [
    "crash", "dump", "capitulat", "panic", "rekt", "liquidation", "bloodbath",
    "sell everything", "get out", "dead", "over", "rug", "collapse", "plunge",
]
GREED_WORDS = [
    "moon", "buy the dip", "accumulate", "bullish", "send it", "ath",
    "generational", "load up", "bottom is in", "reversal",
]


def _load_twitter_key():
    try:
        cfg = json.loads(Path(config.TWITTER_KEY_FILE).read_text())
        return cfg.get("apiKey") or "", cfg.get("endpoint") or ""
    except Exception:  # noqa: BLE001
        return "", ""


def twitter_sentiment():
    """返回推文情绪统计。没有 key 或失败就返回 None，上层标 na。"""
    if not config.TWITTER_ENABLED:
        return None, "disabled"
    key, endpoint = _load_twitter_key()
    if not key:
        return None, "no api key"
    endpoint = endpoint or "https://api.twitterapi.io/twitter/tweet/advanced_search"
    q = urllib.parse.quote(config.TWITTER_QUERY)
    url = f"{endpoint}?query={q}&queryType=Latest"
    d, err = _get(url, headers={"x-api-key": key}, timeout=25)
    if not d:
        return None, err
    tweets = d.get("tweets") or []
    if not tweets:
        return None, "no tweets"
    panic = greed = 0
    texts = []
    for t in tweets[: config.TWITTER_MAX]:
        txt = (t.get("text") or "").lower()
        texts.append(txt)
        if any(w in txt for w in PANIC_WORDS):
            panic += 1
        if any(w in txt for w in GREED_WORDS):
            greed += 1
    n = len(texts)
    return {
        "n": n,
        "panic": panic,
        "greed": greed,
        "panic_ratio": panic / n,
        "greed_ratio": greed / n,
        "sample": texts[:3],
    }, None


# ---------------- 社交情绪：X（Sorsa）----------------

def _sorsa_key():
    """优先环境变量，其次独立文件。绝不读 wallet-board 的任何配置。"""
    k = (os.environ.get("SORSA_API_KEY") or "").strip()
    if k:
        return k
    try:
        cfg = json.loads(Path(config.SORSA_KEY_FILE).read_text())
        return (cfg.get("apiKey") or cfg.get("key") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _x_texts():
    """Sorsa /v3/search-tweets：原生 X 搜索语法，最新的在前。"""
    key = _sorsa_key()
    if not key:
        return [], "no api key"

    texts, cursor, pages, src = [], None, 0, []
    while pages < config.SORSA_PAGES:
        payload = {"query": config.SORSA_QUERY, "order": config.SORSA_ORDER}
        if cursor:
            payload["next_cursor"] = cursor
        d, err = _post(config.SORSA_ENDPOINT, payload,
                       headers={"ApiKey": key}, timeout=25)
        if not d:
            return texts, (err or "request failed")
        batch = d.get("tweets") or []
        for t in batch:
            # full_text 是 Sorsa 的字段，text 是 twitterapi.io 的，兼容两者
            txt = (t.get("full_text") or t.get("text") or "").lower()
            txt = _WS_RE.sub(" ", txt).strip()
            if txt:
                texts.append(txt[: config.SOCIAL_MAX_TEXT])
        pages += 1
        src.append(len(batch))
        cursor = d.get("next_cursor")
        if not cursor:
            break
    return texts, (None if texts else "no tweets")


# ---------------- 社交情绪：免费公开源（兜底）----------------

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _html_text(s, limit=None):
    """Mastodon / Lemmy 的正文是 HTML。

    顺序必须是「先剥标签，再反转义」：反过来会把 &lt;script&gt; 解成真标签，
    再把内容一起剥掉；也会把 href 里的词算进正文。
    """
    t = _TAG_RE.sub(" ", s or "")
    t = html.unescape(t)
    t = _WS_RE.sub(" ", t).strip().lower()
    return t[:limit] if limit else t


def _mastodon_texts():
    """Mastodon 的 #bitcoin 标签时间线，无 key，服务端上限 40 条。"""
    tag = urllib.parse.quote(config.MASTODON_TAG)
    url = (f"{config.MASTODON_INSTANCE}/api/v1/timelines/tag/{tag}"
           f"?limit={config.MASTODON_LIMIT}")
    d, err = _get(url, timeout=25)
    if not isinstance(d, list):
        return [], err or "bad response"
    texts = []
    for st in d:
        # 词表是英文的，混进日文/西班牙文只会稀释命中率，直接过滤
        lang = st.get("language")
        if lang and lang != "en":
            continue
        t = _html_text(st.get("content"), config.SOCIAL_MAX_TEXT)
        if t:
            texts.append(t)
    return texts, (None if texts else "no english posts")


def _lemmy_texts():
    """Lemmy 的帖子搜索（类 Reddit 讨论），无 key。"""
    q = urllib.parse.quote(config.LEMMY_QUERY)
    url = (f"{config.LEMMY_INSTANCE}/api/v3/search"
           f"?q={q}&type_=Posts&limit={config.LEMMY_LIMIT}&sort=New")
    d, err = _get(url, timeout=25)
    if not isinstance(d, dict):
        return [], err or "bad response"
    texts = []
    for row in d.get("posts") or []:
        p = row.get("post") or {}
        t = _html_text((p.get("name") or "") + " " + (p.get("body") or ""),
                       config.SOCIAL_MAX_TEXT)
        if t:
            texts.append(t)
    return texts, (None if texts else "no posts")


def social_sentiment():
    """社交情绪统计，返回结构与 twitter_sentiment 一致。

    优先级：Sorsa（真 X 推文）成功就只用 X；没 key 或失败自动降级到
    Mastodon + Lemmy 免费源。兜底源任一成功就出数，全挂才返回 None。
    """
    if not config.SOCIAL_ENABLED:
        return None, "disabled"

    chunks, failed = [], []

    # 主源：X（Sorsa）
    if config.SORSA_ENABLED:
        try:
            texts, err = _x_texts()
        except Exception as e:  # noqa: BLE001
            texts, err = [], f"{type(e).__name__}: {e}"
        if texts:
            chunks.append(("x", texts))
        else:
            failed.append(f"x: {err or 'empty'}")

    # 兜底：Sorsa 没出数才用；出了数就不混源（词表阈值是按单一语料标的）
    if not chunks:
        for name, fn in (("mastodon", _mastodon_texts), ("lemmy", _lemmy_texts)):
            try:
                texts, err = fn()
            except Exception as e:  # noqa: BLE001
                texts, err = [], f"{type(e).__name__}: {e}"
            if texts:
                chunks.append((name, texts))
            else:
                failed.append(f"{name}: {err or 'empty'}")

    if not chunks:
        return None, "; ".join(failed)

    # 跨源去重：联邦转发容易重复，按前 160 字符判重即可
    seen, texts, counts = set(), [], {}
    for name, group in chunks:
        kept = 0
        for t in group:
            k = t[:160]
            if k in seen:
                continue
            seen.add(k)
            texts.append(t)
            kept += 1
        counts[name] = kept

    n = len(texts)
    if not n:
        return None, "empty after dedup"
    panic = sum(any(w in t for w in PANIC_WORDS) for t in texts)
    greed = sum(any(w in t for w in GREED_WORDS) for t in texts)
    return {
        "n": n,
        "panic": panic,
        "greed": greed,
        "panic_ratio": panic / n,
        "greed_ratio": greed / n,
        "sample": texts[:3],
        "sources": counts,          # 看板注明样本来自哪，别让小样本装成大样本
        "partial": failed or None,  # 单源失败留痕，但不影响出数
    }, None


# ---------------- 汇总 ----------------

def collect_all(symbol=None):
    """拉一轮全部数据，返回 (raw, errors)。"""
    errors = {}
    raw = {}

    def take(name, fn, *a, **kw):
        val, err = fn(*a, **kw)
        raw[name] = val
        if err:
            errors[name] = err
        return val

    take("ticker", ticker_24h, symbol)
    take("ath", all_time_high, symbol)
    take("weekly", klines, symbol, "1w", 200)
    take("daily", klines, symbol, "1d", 120)
    take("funding", funding_now, symbol)
    take("funding_hist", funding_history, symbol, 12)
    take("oi", oi_hist, symbol, "1d", config.OI_HIST_LIMIT)
    take("ls", long_short_ratio, symbol)
    take("taker", taker_ratio, symbol)

    # ETH 辅助信号：只采杠杆层要用的 ticker/oi/funding/ls，不采 K 线（省 3 次请求）。
    # 每个 ETH 源失败只记 error，BTC 主线不受影响。
    if config.ETH_ENABLED:
        eth = config.ETH_SYMBOL
        take("eth_ticker", ticker_24h, eth)
        take("eth_oi", oi_hist, eth, "1d", config.OI_HIST_LIMIT)
        take("eth_funding", funding_now, eth)
        take("eth_funding_hist", funding_history, eth, 12)
        take("eth_ls", long_short_ratio, eth)

    take("fng", fear_greed, 40)
    take("stables", stablecoin_total)
    take("etf", etf_flows)
    take("pegs", stablecoin_pegs)
    take("global", gecko_global)
    take("social", social_sentiment)
    take("dxy", dxy_index)

    raw["collected_at"] = int(time.time())
    raw["collected_iso"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    return raw, errors
