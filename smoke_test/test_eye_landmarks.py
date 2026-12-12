#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""test_eye_landmarks.py — 闭眼检测：landmark EAR 几何 + YuNet 人脸检测接线

覆盖：
  - EAR → openness → state 的映射（闭/半/睁三段）
  - 真实模型文件在仓库内（face_landmarks 4.9MB / YuNet 232KB，sha 钉死）
  - 无脸图片：detect_faces=[]、eye_open_score=None、detect_eyes 明说「未检测到人脸」
  - detect_eyes 优先走 landmark，landmark 不可用才退回 legacy
  - （可选）LP_EYE_TEST_IMAGE=<人像> 时跑真图，打印睁眼度
"""

import hashlib
import os
import sys
import tempfile

os.environ.setdefault("APS_USER_DATA", tempfile.mkdtemp(prefix="lenspilot_eye_"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)

from PIL import Image  # noqa: E402

import eye_detector  # noqa: E402
import model_loader  # noqa: E402

CHECKS = {"pass": 0, "fail": 0}
YUNET_SHA = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"


def check(cond, msg):
    if cond:
        CHECKS["pass"] += 1
        print(f"  [OK] {msg}")
    else:
        CHECKS["fail"] += 1
        print(f"  [FAIL] {msg}")


def main():
    print("== EAR 映射 ==")
    check(eye_detector._openness(0.05) == 0.0, "EAR 0.05 → openness 0")
    check(abs(eye_detector._openness(0.28) - 1.0) < 1e-6, "EAR 0.28 → openness 1")
    check(eye_detector._state(0.0) == "closed", "0.0 → closed")
    check(eye_detector._state(0.29) == "closed", "0.29 → closed")
    check(eye_detector._state(0.45) == "half_open", "0.45 → half_open")
    check(eye_detector._state(0.75) == "open", "0.75 → open")

    print("== 模型文件 ==")
    lm = eye_detector._model_path()
    yn = eye_detector._yunet_path()
    check(bool(lm) and lm.endswith("face_landmarks.onnx"), f"landmark 模型存在（{lm}）")
    check(bool(yn) and os.path.getsize(yn) > 200_000, f"YuNet 存在（{yn}）")
    if yn:
        h = hashlib.sha256(open(yn, "rb").read()).hexdigest()
        check(h == YUNET_SHA, f"YuNet sha256 钉死（{h[:12]}…）")

    print("== 无脸图片 ==")
    tmp = tempfile.mkdtemp(prefix="lp_eye_noface_")
    blank = os.path.join(tmp, "blank.jpg")
    Image.new("RGB", (320, 240), (120, 130, 140)).save(blank, "JPEG")
    faces = eye_detector.detect_faces(blank)
    check(faces == [], f"detect_faces 无脸返回 []（{faces}）")
    check(eye_detector.eye_open_score(blank) is None, "eye_open_score 无脸返回 None")
    r = model_loader.detect_eyes(blank)
    check(r.get("engine") == "landmarks" and r.get("count") == 0
          and r.get("message") == "未检测到人脸",
          f"detect_eyes 明说无人脸（{r.get('engine')} / {r.get('message')}）")

    print("== 调度：landmark 优先 ==")
    fake = [{"face_rect": [10, 10, 80, 80],
             "eyes": [{"state": "closed", "openness": 0.0, "rect": [20, 30, 10, 5]},
                      {"state": "closed", "openness": 0.1, "rect": [60, 30, 10, 5]}],
             "openness": 0.0, "state": "closed"}]
    orig_faces = eye_detector.detect_faces
    orig_legacy = model_loader._detect_eyes_legacy
    try:
        eye_detector.detect_faces = lambda p, max_faces=3: fake
        model_loader._detect_eyes_legacy = lambda p: {"engine": "legacy-probe"}
        r = model_loader.detect_eyes(blank)
        check(r.get("engine") == "landmarks" and r.get("count") == 1
              and r["faces"][0]["eyes"][0]["state"] == "closed",
              "detect_eyes 走 landmark 并保留旧 schema")
        eye_detector.detect_faces = lambda p, max_faces=3: None   # 模型不可用
        r2 = model_loader.detect_eyes(blank)
        check(r2.get("engine") == "legacy-probe", "landmark 不可用时退回 legacy")
    finally:
        eye_detector.detect_faces = orig_faces
        model_loader._detect_eyes_legacy = orig_legacy

    print("== 可选真图 ==")
    img = os.environ.get("LP_EYE_TEST_IMAGE", "").strip()
    if img and os.path.isfile(img):
        r = model_loader.detect_eyes(img)
        print(f"  real: engine={r.get('engine')} faces={r.get('count')} "
              f"{[(f['state'], f['openness']) for f in r.get('faces', [])]}")
        check(r.get("engine") == "landmarks", "真图走 landmark")
    else:
        print("  (skip: 设置 LP_EYE_TEST_IMAGE 可跑真图)")

    print(f"\n  {CHECKS['pass']} passed, {CHECKS['fail']} failed")
    sys.exit(1 if CHECKS["fail"] else 0)


if __name__ == "__main__":
    main()
