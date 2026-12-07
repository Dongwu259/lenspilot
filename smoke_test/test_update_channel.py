#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_update_channel.py — 应用内更新链路的静态一致性检查

更新链路平时没人点，出问题时已经是「下一个版本发不出去」。这里把几处
必须同步、却分散在不同文件里的约定钉住（每一条都对应一次真实事故）：

  1. 更新包主机 ⊆ 主进程下载器白名单（update_downloader.js）。version.json
     指向 GitHub Releases，资产再 302 到 *.githubusercontent.com。
     —— 2026-11-20 更新源切到 GitHub 后更新按钮一直失败，无人察觉。
  2. 安装包在主进程下载，页面不得再把它读成 base64 走 IPC：旧实现超过
     ~402MB（V8 单字符串上限）不报错但写出空文件，GPU 版因此从来更新不了。
  3. 主进程 require 的本地模块必须同时进两份打包清单：electron-builder.yml
     的 files 与 build-win-store.bat 重打 asar 的复制列表——漏了就是开发正常、
     打包后启动即崩。
  4. 两条 CSP（main.js 注入的响应头 + index.html 的 meta）取交集生效，
     connect-src 只写在其中一条里等于没放开。

用法：python smoke_test/test_update_channel.py
"""
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "electron_app")
ROOT_FILES = ["main.js", "preload.js", "python_service.js", "update_downloader.js"]
REQUIRED_HOSTS = ["studio.dwphoto.top", "github.com"]       # version.json 所在 / 入口
REQUIRED_HOST_SUFFIXES = [".githubusercontent.com"]           # 资产实际所在
# electron-builder 始终自动打包；商店脚本单独复制
IMPLICIT = {"package.json"}

FAILED = []


def check(cond, msg):
    print(f"  [{'OK' if cond else 'FAIL'}] {msg}")
    if not cond:
        FAILED.append(msg)


def read(name):
    return io.open(os.path.join(APP, name), encoding="utf-8").read()


print("── 1. 下载器白名单覆盖更新源")
dl = read("update_downloader.js")
hosts = re.findall(r"['\"]([^'\"]+)['\"]", re.search(r"DEFAULT_HOSTS\s*=\s*\[([^\]]*)\]", dl).group(1))
suffixes = re.findall(r"['\"]([^'\"]+)['\"]", re.search(r"DEFAULT_HOST_SUFFIXES\s*=\s*\[([^\]]*)\]", dl).group(1))
print(f"  主机: {hosts}  后缀: {suffixes}")
for h in REQUIRED_HOSTS:
    check(h in hosts, f"白名单包含 {h}")
for s in REQUIRED_HOST_SUFFIXES:
    check(s in suffixes, f"白名单包含 *{s}")
check("'https:'" in dl and "'http:'" not in dl.split("DEFAULT_PROTOCOLS")[1].split("\n")[0],
      "只允许 https")

print("── 2. 安装包在主进程下载")
app = read("src/js/app.js")
preload = read("preload.js")
main = read("main.js")
check("readAsDataURL" not in app and "saveTempFile" not in app, "app.js 不再把安装包读成 base64 / saveTempFile")
check("window.api.downloadUpdate(" in app, "app.js 经 download-update 下载")
check("onUpdateDownloadProgress" in app and "offProgress()" in app, "app.js 订阅进度并在结束后退订")
check("downloadUpdate:" in preload and "onUpdateDownloadProgress:" in preload, "preload 暴露 downloadUpdate / onUpdateDownloadProgress")
check("ipcMain.handle('download-update'" in main and "createUpdateDownloader()" in main, "main.js 注册 download-update")
check("save-temp-file" not in main and "saveTempFile" not in preload, "旧的 save-temp-file 通道已移除")

print("── 3. 主进程本地模块 ⊆ 两份打包清单")
yml = read("electron-builder.yml")
packed = set(re.findall(r"^\s*-\s([\w.\-]+\.js)\s*$", yml, re.M))
store = read("build-win-store.bat")
for f in ROOT_FILES:
    check(f in packed, f"electron-builder.yml files 含 {f}")
    check(re.search(rf"copy /y {re.escape(f)} ", store, re.I) is not None, f"build-win-store.bat 复制 {f}")
for f in ROOT_FILES:
    for m in re.findall(r"require\('\./([\w.\-]+)'\)", read(f)):
        base = m if m.endswith(".json") else m + ".js"
        if base in IMPLICIT:
            continue
        check(base in packed and re.search(rf"copy /y {re.escape(base)} ", store, re.I) is not None,
              f"{f} require('./{m}') → {base} 已进两份打包清单")


def csp_directive(text, directive, what):
    # 指令到分号为止（main.js 里是 JS 字符串拼接，meta 里是 meta 的结尾引号）
    m = re.search(rf"{directive}([^;\"]*)", text)
    if not m:
        sys.exit(f"{what}: 找不到 {directive}")
    return m.group(1).split()


print("── 4. 两条 CSP 的关键指令逐 token 一致（交集生效，漏一条等于没放开）")
m = re.search(r"'Content-Security-Policy': \[(.*?)\]\s*,?\s*\}", main, re.S)
if not m:
    sys.exit("main.js: 找不到注入的 Content-Security-Policy")
meta_csp = read("src/index.html")
for directive in ("connect-src", "media-src"):
    main_toks = csp_directive(m.group(1), directive, "main.js")
    meta_toks = csp_directive(meta_csp, directive, "index.html")
    print(f"  main.js {directive:<11} : {' '.join(main_toks)}")
    print(f"  index.html {directive:<11} : {' '.join(meta_toks)}")
    only_main = set(main_toks) - set(meta_toks)
    only_meta = set(meta_toks) - set(main_toks) - ({"http://127.0.0.1:*"} if directive == "connect-src" else set())
    check(not only_main, f"{directive}: main.js 独有的源（实际不生效）: {sorted(only_main) or '无'}")
    check(not only_meta, f"{directive}: index.html 独有的源（实际不生效）: {sorted(only_meta) or '无'}")
main_connect = csp_directive(m.group(1), "connect-src", "main.js")
check("https://studio.dwphoto.top" in main_connect, "页面仍可读 version.json（studio.dwphoto.top）")
check("data:" in csp_directive(m.group(1), "media-src", "main.js"),
      "通知提示音可用（media-src 放行 data: WAV）")

print("\n  " + ("全部通过 [OK]" if not FAILED else f"存在失败 [FAIL] x{len(FAILED)}"))
sys.exit(1 if FAILED else 0)
