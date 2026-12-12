#!/bin/bash
# 底部雷达一键启动：先起看板，采集在后台线程跑
# 默认监听 0.0.0.0:9811，同一个 WiFi 下的手机/别的电脑也能打开（地址启动后打印）
cd "$(dirname "$0")" || exit 1
PORT="${1:-9811}"
exec python3 radar.py all --port "$PORT"
