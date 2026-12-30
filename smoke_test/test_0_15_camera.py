#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_15_camera.py — 0.15.0 DCP 相机配置文件

覆盖：合成 DCP 容器解析/元数据/unsupported；矩阵与色调曲线数学；导入/列表/
删除/内置保护；错误文件拒绝；raw_develop 集成（mock rawpy 输出）；sidecar
normalize_dev / dev_hash；可选真实 RAW（LP_RAW_SAMPLE）。
"""
import os
import struct
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp015_cam_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

import camera_profiles as cp  # noqa: E402
import color_profiles as colp  # noqa: E402
import raw_develop as rd  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK]", name, detail)
    else:
        FAIL += 1
        print("  [FAIL]", name, detail)


def build_dcp(matrix=None, forward=None, tone=None, name="TestCam Profile",
              camera_model="TestCam X1", extra_tags=None):
    """最小 DCP：TIFF 变体 (II + magic 0x4352 + IFD@8)。"""
    tags = []
    nb = name.encode() + b"\x00"
    tags.append((50736, 2, len(nb), nb))
    mb = camera_model.encode() + b"\x00"
    tags.append((50708, 2, len(mb), mb))
    if matrix is not None:
        vals = b"".join(struct.pack("<ii", int(round(v * 100000)), 100000)
                        for row in matrix for v in row)
        tags.append((50721, 10, 9, vals))
    if forward is not None:
        vals = b"".join(struct.pack("<ii", int(round(v * 100000)), 100000)
                        for row in forward for v in row)
        tags.append((50964, 10, 9, vals))
    if tone is not None:
        raw = np.asarray(tone, dtype="<f4").tobytes()
        tags.append((50940, 11, len(raw) // 4, raw))
    if extra_tags:
        tags.extend(extra_tags)
    n = len(tags)
    ifd_off = 8
    data_off = ifd_off + 2 + n * 12 + 4
    entries = b""
    blobs = b""
    off = data_off
    for tag, typ, count, raw in sorted(tags, key=lambda x: x[0]):
        if len(raw) <= 4:
            entries += struct.pack("<HHI", tag, typ, count) + raw.ljust(4, b"\x00")
        else:
            entries += struct.pack("<HHII", tag, typ, count, off)
            blobs += raw
            off += len(raw)
    return (b"II" + struct.pack("<H", 0x4352) + struct.pack("<I", ifd_off)
            + struct.pack("<H", n) + entries + struct.pack("<I", 0) + blobs)


def main():
    tmp = tempfile.mkdtemp(prefix="lp015_cam_case_")
    mat = [[0.42, 0.35, 0.18], [0.21, 0.72, 0.07], [0.02, 0.12, 0.95]]
    dcp = build_dcp(matrix=mat, name="Test Profile", camera_model="TestCam X1",
                    extra_tags=[(50999, 1, 2, b"\x01\x02")])
    p = os.path.join(tmp, "test.dcp")
    open(p, "wb").write(dcp)

    # 1) 解析
    meta, prof, uns = cp.parse_dcp_file(p)
    check(meta["name"] == "Test Profile" and meta["camera_model"] == "TestCam X1",
          "DCP 元数据解析", f"{meta}")
    check(prof["color_matrix1"].shape == (3, 3)
          and abs(float(prof["color_matrix1"][1, 1]) - 0.72) < 1e-4,
          "ColorMatrix1 解析")
    check("50999" in uns, "未知标签列入 unsupported", str(uns))

    # 2) 矩阵数学
    cam = np.array([[0.05, 0.04, 0.03], [0.08, 0.07, 0.06]], dtype=np.float32)
    got = cp.matrix_to_linear_srgb(cam, prof)
    M = np.asarray(mat, dtype=np.float64)
    srgb_M, _ = colp._family_matrices("srgb")
    adapt = colp._bradford_matrix(colp._xy_to_xyz(colp._D50),
                                  colp._xy_to_xyz((0.3127, 0.3290)))
    T = np.linalg.inv(srgb_M) @ adapt @ M
    want = (cam.astype(np.float64) @ T.T).astype(np.float32)
    check(np.allclose(got, want, atol=1e-5), "矩阵→线性 sRGB 数学一致",
          f"maxdiff={np.abs(got - want).max():.2e}")

    # ForwardMatrix 优先
    fwd = [[0.5, 0.3, 0.2], [0.2, 0.6, 0.2], [0.1, 0.2, 0.7]]
    dcp2 = build_dcp(matrix=mat, forward=fwd, name="Forward")
    _m2, prof2, _u2 = cp.parse_dcp_bytes(dcp2)
    got2 = cp.matrix_to_linear_srgb(cam, prof2)
    check(not np.allclose(got, got2), "ForwardMatrix 优先于 ColorMatrix")

    # 3) ToneCurve
    dcp3 = build_dcp(matrix=mat, tone=[0, 0, 0.5, 0.4, 1, 1])
    _m3, prof3, _ = cp.parse_dcp_bytes(dcp3)
    x = np.array([[0.0, 0.5, 1.0]], dtype=np.float32)
    tc = cp.apply_tone_curve(x, prof3)[0]
    check(abs(float(tc[0])) < 1e-3 and abs(float(tc[1]) - 0.4) < 0.02
          and abs(float(tc[2]) - 1.0) < 1e-3, "ProfileToneCurve 应用", str(tc))

    # 4) 错误文件
    for label, data in (
        ("bad magic", b"II" + struct.pack("<H", 42) + struct.pack("<I", 8)),
        ("too small", b"II"),
        ("no matrix", build_dcp(name="NoMatrix")),
        ("truncated", dcp[:20]),
        ("bad tone curve", build_dcp(matrix=mat, tone=[0, 1, 0, 1])),
    ):
        try:
            cp.parse_dcp_bytes(data)
            ok = False
            err = "no error"
        except Exception as e:
            ok = True
            err = str(e)[:50]
        check(ok, f"拒绝 {label}", err)

    # 5) 导入/列表/删除/命令
    r = cp.import_profile(p)
    check(r.get("ok") and r.get("id") and r.get("meta", {}).get("name") == "Test Profile",
          "import_camera_profile", str({k: r.get(k) for k in ("ok", "id", "error")}))
    pid = r["id"]
    check(os.path.isfile(os.path.join(cp._profile_dir(), pid + ".dcp")), "DCP 已存 userData")
    lst = cp.list_profiles()
    check(any(x["id"] == pid and x["name"] == "Test Profile" for x in lst)
          and lst[0]["id"] == cp.DEFAULT_ID and lst[0]["builtin"],
          "list_camera_profiles 含内置+用户")
    check(cp.resolve_profile(pid) is not None and cp.resolve_profile(cp.DEFAULT_ID) is None,
          "resolve_profile 行为")
    check(cp.delete_profile(cp.DEFAULT_ID).get("error"), "内置配置不可删除")
    d = cp.delete_profile(pid)
    check(d.get("ok") and d.get("deleted") and cp.resolve_profile(pid) is None,
          "delete_camera_profile")

    # 6) normalize_dev / dev_hash
    d0 = rd.normalize_dev({"wb_mode": "manual", "wb_temp": 5600, "camera_profile": pid})
    check(d0.get("camera_profile") == pid, "normalize_dev 保留 camera_profile")
    d1 = rd.normalize_dev({"camera_profile": "builtin:neutral"})
    check("camera_profile" not in d1, "neutral 不写入 develop 默认结构")
    check(rd.dev_hash({"camera_profile": pid}) != rd.dev_hash({}),
          "dev_hash 随 camera_profile 变化")
    check(rd.normalize_dev({"camera_profile": "../evil"}) == rd.DEFAULT_DEVELOP,
          "非法 camera_profile 被过滤")

    # 7) raw_develop 集成（mock rawpy 输出）
    old_pp = rd._postprocess_raw_camera
    old_info = rd._raw_info
    old_ori = rd._raw_orientation
    old_post = rd._postprocess
    old_avail = rd._RAWPY_AVAILABLE
    try:
        fake_raw = np.zeros((16, 20, 3), dtype=np.uint16)
        fake_raw[..., 0] = 4000; fake_raw[..., 1] = 3000; fake_raw[..., 2] = 2000
        rd._postprocess_raw_camera = lambda path, dev, half_size, cancel_check=None: (
            fake_raw.copy(), None)
        rd._raw_info = lambda path: (20, 16, 1)
        rd._raw_orientation = lambda path: 1
        rd._RAWPY_AVAILABLE = True
        # re-import profile
        pid = cp.import_profile(p)["id"]
        rawfile = os.path.join(tmp, "fake.arw")
        open(rawfile, "wb").write(b"\0" * 16)
        img, meta = rd.develop_raw(rawfile, {"camera_profile": pid}, max_side=0)
        check(img is not None and img.size == (20, 16), "raw_develop DCP 路径（mock raw）",
              f"{meta}")
        arr_f, mf = rd.develop_raw_float(rawfile, {"camera_profile": pid})
        check(arr_f is not None and arr_f.dtype == np.float32
              and arr_f.shape == (16, 20, 3) and np.isfinite(arr_f).all(),
              "develop_raw_float DCP 路径")
        # 缺失 profile → 回退 neutral（走 _postprocess）
        calls = {"n": 0}

        def fake_post(path, dev, half_size, cancel_check=None):
            calls["n"] += 1
            return np.full((16, 20, 3), 6000, dtype=np.uint16), None
        rd._postprocess = fake_post
        img2, _ = rd.develop_raw(rawfile, {"camera_profile": "missingid"}, max_side=0)
        check(img2 is not None and calls["n"] == 1, "缺失 profile 安全回退 neutral")
    finally:
        rd._postprocess_raw_camera = old_pp
        rd._raw_info = old_info
        rd._raw_orientation = old_ori
        rd._postprocess = old_post
        rd._RAWPY_AVAILABLE = old_avail

    # 8) 可选真实 RAW
    sample = os.environ.get("LP_RAW_SAMPLE", "")
    if sample and os.path.isfile(sample):
        pid = cp.import_profile(p)["id"]
        arr, m = rd.develop_raw_float(sample, {"camera_profile": pid})
        check(arr is not None and arr.dtype == np.float32
              and arr.ndim == 3 and arr.shape[2] == 3,
              "真机 RAW DCP 开发（LP_RAW_SAMPLE）", f"{arr.shape if arr is not None else m}")
    else:
        print("  [SKIP] 真机 RAW DCP（未设 LP_RAW_SAMPLE）")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
