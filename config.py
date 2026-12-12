#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置中心。调权重、阈值、端口都改这里，别去改业务代码。"""

from pathlib import Path
import os

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
WEB = BASE / "web"
# RADAR_DB 可覆盖库路径，方便拿临时库做回归测试
DB = Path(os.environ.get("RADAR_DB") or (DATA / "radar.db"))

# ---------- 服务 ----------
# 0.0.0.0 = 监听所有网卡，同一局域网内的手机/别的电脑也能打开。
# 只想自己看就改回 "127.0.0.1"。
HOST = "0.0.0.0"
PORT = 9811

# 写操作（采集 / 增删改地址 / 切开关）的闸门，分三档：
#   TRUST_LAN   = True  → 本机 + 同一局域网的私网地址（手机连同一个 WiFi）都能写，默认开
#   REMOTE_WRITE = True → 连公网 IP 也能写（看板没有鉴权，除非做了内网穿透否则别开）
# 判定只看 TCP 源地址，不认 X-Forwarded-For（可以被随便伪造）。
TRUST_LAN = True
REMOTE_WRITE = False

# ---------- 标的 ----------
SYMBOL = "BTCUSDT"
# ETH 作为辅助信号混进同一个总分：杠杆层内按此比例腾挪给 ETH 镜像指标。
# 每个镜像项都是「BTC 占 1-ratio、ETH 占 ratio」，所以层总额恒等于原值（数学保证），
# 分档语义也不变。调这个数就能改 ETH 话语权，不用动代码。
# 关闭后 BTC 各项恢复原满分、ETH 项不参与，总分口径与改动前一致。
ETH_ENABLED = True
ETH_SYMBOL = "ETHUSDT"
ETH_WEIGHT_RATIO = 0.30     # ETH 在杠杆镜像项里占 30%，BTC 留 70%

# ---------- 数据源 ----------
SPOT = "https://api.binance.com"
# 现货备用镜像：api.binance.com 偶发 502/SSL EOF 时自动切换。
# data-api.binance.vision 是币安官方公开行情域名，只读、无 key、无需鉴权。
SPOT_FALLBACK = "https://data-api.binance.vision"
FAPI = "https://fapi.binance.com"
FNG = "https://api.alternative.me/fng/"
LLAMA = "https://stablecoins.llama.fi"
GECKO = "https://api.coingecko.com/api/v3"
# ETF 净流入/流出：Coinucation 免费无 key 只读接口（数据来自 The Block 汇总的发行人申赎）
# 实测 2026-12-08：BTC 728 天 / ETH 596 天历史，最新到 12-04，与 Farside 口径一致
COINUCATION = "https://coinucation.com"
HTTP_TIMEOUT = 20
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# ---------- 五层权重（合计 100）----------
# 杠杆层给 40：加密底部几乎都是杠杆清算画出来的，这层也最难造假。
# 宏观只给 10：它能解释"跌多久"，但不能解释"跌没跌完"，权重给高了会变成宏观择时。
WEIGHTS = {
    "leverage": 40,
    "valuation": 15,
    "sentiment": 17,
    "capital": 18,
    "macro": 10,
}

# ---------- 分档 ----------
# 分数 -> 动作建议。改这里就能改看板结论。
VERDICTS = [
    (75, "右侧确认", "结构修复且多因子共振，可分批建仓", "good"),
    (60, "左侧偏多", "低估区且杠杆开始出清，小仓试探", "info"),
    (45, "谨慎分批", "多数维度偏冷，但要留子弹给二次探底", "warn"),
    (30, "观察", "有零星信号，不足以建仓", "warn"),
    (0,  "不动", "抄底条件不成立，宁可错过", "bad"),
]

# ---------- 否决闸门 ----------
VETO_STABLECOIN_DEPEG = 0.975   # USDC/FDUSD 相对 USDT 跌破此值视为脱锚
VETO_CRASH_24H = -20.0          # 单日跌幅超过此值触发「机制性破坏」复核

# ---------- 宏观立场（人工填）----------
# 政策方向无法用免费接口稳定拿到，与其编数据不如让人填。
# hike=预期收紧 / hold=中性观望 / cut=预期宽松
MACRO_STANCE = "hike"

# ---------- 美元指数 DXY（双源交叉校验）----------
# 2026-12-09 实测：Yahoo/stooq/新浪/东财/FRED/TwelveData/Investing 全挂，
# 只剩 CNBC 与 TradingView 两个免费无 key 接口可用，且读数一致（104.695 vs 104.697）。
# 主源 CNBC 字段全（含 52 周高低），备源 TradingView 用于交叉校验；任一成功即出数。
DXY_ENABLED = True
DXY_CNBC = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
            "?symbols=.DXY&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json")
DXY_TV = "https://scanner.tradingview.com/global/scan"

# ---------- 舆情 ----------
# 主源：Sorsa API 的 X 搜索（真推文），需要 key。
# 兜底：Mastodon + Lemmy 公开只读接口，无 key。
# 优先级：Sorsa 成功就只用 Sorsa；没 key 或失败自动降级到兜底源。
#
# 历史：twitterapi.io 的 key 自 2026-12-05 起返回 402 Payment Required。
# 旧函数 twitter_sentiment() 保留但关闭，且 collect_all 不调它。
# 注意：本项目的 key 绝不读 wallet-board/xnews.json，两边互不影响。
TWITTER_ENABLED = False
TWITTER_QUERY = "($BTC OR #Bitcoin) lang:en -filter:retweets"
TWITTER_MAX = 100

# Sorsa：注册送 100 次永久免费请求（无需绑卡），20 req/s，每页 20 条。
# key 两种给法，任选其一：
#   1) 环境变量 SORSA_API_KEY
#   2) 文件 data/sorsa.json，内容 {"apiKey": "..."}（建议 chmod 600）
SORSA_ENABLED = True
SORSA_ENDPOINT = "https://api.sorsa.io/v3/search-tweets"
SORSA_KEY_FILE = DATA / "sorsa.json"
SORSA_QUERY = "(bitcoin OR $BTC OR #Bitcoin) lang:en -filter:retweets"
SORSA_ORDER = "latest"          # 情绪要即时，不用 popular
SORSA_PAGES = 1                 # 每页 20 条；100 次免费够每小时一次跑 4 天

SOCIAL_ENABLED = True
MASTODON_INSTANCE = "https://mastodon.social"
MASTODON_TAG = "bitcoin"
MASTODON_LIMIT = 40          # 服务端硬上限就是 40，写 100 也只返回 40
LEMMY_INSTANCE = "https://lemmy.world"
LEMMY_QUERY = "bitcoin"
LEMMY_LIMIT = 50
SOCIAL_MAX_TEXT = 600        # 单条截断，避免长文把整条算成恐慌/贪婪

# ---------- ETF 资金流 ----------
# BTC/ETH 现货 ETF 每日净流（百万美元），T+1 披露、周末无数据。
# 打分看 5 日滚动累计，避免单日噪音；数据源挂了则该指标标 na。
ETF_WINDOW_DAYS = 5

# ---------- 采集节奏 ----------
# loop 模式（独立常驻进程）默认 1 小时；server 主进程里的 daemon 线程默认半小时。
# 两者互不影响：radar.py loop 不起 server，server 也不会启动 loop。
COLLECT_INTERVAL_SEC = 3600   # loop 模式默认 1 小时
try:
    AUTO_COLLECT_INTERVAL_SEC = int(os.environ.get("AUTO_COLLECT_INTERVAL_SEC") or 1800)
except (TypeError, ValueError):
    AUTO_COLLECT_INTERVAL_SEC = 1800

# ---------- CoinGlass ETF 补录（每天定时）----------
# Coinucation 有 T+1 延迟，CoinGlass 网页更新更快，所以每天定时补录一次最新单日净流，
# 写进 data/etf_coinglass.json（sources.etf_flows 会合并去重）。
# 由 server.py 里的 daemon 线程按本地时间触发，随主进程启停。
COINGLASS_SYNC_ENABLED = True
COINGLASS_SYNC_HOUR = 12          # 本地时间几点补录
COINGLASS_SYNC_MINUTE = 0
COINGLASS_SYNC_RETRY = 3          # 失败后再试几次（总共 1+3 次）
COINGLASS_SYNC_RETRY_GAP_SEC = 120  # 相邻重试间隔
COINGLASS_SYNC_TIMEOUT = 45       # 单次抓取的页面等待秒数（Chrome 渲染慢，给足）

# ---------- 稳定币价格播报（每半小时）----------
# 四个标的：USDGO 在 Bitget 独家，其余三个在 Binance 现货。
# 用 API 直连拿最新成交价 + 24h 涨跌/高低/成交额，不做网页抓取。
BITGET_SPOT = "https://api.bitget.com"
STABLE_SYMBOLS = [
    {"symbol": "USDGOUSDT", "exchange": "Bitget",  "label": "USDGO/USDT"},
    {"symbol": "UUSDT",     "exchange": "Binance", "label": "U/USDT"},
    {"symbol": "USDCUSDT",  "exchange": "Binance", "label": "USDC/USDT"},
    {"symbol": "USD1USDT",  "exchange": "Binance", "label": "USD1/USDT"},
]
# 后台脚本默认 30 分钟一轮；可用 STABLE_INTERVAL_SEC 环境变量覆盖（测试时调短）
try:
    STABLE_INTERVAL_SEC = int(os.environ.get("STABLE_INTERVAL_SEC") or 1800)
except (TypeError, ValueError):
    STABLE_INTERVAL_SEC = 1800
# 稳定币定时监控开关：页面可切换，状态落 data/stable_watch.json，重启后保持。
# 关掉只停「定时采集+QQ推送」，手动「采集一次」仍可用。
STABLE_WATCH_FILE = DATA / "stable_watch.json"
STABLE_WATCH_DEFAULT = True

# ---------- 其他 ----------
OI_HIST_LIMIT = 30
STABLE_HIST_DAYS = 60
