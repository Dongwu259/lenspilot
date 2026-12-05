#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_update_csp.py — 应用内更新源必须落在 CSP 的 connect-src 白名单里

2026-11-20 更新源从官网切到 GitHub Releases 时只改了 version.json，没改 CSP：
更新条的「下载更新」在渲染层 fetch github.com，被 connect-src 直接拦掉，
用户只能看到 "下载更新失败: Failed to fetch"，而且没有任何测试会发现。

两条 CSP 同时生效（取交集）：main.js 注入的响应头 + index.html 的 meta。
本测试静态核对两者：更新源的主机必须在两条白名单里，且两条的 connect-src
主机集合保持一致（meta 独有的本机回环地址除外）。

用法：python smoke_test/test_update_csp.py
"""
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "electron_app")
# version.json 的更新包地址所在主机（GitHub Releases 下载会 302 到
# release-assets.githubusercontent.com / objects.githubusercontent.com）
REQUIRED_HOSTS = [
    "https://studio.dwphoto.top",      # version.json 本身
    "https://github.com",              # releases/latest/download/<安装包>
    "https://*.githubusercontent.com", # 资产实际所在
]

FAILED = []


def check(cond, msg):
    print(f"  [{'OK' if cond else 'FAIL'}] {msg}")
    if not cond:
        FAILED.append(msg)


def connect_src(text, what):
    # 指令到分号为止（main.js 里是 JS 字符串拼接，meta 里是 meta 的结尾引号）
    m = re.search(r"connect-src([^;\"]*)", text)
    if not m:
        sys.exit(f"{what}: 找不到 connect-src")
    return m.group(1).split()


header_csp = io.open(os.path.join(APP, "main.js"), encoding="utf-8").read()
meta_csp = io.open(os.path.join(APP, "src", "index.html"), encoding="utf-8").read()
# 只取注入 CSP 那一段，避免匹配到注释里的示例
m = re.search(r"'Content-Security-Policy': \[(.*?)\]\s*,?\s*\}", header_csp, re.S)
if not m:
    sys.exit("main.js: 找不到注入的 Content-Security-Policy")
main_hosts = connect_src(m.group(1), "main.js")
meta_hosts = connect_src(meta_csp, "index.html")

print(f"main.js connect-src     : {' '.join(main_hosts)}")
print(f"index.html connect-src  : {' '.join(meta_hosts)}")
for h in REQUIRED_HOSTS:
    check(h in main_hosts, f"main.js 允许 {h}")
    check(h in meta_hosts, f"index.html 允许 {h}")

# 两条策略取交集：只写在其中一条里的主机等于没放开
only_main = set(main_hosts) - set(meta_hosts)
only_meta = set(meta_hosts) - set(main_hosts) - {"http://127.0.0.1:*"}
check(not only_main, f"main.js 独有的主机（实际不生效）: {sorted(only_main) or '无'}")
check(not only_meta, f"index.html 独有的主机（实际不生效）: {sorted(only_meta) or '无'}")

print("\n  " + ("全部通过 [OK]" if not FAILED else f"存在失败 [FAIL] x{len(FAILED)}"))
sys.exit(1 if FAILED else 0)
