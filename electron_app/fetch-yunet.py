#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fetch-yunet.py — 构建前获取 YuNet 人脸检测模型（232KB，MIT，OpenCV Zoo）。

eye_detector.py 用 YuNet 定位人脸（Haar 对侧脸/小脸漏检太多），再用
face_landmarks.onnx 算眼部 EAR。YuNet 文件放在 electron_app/model/（该目录
.gitignore 忽略，与其它模型一致），打包时由 build-win-*.bat 的 --add-data 带入。

用法：python fetch-yunet.py [--force]
  - 文件已存在且 sha256 匹配 → 直接退出 0
  - 缺失/不匹配 → 下载（GitHub raw 主源，失败走 gh-proxy）→ 校验 → 原子落盘
"""
import argparse
import hashlib
import os
import sys
import tempfile
import urllib.request

NAME = "face_detection_yunet_2023mar.onnx"
SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
URLS = [
    "https://raw.githubusercontent.com/opencv/opencv_zoo/main/"
    "models/face_detection_yunet/" + NAME,
    "https://gh-proxy.com/https://raw.githubusercontent.com/opencv/opencv_zoo/"
    "main/models/face_detection_yunet/" + NAME,
]
HERE = os.path.dirname(os.path.abspath(__file__))
DEST = os.path.join(HERE, "model", NAME)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="re-download even if present")
    a = ap.parse_args()

    if not a.force and os.path.isfile(DEST) and digest(DEST) == SHA256:
        print(f"YuNet OK: {DEST}")
        return 0

    os.makedirs(os.path.dirname(DEST), exist_ok=True)
    last = None
    for url in URLS:
        tmp = None
        try:
            print(f"downloading {url}")
            fd, tmp = tempfile.mkstemp(prefix=".yunet.", suffix=".part", dir=os.path.dirname(DEST))
            with os.fdopen(fd, "wb") as out, urllib.request.urlopen(url, timeout=90) as r:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    out.write(chunk)
            got = digest(tmp)
            if got != SHA256:
                raise RuntimeError(f"sha256 mismatch: {got}")
            os.replace(tmp, DEST)
            print(f"YuNet ready: {DEST} ({os.path.getsize(DEST)} bytes)")
            return 0
        except Exception as e:
            last = e
            print(f"  failed: {e}")
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    print(f"ERROR: YuNet download failed: {last}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
