#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""命令行入口。

    python3 radar.py collect          采一轮，打印分数
    python3 radar.py serve            只看板，不采集
    python3 radar.py all              起看板，采集在后台线程跑（最常用）
    python3 radar.py loop -i 3600     常驻，每小时采一次
    python3 radar.py stable           抓一轮稳定币价格（USDGO/U/USDC/USD1）
    python3 radar.py stable-loop      常驻，每半小时抓一次稳定币价格
    python3 radar.py show             打印上次结果
"""

import argparse
import json
import sys

import config
import store
import worker


def cmd_collect(_):
    r = worker.collect_once()
    if not r.get("ok"):
        print("失败:", r.get("error"))
        print("数据源:", json.dumps(r.get("errors", {}), ensure_ascii=False, indent=2))
        return 1
    res = r["result"]
    print()
    print(f"  否决闸门: {'已触发 · ' + '; '.join(res['veto']['reasons']) if res['veto']['triggered'] else '通过'}")
    print(f"  结论    : {res['verdict']} — {res['verdict_note']}")
    if res.get("errors"):
        print(f"  缺数据  : {', '.join(res['errors'].keys())}")
    return 0


def cmd_serve(a):
    import server
    sys.argv = ["server.py", "--port", str(a.port), "--host", a.host]
    server.main()
    return 0


def cmd_all(a):
    # 先把 HTTP 服务拉起来，采集放到 server 的后台线程里跑。
    # 采集要打十几个外部接口，慢的时候几十秒，不能挡住看板启动。
    import server
    sys.argv = ["server.py", "--port", str(a.port), "--host", a.host]
    server.main(collect_on_start=True)
    return 0


def cmd_loop(a):
    worker.loop(a.interval)
    return 0


def cmd_stable(a):
    import stable_worker
    r = stable_worker.collect_once(verbose=True)
    return 0 if r.get("ok") else 1


def cmd_stable_loop(a):
    import stable_worker
    stable_worker.loop(a.interval if getattr(a, 'interval', None) else config.STABLE_INTERVAL_SEC)
    return 0


def cmd_show(_):
    d = store.latest()
    if not d:
        print("还没有数据，先跑 python3 radar.py collect")
        return 1
    print(f"{d['iso']}  {d['symbol']}  ${d['price']:,.0f}  {d['chg24']:+.2f}%")
    print(f"总分 {d['total']}/100  →  {d['verdict']}")
    for l in d["layers"]:
        print(f"  {l['label']:<6s} {l['score']:>5.1f}/{l['max']:<4.0f} {l['pct']:>5.1f}%")
        for i in l["items"]:
            print(f"      [{i['status']:<4s}] {i['label']:<12s} {i['display']}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="币圈抄底雷达")
    ap.add_argument("cmd", choices=["collect", "serve", "all", "loop", "stable",
                                    "stable-loop", "show"])
    ap.add_argument("--port", type=int, default=config.PORT)
    ap.add_argument("--host", default=config.HOST)
    ap.add_argument("-i", "--interval", type=int, default=0,
                    help="循环间隔秒数；0 时各命令用各自默认值")
    a = ap.parse_args()
    handlers = {
        "collect": cmd_collect,
        "serve": cmd_serve,
        "all": cmd_all,
        "loop": cmd_loop,
        "stable": cmd_stable,
        "stable-loop": cmd_stable_loop,
        "show": cmd_show,
    }
    if a.cmd == "loop" and not a.interval:
        a.interval = config.COLLECT_INTERVAL_SEC
    return handlers[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main() or 0)
