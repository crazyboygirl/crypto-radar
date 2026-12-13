# 底部雷达 · Bottom Radar

用五层指标判断「币圈现在能不能抄底」的本地看板。纯 Python 标准库 + 单文件前端。
**零第三方依赖**（唯一例外：`币圈监控` 的地址表用 `pymysql` 连 MySQL，延迟导入，没装不影响雷达功能）。

**它不会告诉你买点，它的主要作用是在你最想买的时候拦住你。**

2026-12-04 实测：恐惧贪婪 6、BTC 距 ATH -58%、200 周线下方 22%，三个"抄底指标"全亮；但 OI 逆势 +20%、账户多空比 4.21（80% 账户在做多）、稳定币一周净赎回 → 综合 26 分，结论「不动」。当天 BTC 又跌了 14%。

---

## 快速开始

```bash
cd ~/zzywork/crypto-bottom-radar

./start.sh                  # 起看板 + 后台采一轮（端口 9811）
python3 radar.py collect    # 只采一轮，终端打印分数
python3 radar.py show       # 看上次结果明细
python3 coinglass_etf.py --collect   # 从 CoinGlass 网页补最新 ETF，再采一轮（手动；服务在内时每天 12:00 会自动补）
python3 radar.py serve      # 只看板，不采集
python3 radar.py loop -i 3600   # 常驻，每小时采一次
python3 radar.py stable         # 抓一轮稳定币价格（USDGO/U/USDC/USD1）
python3 radar.py stable-loop    # 常驻，每半小时抓一次稳定币价格
```

打开 http://127.0.0.1:9811

端口在 `config.py` 的 `PORT` 改，或启动时 `--port` 覆盖。

服务默认监听 `0.0.0.0`，**同一个 WiFi 下的手机、平板、别的电脑也能打开**，地址见下一节。

---

## 局域网访问

启动时终端会直接打印两个地址：

```
底部雷达看板: http://127.0.0.1:9811
局域网访问:   http://192.168.3.8:9811
```

手机连同一个 WiFi，浏览器输入第二个地址即可，**采集 / 新增 / 修改 / 删除都能在手机上直接操作**。三点注意：

- **首次启动 macOS 可能弹防火墙提示，必须选「允许」**，否则局域网连不上（只选"拒绝"过的话，去「系统设置 → 网络 → 防火墙 → 选项」里把 Python 加回来）。
- **写权限按来源地址分三档**（`server._can_write`，只看 TCP 源地址，不认 `X-Forwarded-For`——那个头能随便伪造）：
  1. **本机** 127.0.0.1 / ::1 → 可写；
  2. **同一局域网** 私网地址（192.168.x / 10.x / 172.16-31.x、169.254.x、IPv6 fe80:: / fc00::、以及 `::ffff:` 映射形式）→ 可写，
     由 `config.TRUST_LAN = True` 控制，手机就是走这一档；
  3. **公网 IP**（含内网穿透）→ 只读，要放开才改 `config.REMOTE_WRITE = True`。
  判定工具函数都在 `server.py`：`_is_local` / `_is_lan` / `_can_write`。只读时页面顶部会显示一条红色提示条说明原因，
  不会出现"按钮点了没反应"——手机端侧栏状态灯本来就隐藏，没这条横幅用户根本不知道是被拦了。
- **不要做端口映射到公网。** 没有登录、没有 token，暴露出去等于把持仓判断公开。

> 2026-12-13 之前的行为：写操作只认 127.0.0.1，手机连同一个 WiFi 点采集/添加一律 403，按钮还只是变灰，
> 表现就是「手机上所有功能都用不了」。

想恢复成只给本机用，把 `config.HOST` 改回 `"127.0.0.1"`，或启动时 `--host 127.0.0.1`。

IP 变了一般是路由器重新分配了地址，重开服务看新打印的地址；想固定就在路由器里给这台机绑 MAC。

## 手机浏览器适配

`web/index.html` 只有一个断点体系：`≤900px` 收窄布局，`≤700px` 做手机专门适配（**只改前端，刷新即生效**）。

- **顶部导航**：≤700px 时品牌独占一行，三个导航项等分一行铺满，不再需要横向刨；
  ≤900px 时侧栏已折成顶部横条，`.side-foot` 状态灯会隐藏 —— 所以只读状态改由顶部的红色提示条 `#roBanner` 承担。
- **不允许 iOS 聚焦缩放**：`input/select/textarea{font-size:16px}`。iOS Safari 在字号 <16px 的输入框上聚焦会强制放大整页，
  放大后点哪儿都像点偏了，这是"手机上点不了"的常见假象之一。
- **触控目标**：按钮 `min-height:40px`（小号 32px）、`touch-action:manipulation` 去掉 300ms 双击缩放延迟；
  弹窗 `.mask` 在手机上改成底部抽屉（`align-items:flex-end`，最大高 88vh 可滚），拇指够得着，`env(safe-area-inset-bottom)` 避开 Home 条。
- **表格横滑**：两个表都是 `min-width:900px` 放在 `.wtable-wrap{overflow-x:auto}` 里，手机上左右滑；
  上方常驻一行 `.swipe` 提示「← 左右滑动表格可看全部列 →」，否则用户以为列被删了。
- **横向滚动容器不许抢纵向手势**（「横滑之后再竖滑不灵敏」的根因）：三处一起改，缺一不可——
  ① 去掉 `-webkit-overflow-scrolling:touch`：iOS 会因此给它建一个独立滚动层，横滑过一次后，
     下一笔竖向手势要先被这层判方向，表现就是"竖滑要缓一下"；iOS 13+ / Android 本来就默认惯性滚动；
  ② `overflow-y:hidden`：只写 `overflow-x` 时另一方向计算值是 `auto`，容器变成双向滚动容器，
     纵滑手势会被它先吃一口；
  ③ 手机上 `touch-action:manipulation`（= `pan-x pan-y pinch-zoom`）：两个方向都放行，由浏览器按
     首帧主轴判定——横滑归容器、竖滑因为容器 `overflow-y:hidden` 无可滚距离而立刻沿滚动链交给页面。
     **绝对不能写成 `pan-x pinch-zoom`**：`pan-x` 是"禁止竖向平移"，浏览器会连滚动链一起断掉，
     手指在表格上一竖滑就完全没反应（表格几乎铺满整屏，感觉就是"整页滑不动"）。
  另外固定列右缘**不要放扩散阴影和半透明渐变伪元素**：50 行 × 每次横滑都要重绘一遍，
  手机上就是"滑一下卡一下"。分界只留 1px 实线。
- **概览卡片**：`.astats` 在手机上固定两列（2×2 + 链分布整行）。
- **脚本报错不再静默**：`window.onerror` / `unhandledrejection` 会把错误直接顶到 `#roBanner`。
  手机上只要 JS 抛一次错，后面的 `addEventListener` 就全没绑上，表现同样是「所有按钮都点不动」——
  这条横幅能立刻区分「被服务端拦了」和「脚本挂了」。

**验证手法**（headless Chrome 有 500px 最小窗口宽，直接 `--window-size=390` 量不到真机宽度）：
起一个同源的 `web/_probe390.html`，里面放一个 `width:390px` 的 iframe 指向 `/#alpha`，等 2.5s 后在同源 iframe 里
遍历所有 `button/input/select/.nav-item`，用 `elementFromPoint` 比对中心点命中谁 —— 能查出浮层遮挡（BLOCKED）、
`disabled` 状态、`scrollWidth > clientWidth` 的横向溢出，还能真的 `.click()` 一遍验证事件是否绑上。临时文件用完即删。

**手势类问题不能用 CDP 合成触摸下结论**：`Input.dispatchTouchEvent` 直接把滚动指令喂给合成器，
**绕过 `touch-action` 的手势仲裁**——把 `touch-action` 设成 `pan-x`（竖向本该被锁死）实测竖滑照样滚 500px。
所以上一版「本地测过三步都正常、上手机却整页滑不动」就是这么漏掉的：
合成触摸只能验「布局/尺寸/横向位移」，`touch-action`、`overscroll-behavior` 这类仲裁规则必须真机确认。

---

## 目录

```
crypto-bottom-radar/
├── config.py       权重、阈值、端口、宏观立场 —— 调参只改这里
├── sources.py      数据采集，每个源失败返回 (None, 原因)，永不抛异常
├── indicators.py   18 个指标（含 ETH 镜像 3 项）+ 五层打分 + 否决闸门
├── store.py        SQLite 快照存取（data/radar.db），含稳定币价格表
├── worker.py       采集→打分→入库 的编排
├── stableprice.py  稳定币行情抓取（Bitget USDGO + Binance U/USDC/USD1）
├── stable_worker.py 稳定币采集编排（单次 / --loop / 采集+QQ推送）
├── qqnotify.py     QQ 推送（复用 web3-monitor 的 pushplus_qq 配置，不存密钥）
├── server.py       HTTP 服务 + JSON API（含 /api/stable）+ 稳定币/CoinGlass 定时后台线程
├── radar.py        命令行入口
├── coinglass_etf.py CoinGlass 网页 ETF 抓取（Chrome headless + CDP，无 key）
├── start.sh        一键启动
├── watchlist.py    币圈监控地址表读写（MySQL crypto_radar.monitor_addresses，pymysql 延迟导入）
├── onchain.py      链上转账抓取 + 估值 + 对手方分类 + 多/空判定（公共 RPC，无 key）
├── walletflow.py   资金流存储与聚合（MySQL crypto_radar.wallet_transfer / wallet_watch_config）
├── alphaairdrop.py 币安 Alpha 空投表读写（MySQL crypto_radar.alpha_airdrop，含增量/全量采集、盲盒按币拆行、CSV 导入导出）
├── web/index.html  看板（原生 JS + Canvas，左侧导航：币圈雷达〔底部雷达/数字货币〕+ 币圈监控〔地址表 CRUD + 地址资金流详情页〕+ Alpha 历史〔空投期次〕）
└── data/           radar.db、cache/、alpha_airdrop_contracts.csv（Alpha 历史快照，已冻结：采集不再回写）
```

---

## 五层指标与口径

权重合计 100。缺数据的指标 `max=0`，**不占分母**，所以缺数据只会降低置信度，不会把总分拉低。

### 第 1 层 · 杠杆出清（40 分）

加密底部几乎都是杠杆被清完才出现的，这层也最难靠情绪伪装。

| 指标 | 满分 | 判定 |
|---|---|---|
| 杠杆四象限 | 20（ETH 开时 14） | 价跌+OI降=20（多头出清）／价涨+OI升=16（新钱进场）／价涨+OI降=8（空头回补）／**价跌+OI升=0（接刀加杠杆）** |
| 资金费率 | 8（ETH 开时 5.6） | 3 期均值 < -0.01%/8h → 8；<0 → 6；<0.01% → 3；≥0.01% → 0 |
| 账户多空比 | 8（ETH 开时 5.6） | <1.0 → 8；<1.5 → 6；<2.5 → 3；<3.5 → 1；**>3.5 → 0** |
| 量能结构 | 4 | 放量上涨 4／放量下跌 3（投降式抛售）／缩量上涨 2／缩量下跌 1 |
| **ETH 杠杆四象限**（镜像） | 6 | 与 BTC 四象限同一套分档，喂 ETHUSDT 的价+OI，按比例缩放 |
| **ETH 资金费率**（镜像） | 2.4 | 同一套分档，喂 ETHUSDT 费率 |
| **ETH 多空比**（镜像） | 2.4 | 同一套分档，喂 ETHUSDT 账户比 |

四象限是最核心的一条。**价格跌而 OI 在涨，说明新多头正在接刀，这时候抄底等于给别人的止损单当对手盘。**

**ETH 混进同一总分**（2026-12-11）：不是另起一套 ETH 评分，而是把 ETH 的杠杆信号作为「第二面镜子」塞进杠杆层，
和 BTC 同名项**成对腾挪**——每项 BTC 占 `1-ratio`、ETH 占 `ratio`（默认 `ETH_WEIGHT_RATIO=0.30`，即 BTC 70% / ETH 30%）。
关键点：

- **层总额恒 40、五层总权重恒 100**。腾挪按每个子项配对进行：ETH 某项没出数，对应 BTC 项就保留满分，
  绝不会出现「BTC 缩了分母、ETH 又不占分母」导致分数虚高。已穷举 32 种 ETH 数据缺失组合验证。
- **分档语义不变**：ETH 镜像直接复用 BTC 的判定函数（同样是价跌+OI降=多头出清等），只是喂 ETH 数据、分数按满分缩放。
- **ETH 全挂自动回退**：ETH 三项数据源都失败时，BTC 恢复原满分，总分口径与 ETH 功能关闭时完全一致。
- 数据源：币安合约 `ETHUSDT` 的 ticker/OI/费率/多空比，免费无 key。关掉只需 `config.ETH_ENABLED = False`。
- 只混杠杆层，不混估值/情绪/资金/宏观——那几层要么是全球性的（恐贪、稳定币、DXY），要么已有 ETH ETF 项（资金层）。

### 第 2 层 · 估值位置（15 分）

回答"便宜不便宜"，不回答"什么时候涨"。可以连续几个月都很便宜。

| 指标 | 满分 | 判定 |
|---|---|---|
| 距历史高点 | 6 | ≤-80%→6；≤-70%→5；≤-60%→4；≤-50%→2.5；≤-40%→1 |
| 200 周均线偏离 | 6 | ≤-30%→6；≤-20%→5；≤-10%→3；≤0→1.5 |
| 波动率分位 | 3 | 30 日/120 日波动率比 >1.8 → 3（恐慌极值） |

### 第 3 层 · 情绪钝化（17 分）

情绪要反着看，而且看边际变化。**极端恐惧能持续两个月** —— 2026-11 连续 21 天 <20，之后又跌 14%。

| 指标 | 满分 | 判定 |
|---|---|---|
| 恐惧贪婪指数 | 6 | <10→6；<20→4.5；<30→3；<45→1.5 |
| 恐惧持续天数 | 3 | **必须叠价格确认**：连续≥14 天 + 低点已过≥7 天 + 反弹>5% → 3（真钝化）；连续≥14 天但仍在创新低 → 0.5（下跌趋势，不是钝化） |
| 社交情绪 | 8 | 首选 X 搜索（Sorsa），无 key 时降级到 Mastodon + Lemmy；恐慌词占比 − 贪婪词占比：>0.3→8；>0.15→5；>0→2.5；≤0→0 |

这一层踩过的坑写在代码注释里：最初只按"恐惧天数越长分越高"，跑出来连续 21 天给满分，而事实是那 21 天里市场一直创新低。现在强制要求价格不再新低才给分。

**社交源的口径**（2026-12-05 二次调整）：主源改成 **Sorsa API 的 X 搜索**（真推文，`POST /v3/search-tweets`，原生 X 搜索语法，最新排序，每页 20 条）。没配 key 或请求失败时，自动降级到 Mastodon 公共标签时间线（40 条）+ Lemmy 帖子搜索（50 条），两个都是免 key 的公开只读接口。

Sorsa 成功时**只用 X、不混源**（阈值是按单一语料标的，混源会让分数不可比）；兜底源任一成功就出数并记在 `partial`，全挂才标 na。看板指标备注会写明样本来自 X 还是 Mastodon/Lemmy。HTML 正文先剥标签再反转义（反过来会把 `&lt;script&gt;` 解成真标签）；Mastodon 只取英文帖（词表是英文）；跨源按前 160 字符去重。

**配 key**：注册 Sorsa（送 100 次永久免费请求，无需绑卡），二选一：
- 环境变量 `SORSA_API_KEY`（推荐，不落地文件）
- 文件 `data/sorsa.json`，内容 `{"apiKey": "你的key"}`，建议 `chmod 600`

**不碰 wallet-board 的 xnews**：本项目不读 `xnews.json`，不写 xnews 库，两边完全隔离。换源后阈值没动，头几天的分数要当校准期看。

### 第 4 层 · 资金增量（18 分）

谁在真金白银买：稳定币是场内弹药，现货 ETF 是场外入口。没有增量资金，反弹都是存量博弈。

| 指标 | 满分 | 判定 |
|---|---|---|
| 稳定币 30 日 | 6 | >+3%→6；>+1%→4.5；>0→2.25；>-1%→1.25；≤-1%→0 |
| 稳定币 7 日 | 3 | >+0.3%→3；>0→1.5；≤0→0 |
| 成交额趋势 | 3 | 近 7 日/前 30 日 <0.5→3（枯竭=无人问津）；<0.75→2；<1.3→1；≥1.3→0 |
| **BTC ETF 5 日净流** | **3** | 近 5 日累计（百万美元）>+500→3；>+100→2；>-100→1；>-500→0.5；≤-500→0 |
| **ETH ETF 5 日净流** | **3** | 同上，阈值按 ETH 体量缩到 1/3：>+200→3；>+40→2；>-40→1；>-200→0.5；≤-200→0 |

**ETF 口径**（2026-12-08 新增）：数据来自 Coinucation 免费无 key 接口（源自 The Block 汇总的发行人申赎），BTC 728 天 / ETH 596 天历史，与 Farside 口径交叉验证一致（12-04 BTC −5.357 亿完全对上）。**看 5 日滚动累计而非单日**——ETF 是 T+1 披露、周末无数据，单日噪音太大。最新一日方向与累计相反时备注「边际转向」，但不额外加分（同一份数据不叠加两次信号）。数据源挂了该项标 na，不占分母。层内分数从原三项腾出 6 分给 ETF，**资金层总额仍 18、五层总权重仍 100**。

**Coinglass 补录**（2026-12-09）：CoinGlass 官方 API 需要 Hobbyist key（无 key 返回 `401 API key missing`），但网页会早于 Coinucation 一个交易日。`data/etf_coinglass.json` 可补录网页已披露、Coinucation 还没更新的日期（`total_usd` 单位美元），`etf_flows()` 按日期合并去重；Coinucation 后续更新同日会自动覆盖。补录只解决时效，不改变打分口径。

### 第 5 层 · 宏观环境（10 分）

决定跌多久，不决定跌多深，所以权重故意压低。

| 指标 | 满分 | 判定 |
|---|---|---|
| 政策方向 | 6 | **人工填** `config.MACRO_STANCE`：cut=6 / hold=3 / hike=0 |
| 美元指数 | 4 | DXY ≤95→4（极弱美元）／≤100→3／≤104→2／≤108→1（强美元）／>108→0（极强美元） |

政策方向无法用免费接口稳定拿到，仍由人工填（刻意设计）。美元指数 2026-12-09 起接入：宏观层内从政策方向腾出 4 分给它，**层总额仍 10、五层总权重仍 100**。强美元抽走流动性、压制风险资产，所以 DXY 越高分越低。看板 note 会写明年内分位、当日涨跌、双源读数与偏差。

### 否决闸门（不计分，一票否决）

- 稳定币相对 USDT 跌破 0.975（USDC/FDUSD/TUSD）
- 单日跌幅 ≤ -20%

任一条触发，所有历史估值分位失效（分母已经失去意义）。2022 年 LUNA 和 FTX 那两轮，所有"MVRV 到 0 了快抄"的模型都归零在这上面。

### 结论分档

| 分数 | 结论 |
|---|---|
| ≥75 | 右侧确认 · 可分批建仓 |
| 60–75 | 左侧偏多 · 小仓试探 |
| 45–60 | 谨慎分批 · 留子弹给二次探底 |
| 30–45 | 观察 |
| <30 | 不动 · 宁可错过 |

---

## 数据源

| 源 | 用途 | 状态 |
|---|---|---|
| 币安现货 API | 价格、K 线、ATH、成交量 | 免费无需 key；主域名失败自动切 `data-api.binance.vision` 镜像 |
| 币安合约 API | OI、资金费率、多空账户比、主动买卖比（BTC + ETHUSDT 镜像） | 免费无需 key |
| Coinucation | BTC/ETH 现货 ETF 每日净流 | 免费无 key 只读，60 req/min，按 1h 缓存 |
| CoinGlass 网页 | 补录 Coinucation 尚未更新的 ETF 日期 | `coinglass_etf.py`，Chrome headless + CDP，无需 key；官方 API 另需 Hobbyist 订阅 |
| alternative.me | 恐惧贪婪指数 | 免费 |
| DefiLlama | 稳定币总市值 | 免费，按 6h 缓存 |
| CoinGecko | 全局市值、BTC 占比 | 免费，有 30 req/min 限制 |
| CNBC | 美元指数 DXY 主源（含 52 周高低） | 免费无 key；`.DXY` 报价接口 |
| TradingView | 美元指数 DXY 备源，交叉校验 | 免费无 key，`TVC:DXY` scanner |
| Sorsa API | X 搜索，社交情绪主源 | **需 key**，注册送 100 次永久免费，20 req/s，每页 20 条 |
| Mastodon 公共 API | `#bitcoin` 标签时间线，兜底源 | 免费无需 key，单次上限 40 条 |
| Lemmy 公共 API | 帖子搜索，兜底源 | 免费无需 key，默认 50 条 |
| twitterapi.io | 旧社交源 | **已弃用**，key 返回 402；函数保留但 `collect_all` 不再调用 |

社交情绪走 `config.SOCIAL_ENABLED`。Sorsa 的 key 走环境变量 `SORSA_API_KEY` 或 `data/sorsa.json`；查询词、页数在 `config.py` 的 `SORSA_*` 改。兜底源的实例地址、标签、查询词、样本上限也在 `config.py`；Lemmy 实例挂了可以换 `lemmy.ml`。旧 twitterapi.io 相关配置（`TWITTER_*`）只作历史留存，改它不会影响采集，也**不读 xnews 那边的任何文件**。

缺源的处理：`/api/latest` 的 `errors` 字段会列出失败项，看板「数据源」面板标红，该指标 `max=0` 不计分母。社交双源是例外——单个源失败只记在返回值的 `partial` 里，另一个源照常出数，不标 na。

---

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/latest` | 最新快照（含 layers、veto、errors） |
| GET | `/api/history?days=90` | 历史点，每天取最后一次 |
| GET | `/api/health` | 存活检查，含 `local` / `can_write`（前端据此决定采集按钮是否可用） |
| POST | `/api/collect` | 触发一次采集（异步；429=上一轮未完成，403=来源既不是本机也不在局域网） |
| GET | `/api/watchlist` | 监控地址列表。可选 `?q=关键词`（地址/备注/标签模糊匹配，大小写不敏感）、`?focus=1`（只看重点关注）；返回 `rows` / `count` / `total`（全表）/ `matched` / `query` / `focusOnly` / `db` / `can_write` |
| POST | `/api/watchlist` | 新增，JSON `{address, remark, tag, status, focused}`；409=地址重复，400=校验失败 |
| PUT | `/api/watchlist/<id>` | 修改（同上字段，`tag` / `status` / `focused` 可省略＝不改该列）；404=不存在 |
| DELETE | `/api/watchlist/<id>` | 删除；404=不存在 |
| GET | `/api/alpha` | Alpha 空投全部活动（只读）。可选 `?q=关键词`（项目名/代币符号/合约地址/alphaId 模糊匹配，**纯数字按期号精确命中**）、`?chain=BSC`；返回 `rows` / `count` / `summary`（含 `total` 行数、`periods` 期数、`latestSeq` 最新期号、`boxPeriods` 盲盒期数、`boxRows` 盲盒行数）/ `chains` / `collect` / `canWrite` / `db` |
| GET | `/api/alpha/collect` | 采集进度（给页面轮询用，不重拉数据）：`{state:{state,page,pages,fetched,msg,result}}` |
| POST | `/api/alpha/collect` | 触发一次**增量**采集（只补库里没有的期号，翻到已知期号就停；后台线程）：202=已开始，429=上一轮还没跑完，403=来源既非本机也非局域网 |
| GET | `/address/<0x…>` | 地址资金流详情页（返回 index.html，前端按 path 切到 `#view-addr`） |
| GET | `/api/wallet/overview?addr=&chain=56&hours=24` | 头部 + 判定 + 币种汇总 + 覆盖度 + 扫描状态；`stored=0` 时**自动触发首轮扫描** |
| GET | `/api/wallet/transfers?addr=&chain=&hours=&limit=&offset=&onlyValued=1` | 转账明细（含 `usd` / `price` / `counterparty` / `cpType` / `action`） |
| GET | `/api/wallet/counterparties?addr=&chain=&hours=&limit=&minUsd=` | 大额对手方聚合（对手方反查） |
| GET | `/api/wallet/config?addr=&chain=` | 该地址的扫描配置；返回 `minInterval` / `maxInterval` |
| POST | `/api/wallet/config` | 存配置 `{address, chain, intervalSec}`，间隔夹在 60~86400 秒 |
| GET | `/api/wallet/scan/state` | 扫描进度（`state` / `msg` / `fetched` / `written` / `note` / `busy`），页面轮询用 |
| POST | `/api/wallet/scan` | 触发一次扫描，`{address, chain, full?:true}`；**抢不到锁时排队而不是报错**；409=采集总开关关着 |
| GET | `/api/wallet/switch` | 采集总开关 + worker 概况（`switch` / `state` / `busy` / `queued` / `canWrite`） |
| POST | `/api/wallet/switch` | 拨总开关 `{enabled: true|false}`；关掉后所有地址都不采集（后台不轮转、首次打开不抓、立即扫描返回 409） |

`config.DB` 支持环境变量 `RADAR_DB` 覆盖，方便拿临时库做回归：

```bash
RADAR_DB=/tmp/test.db python3 radar.py collect
```

---

## 币圈监控（MySQL 地址表）

左侧导航【币圈监控】的落地页，数据存本机 MySQL 的 `crypto_radar.monitor_addresses`。

页头右上角有一个**采集总开关**（绿色滑块），管的是「所有地址的链上资金流采集」，
不是这张地址表本身 —— 关掉后不采集、但表里的地址照旧保留。细节见
[采集总开关](#采集总开关一个开关停掉所有地址)。

表结构（每个字段都写了数据库备注，`SHOW FULL COLUMNS FROM monitor_addresses` 可核对）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | BIGINT UNSIGNED AUTO_INCREMENT | 主键，自增 |
| `address` | VARCHAR(128) NOT NULL | 监控地址，原样保存；`0x` 开头必须是 `0x` + 40 位十六进制；**唯一索引** |
| `remark` | VARCHAR(255) NOT NULL DEFAULT '' | 备注，可留空 |
| `tag` | VARCHAR(64) NOT NULL DEFAULT '' | **标签**：人工分类的短名词（如 `交易所` / `项目金库` / `巨鲸`），可留空；查询时会被一并匹配 |
| `status` | TINYINT NOT NULL DEFAULT 1 | 1=启用（参与监控），0=停用 |
| `focused` | TINYINT NOT NULL DEFAULT 0 | **重点关注**：1=是（列表置顶、可单独筛选），0=否 |
| `created_at` | DATETIME DEFAULT CURRENT_TIMESTAMP | 创建时间，插入时自动写入 |
| `updated_at` | DATETIME … ON UPDATE CURRENT_TIMESTAMP | 修改时间，**行内字段真的变了**才刷新 |

### 实现要点

- **建表/补列幂等**：`watchlist._ensure_schema()` 每次读写前先 `CREATE TABLE IF NOT EXISTS`，
  再查 `information_schema.COLUMNS` 拿到现有列，对照 `_ADD_COLUMNS` 把缺的列补上
  （`status`、`focused`、`tag` 都是这样从旧表迁过来的）。新机器、加过字段的老库都能直接用，不需要手工跑 SQL。
  老数据补列后取默认值（`focused` 全 0，`tag` 全空）。`tag` 的 `AFTER remark` 保证补列后列序与新建表一致：
  `id / address / remark / tag / status / focused / created_at / updated_at`。
- **地址唯一性大小写不敏感**：表用 `utf8mb4_0900_ai_ci`，`0xAbC…` 与 `0xabc…` 视为同一地址，
  重复插入返回 409 +「该地址已在监控列表里」。
- **凭证三级回退**：`WATCH_MYSQL_*` → 项目通用 `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_DEV_USER` /
  `MYSQL_DEV_PASSWORD` → 解析 `~/.zshrc_secrets`。最后一级是因为服务可能被 cron 或非登录 shell 拉起，
  那时环境里没有 source 过的变量。错误信息里不带密码。
- **pymysql 延迟导入**：没装时雷达页照常跑，只有 `/api/watchlist` 返回 503 + `code=nopymysql`，
  页面提示区显示原因。`pip3 install pymysql` 即可。
- **写操作与采集同一道闸**：本机 + 同一局域网（手机）可写，公网只读；闸门是 `server._can_write`，
  由 `config.TRUST_LAN`（局域网）与 `config.REMOTE_WRITE`（公网）两级开关控制。
  前端按 `/api/watchlist.can_write` 禁用按钮。
- **全部参数化 SQL**（`%s` 占位），不做字符串拼接；用户输入经 `esc()` 转义后才拼进 HTML。
- **`tag` / `status` / `focused` 省略≠清零**：`PUT` 不带这些字段时不动对应列，避免「只改备注」把停用的
  地址顺手启用、把重点标记抹掉、或把标签清空（`SET` 子句按传入字段动态拼，不是固定 UPDATE 全列）。
  实际传 `"tag": ""` 才是「清空标签」。
- **查询走 SQL 而非前端过滤**：`q` 拼成 `(address LIKE %s ESCAPE '!' OR remark LIKE %s ESCAPE '!' OR tag LIKE %s ESCAPE '!')`，
  用户输入的 `%` `_` 会被当字面量转义（用 `!` 作转义符，比反斜杠少一层转义），
  所以搜 `0x_` 不会变成「任意一个字符」而把全表捞出来。表是 `_ai_ci` 排序规则，
  大小写、重音都不敏感，`0xAbC…` 能被 `0xabc…` 搜到；搜 `交易所` 能一次捞出同标签的地址。
- **重点置顶**：`ORDER BY focused DESC, updated_at DESC, id DESC`，带 ★ 的永远排在最前。

### 前端交互（二次确认）

点「添加 / 保存修改 / 删除」都**不直接发请求**，先弹确认框：删除用红色按钮、弹窗默认焦点在「取消」、
不绑定回车键（防连打误删）、点遮罩或 Esc 取消。弹窗里按「旧 → 新」对比展示地址/备注/标签/状态改动，
确认后才写库，成功后 toast + 重新拉列表。

### 查询

列表上方一个查询框，三种触发方式：输入即搜（防抖 260ms）、回车、点「**查询**」按钮；
「清空」按钮和 `Esc` 一键回到全量。旁边的「**只看重点关注**」复选框走 `?focus=1`，
可与关键词叠加（AND）。关键词同时匹配**地址 / 备注 / 标签**三列，任一命中即返回。
副标题显示「匹配 N 条 · 全表 M 条 · 查询「xxx」· 只看重点关注」，
命中的片段在地址/备注/标签里用 `<mark>` 标出来（先转义再标，不会因为搜 `<b>` 就把 HTML 打进去）。
请求防抖期间若上一次还没回来，会置 `watchPending`，等这次响应回来再补一发，不会丢掉最后那次输入。

列表列：`# / 地址 / 备注 / 标签 / 状态 / 重点 / 创建时间 / 修改时间 / 操作`。地址**完整展示、不截断**
（`word-break` 换行），窄屏下表格整体横向滚动，不会压成一行一个字。重点列显示 `★ 重点` 或 `—`；
标签做成小胶囊，单行显示、超长省略号（`title` 里有完整值），空标签显示 `—`。

地址列是链接（蓝色下划线，`target=_blank`）：点它新开 `/address/0x…`，
进**地址资金流详情页**看这个地址在吸筹还是派发、每笔值多少钱、谁给它打过钱 —— 见下一节。

---

## 地址资金流详情页（onchain.py + walletflow.py）

在【币圈监控】列表里点地址（蓝色下划线那列）会新开一个页面 `/address/0x…`，
回答三个问题：**这个地址在吸筹还是在派发**、**每笔转账值多少钱**、**谁给它打过钱**。

### 页面有什么

| 区块 | 内容 |
|---|---|
| 头部 | 链徽章、完整地址、复制、**扫描间隔下拉**（1/5/15/30/60 分钟，存库、每地址独立）、「立即扫描」 |
| 判定卡 | 五档标签（强烈积累 / 偏积累 / 中性 / 偏派发 / 强烈派发）+ 买入压力比进度条 + 净流入 / 买入 / 卖出 / 交易所提币 / 交易所充值 / DEX 买卖拆解 + 判定理由 |
| 统计窗口 | 统计窗口（默认 24h）、库内笔数、买入·卖出合计、最近一笔时间 |
| 按币种汇总 | 每个币的 买入 / 卖出 / 净额 / 笔数 / 最近时间（买入＝收到币，卖出＝转出币） |
| 大额对手方 | 按金额排序的对手方，标 `DEX / 交易所 / 合约 / 钱包`，「转入」列就是**给它打过钱的地址** |
| 转账明细 | 时间 / 方向 / 币种 / 数量 / **美元价值** / 对手方 / 行为（`buy_dex` `sell_dex` `cex_deposit` `cex_withdraw` …），可勾「只看有估值的」、分页加载 |

### 数据流

```
浏览器 /address/0x…  →  server.py 路由  →  walletflow.scan()
                                            ├─ onchain.fetch_transfers()  抓
                                            ├─ onchain.enrich()           估值 + 对手方分类
                                            └─ walletflow.upsert_transfers() 入库
后台 wallet-worker 线程：每 5 秒挑一次「到点」的地址，走同一条 scan()
```

### 数据源：公共 RPC + 白名单（无 API key）

`onchain.ENABLED_CHAINS = (56,)` —— **当前只开 BSC**。其余链的适配器（RPC、块浏览器、出块时间、
代币白名单、`token_kind` 地址表）全部保留，扩链只改这一行常量。

两条适配器分工：

- **有 Blockscout 实例的链（ETH / Base / Polygon / Arbitrum…）**：走 `blockscout=full`，
  分页抓 `/api/v2/addresses/{addr}/token-transfers` + `/transactions`，能拿到长尾代币与原生币。
- **没有的链（BSC 当前走这条）**：走**白名单 `eth_getLogs`**，只查内置 15 个主流币的
  `Transfer` 事件（USDT/USDC/BUSD/FDUSD/WBNB/BTCB/ETH/CAKE/LINK/SHIB/DOT/XRP/ADA/BCH/FLOKI）。

**为什么必须白名单**：公共节点（publicnode、bsc-dataseed）不允许「不带合约地址」的 `getLogs`
—— 试过 `topics:[Transfer, null, addr]` 全链扫，返回 `-32701` / `-32005 limit exceeded` / 403。
而「某地址收到过哪些代币」这件事在 `getLogs` 里问不出来：一笔 ERC20 转账的 `tx.to` 是**代币合约**，
收款地址只出现在日志里，不给合约地址就没法缩小范围。这是无 key 的硬边界，不是没做。

头部的数据源提示会如实写「白名单模式（仅 15 个主流币，长尾代币与原生币不计）」，
页脚也重复了一遍 —— 别把它当成全量。

### 抓取参数（都是实测调出来的）

| 常量 | 值 | 为什么 |
|---|---|---|
| `WHITELIST_SEG` | 10000 块 | publicnode 单次 `getLogs` 的块范围上限，再大直接报错 |
| `WHITELIST_PROBE` | 2500 块 | **先探最新一段**：PancakeSwap 路由这类地址 2500 块就够 5000 笔上限，实测 4 秒 |
| `WHITELIST_BUDGET` | 45 秒 | 单次抓取的时间预算。到点收手，并把「实际只覆盖到几小时前」写进提示，不装成回看了 3 天 |
| `WHITELIST_FIRST_DAYS` | 3 天 | 用户要求「第一次只查最近 3 天」 |
| `MAX_ROWS_PER_SCAN` | 5000 笔 | 单次入库上限，超出只留最近的 |
| `CP_LOOKUP_LIMIT` | 150 | 只给最大的 150 个对手方查 `eth_getCode`，否则几千个地址串行查要 70 秒 |

抓取顺序是**从最新块往回**：先 `WHITELIST_PROBE` 小窗口探底 → 不够再按 10000 块大段往前搬，
每段跑完就检查是否到 cap，**到数立刻 break**。早期版本「先抓完 3 天再截断 5000」，
遇到 PancakeSwap 路由（3 天 11.7 万笔）90 秒都跑不完，还白传了 11 万条 JSON。

### 估值：实时价，不是转账当时的价

`onchain.price_usd()` 按优先级取：

1. 稳定币直接记 `1`（USDT/USDC/BUSD/FDUSD/USDe…，按**合约地址**判定，不看 symbol）
2. Blockscout 返回的 `exchange_rate` 提示值
3. Binance 现货 `api.binance.com/api/v3/ticker/price`（无 key）
4. DexScreener `tokens/v1/{chain}/{addr}`（无 key）
5. CoinGecko 兜底

价格缓存 120 秒，**查不到也缓存**（否则每笔都重试超时）。估不出来的行 `usd=0`，
明细里勾「只看有估值的」可以过滤，判定时会排除这些行。

`token_kind()` 判断「是不是稳定币」用的是**合约地址 → 类型**的映射表，不是 symbol：
Polygon 的 WMATIC 已改名 WPOL、Arbitrum 返回的符号是 `USD₮0`，靠 symbol 猜会把稳定币当成山寨币，
买卖压力直接算反。

### 判定：对手方语义 + 压力比

不看 K 线，只看钱往哪走。每笔先按对手方定行为：

| 对手方 | 方向 | 行为 | 含义 |
|---|---|---|---|
| DEX（PancakeSwap/Uniswap/Router…） | 转给 DEX | `sell_dex` | 卖出砸盘 |
| DEX | 从 DEX 收到 | `buy_dex` | 买入吸筹 |
| 交易所（币安/OKX/Bybit…内置地址库） | 转给交易所 | `cex_deposit` | 准备卖 |
| 交易所 | 从交易所收到 | `cex_withdraw` | 提币囤着 |
| 其它 | 转入 / 转出 | `transfer_in` / `transfer_out` | 中性，只进对手方表 |

然后 `verdict()` 算**买入压力比**（剔除稳定币，因为稳定币转账不代表方向）：

```
ratio = buy_usd / (buy_usd + sell_usd)
≥0.70 强烈积累 · ≥0.55 偏积累 · ≥0.45 中性 · ≥0.30 偏派发 · <0.30 强烈派发
```

样本太小（`enough_sample=False`）时降级成「数据不足」，不硬给结论 —— 门槛是
**有估值的金额 ≥1000 美元且 ≥3 笔**，理由第一条会写清楚「只有 N 笔 / X 美元，不够下结论」。
判定卡下面会列出理由（哪些金额进了 DEX、哪些进了交易所），不是只给一个标签。

`onchain.addr_kind()` 还会判断**被查地址自己**是 `cex / dex / contract / wallet`，
是前三类时页面顶部多一行免责：

- 交易所钱包：进出是客户资金，不代表单一主体在吸筹或砸盘
- DEX 路由/池子：双向流水是撮合结果，压力比不等于持仓方向
- 合约：流水可能由业务逻辑触发，别当成人做的买卖

这条是必须的：PancakeSwap V2 路由（`0x10ed43…`）算出来 0.44 会标成「偏派发」，
它其实只是个撮合器；币安 BSC 热钱包只有 3 笔 0.04 美元的测试转账，会被判「数据不足」——
不给免责，这两个结论都会误导人。

### 对手方反查（「有没有给该地址大额转账过的地址」）

`walletflow.counterparties()` 按对手方聚合 `inUsd / outUsd / 笔数 / 首次 / 最近`，
再按总金额排序取前 50。**「转入」列非零的就是给它打过钱的地址** —— 资金来源反查。
对手方类型来自 `_contract_flags()` 查 `eth_getCode`（有代码=合约，没代码=钱包）+ 内置 CEX/DEX 地址库；
没收录的交易所会显示成「钱包」，这是启发式结论，页脚写明了别当权威归属。

### 三张表

```sql
wallet_transfer        -- 唯一键 (chain_id, address, tx_hash, log_index, token_addr)
  chain_id, address, tx_hash, log_index, token_addr, symbol, decimals,
  direction(in/out), amount, price, usd, counterparty, cp_type, action,
  block_no, ts, created_at

wallet_watch_config    -- 主键 (address, chain_id)
  interval_sec(默认300, 夹在 60~86400), enabled, pages,
  last_block(增量游标), last_scan_at, last_status

wallet_switch          -- 单行(id=1)：采集总开关
  enabled(1/0), updated_by, updated_at
```

- 入库用 `INSERT … ON DUPLICATE KEY UPDATE`，重复扫同一笔不会翻倍。
- `last_block` 用 `GREATEST(last_block, …)` 单调推进，游标不会倒退。
- **空结果也推游标**：一个「3 天内没有白名单币转账」的地址，早期版本游标一直是 0，
  每次都要重扫 3 天（40~55 秒），后台定时线程还会因此长期占着扫描锁。
  现在抓取成功但 0 条时游标推到链头，第二次扫描 0.5 秒返回。
  抓取**失败**（限速）时不推游标，否则那几天数据就永久漏了。

### 定时扫描

`server.start_wallet_worker()` 在 `main()` 里启动一个 daemon 线程，每 5 秒
`walletflow.list_due()` 挑「`enabled=1` 且距上次扫描已过 `interval_sec`」的地址，
**按地址各自的间隔轮转**（不是一个全局周期）。

- 打开过详情页就会自动登记进 `wallet_watch_config`，关掉页面照样后台跑。
- 全局只有一把扫描锁：公共 RPC 有速率限制，并发抓同一节点会被判定成滥用。
  定时线程抢不到锁就下一轮再说；**用户点「立即扫描」抢不到锁时是排队，不是报错**
  （`WALLET_QUEUE` 去重，同一地址在跑时不重复排队，最多等 240 秒）。
- 未启用链上的地址（比如扩链实验留下的 Base 地址）会被自动 `enabled=0`，不再每轮白跑。

### 采集总开关（一个开关停掉所有地址）

「币圈监控」页标题右边那个绿色滑块，是所有监控地址共用的**总开关**，状态存
`wallet_switch` 表（单行），重启服务仍然有效。

关掉之后**真正一个链上请求都不发**，四个入口一起拦：

| 入口 | 关掉后 |
|---|---|
| 后台轮转线程 `_wallet_worker` | 每 5 秒只看开关，连 `list_due()` 都不查，直接 `state=off` 睡觉 |
| `walletflow.scan()` 本身 | 抛 `ScanDisabled`（扫描的唯一入口，挡住它等于挡住所有路径） |
| 「立即扫描」按钮 → `POST /api/wallet/scan` | **409**（冲突）而不是 429（限速）—— 429 会让人以为节点限流，去重试反而更糟 |
| 首次打开详情页的自动抓一轮 | 跳过（判据里加了 `and sw["enabled"]`） |
| 详情页的 `addr_kind()` 地址身份识别 | 传 `allow_rpc=False`：内置库/缓存命中照常显示，否则回 `unknown`，**不发 `eth_getCode`** |

「地址和身份」这类辅助查询最容易漏 —— 它不算「抓转账」，但确实是真金白银的 RPC 请求。
`allow_rpc=False` 把这条路也堵上了，才是字面意义上的「完全不采集」。

几个刻意的选择：

- **关掉不清数据**。已经入库的流水、判定卡照常显示，只是不再更新。页面顶部会挂
  「采集总开关已关闭」的红色胶囊，「立即扫描」变灰。
- **正在跑的那一轮不掐断**。`kill` 一个发了一半 RPC 请求的线程只会留下半截游标，
  比多跑一轮更麻烦。提示语会如实写「（正在跑的那一轮会跑完）」。
- **读开关失败按「开」处理**。MySQL 抖一下就把采集悄悄停掉、而页面还显示开着，
  比多抓几笔糟得多；反过来「以为开着其实没抓」至少能从 `last_scan_at` 看出来。
- **打开立刻恢复**，不需要重启服务（worker 每 tick 重新读，`state` 从 `off` 翻回 `idle`）。

### 实测性能

| 场景 | 数据量 | 耗时 |
|---|---|---|
| PancakeSwap 路由，首次全量 3 天 | 5000 笔（上限） | 18~34 秒（节点延迟波动） |
| 同一地址，增量（5 分钟 ≈ 100 块） | 2711 笔 | 9.3 秒 |
| 普通地址（44 笔），首次全量 | 44 笔 | 42 秒（成本是 9 段空区间扫描） |
| 同一地址，增量 | 0 笔 | 0.5 秒 |
| **15 个币一条都没转的地址，首次全量** | 0 笔 | 48 秒（到 45 秒预算收手，覆盖约 30 小时） |
| 白名单 `getLogs` 单批 30 调用 / 10000 块 | 空 | 1.2~13.9 秒（**同一请求形状波动极大，是节点侧排队，不是代码问题**） |

### 已知局限

- **只开 BSC**：`ENABLED_CHAINS=(56,)`，调其它链会返回 400 并提示改这个常量。
- **白名单模式有盲区**：长尾代币、原生 BNB 转账、以及不在 15 个币里的任何转账都看不到。
  一个地址如果在山寨币上大量进出，这里的结论会失真 —— 所以页面上写死了数据源说明。
- **估值是扫描时刻的价**，不是转账当时的价。跨天回看时，老转账的美元价值会被现价拉偏。
- **对手方类型靠内置库**，未收录的 CEX 会被当钱包；「转进某地址」不等于「一定是充值到交易所」。
- **压力比只是启发式**：它回答「钱进出的方向」，不回答「价格会不会涨」。DEX 里的买卖对倒、
  做市商的双向流水都会让 ratio 趋近 0.5（这在 PancakeSwap 路由自己身上就是典型）。

---

## 币安 Alpha 空投表（alpha_airdrop）

数据来自币安官方接口，**空请求体就能调，无需登录、无需 key**：

```bash
POST https://www.binance.com/bapi/defi/v1/friendly/wallet-direct/buw/growth/query-alpha-airdrop
Content-Type: application/json
{"page":1,"rows":20}        # ⚠️ 每页固定返回 6 条，rows/pageSize/limit 传多大都没用；GET 会返回 000002 illegal parameter
```

抓全量共 **383 条 / 64 页**，直接写进 MySQL 的 `crypto_radar.alpha_airdrop`。
**库是唯一真相，采集全程不落任何文件**；`data/alpha_airdrop_contracts.csv` 只是当初一次性导入的
历史快照（已冻结，不再随采集更新），想导一份就跑 `export`。

```bash
python3 alphaairdrop.py collect-new  # 增量：只补库里没有的期号（页面【采集】按钮走这条，通常 1~2 页 / <1 秒）
python3 alphaairdrop.py collect      # 全量：整表覆盖写库（清理下架活动、补历史缺口时用）
python3 alphaairdrop.py export       # 手动导出 CSV（默认写 data/alpha_airdrop_contracts.csv，可传路径）
python3 alphaairdrop.py import       # 建表 + 用本地 CSV 全量导入（幂等，重复跑结果一致）
python3 alphaairdrop.py drop         # 删表（改了表结构才用，会丢数据）
```

### 表结构

**普通空投一期一行，盲盒一币一行**，共 21 列，每个字段都写了数据库备注
（`SHOW FULL COLUMNS FROM alpha_airdrop` 可核对）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | BIGINT UNSIGNED | 主键自增 |
| `activity_type` | VARCHAR(16) | 活动类型：`airdrop`=普通空投（单币种），`box`=盲盒（一盒多币） |
| `config_sequence` | INT NULL | 币安活动期号，**联合唯一键之一**；越大越新；盲盒取 `baseInfo.configSequence` |
| `config_name` | VARCHAR(128) | 项目名（如 AriaAI）；盲盒行填「币种（盲盒）」，如 `ELSA（盲盒）` |
| `token_symbol` | VARCHAR(32) | 代币符号（如 ARIA）；盲盒行填该奖励币种 |
| `alpha_id` | VARCHAR(32) NULL | 币安项目编号（如 `ALPHA_332`） |
| `chain` / `chain_id` | VARCHAR(16) | 链名 / 币安链标识（56=BSC，8453=Base，CT_50x=Sui…） |
| `addr_type` | VARCHAR(8) | `EVM` / `非EVM` |
| `contract_address` | VARCHAR(128) | 项目代币合约（**不是空投发放方**），**联合唯一键之二** |
| `points_threshold` | DECIMAL(10,2) | 领取所需 Alpha 积分门槛 |
| `deduct_points` | DECIMAL(10,2) | 领取扣除积分 |
| `airdrop_amount` | DECIMAL(20,4) | 每人可得代币数量；盲盒取 level0 基础档 |
| `total_quota` | INT | 空投总额度（份数）；盲盒取该币 `rewardQuantity`（各档配额合计） |
| `tier_amounts` | JSON NULL | 档位明细（仅盲盒）：`{"level0":466,"level1":583,"level2":1666}` |
| `claim_start` / `claim_end` | DATETIME | 领取窗口（北京时间） |
| `status` | VARCHAR(16) | 活动状态（当前全部 ended） |
| `project_type` | VARCHAR(32) | `circulating` / `initial` |
| `imported_at` / `updated_at` | DATETIME | 入库 / 更新时间 |

唯一键是 `uk_seq_addr (config_sequence, contract_address)`，另有 `idx_activity_type` / `idx_alpha_id` /
`idx_chain_id` / `idx_contract_address` / `idx_claim_start` 五个普通索引。

### 四个必须知道的坑

1. **`alpha_id` 不是期号，是项目编号**。同一个项目发多期空投时它不变——AriaAI 的 `ALPHA_332`
   有 2025-08-21 和 2026-12-11 两期；SOON 的 `ALPHA_199` 发过 4 期。所以它只建普通索引。
2. **`contract_address` 不能单独唯一**：同一项目的多期指向同一个代币合约（388 条 EVM 地址去重后更少）。
3. **`config_sequence` 也不能单独唯一**：盲盒一期含 2~3 个币种，按币拆行后同一期号会有多行
   （`seq=399` → `ELSA`、`TAKE` 两行）。唯一键必须是 `(期号, 合约地址)` 联合键。
4. **这些是项目代币合约，不是空投发放地址**。真正的空投由币安 Alpha 系统内部发放，链上由
   币安热钱包批量转账（`0x73D8bD54F7Cf5FAb43fE4Ef40A62D390644946Db` 那类）。想监控「要发空投」
   盯项目合约；想监控「已经发了」盯币安热钱包。

### 盲盒（`activityType="box"`）是怎么落的

盲盒的奖励不在顶层：`contractAddress` / `tokenSymbol` / `alphaId` / `airdropAmount` 全是 `null`，
真实内容全在 `boxConfigInfo` 里：

- `baseInfo.configSequence` —— 真实期号（顶层 `configSequence` 也是 null）
- `baseInfo.pointsThreshold` / `deductPoints` —— 门槛与扣分
- `rewardGroupInfos[i]` —— **一个奖励组 = 一个币种**；组内 `unitInfos` 是 level0 / level1 / level2
  三个档位（每档一个 unit，各带 `totalQuota`）；`rewardQuantity` 是该币三档配额合计
- 早期盲盒只有一档，且 `level` 是空串，统一记为 `default`

所以一条盲盒按「**一组一币一行**」展开：`config_name` 加「（盲盒）」后缀、`tier_amounts` 存三档数量、
`airdrop_amount` 取 level0、`total_quota` 取 `rewardQuantity`。

当前 383 条配置 = 364 条普通空投 + 19 条盲盒；19 条盲盒展开成 44 行，**表内共 408 行**。

### 页面：左侧导航第三项「Alpha 历史」（`#alpha`）

列表 + 一个采集按钮，383 期 / 408 行全量展示，`GET /api/alpha` 一次拉完（约 210 KB），
前端在内存里筛选，输入零延迟。

- **概览卡片**：总期数（383，按期号 `config_sequence` 去重，**盲盒一期多币只算 1 期**）/ 记录行（408，含盲盒拆行）/
  EVM 合约数 / 时间跨度 + 一行链分布（含项目数）。
  数字取接口的 `summary`（全量），**不随筛选跳动**——避免一边搜一边看统计闪烁。
  > **期 ≠ 行**：期号是币安全局配置序号，最新期号 **401**，但中间有 18 个号段不是空投活动（接口
  > `pageInfo.total` 就是 383），所以「总期数 383 ≤ 最新期号 401 ≤ 记录行 408」是正常关系，
  > 别把 408 行读成 408 期。
- **筛选**：一个搜索框（项目名 / 代币符号 / 合约地址 / alphaId 任一模糊命中，纯数字还会按期号精确命中，
  260ms 防抖，回车立即筛，Esc 清空）+ 一个链下拉（选项来自 `chains()`，带条数）。两者 AND 叠加。
  副标题显示「匹配 N 行 / K 期 · 全表 M 期 / J 行 · 查询「xxx」· 链 X」，列表标题也带「K 期 / N 行」。
- **分页**：每页 50 行，页码窗口是「当前页 ±1 + 首尾页」，中间用 `…`；翻页后平滑滚到表格顶部。
- **列（11 列）**：期号 / **代币** / 链（主行链名、次行 chainId）/ 合约地址（**完整不截断**，等宽字体）/
  门槛 / 扣分 / 每人 / 额度 / **领取开始** / **领取结束** / 状态。两个时间列都是「日期一行 + 时刻一行」，
  两列并排也只占一列宽度。`min-width:986px` + 外层 `overflow-x:auto`，
  1440 / 1366 宽屏都能完整放下，更窄就整体横向滚动。
- **代币列合了项目名**（原「项目」列已删）：普通空投上行项目名、下行币种符号（金色等宽）；
  盲盒只显示币名 + 「盲盒」小徽章（盲盒行的 `config_name` 就是币名加「（盲盒）」，再显示项目名纯属重复）；
  名称与符号相同的行（如 `STBL`/`STBL`）压成一行。搜索仍按项目名 / 币种 / 合约地址 / alphaId / 期号命中。
- **前两列固定**：期号 / 代币 `position:sticky` 钉在左边，横向滑动时只有后面 9 列动，
  滑到最右也知道自己在看哪一期。实现要点（`syncAlphaSticky()`）：
  ① 只有 `.wtable-wrap` 真的溢出（`scrollWidth - clientWidth > 2`）才给表格加 `.can-scroll`，
  宽屏下这套规则完全不生效，不会平白多一条分界线；
  ② 代币列的 `left` 偏移取 JS 量到的期号列实际宽度写进 `--aL2`，列宽随内容变化也不会错位；
  ③ 只在页面可见时量（`display:none` 下宽度全是 0，写成 0px 会让两列叠在一起）；
  ④ sticky 单元格必须实心背景，`.atable` 用 `border-collapse:separate` + `border-spacing:0`
  （collapsed 表格里 sticky 单元格边框不跟内容走），右边一条 `border-right` + 阴影 + 12px 白渐隐做分界。
- **盲盒标记**：库里的 `config_name` 是 `ELSA（盲盒）`，前端把后缀拆成金色小徽章显示，搜索仍按完整名字
  命中（搜「盲盒」能一次捞出全部 44 行）。每人数量只显示 level0 基础档，鼠标悬停看三档明细。
- **为什么本地筛而不走 SQL**：408 行一次拉完约 210 KB，本地 `filter` 是微秒级；走接口每敲一个字要
  往返一次、还要防抖排队，体验反而差。接口的 `?q=` / `?chain=` 仍然保留，供脚本和将来数据量变大时用。

### 页面上的【采集】按钮（增量）

右上角「采集」走 `POST /api/alpha/collect` → 后台线程调 `alphaairdrop.collect(incremental=True)`，
**只补库里还没有的期号，不整表替换、不删任何行**：

1. `db_seqs()` 取库内已有期号集合与最大期号（现在 383 期 / 最大 401）；
2. `fetch_new()` 从第 1 页往后翻，扫完一页算一次「有没有新期号」。接口每页固定 6 条、大致按新→旧排，
   所以正常情况**第 1 页就全是已知期号、翻 1 页即收工**（约 0.4~0.5 秒）；
   有新期时第 1 页出现新期号，第 2 页确认没有更多才停（约 0.7 秒），比全量 64 页的 3~6 秒快一个量级；
3. 停止条件是**双保险**：整页都是已知期号 **且** 这页最大期号 ≤ 库内最大期号。
   只判断前者不够——接口顺序偶尔不严格倒序，会把新期号排到后面；
4. 只把新期号对应的配置转成行（盲盒照旧按币拆行），`INSERT ... ON DUPLICATE KEY UPDATE`
   写入（唯一键 `uk_seq_addr` 兜底，重复点也不会插出重复行）；落在同页的已知期号会被顺手刷新；
5. 落库即结束——**不写任何文件**（CSV 已退出采集流程，需要文件跑 `python3 alphaairdrop.py export`）；
6. 返回 `mode=incremental` / `pages` / `added` / `rows` / `periods` / `latestSeq`。

增量的三个已知取舍（都靠全量 `python3 alphaairdrop.py collect` 兜底）：
**① 下架/消失的活动不会被删；② 期号比库内最大值更小的历史补录抓不到；③ 已知期号的字段变化只在落在翻到的那几页时才刷新。**

页面每 1 秒轮询 `GET /api/alpha/collect`（独立端点，**不重拉 408 行数据**，页码和筛选都不会被冲掉），
按钮上实时显示「采集中 第1页 · 新2期」（增量不显示 `N/64`，那个总页数对增量没意义），
完成后 toast「增量采集 1 页：新增 2 期 / 2 行 · 现共 385 期」并自动刷新列表。
没有新期号时 toast「增量采集 1 页：没有新期号 · 现共 383 期」——比笼统的「采集完成」有用。
采集对本机与同一局域网开放（`canWrite=false` 时按钮置灰并在顶部显示只读提示条），且同一时刻只允许一轮（429）。

---

## 定时采集

**主采集已内置到主进程**：`server.main()`（`radar.py all` / `start.sh` / `radar.py serve`）会拉起
名为 `auto-collect` 的 daemon 线程，每 `AUTO_COLLECT_INTERVAL_SEC`（默认 1800s = 30 分钟）
自动采一轮，与看板手动采集共用 `COLLECT_LOCK`，上一轮没结束就跳过（记 `skips`），不排队堆积。
看板 `/api/latest.auto_collect` 与 `/api/health.auto_collect` 可看 `runs` / `skips` / `next_at`。
改间隔用环境变量：`AUTO_COLLECT_INTERVAL_SEC=60 python3 radar.py all`（测试用）。

下面两种方式**只给 `radar.py loop` 这种不带 server 的纯采集进程用**，一般不需要：

```bash
# 方式一：常驻进程
python3 radar.py loop -i 3600

# 方式二：crontab，每小时第 5 分钟
5 * * * * cd ~/zzywork/crypto-bottom-radar && /usr/bin/python3 radar.py collect >> data/collect.log 2>&1
```

建议每 1 小时一次（纯采集进程）；主进程里的 auto-collect 用 30 分钟。日线级别的指标（200 周线、稳定币 30 日）不需要更高频。Sorsa 的免费额度是 100 次请求，`SORSA_PAGES=1` 时每小时一次能跑约 4 天；调大页数会按比例缩短。兜底的 Mastodon/Lemmy 没有严格 QPS 限制，但也别开成分钟级——那只会反复抓同一批帖子。

### CoinGlass ETF 每日补录（每天 12:00）

CoinGlass 网页比 Coinucation 早一个交易日。`server.main()`（`radar.py all` / `start.sh`）会拉起
名为 `coinglass-sync` 的 daemon 线程，**每天本地时间 12:00** 抓一次 CoinGlass，写入
`data/etf_coinglass.json`，下次采集自动合并（`sources.etf_flows()` 按日期去重，同一天以 CoinGlass 为准）。

- 失败（Chrome 没起来 / 页面被挡 / 解析不到数字）会重试，共 `1 + COINGLASS_SYNC_RETRY = 4` 次，
  相邻间隔 `COINGLASS_SYNC_RETRY_GAP_SEC = 120s`；全部失败只记状态，不影响次日。
- 线程随主进程启停，不需要 crontab；机器休眠中错过 12:00，唤醒后会立刻补跑当天一次。
- 状态可查：`GET /api/health` → `coinglass_sync`（`state` / `runs` / `fails` / `day` / `next_at` / `msg`）。
- 补录成功后会立刻触发一轮采集（复用 `start_collect_async()`，共用 `COLLECT_LOCK`，正在采集就跳过），
  这样看板当天就能吃到新 ETF 数据，不用等下一个 30 分钟周期；补录全部失败则不触发。
- 配置都在 `config.py`：`COINGLASS_SYNC_ENABLED`、`COINGLASS_SYNC_HOUR/MINUTE`、
  `COINGLASS_SYNC_RETRY`、`COINGLASS_SYNC_RETRY_GAP_SEC`、`COINGLASS_SYNC_TIMEOUT`。
- 手动补录仍可随时跑 `python3 coinglass_etf.py --collect`，与定时线程共用同一把锁，不会同时起两个 Chrome。
- 只跑 `radar.py serve`（不带 `all`）也会启动该线程；`python3 radar.py loop` 是纯采集进程，不含补录。

### 稳定币价格播报（每半小时）

看板【币圈雷达】→【数字货币】子标签展示 USDGO/USDT（Bitget）+ U/USDT、USDC/USDT、USD1/USDT（Binance）
的最新价、24h 涨跌/高低/成交额，独立于雷达打分，写 `stable_prices` 表。

**定时采集 + QQ 通知随主进程自动启动**：`server.main()`（即 `radar.py all` / `start.sh`）
拉起一个 daemon 后台线程，每 `STABLE_INTERVAL_SEC`（默认 1800s = 30 分钟）采集一轮并把
四个价格推到 QQ，主进程退出即终止，无需 crontab / 独立进程。启动后先睡一个间隔再首推，
不打扰启动瞬间；看板【数字货币】子标签可看到「后台每 30 分钟推送 · 下次 HH:MM · 已推 N 次」。
- **QQ 消息格式**（`stable_worker.format_message`）：纯文本、每行「币种：价格」、价格 4 位小数，
  聊天窗口直接可见，例如 `USDGO：1.0008`。不带涨跌幅/箭头。
- **不用富文本**：`qqnotify.py` 强制 `template="txt"`（不读配置，杜绝被改成 html/markdown/json），
  推送标题传空，正文即原始文本，不套 pushplus 卡片标题。
- 推QQ配置复用 `~/zzywork/web3-monitor/config.json` 的 `notify.wechat`（当前 active=pushplus_qq），
  本项目不存任何 token；改动 QQ 渠道只需改那一份配置。
- 间隔可用环境变量覆盖（测试用）：`STABLE_INTERVAL_SEC=8 python3 radar.py all`。
- 手动：看板【数字货币】子标签点「采集一次」只入库不推送；命令行 `python3 radar.py stable` 抓一轮，
  `python3 radar.py stable-loop` 独立常驻（也会推送，一般不单独用）。
- 抓价 `stableprice.py` 走系统代理、带超时与重试，单个标的失败不影响其余；Binance 主域挂了自动切官方镜像 `data-api.binance.vision`。

---

## 已知局限（读之前先看）

1. **样本量不够。** BTC 只有 4 次大周期底部，40/15/17/18/10 这组权重是经验值，不是拟合出来的。**不要做参数寻优**，会过拟合到 2018 年。
2. **回测的底是事后标注的。** 实盘你不知道当时是不是底。这套分数只能说"条件更好了"，不能说"这里是底"。
3. **社交抽样噪音大。** X 搜索每页只有 20 条，兜底源约 76 条，panic/greed 比例逐次波动明显（同一天两次采集可能一个 5 分一个 2.5 分）。看趋势，别看单次。Mastodon `#bitcoin` 时间线里混有新闻机器人转发，恐慌词可能来自标题而非个人观点；X 搜索 `order=latest` 也会混进机器人营销号。阈值沿用旧数据源的经验值，需要几天校准。
4. **指标有共线性。** MVRV、已实现价格、亏损供应占比本质是同一份成本基础数据的三种画法。这版刻意只留了距 ATH 和 200 周线，避免用同一份证据凑分。
5. **左侧信号会很久。** 高分出现时往往还要磨几周。仓位管理比择时重要：分 4–5 档、每跌 10% 加一档，比猜一个点现实。
6. **不构成投资建议。** 分数是"条件齐备度"，不是"涨跌预测"。

---

## 2026-12-13 改动纪要（移动端 + 采集 + 口径）

这一轮集中处理「手机不能用 / 数字对不上 / 采集太慢」三类反馈。六个问题的现象、根因、处置、验证如下，
逐条细节见「维护备注」，滚动相关的坑见「手机浏览器适配」。

| # | 现象 | 根因 | 处置 | 验证 |
|---|---|---|---|---|
| 1 | 最新 401 期，总期数却写 408 | 408 是**行数**：19 期盲盒展开成 44 行，同一期号落多行 | `summary()` 拆双口径 `total`（行）/ `periods`（去重期号）/ `latestSeq`，概览卡片取 `periods` | 383 期 ≤ 401 最新 ≤ 408 行，三方对账 |
| 2 | 手机上「采集」「添加」全点不动 | 服务端 `_is_local` 只认 `127.0.0.1`，手机是 `192.168.x.x`，写接口一律 403 | 权限三档 `_can_write()`：本机 ∪ 局域网（`TRUST_LAN`）∪ 公网（`REMOTE_WRITE`）；前端补红色只读横幅 + `window.onerror` 上报 | 手机 POST 403 → 200，`/api/health` 回 `can_write` |
| 3 | 手机排版挤、按钮难点、聚焦后整页被放大 | 没有移动断点；输入框字号 <16px 触发 iOS 聚焦缩放 | `≤700px`：40px 触控目标、16px 输入、弹窗改底部抽屉、表格常驻横滑提示 | 390 视口 `elementFromPoint` 全量探针 |
| 4 | 每轮采集都全量重刷 | 整表 `DELETE` + 重插 408 行，而接口每页只有 6 条 | `db_seqs()` + `fetch_new()` 增量扫到已知为止；`INSERT … ON DUPLICATE KEY UPDATE` 替代删表 | 库内 408 行不变，只拉新增页 |
| 5 | 横滑之后竖滑不灵敏 | 三道拦截：`-webkit-overflow-scrolling` 独立滚动层、`overflow-y` 计算成 `auto`、缺 `touch-action`；外加每帧重绘的阴影渐变 | 三处同时改，见「手机浏览器适配」 | CDP 横滑 + 竖滑三步 |
| 6 | 竖向完全滑不动（第 5 条的回归） | 修第 5 条时写成 `touch-action:pan-x pinch-zoom`，`pan-x` = 禁止竖向平移，浏览器连滚动链一起断掉 | 改回 `manipulation` | 七项手势实测 |

**顺带砍掉的**：不再回写 `data/alpha_airdrop_contracts.csv`（增量后 CSV 只会越来越陈旧，真值以库为准）；
Alpha 表格删掉「项目」列（项目名并进「代币」列，盲盒只挂徽章），固定列从三列收成两列。

**三条方法论**——比具体改动更值钱：

1. **CDP 合成触摸不能给手势类问题下结论。** `Input.dispatchTouchEvent` 把滚动指令直接喂给合成器，
   绕过 `touch-action` 的手势仲裁：把值设成 `pan-x`（竖向本该锁死），实测竖滑照样滚 500px。
   第 5 条「本地三步都正常、上手机整页锁死」就是这么漏掉的。合成触摸只可信「布局 / 尺寸 / 横向位移」。
2. **沙箱里起无头 Chrome 必须带 `--no-sandbox`。** 否则 `sandbox initialization failed` → GPU 进程退出 →
   `GPU process isn't usable. Goodbye.` 立刻退出；只加 `--disable-gpu` 不管用。
3. **「手机什么都点不了」先查服务端，再查前端。** 最初判成前端事件没绑，实际是写接口 403，
   而按钮 `disabled` 又没有任何提示。现在两侧都有信号：`/api/health` 回 `can_write`，页面顶部红条说明原因。

**当前状态**：服务端口 9811；库内 408 行 / 383 期 / 最新 401 / 盲盒 19 期 44 行；
提交到 `1db8b97`；滚动体感仍需真机确认（桌面无头 Chrome 复现不出 `touch-action` 仲裁）。

---

## 维护备注

- 改 `config.py` 或 `indicators.py` 后**必须重启服务**（顶层 import，不会热加载）。只改 `web/index.html` 刷新即可。
- 2026-12-11 ETH 混进打分：杠杆层加 3 个 ETH 镜像项（四象限/费率/多空比），与 BTC 同名项成对腾挪。
  **最大的坑**是分母：若「BTC 缩了、ETH 没出数」，层 max 会塌、总分虚高。修法是按子项配对——ETH 某项有数才缩对应 BTC 项，
  否则 BTC 原样保留。穷举 32 种缺失组合验证层 max 恒 40 / 总 max 恒 100。开关 `ETH_ENABLED`、比例 `ETH_WEIGHT_RATIO`（默认 0.30）。
  历史快照没有 eth_* 字段也能正常评估（回退到原口径）。改了 config/indicators 需重启服务。
- 2026-12-11 页面展示 ETH/USDT 价格：`indicators.evaluate` 返回加 `eth_symbol` / `eth_price` / `eth_chg24`
  三个**纯展示字段**（读 `raw.eth_ticker`，不参与打分），前端 hero 区 BTC 价格下方加一行 ETH 价格+24h 涨跌。
  `eth_price` 缺失（关 ETH / 接口挂 / 老快照）时整行隐藏。改了 `indicators.py` 需重启 + 重采一轮字段才入库；
  只改 `web/index.html` 刷新即可。
- 2026-12-13 【币圈监控】加标签字段：
  ① 表新增 `tag` VARCHAR(64) NOT NULL DEFAULT ''（人工分类短名词，如 `交易所`/`项目金库`/`巨鲸`），
  `_ADD_COLUMNS` 幂等补列且 `AFTER remark`，老库补完列序与新建表一致，老数据全空；
  ② `GET /api/watchlist` 的 `?q=` 扩展为 **地址 / 备注 / 标签三列任一命中**
  （`(address LIKE … OR remark LIKE … OR tag LIKE …)`，同样 `ESCAPE '!'`、大小写不敏感），
  所以同一个关键词能捞出同标签的全部地址；
  ③ `POST` / `PUT` 收 `tag`，`PUT` 里 `tag` 缺省＝不改（传 `""` 才是清空），与 `status`/`focused` 同语义；
  ④ 前端表单加「标签」输入框（`maxlength=64`），表格加「标签」列（胶囊、单行、超长省略号 + `title`），
  确认弹窗按「旧 → 新」对比标签，查询框 placeholder 改为「按地址 / 备注 / 标签查询」。
  **改动含后端 → 需重启服务**；只改前端刷新即可。
- 2026-12-13 【币圈监控】加查询与重点关注：
  ① 表新增 `focused` TINYINT DEFAULT 0（重点关注 1=是），`_ADD_COLUMNS` 幂等补列，老数据全 0；
  ② `GET /api/watchlist` 支持 `?q=`（地址/备注 LIKE，`ESCAPE '!'` 转义 `%` `_`，大小写不敏感）
  与 `?focus=1`，并返回 `total`/`matched` 便于显示「匹配 N / 全表 M」；
  ③ 前端查询框三种触发（输入防抖 260ms / 回车 / 「查询」按钮），另有「清空」「只看重点关注」，
  命中片段 `<mark>` 高亮；④ 重点地址 `ORDER BY focused DESC` 置顶，表格加「重点」列，表单加下拉框，
  增改删仍然全部走二次确认（弹窗按「旧 → 新」对比重点状态）。
  **注意**：查询和重点筛选都在 SQL 侧完成，不要退化成前端过滤——前端只拿到 LIMIT 500 的窗口，
  在库里过滤才是准的。`status`/`focused` 在 `PUT` 里都是「不传＝不改」，别写成默认 0。
- 2026-12-13 修「竖向完全滑不动」（上一版引入的回归）：为了消掉竖滑那 100ms 方向判定，手机端写成了
  `touch-action:pan-x pinch-zoom`——`pan-x` 是"禁止竖向平移"，浏览器连滚动链一起断掉，
  而表格高达 2834px、几乎铺满整屏，手指落在哪都在容器内，体感就成了整页滑不动。
  改回 `manipulation`（= pan-x pan-y pinch-zoom），双向放行、由首帧主轴决定归属。
  390 视口复测七项：竖滑↑ 555→1128 / 竖滑↓ 1128→64 / 横滑 scrollLeft 0→375（scrollY 不动）/ 
  横滑后竖滑 555→1088 / 横滑回 −375 / 再竖滑 555→1067 / 慢速竖滑（6 步 ×40ms）555→840。
  **教训**：CDP `Input.dispatchTouchEvent` 绕过 `touch-action` 仲裁——把值设成 `pan-x pinch-zoom`，
  同样手势实测照样滚 500px，所以上一版"本地三步都正常"是假阳性。这类仲裁规则只能真机确认。
- 2026-12-13 修「横滑之后再竖滑不灵敏」：根因是横向滚动容器的三道拦截 ——
  ① `-webkit-overflow-scrolling:touch` 让 iOS 把它变成独立滚动层，横滑后竖滑要先被它判一次方向；
  ② 只写 `overflow-x:auto` 时 `overflow-y` 计算成 `auto`，容器成了双向滚动容器，纵滑手势被先吃一口；
  ③ 手机上没声明 `touch-action`，浏览器每次都要做手势方向判定（约 100ms 的犹豫）。
  现在 `.wtable-wrap` / 手机 `.nav` 统一 `overflow-x:auto;overflow-y:hidden;overscroll-behavior-x:contain`，
  手机再加 `touch-action:pan-x pinch-zoom`，`-webkit-overflow-scrolling` 直接删掉。
  （此处的 `pan-x pinch-zoom` 是错的，导致竖向锁死，已由下一条改为 `manipulation`。）
  同时把固定列右缘的扩散阴影和 12px 渐变伪元素去掉——它们让横滑每帧重绘 50 行，
  这类重绘在手机上同样表现为"滑一下卡一下"，分界只留 1px 实线。
  CDP 合成触摸手势实测（390 视口）：横滑 296→474、随后竖滑 scrollY 1730→2053、再横滑 474→562，三步都正常。
  **注意：`-webkit-overflow-scrolling` 的层问题只在真机 iOS Safari 上暴露，桌面无头 Chrome 复现不出来，
  所以这一条需要手机上滑一下确认。**
- 2026-12-13 删除「项目」列，项目名并进「代币」列：普通空投上行项目名、下行币种符号；盲盒只有币名 +
  「盲盒」徽章（盲盒行的 config_name 本身就是「币名（盲盒）」，再显示一遍是重复）；name == symbol 的行压成一行。
  表格 12 → 11 列，固定列随之从三列（期号/项目/代币）收成两列（期号/代币），`--aL3` 变量删掉。
  手机 390 实测：固定区从占 65% 降到 44%，滑动区宽了一倍多；滚 240px 后前两列 left 恒为 26/78。
- 2026-12-13 Alpha 表格前三列固定：期号 / 项目 / 代币 `position:sticky`，横向滑动时只有后面 9 列动。
  `syncAlphaSticky()` 量出前三列实际宽度写进 `--aL2/--aL3`，按「真的溢出了」才加 `.can-scroll`；
  `.atable` 改 `border-collapse:separate`（collapsed 下 sticky 单元格边框不跟内容走），
  右缘 `border-right` + 阴影 + 12px 白渐隐做分界。手机 390 宽实测：卷到 260px 时前三列
  left 恒为 26/72/170，整页 `scrollWidth` 仍等于视口宽（没有把页面撑宽）。
- 2026-12-13 采集不再写 CSV：MySQL 是唯一真相，`collect()` / `collect_new()` 的 `update_csv` 默认改为 `False`，
  采集流程里没有任何文件 IO（之前每次增量有新增就整表导出重建 CSV，还为了「逐字节一致」维护
  `_csv_cell` 的 Decimal→float 转换，纯属自找麻烦）。`data/alpha_airdrop_contracts.csv` 保留为
  当初一次性导入的历史快照（已冻结，不再随采集变化）。需要文件时手动跑 `python3 alphaairdrop.py export [路径]`。
  `import_csv()` 仍在，只用于「拿一份旧 CSV 重建库」这种一次性场景。
- 2026-12-13 页面【采集】改成增量：原先点一次就翻 64 页整表 DELETE+INSERT（3~6 秒），现在只补库里没有的期号。
  `db_seqs()` 取库内期号集合/最大值 → `fetch_new()` 从第 1 页往后翻，扫完一页判断「整页已知且不比库内新」就停，
  正常情况 1 页 0.4~0.5 秒；有新期时第 2 页确认后才停，0.7 秒。写入用 `INSERT ... ON DUPLICATE KEY UPDATE`
  （唯一键 `uk_seq_addr` 兜底），不再 DELETE 全表。有新增时从库整表导出重建 CSV（`_csv_cell` 补 `Decimal→float`
  转换，否则 DECIMAL 的 4 位小数会让「重建的 CSV」和「接口快照的 CSV」逐字节不同；实测 408 行零差异）。
  **增量抓不到的东西**：下架活动不删、更小期号的历史补录看不到、已知期号字段变化只在翻到那几页时刷新——
  这三种情况跑 `python3 alphaairdrop.py collect`（全量，仍是整表替换）。CLI 新增 `collect-new`，
  页面按钮文案改成「采集中 第N页 · 新M期」，完成 toast 会明确说「没有新期号」。
  **实测**：删掉 401 期后点采集 → 翻 2 页、`addedSeqs=[401]`、407→408 行、CSV 与删前逐字节一致。
  **改 `alphaairdrop.py` / `server.py` 需重启服务，前端刷新即可。**
- 2026-12-13 手机端能操作了 + 手机浏览器适配：① 根因是写操作闸门只认 127.0.0.1，
  手机经 `http://192.168.x.x:9811` 进来时源地址是私网 IP，`POST` 一律 403、按钮只是变灰（手机端侧栏状态灯又隐藏），
  表现就是「所有功能都点不了」。现在 `_can_write` = 本机 ∪ 私网（`config.TRUST_LAN=True`）∪ `REMOTE_WRITE`，
  公网 IP 仍然只读；实测同一台机走局域网 IP：`/api/watchlist` 新增→删除、`POST /api/alpha/collect` 都返回 200/202。
  ② 只读时页面顶部出现红色提示条（含「连同一个 WiFi / 用局域网地址打开」的解法），不再是无声的灰按钮。
  ③ ≤700px 手机适配：导航改两行等分、输入框 16px（防 iOS 聚焦放大整页）、按钮 40px 触控高度 +
  `touch-action:manipulation`、弹窗改底部抽屉 + 安全区、表格 `min-width:900px` 横滑并加常驻横滑提示、卡片固定两列。
  ④ `window.onerror` / `unhandledrejection` 把脚本错误顶到提示条，区分「被拦」与「脚本挂了」。
  **改 server.py / config.py 需重启服务，前端刷新即可。**
- 2026-12-13 统计口径纠错「期 vs 行」：概览卡片原先把 `summary.total`（行数 408）当「总期数」显示，
  而最新期号才 401 —— 行数比期号还大，一眼就假。现改为：`summary.periods` = `config_sequence`
  去重后的期数（**盲盒一期多币只算 1 期**，383 = 364 普通 + 19 盲盒），`latestSeq` = 最新期号 401，
  `boxPeriods` / `boxRows` = 19 / 44 单列。卡片改成「总期数 383 期 / 最新期号 401」「记录行 408 行 /
  19 期盲盒 → 44 行」，列表标题和副标题都同时报「K 期 / N 行」，`collect()` 返回值也补 `periods` 与
  `latestSeq`，采集完成的 toast 从「采集 408 行」变成「采集 383 期 / 408 行」。
  **口径恒等式**：总期数 ≤ 最新期号 ≤ 记录行（383 ≤ 401 ≤ 408）；期号 1–401 里有 18 个号段
  不是空投活动，接口 `pageInfo.total` 也是 383，所以 383 ≠ 401 是数据本身的样子，不是漏采。
  改 `alphaairdrop.py` / `server.py` 需重启服务，前端刷新即可。
- 2026-12-13 Alpha 盲盒支持：① 表新增 `activity_type`（`airdrop`/`box`）与 `tier_amounts`（JSON，仅盲盒），
  `_ADD_COLUMNS` + `_migrate_indexes` 幂等补列改索引；② `activityType="box"` 的奖励藏在 `boxConfigInfo` 里
  （顶层 `contractAddress`/`tokenSymbol`/`alphaId` 全 null），按「一组一币一行」展开，`config_name` 加
  「（盲盒）」后缀，level0/1/2 三档数量进 `tier_amounts`；③ 唯一键从 `uk_config_sequence` 换成
  `uk_seq_addr (config_sequence, contract_address)` —— 一期多币后单列唯一会把后一个币顶掉；
  ④ 前端把「（盲盒）」后缀渲染成金色徽章（搜索仍按完整名字命中，搜「盲盒」出 44 行），
  每人数量只显示 level0、悬停看三档；⑤ 搜索补「纯数字按期号精确命中」，避免搜 `399` 只命中地址里的数字。
  **结果**：383 条配置 → 408 行（364 普通空投 + 44 盲盒行），无期号 / 无地址的行从 19 条降到 0 条。
  **教训**：之前把 19 条「无地址」误判成「早期活动字段缺失」，实际是 `activityType="box"`
  —— 采集时只读顶层字段，把盲盒里 4 个币种的合约地址全丢了。
- 2026-12-13 Alpha 历史页：① 表格补「领取结束」列（`claim_end`），两个时间列都改成
  「日期一行 / 时刻一行」，12 列在 1440、1366 下均完整显示（`min-width` 986px，地址列限宽 236px）；
  ② 右上角加【采集】按钮 → `POST /api/alpha/collect`，后台线程调接口、6 并发拉 64 页（约 3~6 秒），
  事务内整表替换，完成后回写 CSV 并返回新增/变更/摘除条数；前端轮询 `GET /api/alpha/collect`
  显示「采集中 12/64」，完成后 toast 并刷新。**接口每页固定 6 条**，`rows` 参数无效，串行要 24 秒。
- 2026-12-13 新增导航【Alpha 历史】(`#alpha`)：只读展示 `alpha_airdrop` 全表 383 期。
  新增 `GET /api/alpha`（`alphaairdrop.list_rows/summary/chains`），前端一次拉全量、本地筛选、
  每页 50 行分页，概览卡片取全量统计。表格 11 列、`min-width:1046px`；
  1440 宽屏下所有列完整可见（首版 `min-width:1150px` 把「状态」列挤出视口，改小后解决）。
  探针实测：搜 `aria` → 3 期、叠加 `Sui` → 0 期（空态正常）、只看 `Sui` → 20 期、
  翻第 2 页首期号 339，全部符合预期。
- 2026-12-13 新增币安 Alpha 空投表：`crypto_radar.alpha_airdrop`（19 列、一期一行、每列带备注），
  数据源是币安官方 `query-alpha-airdrop` 接口（POST 空体即可，`{"page","rows"}` 分页，共 383 条），
  全量快照落 `data/alpha_airdrop_contracts.csv`，由新增的 `alphaairdrop.py` 幂等导入
  （`import` / `drop` 两个命令）。唯一键用 `config_sequence`。
  **踩的坑**：一开始把 `alpha_id` 当每期唯一编号建了唯一索引，导入直接报
  `1062 Duplicate entry 'ALPHA_1228'` —— 实际上 `alpha_id` 是**项目级编号**，
  同一项目多期共用（AriaAI `ALPHA_332` 两期、SOON `ALPHA_199` 四期，38 个编号重复、涉及 82 行）。
  改成 `config_sequence` 唯一（364 条非空零重复）+ `alpha_id` 普通索引后一次通过。
- 2026-12-13 新增【币圈监控】：MySQL `crypto_radar.monitor_addresses` 监控地址表 + 页面增删改查。
  字段 `id / address / remark / status / created_at / updated_at`，**每个字段都写了数据库备注**；
  `address` 唯一索引（`utf8mb4_0900_ai_ci`，大小写不敏感），`status` TINYINT 1=启用 0=停用，
  `updated_at` 靠 `ON UPDATE CURRENT_TIMESTAMP` 只在值真变时刷新。
  新增 `watchlist.py`（pymysql 延迟导入 + 凭证三级回退 + 幂等建表补列）与 4 个 API
  （`GET/POST /api/watchlist`、`PUT/DELETE /api/watchlist/<id>`），写操作与采集同一道本机闸。
  前端每次写操作都先弹自定义确认框（删除红色、默认焦点在取消、不绑回车），确认后才发请求；
  用户输入全部 `esc()` 转义，地址完整展示不截断。
  **踩过两个坑**：① 最初想在 `SET address=…, remark=…, updated_at=IF(address<=>…)` 里判断"值没变
  就不刷新时间"，但 MySQL 单表 UPDATE 赋值**从左到右求值**，轮到 IF 时 address 已是新值，比较恒真 →
  `updated_at` 永远不动；删掉那段 IF、直接依赖 `ON UPDATE CURRENT_TIMESTAMP` 才对。② 窄屏下表格
  不给 `min-width` 会被压成一列单字，改为 `min-width:820px` + 外层 `overflow-x:auto`。
- 2026-12-12 布局改为左侧导航：左侧 20%（`min-width:186px`）固定侧栏，一级导航两项 ——
  【币圈雷达】（内含【底部雷达】/【数字货币】子标签，位置与内容不变，右上角操作随子标签切换）
  与【币圈监控】（新建空白页，仅占位、未接任何数据源）。路由用 hash：`#radar` / `#stable` / `#monitor`，
  老链接 `#stable` 仍直接落在数字货币子标签。≤900px 时侧栏折叠成顶部横条。
  侧栏底部状态灯读 `/api/health.can_write` 显示「可操作 · 本机/同局域网」或「只读模式 · 公网访客」。**只改 `web/index.html`，刷新即可。**
- 2026-12-12 稳定币定时监控可在页面开关：数字货币子标签加了「定时监控」拨钮。
  **Python 线程无法从外部安全 kill**，所以关掉是让 `stable-scheduler` 到点时检查
  `STABLE_SCHED["watch"]`，False 就跳过采集+QQ推送（线程仍空转、next_at 照常推进，
  重开后下一个 30 分钟点自然恢复，不会立刻补推送）。状态落 `data/stable_watch.json`，
  重启后保持；文件缺失/坏 JSON 回退 `config.STABLE_WATCH_DEFAULT=True`。
  `POST /api/stable/watch?enabled=0|1`（本机限定，与采集同一道闸），`/api/stable.scheduler.watch` 可读。
  **只关定时，手动「采集一次」不受影响**。调度 sleep 改成 5s 分段，机器休眠后能自愈。
  改了 `config.py` / `server.py` 需重启服务。
- 2026-12-10 修「层一展开就自动收起」：根因不是采集失败，是前端 `setInterval(load, 60000)` 和采集轮询
  `setPolling()`（采集期间每 1.8s）都会调 `render()`，而 `render()` 里 `box2.innerHTML=''` 重建全部层 DOM，
  把它们重置成「只有第一层展开」。现用模块级 `LAYER_OPEN` 按 `L.key` 记住每层展开/收起状态，
  重绘时优先恢复，只有从未操作过的层才走默认规则（第一层展开）。前端改动，刷新页面即生效。
- 2026-12-09 22:40 主采集改为进程内定时：新增 `auto-collect` daemon 线程，每 `AUTO_COLLECT_INTERVAL_SEC`（默认 1800s）自动采一轮，直接复用 `start_collect_async()` 与 `COLLECT_LOCK`，不另起线程写库；上一轮没结束就跳过并记 `skips`。同时 CoinGlass 补录成功后也调用同一入口触发采集，失败则不触发。`AUTO_COLLECT_SCHED` 走 `/api/health.auto_collect` 与 `/api/latest.auto_collect`。改 `config.py` / `server.py` 需重启服务。
- `data/radar.db` 每次采集追加一条快照，不裁剪。按每小时一次算，一年约 8760 条，体积很小，不用管。
- 2026-12-04 首次实测基线：BTC 53152、26 分、杠杆层 6/40（四象限 0 分，多头拥挤）。
- 2026-12-05 社交源两次切换：twitterapi.io key 返回 `402 Payment Required` → 先换 Mastodon + Lemmy → 同日再换 Sorsa（X 搜索）为主源，免费源留作兜底。
- 2026-12-08 资金层加 ETF：Coinucation 免费接口，BTC/ETH 各 3 分，层内从原三项腾挪、总额仍 18。Farside/SosoValue/Coinglass 网页和 API 全被 Cloudflare 或付费墙挡，Coinucation 是唯一可脚本化的免费无 key 通道。
- 币安现货主域名 `api.binance.com` 会偶发 SSL EOF / 502（2026-12-08 实测整站不通），`_spot_get()` 自动切 `data-api.binance.vision` 官方镜像。fapi 没有可用镜像，挂了就标 na 不拉低总分。**别把"币安接口全挂"误判成代码 bug**——先用 curl 探 `data-api.binance.vision` 和 `fapi.binance.com` 分别确认。
- 免费抓 X 的实测结论：Nitter 全灭（410/超时）、RSSHub twitter 路由 404、X embed 时间线 429、vxTwitter/twiiit 被 Cloudflare 挡、Google/Bing/Brave 搜不到推文 ID。**免 key 只能取已知 ID 的单条推文**（syndication 8/8 成功、FxTwitter 200），没有搜索/时间线通道，所以批量情绪只能用付费 API 的免费额度。
- 第一批候选源实测：Bluesky `public.api.bsky.app` 403、Reddit JSON 403、Warpcast 401、Reddit RSS 404；只有 Mastodon / Lemmy / HN Algolia 免 key 可用。HN 没采用——它搜索 "bitcoin" 的结果大量是技术讨论，会稀释市场情绪信号。
- 局域网 IP 探测不能只靠 `UDP connect(8.8.8.8)`：开了 Clash 之类代理的 TUN/fake-ip，会拿到 `198.18.x.x` 虚拟地址，别人连不上。`server._lan_ip()` 在 macOS 上先用 `ipconfig getifaddr en0` 问物理网卡，并且只接受私网段（10/172.16-31/192.168）——代理软件的虚拟网卡直接被过滤掉。
- 2026-12-09 Coinglass 实测：官方 v4 `/api/etf/bitcoin/flow-history` 无 key 返回 `401 API key missing`，Hobbyist $35/月（年付 $29/月）起；网页 `/etf`、`/etf/bitcoin` 免费可见最新 12-07 数据，但客户端渲染，`curl` 抓 HTML 取不到。已把网页 12-07 的 BTC +214M / ETH −33.6M 补录到 `data/etf_coinglass.json`，5 日累计从 −1.80B/−320M 改善到 −1.16B/−247M，两项仍 0/3。长期自动同步需要 API key。已加 `coinglass_etf.py`：用本机 Chrome headless + CDP 等页面渲染后读 DOM，`python3 coinglass_etf.py --collect` 抓取并回写补录文件；依赖本机 Chrome，无第三方 Python 包。
- 2026-12-09 美元指数接入：`sources.dxy_index()` 双源交叉校验。逐个实测：**可用**只有 CNBC（`.DXY`，字段全含 52 周高低）+ TradingView（`TVC:DXY` scanner），两源读数常一致到小数点后 1–2 位（104.714 / 104.718，差 0.004）；**已挂** Yahoo `DX-Y.NYB`（429 限流）、stooq `dx.f`（JS 验证墙）、新浪 `hf_DINIW`/`hf_DX`（空/Forbidden）、东方财富 `100.DINIW`（空）、腾讯 `qt.gtimg.cn`（不匹配）、FRED `DTWEXBGS`（超时）、TwelveData（demo key 401）、Investing.com（403）。以 CNBC 为主源、TV 仅校验，偏差 >0.5% 记 note 但不换源。打分按绝对值分档而非 52 周分位——备源无 52 周字段，按绝对值才能保证两源口径一致、缺字段时分数可比。宏观层从政策方向腾 4 分给 DXY，层总额仍 10。另：FOMC 12/8–9 开会，决议北京时间 12/10 凌晨 3 点出，当前 93 位经济学家一致预期加息 25bp 至 4.00–4.25%，`MACRO_STANCE=hike` 与之相符；决议落地后需人工复核是否改口径。
- 2026-12-09 `radar.py all` 改为「先起 HTTP 服务，采集后台线程跑」：`cmd_all` 不再同步 `cmd_collect`，改为 `server.main(collect_on_start=True)`；`server.start_collect_async()` 用 daemon 线程 + 进程级 `COLLECT_LOCK`，`POST /api/collect` 复用同一把锁，重复触发返回 429。启动耗时从采集的几十秒降到绑定端口的时间（本机 `_lan_ip` 探测约 5s）。
- 2026-12-09 CoinGlass 补录改为进程内定时：原先 `coinglass_etf.py --collect` 只能手动跑，数据停在最后一次手动的日期。现在 `server.py` 加了 `_coinglass_scheduler`（线程名 `coinglass-sync`，daemon，随主进程起停），每天 12:00 本地时间补录，失败重试 3 次（共 4 次，间隔 120s）。为此把 `coinglass_etf.main()` 的抓取主体抽成 `fetch_and_write(timeout, dry_run, keep_profile)`，CLI 和定时线程共用，抓取逻辑只此一份。CLI 行为不变。状态走 `/api/health.coinglass_sync`。**已知限制**：线程只在主进程里活；用 `loop` 常驻而不起 server 的用户不会有自动补录。同步新增 `config.COINGLASS_SYNC_*` 五个配置项。改 `config.py` / `server.py` 需重启服务。
