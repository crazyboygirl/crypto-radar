#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QQ 推送：复用 web3-monitor 项目里现成的 pushplus(qq) 配置，不在本项目复制凭据。

配置来源只有一个：~/zzywork/web3-monitor/config.json 的 notify.wechat。
取当前启用的渠道（active，默认 pushplus_qq），按 type=pushplus / channel=qq 推送。
与 web3-monitor/monitor.py 的 send_wechat 同协议：POST https://www.pushplus.plus/send
  {token, title, content, template:"txt", channel:"qq", option:<4位渠道编码>}
token/option 都从那份 config 读，本项目不存密钥。

设计原则：推送失败只记日志、绝不抛异常，绝不影响采集与入库主流程。
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

# 配置真源：web3-monitor 的 config.json（固定相对用户的 zzywork 目录）
CONFIG_PATH = os.environ.get(
    "QQNOTIFY_CONFIG",
    os.path.expanduser("~/zzywork/web3-monitor/config.json"),
)
PUSHPLUS_URL = "https://www.pushplus.plus/send"


def _log(msg):
    print(f"[qqnotify] {msg}", flush=True)


def _load_channel():
    """读 web3-monitor 配置，返回可用的 pushplus qq 渠道 dict；失败返回 (None, 原因)。"""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        return None, f"读取配置失败 {CONFIG_PATH}: {e}"

    wechat = (cfg.get("notify") or {}).get("wechat") or {}
    channels = wechat.get("channels")
    if not channels:
        return None, "配置里没有 notify.wechat.channels"

    # 归一化成 name->dict
    if isinstance(channels, list):
        chans = {c.get("name") or c.get("type") or f"c{i}": c
                 for i, c in enumerate(channels) if isinstance(c, dict)}
    elif isinstance(channels, dict):
        chans = {k: v for k, v in channels.items() if isinstance(v, dict)}
    else:
        return None, "channels 格式不认识"

    # 优先 active 指定的渠道；否则找 channel=qq 的启用渠道
    active = wechat.get("active") or wechat.get("switch") or ""
    names = [x.strip() for x in str(active).replace(",", " ").split() if x.strip()]
    cand = [chans[n] for n in names if n in chans]
    if not cand:
        cand = [c for c in chans.values()
                if str(c.get("channel") or "").lower() == "qq" and c.get("enabled", True)]
    if not cand:
        return None, "没有启用的 QQ 推送渠道"

    ch = dict(cand[0])
    # pushplus 同类型渠道可共用顶层 token：渠道自己没写 key 就继承顶层
    if not ch.get("key") and not ch.get("key_env"):
        ch["key"] = wechat.get("key") or ""
    ch.setdefault("type", "pushplus")
    return ch, None


def _token(ch):
    raw = str(ch.get("key") or "").strip()
    if raw.startswith("env:"):
        return os.environ.get(raw[4:].strip(), "").strip()
    if raw:
        return raw
    env_name = str(ch.get("key_env") or "").strip()
    return os.environ.get(env_name, "").strip() if env_name else ""


def send(title, content):
    """推一条 QQ 消息，返回 (成功, 说明)。失败只返回 False，不抛异常。"""
    ch, err = _load_channel()
    if err:
        _log(f"跳过推送：{err}")
        return False, err
    token = _token(ch)
    if not token:
        msg = "pushplus token 为空，无法推送"
        _log(msg)
        return False, msg

    kind = str(ch.get("type") or "pushplus").lower()
    if kind != "pushplus":
        _log(f"当前渠道 type={kind}，本模块只走 pushplus；尝试按 pushplus 协议发送")

    title = " ".join(str(title or "").split())
    # 强制纯文本：无论配置里 template 写成什么，都不走 html/markdown/json 富文本模板
    payload = {
        "token": token,
        "title": title,
        "content": str(content),
        "template": "txt",
        "channel": str(ch.get("channel") or "qq"),
    }
    option = str(ch.get("option") or "").strip()
    if option:
        payload["option"] = option

    # QQ 渠道服务端约 2000 字上限，自己先切
    if len(payload["content"]) > 1900:
        payload["content"] = payload["content"][:1900] + "\n…（内容过长已截断）"

    try:
        req = urllib.request.Request(
            PUSHPLUS_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read().decode("utf-8", "replace")
        data = json.loads(body)
        ok = data.get("code") == 200
        detail = str(data.get("msg") or body)[:120]
        _log(f"{'已推送 QQ' if ok else '推送被拒'}: {title} · {detail}")
        return ok, detail
    except (urllib.error.URLError, OSError, ValueError) as e:
        detail = f"{type(e).__name__}: {e}"
        _log(f"推送异常: {detail}")
        return False, detail


if __name__ == "__main__":
    import sys
    text = " ".join(sys.argv[1:]) or "QQ 推送通道自测：这是一条测试消息。"
    ok, detail = send("[稳定币播报] 通道测试", text)
    print("结果:", ok, detail)
    raise SystemExit(0 if ok else 1)
