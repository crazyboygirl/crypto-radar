#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标计算与五层打分。

约定：
  - 每个 item 的 status 表示「对抄底是否有利」，不是「市场好坏」。
    good = 支持抄底，bad = 反对抄底，warn = 中性偏弱，na = 无数据。
  - na 的 item 把 max 置 0，不占分母。缺数据不会把总分拉低，只会降低置信度。
  - 所有阈值都写在函数里，改口径直接改这里。
"""

import math
import statistics

import config


def _item(key, label, value, display, score, max_score, status, note=""):
    if max_score == 0:
        score = 0
        status = "na"
    return {
        "key": key, "label": label, "value": value, "display": display,
        "score": round(score, 2), "max": round(max_score, 2),
        "status": status, "note": note,
    }


def _na(key, label, note):
    return _item(key, label, None, "无数据", 0, 0, "na", note)


# ---------------- 第 1 层：杠杆出清 ----------------

def _price_dir(chg):
    if chg <= -3:
        return "down"
    if chg >= 3:
        return "up"
    return "flat"


def item_oi_quadrant(ticker, oi):
    if not ticker or not oi or len(oi) < 2:
        return _na("oi_quadrant", "杠杆四象限", "缺 OI 或价格数据")
    chg = ticker["chg24"]
    prev, cur = oi[-2]["oi"], oi[-1]["oi"]
    if not prev:
        return _na("oi_quadrant", "杠杆四象限", "OI 基准为 0")
    oi_chg = (cur / prev - 1) * 100
    pd_ = _price_dir(chg)
    oi_down = oi_chg < -2
    oi_up = oi_chg > 2

    if pd_ == "down" and oi_down:
        return _item("oi_quadrant", "杠杆四象限", oi_chg,
                     "多头出清", 20, 20, "good",
                     f"价格 {chg:+.1f}%，OI {oi_chg:+.1f}%，杠杆在被强制了结")
    if pd_ == "up" and oi_up:
        return _item("oi_quadrant", "杠杆四象限", oi_chg,
                     "新钱进场", 16, 20, "good",
                     f"价格 {chg:+.1f}%，OI {oi_chg:+.1f}%，右侧启动形态")
    if pd_ == "up" and oi_down:
        return _item("oi_quadrant", "杠杆四象限", oi_chg,
                     "空头回补", 8, 20, "warn",
                     f"价格 {chg:+.1f}%，OI {oi_chg:+.1f}%，反弹靠平空，不牢")
    if pd_ == "down" and oi_up:
        return _item("oi_quadrant", "杠杆四象限", oi_chg,
                     "接刀加杠杆", 0, 20, "bad",
                     f"价格 {chg:+.1f}%，OI {oi_chg:+.1f}%，新多头在接刀，底还没到")
    if pd_ == "flat":
        score = 12 if oi_down else (6 if oi_up else 9)
        return _item("oi_quadrant", "杠杆四象限", oi_chg,
                     f"横盘 + OI {'降' if oi_down else ('升' if oi_up else '平')}",
                     score, 20, "warn", f"价格 {chg:+.1f}%，OI {oi_chg:+.1f}%")
    return _item("oi_quadrant", "杠杆四象限", oi_chg, "信号不明确", 4, 20, "warn",
                 f"价格 {chg:+.1f}%，OI {oi_chg:+.1f}%")


def item_funding(funding_hist, funding_now):
    if not funding_hist:
        return _na("funding", "资金费率", "无费率历史")
    recent = funding_hist[-3:]
    mean = sum(recent) / len(recent)
    pct = mean * 100
    cur = (funding_now or {}).get("rate", mean) * 100
    if pct < -0.01:
        return _item("funding", "资金费率", pct, "空头付费", 8, 8, "good",
                     f"近 3 期均值 {pct:+.4f}%/8h，空头拥挤，反向弹性大")
    if pct < 0:
        return _item("funding", "资金费率", pct, "费率为负", 6, 8, "good",
                     f"近 3 期均值 {pct:+.4f}%/8h")
    if pct < 0.01:
        return _item("funding", "资金费率", pct, "接近零", 3, 8, "warn",
                     f"近 3 期均值 {pct:+.4f}%/8h，杠杆成本已正常化")
    return _item("funding", "资金费率", pct, "多头付费", 0, 8, "bad",
                 f"当期 {cur:+.4f}%/8h，多头还在付费持仓，没洗完")


def item_ls_ratio(ls):
    if not ls:
        return _na("ls_ratio", "账户多空比", "无持仓比数据")
    r = ls[-1]["ratio"]
    long_pct = ls[-1]["long_pct"]
    if r < 1.0:
        return _item("ls_ratio", "账户多空比", r, f"{r:.2f} · 空头为主", 8, 8, "good",
                     f"多头账户仅 {long_pct:.0f}%，散户已转向做空")
    if r < 1.5:
        return _item("ls_ratio", "账户多空比", r, f"{r:.2f} · 偏空", 6, 8, "good",
                     f"多头账户 {long_pct:.0f}%")
    if r < 2.5:
        return _item("ls_ratio", "账户多空比", r, f"{r:.2f} · 中性", 3, 8, "warn",
                     f"多头账户 {long_pct:.0f}%")
    if r < 3.5:
        return _item("ls_ratio", "账户多空比", r, f"{r:.2f} · 偏多", 1, 8, "bad",
                     f"多头账户 {long_pct:.0f}%，抄底的人有点多")
    return _item("ls_ratio", "账户多空比", r, f"{r:.2f} · 多头拥挤", 0, 8, "bad",
                 f"多头账户 {long_pct:.0f}%，散户在集体接刀，这是反指")


def item_volume(daily, ticker):
    if not daily or len(daily) < 30 or not ticker:
        return _na("volume", "量能结构", "日线不足 30 根")
    vols = [k[6] for k in daily[-31:-1]]
    base = sum(vols) / len(vols)
    if not base:
        return _na("volume", "量能结构", "均量为 0")
    ratio = ticker["quote_volume"] / base
    chg = ticker["chg24"]
    if chg < 0 and ratio > 1.5:
        return _item("volume", "量能结构", ratio, "放量下跌", 3, 4, "warn",
                     f"成交额是 30 日均值的 {ratio:.2f} 倍，恐慌盘在出")
    if chg < 0 and ratio < 0.7:
        return _item("volume", "量能结构", ratio, "缩量下跌", 1, 4, "bad",
                     f"量能仅均值的 {ratio:.2f} 倍，反弹缺燃料")
    if chg > 0 and ratio > 1.3:
        return _item("volume", "量能结构", ratio, "放量上涨", 4, 4, "good",
                     f"量能 {ratio:.2f} 倍均量")
    if chg > 0:
        return _item("volume", "量能结构", ratio, "缩量上涨", 2, 4, "warn",
                     f"量能 {ratio:.2f} 倍均量")
    return _item("volume", "量能结构", ratio, "量价平稳", 2, 4, "warn",
                 f"量能 {ratio:.2f} 倍均量")


# ---------------- ETH 辅助信号（杠杆层镜像）----------------
# 思路：复用 BTC 那套打分函数的判定逻辑，只是把 ETH 的数据喂进去、分数按比例缩放。
# 这样分档语义完全一致（good/bad 的定义不变），ETH 只是"另一个标的的同一面镜子"。

def _scale_item(item, key, label, new_max):
    """按比例缩放一个 item 的满分/得分，换 key/label。缺数据(max=0)保持 na。"""
    if not item or item.get("max", 0) == 0:
        return _na(key, label, "ETH 数据缺失" if item is None else item["note"])
    old_max = item["max"]
    ratio = new_max / old_max
    note = item["note"] + f"（ETH 镜像，满分 {new_max}）"
    return _item(key, label, item["value"], item["display"],
                 item["score"] * ratio, new_max, item["status"], note)


def leverage_with_eth(btc_items, raw):
    """杠杆层 BTC 三项 + ETH 镜像项，成对腾挪，保证层总额恒等于原值。

    对每一对（BTC 四象限/费率/多空比 ⟷ ETH 同名项）：
      - ETH 出数  -> BTC 占 (1-ratio)、ETH 占 ratio，两者 max 之和 = 原 max；
      - ETH 缺数  -> BTC 保留全部 max，不生成 ETH 项。
    这样任何数据缺失组合下，杠杆层 max 都不变（仍是 40），
    不会出现「BTC 缩了分母、ETH 又不占分母」的分数虚高。
    """
    if not config.ETH_ENABLED:
        return list(btc_items)
    r = config.ETH_WEIGHT_RATIO

    # 三项的原始满分（与各自 item 函数的 max 一致）
    spec = [
        ("oi_quadrant", 20, "eth_oi_quadrant", "ETH 杠杆四象限",
         lambda: item_oi_quadrant(raw.get("eth_ticker"), raw.get("eth_oi"))),
        ("funding", 8, "eth_funding", "ETH 资金费率",
         lambda: item_funding(raw.get("eth_funding_hist"), raw.get("eth_funding"))),
        ("ls_ratio", 8, "eth_ls_ratio", "ETH 多空比",
         lambda: item_ls_ratio(raw.get("eth_ls"))),
    ]
    by_key = {it["key"]: it for it in btc_items}
    btc_out, eth_out = [], []

    for bkey, base, ekey, elabel, eth_fn in spec:
        btc = by_key.get(bkey)
        if btc is None:
            continue
        eth_raw = eth_fn()
        # 只有 ETH 真的出数（max>0）才腾挪；否则 BTC 原样保留
        if eth_raw and eth_raw.get("max", 0) > 0:
            eth = _scale_item(eth_raw, ekey, elabel, base * r)
            keep_ratio = 1 - r
            btc = _item(
                bkey, btc["label"], btc["value"], btc["display"],
                btc["score"] * keep_ratio, base * keep_ratio, btc["status"],
                btc["note"] + f"（BTC 占 {keep_ratio:.0%}，{base*r:g} 分给 ETH；分档语义不变）")
            eth_out.append(eth)
        btc_out.append(btc)

    # 非镜像项（如量能结构）原样追加，保持原顺序
    for it in btc_items:
        if it["key"] not in {s[0] for s in spec}:
            btc_out.append(it)
    return btc_out + eth_out


# ---------------- 第 2 层：估值位置 ----------------

def item_drawdown(ticker, ath):
    if not ticker or not ath:
        return _na("drawdown", "距历史高点", "缺 ATH")
    dd = (ticker["price"] / ath["price"] - 1) * 100
    if dd <= -80:
        s, st = 6, "good"
    elif dd <= -70:
        s, st = 5, "good"
    elif dd <= -60:
        s, st = 4, "good"
    elif dd <= -50:
        s, st = 2.5, "warn"
    elif dd <= -40:
        s, st = 1, "warn"
    else:
        s, st = 0, "bad"
    return _item("drawdown", "距历史高点", dd, f"{dd:.1f}%", s, 6, st,
                 f"ATH {ath['price']:,.0f} → 现价 {ticker['price']:,.0f}")


def item_ma200w(ticker, weekly):
    if not ticker or not weekly or len(weekly) < 100:
        return _na("ma200w", "200 周均线偏离", "周线不足 100 根")
    closes = [k[4] for k in weekly[-200:]]
    ma = sum(closes) / len(closes)
    dev = (ticker["price"] / ma - 1) * 100
    if dev <= -30:
        s, st = 6, "good"
    elif dev <= -20:
        s, st = 5, "good"
    elif dev <= -10:
        s, st = 3, "warn"
    elif dev <= 0:
        s, st = 1.5, "warn"
    else:
        s, st = 0, "bad"
    return _item("ma200w", "200 周均线偏离", dev, f"{dev:+.1f}%", s, 6, st,
                 f"200 周均线 {ma:,.0f}，现价在{'下' if dev < 0 else '上'}方")


def item_volatility(daily):
    if not daily or len(daily) < 60:
        return _na("volatility", "波动率分位", "日线不足 60 根")
    closes = [k[4] for k in daily]
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    if len(rets) < 40:
        return _na("volatility", "波动率分位", "样本不足")
    v30 = statistics.pstdev(rets[-30:]) * math.sqrt(365) * 100
    v120 = statistics.pstdev(rets) * math.sqrt(365) * 100
    ratio = v30 / v120 if v120 else 1
    if ratio > 1.8:
        s, st, txt = 3, "good", "波动率爆表"
    elif ratio > 1.3:
        s, st, txt = 2, "good", "波动率抬升"
    elif ratio > 0.8:
        s, st, txt = 1, "warn", "波动率正常"
    else:
        s, st, txt = 0.5, "warn", "波动率压缩"
    return _item("volatility", "波动率分位", ratio, txt, s, 3, st,
                 f"30 日年化 {v30:.0f}% vs 120 日 {v120:.0f}%")


# ---------------- 第 3 层：情绪 ----------------

def item_fng(fng):
    if not fng:
        return _na("fng", "恐惧贪婪指数", "无数据")
    v = fng[-1]["value"]
    if v < 10:
        s, st = 6, "good"
    elif v < 20:
        s, st = 4.5, "good"
    elif v < 30:
        s, st = 3, "warn"
    elif v < 45:
        s, st = 1.5, "warn"
    elif v <= 55:
        s, st = 0, "bad"
    else:
        s, st = 0, "bad"
    return _item("fng", "恐惧贪婪指数", v, f"{v} · 极度恐惧" if v < 25 else (f"{v} · 恐惧" if v < 45 else f"{v} · {fng[-1]['label']}"), s, 6, st,
                 "极端恐惧本身不是买点，要配合持续性看")


def item_fng_streak(fng, daily=None, ticker=None):
    """恐惧持续天数，必须叠价格确认。

    单看「连续 N 天极端恐惧」会骗人：2026-11 连续 21 天 <20，结果 12-03 又跌 14%。
    真正有意义的是「情绪已经麻了、但价格不再创新低」——底抬高。
    """
    if not fng:
        return _na("fng_streak", "恐惧持续天数", "无数据")
    streak = 0
    for x in reversed(fng):
        if x["value"] < 20:
            streak += 1
        else:
            break

    if not daily or not ticker or len(daily) < 30:
        if streak >= 14:
            return _item("fng_streak", "恐惧持续天数", streak,
                         f"连续 {streak} 天 · 无价格确认", 1, 3, "warn",
                         "恐惧拖得久，但缺日线数据无法判断是否还在创新低")
        return _item("fng_streak", "恐惧持续天数", streak, "持续中", 0.5, 3, "warn",
                     "极端恐惧刚开始")

    lows = [k[3] for k in daily[-30:]]
    min_low = min(lows)
    days_since_low = len(lows) - 1 - lows.index(min_low)
    rebound = (ticker["price"] / min_low - 1) * 100

    if streak >= 14 and days_since_low >= 7 and rebound > 5:
        return _item("fng_streak", "恐惧持续天数", streak,
                     "底部抬高", 3, 3, "good",
                     f"最低点已过 {days_since_low} 天，现价比低点高 {rebound:.1f}%，情绪钝化才算成立")
    if streak >= 14 and days_since_low <= 3:
        return _item("fng_streak", "恐惧持续天数", streak,
                     "仍创新低", 0.5, 3, "bad",
                     f"低点就在 {days_since_low} 天前，恐惧没换来止跌，这是下跌趋势不是钝化")
    if streak >= 14:
        return _item("fng_streak", "恐惧持续天数", streak,
                     "反弹不足", 2, 3, "warn",
                     f"最低点 {days_since_low} 天前，反弹幅度不够，还在磨")
    if streak >= 7:
        return _item("fng_streak", "恐惧持续天数", streak, "持续中", 1.5, 3, "warn",
                     "恐慌持续中，等待价格止跌确认")
    if streak >= 3:
        return _item("fng_streak", "恐惧持续天数", streak, "持续中", 0.5, 3, "warn",
                     "极端恐惧刚开始")
    return _item("fng_streak", "恐惧持续天数", streak, f"极端恐惧仅 {streak} 天", 0, 3, "bad",
                 "刚进入恐慌，通常还要跌")


def item_social(social):
    if not social:
        return _na("social", "社交情绪", "未接入或拉取失败")
    net = social["panic_ratio"] - social["greed_ratio"]
    if net > 0.3:
        s, st, txt = 8, "good", "恐慌占主导"
    elif net > 0.15:
        s, st, txt = 5, "good", "偏恐慌"
    elif net > 0:
        s, st, txt = 2.5, "warn", "多空混杂"
    else:
        s, st, txt = 0, "bad", "仍在喊多"
    labels = {"x": "X", "mastodon": "Mastodon", "lemmy": "Lemmy"}
    src = social.get("sources") or {}
    parts = "、".join(f"{labels.get(k, k)} {v}" for k, v in src.items())
    note = f"抽样 {social['n']} 条"
    if parts:
        note += f"（{parts}）"
    note += f"：恐慌 {social['panic']} / 贪婪 {social['greed']}"
    return _item("social", "社交情绪", net, txt, s, 8, st, note)


# ---------------- 第 4 层：资金增量 ----------------

def _chg_over(rows, days):
    if not rows or len(rows) < 2:
        return None
    last_ts, last_val = rows[-1]
    target = last_ts - days * 86400
    base = None
    for ts, val in rows:
        if ts <= target:
            base = val
        else:
            break
    if base is None:
        base = rows[0][1]
    if not base:
        return None
    return (last_val / base - 1) * 100


def item_stable_30d(stables):
    chg = _chg_over(stables, 30)
    if chg is None:
        return _na("stable_30d", "稳定币 30 日", "无数据")
    cur = stables[-1][1] / 1e9
    # 原满分 8，让 2 分给 ETF（层内腾挪，资金层总额不变）
    if chg > 3:
        s, st = 6, "good"
    elif chg > 1:
        s, st = 4.5, "good"
    elif chg > 0:
        s, st = 2.25, "warn"
    elif chg > -1:
        s, st = 1.25, "warn"
    else:
        s, st = 0, "bad"
    return _item("stable_30d", "稳定币 30 日", chg, f"{chg:+.2f}%", s, 6, st,
                 f"总市值 ${cur:.0f}B。稳定币是场内弹药，缩水说明没有增量资金")


def item_stable_7d(stables):
    chg = _chg_over(stables, 7)
    if chg is None:
        return _na("stable_7d", "稳定币 7 日", "无数据")
    if chg > 0.3:
        s, st = 3, "good"
    elif chg > 0:
        s, st = 1.5, "warn"
    else:
        s, st = 0, "bad"
    return _item("stable_7d", "稳定币 7 日", chg, f"{chg:+.2f}%", s, 3, st,
                 "看边际变化：最近一周有没有新钱进来")


def item_vol_trend(daily):
    if not daily or len(daily) < 60:
        return _na("vol_trend", "成交额趋势", "日线不足 60 根")
    recent = sum(k[6] for k in daily[-7:]) / 7
    base = sum(k[6] for k in daily[-37:-7]) / 30
    if not base:
        return _na("vol_trend", "成交额趋势", "基准为 0")
    r = recent / base
    if r < 0.5:
        s, st, txt = 3, "good", "成交额枯竭"
    elif r < 0.75:
        s, st, txt = 2, "good", "成交额萎缩"
    elif r < 1.3:
        s, st, txt = 1, "warn", "成交额正常"
    else:
        s, st, txt = 0, "bad", "成交额放大 · 还在博弈"
    return _item("vol_trend", "成交额趋势", r, txt, s, 3, st,
                 f"近 7 日均额是前 30 日的 {r:.2f} 倍")


def _etf_item(key, label, rows, bands):
    """ETF 净流打分：5 日滚动累计（百万美元）+ 边际方向。

    bands 是 [(下界, 分数, 状态, 短标签), ...]，必须按下界降序排。
    ETF 是 T+1 披露、周末无数据，看单日会被噪音骗，所以看 5 日累计。
    最新一日方向与累计方向相反时，在 note 里标注边际转向，但不额外加分
    （避免在同一份数据上叠加两次信号）。
    """
    w = config.ETF_WINDOW_DAYS
    if not rows or len(rows) < w:
        return _na(key, label, "ETF 数据不足")
    window = rows[-w:]
    total = sum(v for _, v in window)          # 近 5 日累计，百万美元
    score, st, txt = bands[-1][1:]             # 默认最低档
    for lower, s, status, text in bands:       # 降序找第一个命中的档
        if total > lower:
            score, st, txt = s, status, text
            break
    latest_day, latest = window[-1]
    streak = 0                                  # 连续同向天数
    for _, v in reversed(rows):
        if (v > 0) == (latest > 0):
            streak += 1
        else:
            break
    tag = f"{total / 1000:+.2f}B" if abs(total) >= 1000 else f"{total:+.0f}M"
    # 主数字显示「单日」——和 CoinGlass / Farside 卡片口径一致，一眼能对上。
    # 5 日累计只用于打分（过滤 T+1 和周末噪音），放在 note 里说明，不再抢主位，
    # 否则用户会把「近 5 日累计 -256M」误当成单日数、以为抓错了。
    day_tag = f"{latest / 1000:+.2f}B" if abs(latest) >= 1000 else f"{latest:+.1f}M"
    note = (f"{latest_day} 当日 {day_tag}（连续 {streak} 日{'流入' if latest > 0 else '流出'}）"
            f"；评分看近 {w} 日累计 {tag}")
    if (total > 0) != (latest > 0):
        note += " · 边际转向" if latest > 0 else " · 流入放缓"
    return _item(key, label, latest, f"{day_tag}（当日）", score, 3, st, note)


def item_etf_btc(etf):
    rows = (etf or {}).get("bitcoin")
    # 阈值（百万美元）：BTC ETF 体量大，单日常几百 M
    bands = [
        (500,   3,   "good", "持续大幅流入"),
        (100,   2,   "good", "净流入"),
        (-100,  1,   "warn", "基本平衡"),
        (-500,  0.5, "bad",  "净流出"),
        (-1e12, 0,   "bad",  "大幅流出"),
    ]
    return _etf_item("etf_btc", "BTC ETF", rows, bands)


def item_etf_eth(etf):
    rows = (etf or {}).get("ethereum")
    # ETH ETF 体量约为 BTC 的 1/3，阈值按比例缩小
    bands = [
        (200,   3,   "good", "持续大幅流入"),
        (40,    2,   "good", "净流入"),
        (-40,   1,   "warn", "基本平衡"),
        (-200,  0.5, "bad",  "净流出"),
        (-1e12, 0,   "bad",  "大幅流出"),
    ]
    return _etf_item("etf_eth", "ETH ETF", rows, bands)


# ---------------- 第 5 层：宏观 ----------------

def item_macro_stance():
    stance = (config.MACRO_STANCE or "hold").lower()
    # 满分 10 → 6，让 4 分给美元指数（层内腾挪，宏观层总额仍 10）
    table = {
        "cut": (6, "good", "预期宽松 · 逆风转顺风"),
        "hold": (3, "warn", "中性观望"),
        "hike": (0, "bad", "预期收紧"),
    }
    s, st, txt = table.get(stance, table["hold"])
    return _item("macro_stance", "政策方向", None, txt, s, 6, st,
                 f"config.MACRO_STANCE = {stance}（人工填写，宏观无法用免费接口稳定获取）")


def item_dxy(dxy):
    """美元指数打分：强美元抽走流动性、压制风险资产，所以越高分越低。

    按绝对值分档（不按 52 周分位分档）——备源 TradingView 没有 52 周高低字段，
    用绝对值才能保证两源口径一致、缺字段时分数可比。年内位置只写进 note 佐证。
    """
    if not dxy or dxy.get("value") is None:
        return _na("dxy", "美元指数", "CNBC / TradingView 双源均未取到")
    v = dxy["value"]
    if v <= 95:
        s, st, txt = 4, "good", "极弱美元"
    elif v <= 100:
        s, st, txt = 3, "good", "弱美元"
    elif v <= 104:
        s, st, txt = 2, "warn", "中性"
    elif v <= 108:
        s, st, txt = 1, "warn", "强美元"
    else:
        s, st, txt = 0, "bad", "极强美元"

    note = f"DXY {v:.2f}（{txt}）"
    hi, lo = dxy.get("yr_hi") or 0, dxy.get("yr_lo") or 0
    if hi > lo:
        pos = (v - lo) / (hi - lo) * 100
        note += f"，处年内区间 {lo:.1f}–{hi:.1f} 的 {pos:.0f}% 分位"
    if dxy.get("change_pct") is not None:
        note += f"，当日 {dxy['change_pct']:+.2f}%"
    src = dxy.get("source", "?")
    if dxy.get("spread") is not None:
        tag = "一致" if dxy.get("agree") else "偏差偏大"
        note += f"；双源 {src} 主 / {dxy.get('sources')}（差 {dxy['spread']}，{tag}）"
    else:
        note += f"；单源 {src}"
    return _item("dxy", "美元指数", v, f"{v:.2f} · {txt}", s, 4, st, note)


# ---------------- 组装 ----------------

def build_layers(raw):
    ticker = raw.get("ticker")
    oi = raw.get("oi")
    fng = raw.get("fng")
    stables = raw.get("stables")

    layers = []

    items = [
        item_oi_quadrant(ticker, oi),
        item_funding(raw.get("funding_hist"), raw.get("funding")),
        item_ls_ratio(raw.get("ls")),
        item_volume(raw.get("daily"), ticker),
    ]
    # ETH 混进同一总分：三项成对腾挪，层总额恒 40（详见 leverage_with_eth）
    items = leverage_with_eth(items, raw)
    layers.append(_layer("leverage", "杠杆出清", items,
                         "加密底部几乎都是杠杆被清完才出现的。这层是唯一无法靠情绪伪装的。"))

    items = [
        item_drawdown(ticker, raw.get("ath")),
        item_ma200w(ticker, raw.get("weekly")),
        item_volatility(raw.get("daily")),
    ]
    layers.append(_layer("valuation", "估值位置", items,
                         "回答便宜不便宜，不回答什么时候涨。可以连续几个月都很便宜。"))

    items = [
        item_fng(fng),
        item_fng_streak(fng, raw.get("daily"), ticker),
        item_social(raw.get("social")),
    ]
    layers.append(_layer("sentiment", "情绪钝化", items,
                         "情绪要反着看，而且看边际变化。极端恐惧能持续两个月。"))

    items = [
        item_stable_30d(stables),
        item_stable_7d(stables),
        item_vol_trend(raw.get("daily")),
        item_etf_btc(raw.get("etf")),
        item_etf_eth(raw.get("etf")),
    ]
    layers.append(_layer("capital", "资金增量", items,
                         "谁在真金白银买：稳定币是场内弹药，现货 ETF 是场外入口。"))

    items = [item_macro_stance(), item_dxy(raw.get("dxy"))]
    layers.append(_layer("macro", "宏观环境", items,
                         "决定跌多久，不决定跌多深。权重故意压低。"))

    return layers


def _layer(key, label, items, desc):
    score = sum(i["score"] for i in items)
    max_score = sum(i["max"] for i in items)
    if max_score == 0:
        pct = 0.0
    else:
        pct = score / max_score * 100
    return {
        "key": key,
        "label": label,
        "weight": config.WEIGHTS.get(key, 0),
        "score": round(score, 2),
        "max": round(max_score, 2),
        "pct": round(pct, 1),
        "status": "good" if pct >= 70 else ("warn" if pct >= 40 else "bad"),
        "desc": desc,
        "items": items,
    }


def check_veto(raw, ticker):
    """否决闸门：机制性破坏时，所有估值分位失效。"""
    checks = []
    reasons = []

    pegs = raw.get("pegs")
    depegged = []
    if pegs:
        for name, price in pegs.items():
            ok = price >= config.VETO_STABLECOIN_DEPEG
            checks.append({
                "name": f"{name} 锚定",
                "value": f"{price:.4f}",
                "ok": ok,
            })
            if not ok:
                depegged.append(f"{name} 报 {price:.4f}")
    else:
        checks.append({"name": "稳定币锚定", "value": "无数据", "ok": None})

    if depegged:
        reasons.append("稳定币脱锚：" + "、".join(depegged))

    if ticker and ticker["chg24"] <= config.VETO_CRASH_24H:
        checks.append({
            "name": "单日跌幅",
            "value": f"{ticker['chg24']:.1f}%",
            "ok": False,
        })
        reasons.append(f"单日跌 {ticker['chg24']:.1f}%，需人工确认是否机制性事件")
    elif ticker:
        checks.append({"name": "单日跌幅", "value": f"{ticker['chg24']:.1f}%", "ok": True})

    return {
        "triggered": bool(reasons),
        "reasons": reasons,
        "checks": checks,
        "note": ("叙事型下跌：机制没坏，估值指标仍有效，但情绪会被放大"
                 if not reasons else "存在机制性风险，历史分位全部失效，不要用这套分数抄底"),
    }


def verdict_for(total, veto):
    if veto["triggered"]:
        return "机制性风险", "有否决项触发，暂停使用分数，先人工核实", "bad"
    for floor, name, note, level in config.VERDICTS:
        if total >= floor:
            return name, note, level
    return "不动", "抄底条件不成立", "bad"


def evaluate(raw):
    layers = build_layers(raw)
    ticker = raw.get("ticker")
    veto = check_veto(raw, ticker)

    score = sum(l["score"] for l in layers)
    max_score = sum(l["max"] for l in layers)
    total = round(score / max_score * 100, 1) if max_score else 0.0

    name, note, level = verdict_for(total, veto)

    # ETH 价格仅用于页面展示，不参与打分（ETH 的杠杆信号已在杠杆层计入）。
    # 关闭 ETH_ENABLED 或接口挂掉时 eth_ticker 缺失 → 返回 None，前端自动隐藏。
    eth_ticker = raw.get("eth_ticker")

    return {
        "ts": raw.get("collected_at"),
        "iso": raw.get("collected_iso"),
        "symbol": config.SYMBOL,
        "price": ticker["price"] if ticker else None,
        "chg24": ticker["chg24"] if ticker else None,
        "eth_symbol": config.ETH_SYMBOL if eth_ticker else None,
        "eth_price": eth_ticker["price"] if eth_ticker else None,
        "eth_chg24": eth_ticker["chg24"] if eth_ticker else None,
        "total": total,
        "score_raw": round(score, 2),
        "max_raw": round(max_score, 2),
        "verdict": name,
        "verdict_note": note,
        "verdict_level": level,
        "veto": veto,
        "layers": layers,
    }
