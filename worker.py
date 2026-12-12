#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一轮完整流程：采集 -> 打分 -> 入库。"""

import time
import traceback

import indicators
import sources
import store


def collect_once(verbose=True):
    t0 = time.time()
    raw, errors = sources.collect_all()
    if not raw.get("ticker"):
        return {
            "ok": False,
            "error": "核心行情拉取失败，本轮跳过",
            "errors": errors,
        }
    result = indicators.evaluate(raw)
    result["errors"] = errors
    result["elapsed"] = round(time.time() - t0, 2)
    rid = store.save_run(result, errors)
    result["run_id"] = rid

    if verbose:
        print(f"[{result['iso']}] {result['symbol']} "
              f"${result['price']:,.0f} ({result['chg24']:+.2f}%)  "
              f"分数 {result['total']:.0f}/100 → {result['verdict']}")
        for layer in result["layers"]:
            print(f"    {layer['label']:<6s} {layer['score']:>5.1f}/{layer['max']:<4.0f} "
                  f"{layer['pct']:>5.1f}%")
        if errors:
            print(f"    数据源异常 {len(errors)} 项: {', '.join(errors.keys())}")

    return {"ok": True, "result": result}


def loop(interval, verbose=True):
    print(f"循环采集已启动，间隔 {interval}s。Ctrl-C 退出。")
    while True:
        try:
            collect_once(verbose=verbose)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已退出。")
            return
