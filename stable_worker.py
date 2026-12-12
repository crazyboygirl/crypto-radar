#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""稳定币价格后台脚本：抓价 -> 入库。每半小时一轮。

用法：
    python3 stable_worker.py              # 单次采集（给定时任务 / 手动跑）
    python3 stable_worker.py --loop       # 常驻后台，每 STABLE_INTERVAL_SEC 秒一轮
    python3 stable_worker.py --loop --interval 1800

常驻模式适合直接 `nohup ... &` 或交给进程守护；单次模式适合交给 cron / 自动化，
每半小时触发一次。两种模式写的是同一张 stable_prices 表，看板读最新一条。
"""

import argparse
import time
import traceback
from datetime import datetime, timedelta, timezone

import config
import stableprice
import store

CST = timezone(timedelta(hours=8))


def collect_once(verbose=True):
    t0 = time.time()
    snap, errors = stableprice.collect()
    snap["errors"] = errors
    snap["elapsed"] = round(time.time() - t0, 2)
    if snap["count"]:
        store.save_stable(snap)
    result = {"ok": snap["count"] > 0, "snapshot": snap}
    if verbose:
        stamp = datetime.fromtimestamp(snap["ts"], CST).strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{stamp}] 抓到 {snap['count']}/{len(config.STABLE_SYMBOLS)} 个稳定币 "
              f"· 耗时 {snap['elapsed']}s")
        for r in snap["rows"]:
            print(f"    {r['label']:<12} {r['last']:.6f}  {r['chg']:+.3f}%")
        if errors:
            print(f"    异常 {len(errors)} 项: {errors}")
    return result


def format_message(snapshot, errors=None):
    """把一轮快照拼成 QQ 推送纯文本：每行「币种：价格」，价格直接可见。"""
    lines = []
    for r in snapshot.get("rows", []):
        label = r.get("label") or r["symbol"]
        name = label.split("/")[0]           # USDGO/USDT -> USDGO
        lines.append(f"{name}：{r['last']:.4f}")
    if errors:
        lines.append("（抓取异常：" + "；".join(f"{k}:{v}" for k, v in errors.items())[:200] + "）")
    return "\n".join(lines)


def collect_and_notify(notify=True, verbose=True):
    """采集一轮 +（可选）QQ 推送。返回 collect_once 的结果。"""
    r = collect_once(verbose=verbose)
    if notify and r.get("ok"):
        try:
            import qqnotify
            msg = format_message(r["snapshot"], r["snapshot"].get("errors"))
            qqnotify.send("", msg)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
    return r


def loop(interval, verbose=True):
    print(f"稳定币价格后台脚本已启动，间隔 {interval}s（{interval//60} 分钟）。Ctrl-C 退出。",
          flush=True)
    while True:
        try:
            collect_and_notify(verbose=verbose)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已退出。", flush=True)
            return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true", help="常驻模式，按间隔循环采集")
    ap.add_argument("--interval", type=int, default=config.STABLE_INTERVAL_SEC,
                    help=f"循环间隔秒数，默认 {config.STABLE_INTERVAL_SEC}")
    a = ap.parse_args()
    if a.loop:
        loop(a.interval)
    else:
        r = collect_once()
        return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
