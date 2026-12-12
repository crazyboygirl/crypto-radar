#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 CoinGlass 网页抓取 BTC/ETH 现货 ETF 最新单日净流。

为什么不用官方 API：
    CoinGlass 官方 v4 `/api/etf/{bitcoin,ethereum}/flow-history` 需要
    Hobbyist 及以上的 API key，无 key 返回 `401 API key missing`。
    网页 `https://www.coinglass.com/etf` 免费可见，但数据是客户端渲染，
    curl 直接抓 HTML 只能拿到 “—”，所以这里用本机 Chrome headless +
    Chrome DevTools Protocol（CDP）等页面渲染完，再读 DOM.innerText。

输出：
    data/etf_coinglass.json
    格式与 sources.py:etf_flows() 的补录读取逻辑一致：
    {"bitcoin":[{"day":"2026-12-07","total_usd":214000000}], "ethereum":[...]}

用法：
    python3 coinglass_etf.py                 # 抓取并写补录文件
    python3 coinglass_etf.py --dry-run       # 只打印，不写
    python3 coinglass_etf.py --collect       # 抓完顺带跑 radar.py collect
    python3 coinglass_etf.py --timeout 45    # 自定义页面等待秒数

依赖：
    macOS 安装 Google Chrome / Chromium / Edge 任一即可。
    纯 Python 标准库，没有第三方包。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
OUT_FILE = ROOT / "data" / "etf_coinglass.json"
PAGE_URL = "https://www.coinglass.com/etf"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
]


def find_chrome() -> str:
    for p in CHROME_CANDIDATES:
        if Path(p).is_file() and os.access(p, os.X_OK):
            return p
    for name in ("google-chrome", "chromium", "chromium-browser", "msedge"):
        p = shutil.which(name)
        if p:
            return p
    raise SystemExit("未找到 Chrome/Chromium/Edge。请先安装 Google Chrome，或改脚本里的 CHROME_CANDIDATES。")


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------- 最小 CDP WebSocket 客户端 ----------------
# 只实现本脚本需要的部分：握手、发送文本帧、接收文本帧（含分片）、Runtime.evaluate。
# 不引第三方 websocket 包，保持项目纯标准库。

def ws_connect(ws_url: str, timeout: float = 20.0) -> socket.socket:
    u = urlparse(ws_url)
    s = socket.create_connection((u.hostname, u.port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
           "Upgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
    s.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            raise RuntimeError("WebSocket 握手时连接被关闭")
        buf += chunk
    status = buf.split(b"\r\n", 1)[0]
    if b"101" not in status:
        raise RuntimeError("WebSocket 握手失败: " + status.decode("latin1", "replace"))
    return s


def recv_exact(s: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = s.recv(n - len(out))
        if not chunk:
            raise EOFError("socket closed")
        out += chunk
    return out


def ws_send_text(s: socket.socket, text: str) -> None:
    data = text.encode("utf-8")
    mask = os.urandom(4)
    n = len(data)
    hdr = bytearray([0x81])  # FIN + text
    if n < 126:
        hdr.append(0x80 | n)
    elif n < 65536:
        hdr.append(0x80 | 126)
        hdr += struct.pack("!H", n)
    else:
        hdr.append(0x80 | 127)
        hdr += struct.pack("!Q", n)
    hdr += mask
    s.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def ws_recv_text(s: socket.socket) -> str:
    """读一条完整文本消息；处理分片和控制帧（ping 直接忽略）。"""
    chunks: list[bytes] = []
    first_op = None
    while True:
        h = recv_exact(s, 2)
        fin = bool(h[0] & 0x80)
        op = h[0] & 0x0F
        n = h[1] & 0x7F
        masked = bool(h[1] & 0x80)
        if n == 126:
            n = struct.unpack("!H", recv_exact(s, 2))[0]
        elif n == 127:
            n = struct.unpack("!Q", recv_exact(s, 8))[0]
        mk = recv_exact(s, 4) if masked else None
        payload = recv_exact(s, n)
        if mk:
            payload = bytes(b ^ mk[i % 4] for i, b in enumerate(payload))
        if op == 8:  # close
            raise EOFError("WebSocket closed by server")
        if op == 9:  # ping -> pong
            # 简化：不回复 pong，CDP 一般不发 ping
            continue
        if op in (1, 0):  # text / continuation
            if first_op is None:
                first_op = op
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8", "replace")


class CDP:
    def __init__(self, ws_url: str):
        self.sock = ws_connect(ws_url)
        self._id = 0

    def send(self, method: str, params: dict | None = None) -> int:
        self._id += 1
        msg = {"id": self._id, "method": method}
        if params:
            msg["params"] = params
        ws_send_text(self.sock, json.dumps(msg))
        return self._id

    def wait(self, rid: int) -> dict:
        while True:
            msg = json.loads(ws_recv_text(self.sock))
            if msg.get("id") == rid:
                return msg

    def eval(self, expression: str):
        rid = self.send("Runtime.evaluate",
                        {"expression": expression, "returnByValue": True})
        msg = self.wait(rid)
        result = msg.get("result", {})
        if result.get("exceptionDetails"):
            raise RuntimeError("页面 JS 执行失败: " + json.dumps(result["exceptionDetails"])[:300])
        return result.get("result", {}).get("value")

    def close(self):
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------- 页面解析 ----------------

def parse_money(raw: str) -> float | None:
    s = raw.strip().replace("−", "-").replace("$", "").replace(",", "")
    if not s or s in ("-", "--", "—"):
        return None
    mult = 1.0
    if s[-1].upper() in ("K", "M", "B"):
        mult = {"K": 1e3, "M": 1e6, "B": 1e9}[s[-1].upper()]
        s = s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return None


def parse_flow(text: str, label: str) -> float | None:
    """抓 'Bitcoin ETF Net Flows' 后面那一个金额。"""
    m = re.search(
        re.escape(label) + r"\s*\n?\s*([+−\-]?\$?[\d,]+(?:\.\d+)?\s*[KMB]?)",
        text,
    )
    return parse_money(m.group(1)) if m else None


def parse_update_day(text: str) -> str | None:
    m = re.search(r"Last update\s*:\s*(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)
    # 兜底：Dec 08, 2026
    m = re.search(r"Last update\s*:\s*([A-Z][a-z]{2} \d{1,2}, \d{4})", text)
    if m:
        try:
            return datetime.strptime(m.group(1), "%b %d, %Y").strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


def wait_for_data(cdp: CDP, timeout_sec: float) -> str:
    """轮询 innerText，直到 BTC/ETH 金额从 '—' 变成数字。"""
    deadline = time.time() + timeout_sec
    last = ""
    while time.time() < deadline:
        try:
            txt = cdp.eval("document.body.innerText") or ""
        except Exception:  # noqa: BLE001
            txt = ""
        if txt:
            last = txt
            btc = parse_flow(txt, "Bitcoin ETF Net Flows")
            eth = parse_flow(txt, "Ethereum ETF Net Flows")
            if btc is not None or eth is not None:
                return txt
        time.sleep(1.2)
    return last


def check_blocked(text: str) -> None:
    lowered = text.lower()
    for bad in ("just a moment", "enable javascript", "cf-challenge", "access denied"):
        if bad in lowered:
            raise RuntimeError(f"页面被拦截或未加载：命中关键字 {bad!r}")


def merge_override(day: str, flows: dict[str, float]) -> dict:
    data = {}
    if OUT_FILE.exists():
        try:
            data = json.loads(OUT_FILE.read_text())
        except Exception:  # noqa: BLE001
            data = {}
    for asset, usd in flows.items():
        rows = [r for r in (data.get(asset) or []) if isinstance(r, dict) and r.get("day") != day]
        rows.append({"day": day, "total_usd": usd})
        rows.sort(key=lambda r: str(r.get("day", "")))
        data[asset] = rows[-60:]
    data["source"] = "CoinGlass web: https://www.coinglass.com/etf"
    data["fetched_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    data["latest_day"] = day
    data["note"] = ("CoinGlass 网页抓取（Chrome headless + CDP）。官方 API 需 Hobbyist key；"
                    "本文件补录 Coinucation 尚未更新的日期，total_usd 单位美元，"
                    "同日会被 Coinucation 后续数据去重覆盖。")
    return data


def atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def fetch_and_write(timeout: float = 30.0, dry_run: bool = False,
                    keep_profile: bool = False) -> dict:
    """抓一次 CoinGlass 并写补录文件。失败抛异常，不吞错，也不打印任何东西。

    返回值：{"day": "2026-12-08", "flows": {"bitcoin": 4.18e8, ...}, "written": bool}
    供两处调用：CLI 的 main()，以及 server.py 里每天定时补录的 daemon 线程。
    """
    chrome = find_chrome()
    port = free_port()
    profile = tempfile.mkdtemp(prefix="cg-etf-")
    proc = None
    cdp = None
    try:
        proc = subprocess.Popen(
            [
                chrome, "--headless", "--disable-gpu", "--no-sandbox",
                "--no-first-run", "--no-default-browser-check",
                "--no-proxy-server", "--disable-blink-features=AutomationControlled",
                f"--user-agent={UA}", f"--user-data-dir={profile}",
                f"--remote-debugging-port={port}", PAGE_URL,
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        # 等 Chrome 的调试端口起来，拿到页面 target
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        target = None
        for _ in range(40):
            try:
                with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
                    tabs = json.loads(r.read().decode("utf-8", "replace"))
                pages = [t for t in tabs if t.get("type") == "page" and "coinglass" in t.get("url", "")]
                if pages:
                    target = pages[0]
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)
        if not target:
            raise RuntimeError("Chrome 调试端口未就绪，或页面 target 没打开")

        cdp = CDP(target["webSocketDebuggerUrl"])
        cdp.send("Runtime.enable")
        text = wait_for_data(cdp, timeout)
        check_blocked(text)

        day = parse_update_day(text)
        btc = parse_flow(text, "Bitcoin ETF Net Flows")
        eth = parse_flow(text, "Ethereum ETF Net Flows")
        if not day:
            raise RuntimeError("没解析到 Last update 日期")
        if btc is None and eth is None:
            raise RuntimeError("BTC/ETH 净流仍是占位符，页面数据没加载出来")

        # 日期不能太旧（ETF 周末/假期会滞后，给 10 天余量）
        try:
            d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            raise RuntimeError(f"日期格式不对: {day}")
        age_days = (datetime.now(timezone.utc) - d).days
        if age_days > 10:
            raise RuntimeError(f"页面最新日期 {day} 已滞后 {age_days} 天，拒绝写入")

        flows: dict[str, float] = {}
        if btc is not None:
            if abs(btc) > 5e9:
                raise RuntimeError(f"BTC 金额异常: {btc}")
            flows["bitcoin"] = btc
        if eth is not None:
            if abs(eth) > 5e9:
                raise RuntimeError(f"ETH 金额异常: {eth}")
            flows["ethereum"] = eth

        written = False
        if not dry_run:
            atomic_write(OUT_FILE, merge_override(day, flows))
            written = True
        return {"day": day, "flows": flows, "written": written}
    finally:
        if cdp:
            cdp.close()
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                proc.kill()
        if not keep_profile:
            shutil.rmtree(profile, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="抓取 CoinGlass 网页上的 BTC/ETH ETF 最新净流")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写 data/etf_coinglass.json")
    ap.add_argument("--collect", action="store_true", help="写完后运行 radar.py collect")
    ap.add_argument("--timeout", type=float, default=30.0, help="页面等待秒数，默认 30")
    ap.add_argument("--keep-profile", action="store_true", help="保留临时 Chrome profile，调试用")
    args = ap.parse_args()

    r = fetch_and_write(timeout=args.timeout, dry_run=args.dry_run,
                        keep_profile=args.keep_profile)
    day, flows, written = r["day"], r["flows"], r["written"]
    print(f"CoinGlass 最新交易日 {day}")
    for k, v in flows.items():
        print(f"  {k:8s} {v/1e6:+.2f}M")
    if not written:
        print("dry-run：不写文件")
        return 0
    data = json.loads(OUT_FILE.read_text())
    print(f"已写入 {OUT_FILE.relative_to(ROOT)}"
          f"（btc {len(data.get('bitcoin', []))} 条 / eth {len(data.get('ethereum', []))} 条）")
    if args.collect:
        print("运行 radar.py collect ...")
        subprocess.run([sys.executable, "radar.py", "collect"], cwd=ROOT, check=False)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as e:  # noqa: BLE001
        print(f"抓取失败: {e}", file=sys.stderr)
        raise SystemExit(1)
