#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP 服务：看板 + JSON API。零第三方依赖。

    python3 server.py [--port 9811] [--host 0.0.0.0]

默认监听 0.0.0.0，局域网内其他设备可直接用 http://<本机IP>:9811 打开。
写操作默认对本机 + 同一局域网（手机）开放，见 config.TRUST_LAN / REMOTE_WRITE。
"""

import argparse
import json
import socket
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import config
import store
import worker

COLLECT_LOCK = threading.Lock()
LAST_COLLECT = {"at": 0, "state": "idle", "msg": ""}
AUTO_COLLECT_SCHED = {"enabled": False,
                      "interval": config.AUTO_COLLECT_INTERVAL_SEC,
                      "next_at": 0, "last_at": 0, "runs": 0, "skips": 0}
STABLE_LOCK = threading.Lock()
STABLE_WATCH_LOCK = threading.Lock()
LAST_STABLE = {"at": 0, "state": "idle", "msg": ""}
STABLE_SCHED = {"enabled": False, "interval": config.STABLE_INTERVAL_SEC,
                "next_at": 0, "last_at": 0, "runs": 0,
                "watch": config.STABLE_WATCH_DEFAULT}
ALPHA_LOCK = threading.Lock()
ALPHA_COLLECT = {"at": 0, "state": "idle", "msg": "", "page": 0, "pages": 0,
                 "fetched": 0, "result": None}
CG_SYNC_LOCK = threading.Lock()
CG_SYNC = {"enabled": False, "at": f"{config.COINGLASS_SYNC_HOUR:02d}:{config.COINGLASS_SYNC_MINUTE:02d}",
           "next_at": 0, "last_at": 0, "state": "idle", "msg": "",
           "runs": 0, "fails": 0, "day": None}

# ---- 地址资金流：后台定时扫描 ----
# 与上面几个线程的区别：这里要按「每个地址各自配置的间隔」轮转，不是一个全局固定周期，
# 所以 worker 只负责挑 due 的地址，间隔本身存在 wallet_watch_config 表里。
WALLET_LOCK = threading.Lock()
WALLET_STATE = {"state": "idle", "msg": "", "at": 0, "address": "", "chainId": 0,
                "fetched": 0, "written": 0, "note": ""}
WALLET_WORKER_TICK = 5          # 每 5 秒看一次有没有到点的地址
WALLET_QUEUE = []               # 正在跑 / 排队中的 (address, chainId)
WALLET_QLOCK = threading.Lock()

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


# ---------- 币圈监控地址表（MySQL）----------
def watch_api_error(e):
    """把 watchlist.WatchError 翻成 (HTTP 状态码, JSON 体)。"""
    import watchlist
    if not isinstance(e, watchlist.WatchError):
        return 500, {"ok": False, "msg": f"内部错误：{e.__class__.__name__}", "code": "error"}
    status = {
        "nopymysql": 503, "noconfig": 503, "dbconn": 503,
        "duplicate": 409, "dbsql": 500, "db": 500,
    }.get(e.code, 400)
    return status, {"ok": False, "msg": str(e), "code": e.code}


def start_collect_async():
    if not COLLECT_LOCK.acquire(blocking=False):
        return False, "上一轮还没跑完"
    LAST_COLLECT.update({"state": "running", "msg": "采集中"})

    def job():
        try:
            r = worker.collect_once(verbose=False)
            if r.get("ok"):
                res = r["result"]
                LAST_COLLECT.update({
                    "state": "ok", "at": time.time(),
                    "msg": f"{res['total']:.0f} 分 · {res['verdict']}",
                })
            else:
                LAST_COLLECT.update({"state": "error", "at": time.time(), "msg": r.get("error", "失败")})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            LAST_COLLECT.update({"state": "error", "at": time.time(), "msg": str(e)[:200]})
        finally:
            COLLECT_LOCK.release()

    threading.Thread(target=job, daemon=True).start()
    return True, "已开始采集"


def start_alpha_collect_async():
    """币安 Alpha 空投数据采集：后台线程跑，页面轮询 GET /api/alpha/collect 看进度。

    整轮约 3~6 秒（64 页并发拉取），但接口偶尔抽风会更久，所以不做同步等待。
    """
    if not ALPHA_LOCK.acquire(blocking=False):
        return False, "上一轮采集还没跑完"
    ALPHA_COLLECT.update({"state": "running", "msg": "正在从币安拉取…",
                          "page": 0, "pages": 0, "fetched": 0, "new": None, "result": None})

    def on_page(p):
        ALPHA_COLLECT.update({"page": p.get("page") or 0,
                              "pages": p.get("pages") or 0,
                              "fetched": p.get("fetched") or 0,
                              "new": p.get("new")})

    def job():
        try:
            import alphaairdrop
            # 页面【采集】走增量：只补库里没有的期号，翻到已知期号就停（通常 1~2 页）
            r = alphaairdrop.collect(on_page=on_page, incremental=True)
            if r.get("mode") == "incremental":
                if r["added"]:
                    msg = (f"增量采集 {r['pages']} 页（{r['fetched']} 条）· 新增 {r['added']} 期 / "
                           f"{r['rows']} 行 · 现共 {r['periods']} 期（最新 {r['latestSeq']}）")
                else:
                    msg = (f"增量采集 {r['pages']} 页（{r['fetched']} 条）· 没有新期号，"
                           f"库内仍 {r['periods']} 期（最新 {r['latestSeq']}）")
            else:
                msg = (f"采集 {r['periods']} 期 / {r['rows']} 行（{r['fetched']} 条配置，"
                       f"盲盒按币拆行）· 新增 {r['added']} 期 · 变更 {r['changed']} 期")
            ALPHA_COLLECT.update({"state": "ok", "at": time.time(), "result": r, "msg": msg})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            ALPHA_COLLECT.update({"state": "error", "at": time.time(), "msg": str(e)[:200]})
        finally:
            ALPHA_LOCK.release()

    threading.Thread(target=job, daemon=True).start()
    return True, "已开始采集"


# ---------------------------------------------------------------- 地址资金流扫描
def scan_wallet_async(address, chain_id, force_full=False):
    """异步扫一个地址。返回 (是否已开始, 提示)。

    全局只有一把锁：公共 RPC 有速率限制，而且同一条链上并发抓取容易被判定成滥用。
    所以并发请求一律改成「排队等」，不再直接回 429 —— 用户点「立即扫描」时
    后台定时线程正占着锁的概率并不低，直接报错会让人以为按钮坏了。
    """
    # 采集总开关：关着时连队列都不进，一个网络请求都不发
    try:
        import walletflow
        if not walletflow.get_switch()["enabled"]:
            return False, "采集总开关已关闭，先在「币圈监控」页打开再扫描"
    except Exception:                # noqa: BLE001  读开关失败时按「开」处理，与 walletflow 一致
        pass

    key = (address, int(chain_id))
    with WALLET_QLOCK:
        if key in WALLET_QUEUE:
            return True, "这个地址已经在跑或排队中，跑完就会刷新"
        WALLET_QUEUE.append(key)

    def job():
        got = WALLET_LOCK.acquire(timeout=240)
        try:
            if not got:
                WALLET_STATE.update({"state": "error", "at": time.time(),
                                     "msg": "排队超时：前面的扫描太久，稍后再试"})
                return
            import walletflow
            WALLET_STATE.update({"state": "running", "msg": "正在抓链上转账…",
                                 "at": time.time(), "address": address,
                                 "chainId": chain_id})
            r = walletflow.scan(address, chain_id, force_full=force_full)
            WALLET_STATE.update({
                "state": "ok", "at": time.time(), "fetched": r.get("fetched") or 0,
                "written": r.get("written") or 0, "note": r.get("note") or "",
                "msg": f"抓 {r.get('fetched')} 条 / 入库 {r.get('written')} 条",
            })
        except walletflow.ScanDisabled as e:
            # 排队期间总开关被关掉：不算错误，如实说明就行
            WALLET_STATE.update({"state": "off", "at": time.time(), "msg": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            WALLET_STATE.update({"state": "error", "at": time.time(), "msg": str(e)[:200]})
        finally:
            if got:
                WALLET_LOCK.release()
            with WALLET_QLOCK:
                if key in WALLET_QUEUE:
                    WALLET_QUEUE.remove(key)

    threading.Thread(target=job, daemon=True).start()
    return True, ("已开始扫描" if not WALLET_LOCK.locked() else "已排队，前面的扫完就开始")


def _wallet_worker():
    """常驻线程：按各地址自己的 interval_sec 轮转扫描。

    只在「有人配置过」的地址上工作 —— 打开过详情页就会自动登记，
    关掉页面后仍然继续跑（用户要的就是后台盯着）。
    """
    import walletflow
    while True:
        try:
            # 采集总开关：关着就一轮都不跑，连 list_due 也不查。
            # 注意这一段不能提前 break —— 打开开关后要能自己恢复，不能要用户重启。
            if not walletflow.get_switch()["enabled"]:
                if WALLET_STATE.get("state") != "off":
                    WALLET_STATE.update({"state": "off", "at": time.time(),
                                         "msg": "采集总开关已关闭，后台不采集"})
                time.sleep(WALLET_WORKER_TICK)
                continue
            due = walletflow.list_due(limit=2)
            for c in due:
                # 库里可能有「扩链时登记、后来又关掉」的地址（比如现在只开 BSC，
                # 但之前试过 Base）。直接跳过并停用，别每 5 秒白跑一次网络请求。
                try:
                    import onchain
                    if not onchain.is_enabled(c["chainId"]):
                        walletflow.set_config(c["address"], c["chainId"], enabled=False)
                        continue
                except Exception:  # noqa: BLE001
                    pass
                if not WALLET_LOCK.acquire(blocking=False):
                    break
                try:
                    WALLET_STATE.update({"state": "running", "msg": "定时扫描中…",
                                         "at": time.time(), "address": c["address"],
                                         "chainId": c["chainId"]})
                    r = walletflow.scan(c["address"], c["chainId"])
                    WALLET_STATE.update({"state": "ok", "at": time.time(),
                                         "fetched": r.get("fetched") or 0,
                                         "written": r.get("written") or 0,
                                         "note": r.get("note") or "",
                                         "msg": f"定时扫描：{r.get('fetched')} 条"})
                except walletflow.ScanDisabled:
                    pass               # 点「关」的那一刻正好在扫：安静收手，不算错
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                finally:
                    WALLET_LOCK.release()
                time.sleep(1)          # 地址之间留一口气，别把 RPC 占满
        except Exception:              # noqa: BLE001  数据库没配好时静默重试
            time.sleep(60)
        time.sleep(WALLET_WORKER_TICK)


def start_wallet_worker():
    if any(t.name == "wallet-worker" for t in threading.enumerate()):
        return
    threading.Thread(target=_wallet_worker, name="wallet-worker", daemon=True).start()



def _auto_collect_scheduler():
    """主进程内的守护线程：每 AUTO_COLLECT_INTERVAL_SEC 秒自动采集一轮。

    不自己写库，直接复用 start_collect_async() —— 与看板手动采集共用 COLLECT_LOCK，
    因此不会同时在跑两轮；若上一轮没结束就跳过本轮（记 skips），不排队堆积。
    随主进程启停，失败不影响下一轮。
    """
    interval = max(1, int(config.AUTO_COLLECT_INTERVAL_SEC))
    AUTO_COLLECT_SCHED.update({"enabled": True, "interval": interval,
                               "next_at": time.time() + interval})
    log = lambda m: print(f"[auto-collect] {m}", flush=True)
    log(f"已启动，每 {interval}s（{interval/60:g} 分钟）自动采集，随主进程退出")
    while True:
        time.sleep(interval)
        AUTO_COLLECT_SCHED["next_at"] = time.time() + interval
        ok, msg = start_collect_async()
        if ok:
            AUTO_COLLECT_SCHED.update({"last_at": time.time(),
                                       "runs": AUTO_COLLECT_SCHED["runs"] + 1})
            log(f"第 {AUTO_COLLECT_SCHED['runs']} 轮已触发采集")
        else:
            AUTO_COLLECT_SCHED["skips"] = AUTO_COLLECT_SCHED["skips"] + 1
            log(f"跳过本轮：{msg}")


def start_auto_collect_scheduler():
    """启动主采集定时线程（daemon，随主进程退出）。返回是否新启动。"""
    if any(t.name == "auto-collect" for t in threading.enumerate()):
        return False
    t = threading.Thread(target=_auto_collect_scheduler, name="auto-collect", daemon=True)
    t.start()
    return True


def _read_stable_watch():
    """读持久化开关；文件缺失/损坏一律回退默认值，绝不让开关读不出来就变成「关」。"""
    try:
        with open(config.STABLE_WATCH_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("enabled"), bool):
            return d["enabled"]
    except Exception:  # noqa: BLE001 - 文件不存在/坏 JSON 都按默认处理
        pass
    return config.STABLE_WATCH_DEFAULT


def set_stable_watch(enabled):
    """切换稳定币定时监控。原子写文件 + 更新内存标志，返回 (ok, msg)。

    注意：只改 watch 标志，不动 next_at —— 线程仍按原节奏空转，
    重新打开后到下一个 30 分钟点自然恢复，不会立刻补一轮推送打扰人。
    """
    enabled = bool(enabled)
    with STABLE_WATCH_LOCK:
        tmp = config.STABLE_WATCH_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"enabled": enabled}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(config.STABLE_WATCH_FILE)
        STABLE_SCHED["watch"] = enabled
    return True, ("已开启定时监控" if enabled else "已关闭定时监控（手动采集仍可用）")


def start_stable_async():
    """异步抓一轮稳定币价格，写 stable_prices 表。"""
    if not STABLE_LOCK.acquire(blocking=False):
        return False, "稳定币采集中，请稍候"
    LAST_STABLE.update({"state": "running", "msg": "采集中"})

    def job():
        try:
            import stable_worker
            r = stable_worker.collect_once(verbose=False)
            snap = r.get("snapshot", {})
            if r.get("ok"):
                LAST_STABLE.update({
                    "state": "ok", "at": time.time(),
                    "msg": f"{snap.get('count', 0)}/{len(config.STABLE_SYMBOLS)} 个标的",
                })
            else:
                LAST_STABLE.update({"state": "error", "at": time.time(), "msg": "抓取失败"})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            LAST_STABLE.update({"state": "error", "at": time.time(), "msg": str(e)[:200]})
        finally:
            STABLE_LOCK.release()

    threading.Thread(target=job, daemon=True).start()
    return True, "已开始采集"


def _stable_scheduler():
    """主进程内的守护线程：每 STABLE_INTERVAL_SEC 秒采集稳定币价格并 QQ 推送。

    随主进程启动、随主进程退出（daemon=True）。用 STABLE_LOCK 串行化，
    与「看板手动采集」共用同一把锁，避免同一时刻两条线程同时写库/推送。
    每轮内部把异常吃干净，单轮失败不影响下一轮。
    """
    import stable_worker
    interval = config.STABLE_INTERVAL_SEC
    # 启动即写入首推时间，避免第一轮跑完前看板把 next_at=0 显示成 1970 年
    STABLE_SCHED.update({"enabled": True, "interval": interval,
                         "next_at": time.time() + interval})
    log = lambda m: print(f"[stable-sched] {m}", flush=True)
    log(f"已启动，间隔 {interval}s（{interval // 60} 分钟），首推约 {interval // 60} 分钟后，随主进程退出")
    while True:
        # 分段睡（最多 5s 一段）：机器休眠/改系统时间后能自愈，不会睡死。
        # 开关关掉时线程仍在这里空转、next_at 照常推进，但到点不采集不推送。
        wait = STABLE_SCHED["next_at"] - time.time()
        if wait > 0:
            time.sleep(min(wait, 5))
            continue
        # 到点：先推进下次时间，再做开关判断（关掉时也推进，避免忙循环）
        STABLE_SCHED["next_at"] = time.time() + interval
        if not STABLE_SCHED["watch"]:
            log("定时监控已关闭，跳过本轮（手动采集不受影响）")
            continue
        if not STABLE_LOCK.acquire(blocking=False):
            log("上一轮未结束，跳过本轮")
            continue
        try:
            r = stable_worker.collect_and_notify(notify=True, verbose=False)
            snap = r.get("snapshot", {})
            if r.get("ok"):
                STABLE_SCHED.update({"last_at": time.time(), "runs": STABLE_SCHED["runs"] + 1})
                LAST_STABLE.update({"state": "ok", "at": time.time(),
                                    "msg": f"定时 {snap.get('count', 0)}/{len(config.STABLE_SYMBOLS)}"})
                log(f"第 {STABLE_SCHED['runs']} 轮完成：{snap.get('count', 0)} 个标的已入库并推送")
            else:
                log("本轮抓价失败，跳过推送")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            log(f"本轮异常: {e}")
        finally:
            STABLE_LOCK.release()


def start_stable_scheduler():
    """启动稳定币定时后台线程（daemon，随主进程退出）。返回是否新启动。"""
    if any(t.name == "stable-scheduler" for t in threading.enumerate()):
        return False
    STABLE_SCHED["watch"] = _read_stable_watch()   # 恢复上次页面设置的状态
    t = threading.Thread(target=_stable_scheduler, name="stable-scheduler", daemon=True)
    t.start()
    return True


def _next_cg_run_at(now=None):
    """今天/明天的补录时刻（本地时区）。"""
    now = now or datetime.now()
    target = now.replace(hour=config.COINGLASS_SYNC_HOUR,
                         minute=config.COINGLASS_SYNC_MINUTE, second=0, microsecond=0)
    if target <= now:                       # 今天的点已过 -> 排到明天
        target += timedelta(days=1)
    return target


def _cg_sync_once():
    """抓一次并写补录文件，返回 {"day","flows"}；失败抛异常。

    注意 find_chrome() 找不到浏览器时抛的是 SystemExit（不是 Exception），
    直接冒出去会静默杀死整条调度线程，所以这里转成 RuntimeError 走正常重试。
    """
    import coinglass_etf
    try:
        return coinglass_etf.fetch_and_write(timeout=config.COINGLASS_SYNC_TIMEOUT, dry_run=False)
    except SystemExit as e:
        raise RuntimeError(f"抓取前置检查失败（多半是没装 Chrome）: {e}") from None


def _coinglass_scheduler():
    """主进程内的守护线程：每天 COINGLASS_SYNC_HOUR:MINUTE 补录一次 CoinGlass ETF 净流。

    随主进程启动/退出（daemon）。失败按 COINGLASS_SYNC_RETRY 重试，间隔
    COINGLASS_SYNC_RETRY_GAP_SEC 秒；全部失败只记状态，不影响下一日。
    与手动补录共用 CG_SYNC_LOCK，避免两处同时起 Chrome。
    """
    log = lambda m: print(f"[cg-sync] {m}", flush=True)
    CG_SYNC.update({"enabled": True, "next_at": _next_cg_run_at().timestamp()})
    log(f"已启动，每天 {CG_SYNC['at']} 补录 CoinGlass ETF（失败重试 {config.COINGLASS_SYNC_RETRY} 次），随主进程退出")

    while True:
        target = _next_cg_run_at()
        CG_SYNC["next_at"] = target.timestamp()
        # 分段睡（最多 300s 一段）：机器休眠唤醒后 time.time() 跳变，left<=0 会立刻补跑当天
        while True:
            left = target.timestamp() - time.time()
            if left <= 0:
                break
            time.sleep(min(left, 300))

        attempts = 1 + max(0, int(config.COINGLASS_SYNC_RETRY))
        for i in range(1, attempts + 1):
            if not CG_SYNC_LOCK.acquire(blocking=False):
                log("上一轮还没结束，跳过本轮")
                break
            done = False
            try:
                r = _cg_sync_once()
                day = r.get("day")
                flows = r.get("flows") or {}
                CG_SYNC.update({"state": "ok", "last_at": time.time(), "day": day,
                                "runs": CG_SYNC["runs"] + 1,
                                "msg": f"{day} · " + " / ".join(
                                    f"{ {'bitcoin': 'BTC', 'ethereum': 'ETH'}.get(k, k.upper()) } "
                                    f"{v/1e6:+.2f}M" for k, v in flows.items())})
                log(f"第 {i} 次成功：{CG_SYNC['msg']}")
                done = True
            except Exception as e:  # noqa: BLE001
                msg = str(e)[:200]
                traceback.print_exc()
                log(f"第 {i}/{attempts} 次失败: {msg}")
                CG_SYNC.update({"state": "error", "last_at": time.time(),
                                "msg": f"第 {i}/{attempts} 次失败: {msg}"})
            finally:
                CG_SYNC_LOCK.release()      # 先放锁再睡，别把手动补录卡住
            if done:
                # 补录已落盘，立刻触发一轮采集让看板吃到新数据；
                # 复用 COLLECT_LOCK，若在采集就跳过，不排队堆积。
                ok, msg = start_collect_async()
                log(f"补录后触发采集：{msg}")
                break
            if i >= attempts:
                CG_SYNC["fails"] = CG_SYNC["fails"] + 1
                log("本轮全部失败，明天再试")
            else:
                gap = max(1, int(config.COINGLASS_SYNC_RETRY_GAP_SEC))
                log(f"{gap}s 后重试")
                time.sleep(gap)
        CG_SYNC["next_at"] = _next_cg_run_at().timestamp()


def start_coinglass_scheduler():
    """启动 CoinGlass 每日补录线程（daemon，随主进程退出）。返回是否新启动。"""
    if not config.COINGLASS_SYNC_ENABLED:
        return False
    if any(t.name == "coinglass-sync" for t in threading.enumerate()):
        return False
    t = threading.Thread(target=_coinglass_scheduler, name="coinglass-sync", daemon=True)
    t.start()
    return True


def _is_private(ip):
    """只认 RFC1918 私有地址。代理软件的 fake-ip（198.18/15 等）不算局域网地址。"""
    try:
        a, b = (int(x) for x in ip.split(".")[:2])
    except (ValueError, IndexError):
        return False
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)


def _lan_ip():
    """拿本机在局域网里的地址。

    注意：不能只靠 UDP connect(8.8.8.8)。开了代理软件（Clash 的 TUN/fake-ip）时，
    那样拿到的是 198.18.x.x 这种虚拟地址，别人根本连不上。
    所以在 macOS 上先直接问物理网卡。
    """
    if sys.platform == "darwin":
        for dev in ("en0", "en1", "en2", "en3", "en4", "en5", "bridge0"):
            try:
                out = subprocess.run(["ipconfig", "getifaddr", dev],
                                     capture_output=True, text=True, timeout=2)
                ip = (out.stdout or "").strip()
                if ip and _is_private(ip):
                    return ip
            except (OSError, subprocess.SubprocessError):
                continue

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        if _is_private(ip):
            return ip
    except OSError:
        pass
    finally:
        s.close()

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if _is_private(ip):
                return ip
    except OSError:
        pass
    return None


def _is_local(addr):
    """本机访问判定。::ffff:127.0.0.1 是 IPv6 映射形式，也要算本机。"""
    if not addr:
        return False
    a = addr.split("%")[0]
    return a in ("127.0.0.1", "::1", "localhost", "0.0.0.0", "::") or a.startswith("127.") \
        or a == "::ffff:127.0.0.1"


def _is_lan(addr):
    """局域网客户端判定。手机连同一个 WiFi 打开 http://<本机IP>:9811 时，
    源地址就是这台路由器下的私网 IP（192.168.x.x / 10.x / 172.16-31.x），
    开了 IPv6 的可能是 fe80:: 链路本地或 fc00::/7 唯一本地地址。

    只认私网段：公网 IP（含内网穿透、公网直连）仍按只读处理，要写还得开
    config.REMOTE_WRITE。不读 X-Forwarded-For——那个头谁都能伪造。
    """
    if not addr:
        return False
    a = addr.split("%")[0].lower()
    if a.startswith("::ffff:"):        # IPv4-mapped IPv6 → 拆出 IPv4 再判
        a = a[7:]
    if _is_private(a):
        return True
    if a.startswith("169.254."):       # IPv4 链路本地（手机热点直连偶尔是这个）
        return True
    if a.startswith("fe80:") or a.startswith("fc") or a.startswith("fd"):
        return True
    return False


def _can_write(addr):
    """写操作总闸门：本机 / 受信局域网 / 显式放开 REMOTE_WRITE。"""
    return (_is_local(addr)
            or (config.TRUST_LAN and _is_lan(addr))
            or bool(config.REMOTE_WRITE))


class Handler(BaseHTTPRequestHandler):
    server_version = "BottomRadar/1.0"

    def log_message(self, fmt, *args):  # 静音，避免刷屏
        # 注意：send_error() 会走 log_error() -> log_message("code %d, message %s", 404, "...")
        # 此时 args[0] 是 int，不能直接做 `in` 判断，否则 TypeError。先拼成字符串再筛。
        try:
            text = fmt % args
        except Exception:  # noqa: BLE001
            text = " ".join(str(a) for a in (fmt,) + args)
        if "/api/" in text or "favicon" in text:
            return
        # send_error() 会额外打一行 "code 404, message not found"，请求行里已有 404，去掉重复
        if text.startswith("code 404,"):
            return
        sys.stderr.write("%s - %s\n" % (self.client_address[0], text))

    # ---------- 工具 ----------
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path):
        if not path.exists() or not path.is_file():
            self.send_error(404, "not found")
            return
        ext = path.suffix.lower()
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _can_write(self):
        """写操作闸门：本机或显式放开 REMOTE_WRITE。"""
        return _can_write(self.client_address[0])

    def _body(self, limit=64 * 1024):
        """读 JSON 请求体。非法/超长一律返回 {}，交给业务层报校验错。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if n <= 0 or n > limit:
            return {}
        raw = self.rfile.read(n)
        try:
            d = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return d if isinstance(d, dict) else {}

    # ---------- 路由 ----------
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        q = parse_qs(u.query)

        if p in ("/", "/index.html"):
            self._file(config.WEB / "index.html")
            return
        if p == "/api/latest":
            d = store.latest()
            if not d:
                self._json({"empty": True, "collect": LAST_COLLECT,
                            "auto_collect": dict(AUTO_COLLECT_SCHED)})
                return
            d["collect"] = LAST_COLLECT
            d["auto_collect"] = dict(AUTO_COLLECT_SCHED)
            d["runs"] = store.run_count()
            self._json(d)
            return
        if p == "/api/history":
            days = int((q.get("days") or ["90"])[0])
            self._json({"days": days, "points": store.history(days)})
            return
        if p == "/api/stable":
            d = store.latest_stable()
            if not d:
                self._json({"empty": True, "collect": LAST_STABLE,
                            "scheduler": dict(STABLE_SCHED)})
                return
            d["collect"] = LAST_STABLE
            d["scheduler"] = dict(STABLE_SCHED)
            d["runs"] = store.stable_count()
            self._json(d)
            return
        if p == "/api/watchlist":
            try:
                import watchlist
                kw = watchlist.normalize_query((q.get("q") or [""])[0])
                focus_only = (q.get("focus") or [""])[0].strip().lower() in ("1", "true", "on")
                rows = watchlist.list_rows(q=kw, focus_only=focus_only)
                self._json({"ok": True, "rows": rows, "count": len(rows),
                            "query": kw, "focusOnly": focus_only,
                            # 全表条数：让前端能区分「库里就这么多」和「被筛选掉了」
                            "total": watchlist.count_rows(),
                            "matched": watchlist.count_rows(kw, focus_only) if (kw or focus_only) else len(rows),
                            "db": watchlist.db_label(),
                            "can_write": _can_write(self.client_address[0])})
            except Exception as e:  # noqa: BLE001
                status, body = watch_api_error(e)
                self._json(body, status)
            return
        if p == "/api/alpha":
            try:
                import alphaairdrop
                kw = (q.get("q") or [""])[0]
                chain = (q.get("chain") or [""])[0].strip()
                rows = alphaairdrop.list_rows(q=kw, chain=chain)
                self._json({"ok": True, "rows": rows, "count": len(rows),
                            # 统计基于「本次筛选结果」，前端改筛选时能即时显示对应概览
                            "summary": alphaairdrop.summary(rows),
                            "chains": alphaairdrop.chains(),
                            "collect": ALPHA_COLLECT,
                            "canWrite": _can_write(self.client_address[0]),
                            "db": alphaairdrop.db_label()})
            except Exception as e:  # noqa: BLE001
                status, body = watch_api_error(e)
                self._json(body, status)
            return
        if p == "/api/alpha/collect":
            # 采集进度轮询用：独立端点，避免每次查进度都把 383 行数据重拉一遍
            self._json({"ok": True, "state": ALPHA_COLLECT})
            return
        if p.startswith("/address/"):
            # 地址详情页：真路径而不是 hash，刷新 / 新标签 / 分享链接都能直接打开。
            # 前端看到 pathname 以 /address/ 开头就切到这个视图。
            self._file(config.WEB / "index.html")
            return
        if p == "/api/wallet/overview":
            self._wallet_overview(q)
            return
        if p == "/api/wallet/transfers":
            self._wallet_transfers(q)
            return
        if p == "/api/wallet/counterparties":
            self._wallet_counterparties(q)
            return
        if p == "/api/wallet/config":
            self._wallet_config_get(q)
            return
        if p == "/api/wallet/scan/state":
            self._json({"ok": True, "state": dict(WALLET_STATE),
                        "busy": WALLET_LOCK.locked()})
            return
        if p == "/api/wallet/switch":
            self._switch_get()
            return
        if p == "/api/health":
            self._json({
                "ok": True,
                "port": self.server.server_address[1],
                "runs": store.run_count(),
                "local": _is_local(self.client_address[0]),
                "can_write": _can_write(self.client_address[0]),
                "coinglass_sync": dict(CG_SYNC),
                "auto_collect": dict(AUTO_COLLECT_SCHED),
            })
            return
        if p.startswith("/web/"):
            rel = p[len("/web/"):]
            if ".." in rel:
                self.send_error(403)
                return
            self._file(config.WEB / rel)
            return
        self.send_error(404, "not found")

    # ---------- 地址资金流（/address/<addr> 页面的数据） ----------
    def _wallet_args(self, q, body=None):
        """解析并校验 address / chain。失败时已经写好响应，返回 None。"""
        src = body or {}
        addr = str(src.get("address") or (q.get("addr") or [""])[0]).strip()
        raw_chain = src.get("chain") or src.get("chainId") or (q.get("chain") or [1])[0]
        try:
            chain_id = int(raw_chain)
        except (TypeError, ValueError):
            chain_id = 1
        if not addr:
            self._json({"ok": False, "msg": "缺少 address 参数"}, 400)
            return None
        import onchain
        if not onchain.is_evm(addr):
            self._json({"ok": False, "msg": "只支持 0x 开头的 EVM 地址，"
                                            "BTC/Tron 地址暂不支持资金流分析"}, 400)
            return None
        if not onchain.is_enabled(chain_id):
            self._json({"ok": False,
                        "msg": f"链 {chain_id} 暂未启用，当前只开了 BSC（56）。"
                               f"其它链的适配器已留好，扩链只需改 onchain.ENABLED_CHAINS"}, 400)
            return None
        return onchain.normalize_addr(addr), chain_id

    @staticmethod
    def _hours_arg(q, body=None):
        raw = (body or {}).get("hours") or (q.get("hours") or ["24"])[0]
        try:
            h = int(raw)
        except (TypeError, ValueError):
            h = 24
        return max(1, min(h, 24 * 30))

    def _wallet_overview(self, q):
        got = self._wallet_args(q)
        if not got:
            return
        addr, chain_id = got
        hours = self._hours_arg(q)
        try:
            import onchain
            import walletflow
            cid, info = onchain.chain_info(chain_id)
            cfg = walletflow.ensure_config(addr, cid)
            rows = walletflow.window_rows(addr, cid, hours)
            verdict = onchain.verdict(rows) if rows else {
                "label": "暂无数据", "level": 3, "ratio": 0.5, "buy_usd": 0, "sell_usd": 0,
                "net_usd": 0, "dex_buy_usd": 0, "dex_sell_usd": 0, "cex_in_usd": 0,
                "cex_out_usd": 0, "stable_in_usd": 0, "stable_out_usd": 0,
                "enough_sample": False, "reasons": ["还没有扫到转账记录"],
            }
            cov = walletflow.last_seen(addr, cid)
            can_write = _can_write(self.client_address[0])
            busy = WALLET_LOCK.locked()
            # 首次打开自动抓一轮：否则用户进来只看到空表，以为坏了。
            # 判据必须是「从没扫过」而不是「库里 0 条」—— 一个真的没有白名单币转账
            # 的地址永远存不进 0 条以上，用 stored==0 当条件会让页面每次轮询都重开一轮
            # 3 天全量扫描，公共节点被自己打满，页面还会一直卡在「正在首次采集」。
            sw = walletflow.get_switch()
            if not (cfg or {}).get("lastScanAt") and can_write and not busy and sw["enabled"]:
                scan_wallet_async(addr, cid, force_full=True)
            self._json({
                "ok": True, "address": addr, "chainId": cid,
                "chainName": info["name"], "native": info["native"],
                "hours": hours, "config": cfg, "verdict": verdict,
                "selfKind": onchain.addr_kind(cid, addr, allow_rpc=sw["enabled"]),
                "byToken": walletflow.by_token(addr, cid, hours),
                "coverage": cov, "canWrite": can_write,
                "scanning": WALLET_LOCK.locked(), "scan": dict(WALLET_STATE),
                "switch": sw,
                "source": {"full": info["full"], "tokens": len(info["whitelist"]),
                           "firstDays": walletflow.FIRST_DAYS},
                "chains": onchain.enabled_chains(),
            })
        except Exception as e:  # noqa: BLE001
            status, body = watch_api_error(e)
            self._json(body, status)

    def _wallet_transfers(self, q):
        got = self._wallet_args(q)
        if not got:
            return
        addr, chain_id = got
        try:
            import walletflow
            cid, _info = __import__("onchain").chain_info(chain_id)
            try:
                limit = max(1, min(int((q.get("limit") or ["100"])[0]), 500))
            except (TypeError, ValueError):
                limit = 100
            try:
                offset = max(0, int((q.get("offset") or ["0"])[0]))
            except (TypeError, ValueError):
                offset = 0
            valued = (q.get("valued") or ["0"])[0].lower() in ("1", "true", "on")
            d = walletflow.transfers(addr, cid, self._hours_arg(q), limit, offset, valued)
            self._json({"ok": True, **d, "limit": limit, "offset": offset})
        except Exception as e:  # noqa: BLE001
            status, body = watch_api_error(e)
            self._json(body, status)

    def _wallet_counterparties(self, q):
        got = self._wallet_args(q)
        if not got:
            return
        addr, chain_id = got
        try:
            import onchain
            import walletflow
            cid, _info = onchain.chain_info(chain_id)
            try:
                limit = max(1, min(int((q.get("limit") or ["50"])[0]), 200))
            except (TypeError, ValueError):
                limit = 50
            try:
                min_usd = max(0.0, float((q.get("min") or ["0"])[0]))
            except (TypeError, ValueError):
                min_usd = 0.0
            rows = walletflow.counterparties(addr, cid, self._hours_arg(q), min_usd, limit)
            for r in rows:
                r["label"] = onchain.CEX_ADDRESSES.get(r["address"]) or \
                             onchain.DEX_ADDRESSES.get(r["address"]) or ""
            self._json({"ok": True, "rows": rows, "minUsd": min_usd})
        except Exception as e:  # noqa: BLE001
            status, body = watch_api_error(e)
            self._json(body, status)

    def _wallet_config_get(self, q):
        got = self._wallet_args(q)
        if not got:
            return
        addr, chain_id = got
        try:
            import onchain
            import walletflow
            cid, info = onchain.chain_info(chain_id)
            cfg = walletflow.ensure_config(addr, cid)
            self._json({"ok": True, "config": cfg, "chainName": info["name"],
                        "canWrite": _can_write(self.client_address[0]),
                        "minInterval": walletflow.MIN_INTERVAL,
                        "maxInterval": walletflow.MAX_INTERVAL})
        except Exception as e:  # noqa: BLE001
            status, body = watch_api_error(e)
            self._json(body, status)

    def _switch_get(self):
        """采集总开关状态。带上 worker 概况，页面据此显示「已停 / 正在跑第几个」。"""
        try:
            import walletflow
            sw = walletflow.get_switch()
            self._json({"ok": True, "switch": sw, "state": dict(WALLET_STATE),
                        "busy": WALLET_LOCK.locked(), "queued": len(WALLET_QUEUE),
                        "canWrite": _can_write(self.client_address[0])})
        except Exception as e:  # noqa: BLE001
            status, body = watch_api_error(e)
            self._json(body, status)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/collect":
            if not _can_write(self.client_address[0]):
                self._json({"ok": False, "msg": "采集只允许在局域网内发起"}, 403)
                return
            ok, msg = start_collect_async()
            self._json({"ok": ok, "msg": msg, "state": LAST_COLLECT}, 202 if ok else 429)
            return
        if u.path == "/api/stable/collect":
            if not _can_write(self.client_address[0]):
                self._json({"ok": False, "msg": "采集只允许在局域网内发起"}, 403)
                return
            ok, msg = start_stable_async()
            self._json({"ok": ok, "msg": msg, "state": LAST_STABLE}, 202 if ok else 429)
            return
        if u.path == "/api/alpha/collect":
            if not self._can_write():
                self._json({"ok": False, "msg": "采集只允许在运行服务的本机或同一局域网发起"}, 403)
                return
            ok, msg = start_alpha_collect_async()
            self._json({"ok": ok, "msg": msg, "state": ALPHA_COLLECT}, 202 if ok else 429)
            return
        if u.path == "/api/stable/watch":
            if not _can_write(self.client_address[0]):
                self._json({"ok": False, "msg": "切换只允许在局域网内发起"}, 403)
                return
            raw = (q.get("enabled") or [""])[0].strip().lower()
            if raw not in ("0", "1", "true", "false", "on", "off"):
                self._json({"ok": False, "msg": "enabled 参数只接受 0/1"}, 400)
                return
            ok, msg = set_stable_watch(raw in ("1", "true", "on"))
            self._json({"ok": ok, "msg": msg, "watch": STABLE_SCHED["watch"]})
            return
        if u.path == "/api/wallet/switch":
            if not self._can_write():
                self._json({"ok": False, "msg": "改总开关只允许在运行服务的本机或同一局域网发起"}, 403)
                return
            body = self._body()
            raw = body.get("enabled")
            if isinstance(raw, bool):
                want = raw
            elif str(raw).lower() in ("1", "true", "on", "yes"):
                want = True
            elif str(raw).lower() in ("0", "false", "off", "no"):
                want = False
            else:
                self._json({"ok": False, "msg": "enabled 参数只接受 true/false 或 0/1"}, 400)
                return
            try:
                import walletflow
                sw = walletflow.set_switch(want, by=f"{self.client_address[0]}")
                if want:
                    # 打开后立刻把状态从 off 翻过来，页面不用等下一轮 tick
                    if WALLET_STATE.get("state") == "off":
                        WALLET_STATE.update({"state": "idle", "at": time.time(),
                                             "msg": "总开关已打开，等下一个到点地址"})
                    msg = "已打开，后台按各地址间隔继续采集"
                else:
                    WALLET_STATE.update({"state": "off", "at": time.time(),
                                         "msg": "采集总开关已关闭，后台不采集"})
                    msg = ("已关闭，不再有新采集" +
                           ("（正在跑的那一轮会跑完）" if WALLET_LOCK.locked() else ""))
                self._json({"ok": True, "switch": sw, "msg": msg,
                            "state": dict(WALLET_STATE)})
            except Exception as e:  # noqa: BLE001
                status, payload = watch_api_error(e)
                self._json(payload, status)
            return
        if u.path == "/api/wallet/scan":
            if not self._can_write():
                self._json({"ok": False, "msg": "扫描只允许在运行服务的本机或同一局域网发起"}, 403)
                return
            body = self._body()
            got = self._wallet_args(q, body)
            if not got:
                return
            addr, chain_id = got
            # 总开关关着时给 409（冲突）而不是 429（限速）—— 429 会让人以为是节点限流，
            # 去重试反而更糟
            try:
                import walletflow
                if not walletflow.get_switch()["enabled"]:
                    self._json({"ok": False, "switch": walletflow.get_switch(),
                                "msg": "采集总开关已关闭，先在「币圈监控」页打开再扫描"}, 409)
                    return
            except Exception:      # noqa: BLE001  读开关失败就按「开」继续，与别处一致
                pass
            ok, msg = scan_wallet_async(addr, chain_id, force_full=bool(body.get("full")))
            self._json({"ok": ok, "msg": msg, "state": dict(WALLET_STATE)}, 202 if ok else 429)
            return
        if u.path == "/api/wallet/config":
            if not self._can_write():
                self._json({"ok": False, "msg": "改配置只允许在运行服务的本机或同一局域网发起"}, 403)
                return
            body = self._body()
            got = self._wallet_args(q, body)
            if not got:
                return
            addr, chain_id = got
            try:
                import walletflow
                cfg = walletflow.set_config(addr, chain_id,
                                            interval_sec=body.get("intervalSec"),
                                            enabled=body.get("enabled"),
                                            pages=body.get("pages"))
                self._json({"ok": True, "config": cfg, "msg": "已保存"})
            except Exception as e:  # noqa: BLE001
                status, payload = watch_api_error(e)
                self._json(payload, status)
            return
        if u.path == "/api/watchlist":
            if not self._can_write():
                self._json({"ok": False, "msg": "增删改只允许在局域网内发起"}, 403)
                return
            body = self._body()
            try:
                import watchlist
                new_id = watchlist.create(body.get("address"), body.get("remark") or "",
                                          body.get("tag") or "",
                                          body.get("status"), body.get("focused"))
                self._json({"ok": True, "id": new_id, "msg": "已添加"}, 201)
            except Exception as e:  # noqa: BLE001
                status, payload = watch_api_error(e)
                self._json(payload, status)
            return
        self.send_error(404, "not found")

    # ---------- 监控地址：改 / 删 ----------
    def _watch_target(self):
        """/api/watchlist/<id> 取出 id；路径不对返回 None。"""
        p = urlparse(self.path).path
        if not p.startswith("/api/watchlist/"):
            return None
        tail = p[len("/api/watchlist/"):].strip("/")
        return int(tail) if tail.isdigit() else None

    def do_PUT(self):
        rid = self._watch_target()
        if rid is None:
            self.send_error(404, "not found")
            return
        if not self._can_write():
            self._json({"ok": False, "msg": "修改只允许在局域网内发起"}, 403)
            return
        body = self._body()
        try:
            import watchlist
            n = watchlist.update(rid, body.get("address"), body.get("remark") or "",
                                 body.get("tag"), body.get("status"), body.get("focused"))
            if not n:
                self._json({"ok": False, "msg": "记录不存在，可能已被删除", "code": "notfound"}, 404)
                return
            self._json({"ok": True, "msg": "已保存"})
        except Exception as e:  # noqa: BLE001
            status, payload = watch_api_error(e)
            self._json(payload, status)

    def do_DELETE(self):
        rid = self._watch_target()
        if rid is None:
            self.send_error(404, "not found")
            return
        if not self._can_write():
            self._json({"ok": False, "msg": "删除只允许在局域网内发起"}, 403)
            return
        try:
            import watchlist
            n = watchlist.delete(rid)
            if not n:
                self._json({"ok": False, "msg": "记录不存在，可能已被删除", "code": "notfound"}, 404)
                return
            self._json({"ok": True, "msg": "已删除"})
        except Exception as e:  # noqa: BLE001
            status, payload = watch_api_error(e)
            self._json(payload, status)


def main(collect_on_start=False):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=config.PORT)
    ap.add_argument("--host", default=config.HOST)
    a = ap.parse_args()

    store.init()
    # 主采集定时线程：每 AUTO_COLLECT_INTERVAL_SEC 秒自动采一轮（与手动采集共用锁）
    start_auto_collect_scheduler()
    # 地址资金流的定时扫描线程：按每个地址自己配置的间隔轮转（默认 5 分钟）
    start_wallet_worker()
    # 稳定币定时采集+QQ推送：随主进程启动的daemon线程，主进程退出即终止
    start_stable_scheduler()
    # CoinGlass ETF 每日定时补录：同样随主进程起停
    start_coinglass_scheduler()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    # flush=True：输出被重定向到日志文件时也能立刻看到地址
    print(f"底部雷达看板: http://127.0.0.1:{a.port}", flush=True)
    if a.host in ("0.0.0.0", "", "::"):
        ip = _lan_ip()
        if ip:
            print(f"局域网访问:   http://{ip}:{a.port}", flush=True)
        else:
            print("局域网访问:   没探测到私有网段地址，检查下 WiFi 是否连上", flush=True)
        print("  · 手机/别的电脑要在同一个 WiFi 下", flush=True)
        print("  · 首次启动若弹出防火墙提示，必须选「允许」", flush=True)
        print(f"  · 手机同 WiFi 打开即可读写（TRUST_LAN={config.TRUST_LAN}）；"
              f"公网 IP {'也放行' if config.REMOTE_WRITE else '只读'}，看板无鉴权，别映射到公网", flush=True)
    else:
        print(f"仅本机可访问（host={a.host}）", flush=True)
    if collect_on_start:
        ok, msg = start_collect_async()
        print(f"后台采集: {msg}", flush=True)
    print("(Ctrl-C 停止)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
