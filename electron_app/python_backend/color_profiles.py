"""color_profiles.py — 内置 ICC v2 矩阵 profile 生成与宽色域转换（0.15.0）

支持目标空间：sRGB / Display P3 / Adobe RGB (1998) / ProPhoto RGB。
- 按公开标准原色/白点/TRC 数值程序化生成 ICC v2 矩阵 profile（不复制第三方
  profile 文件字节）；`ImageCms` 可解析并用于 8-bit 转换。
- float32 转换：sRGB 线性 → XYZ(D65) → Bradford 适应 → 目标线性 → 目标 TRC；
  超色域裁剪 [0,1]（不做软打样/色域映射）。
- 8-bit 转换 `convert_pil` 复用同一 float 转换，结果量化到 uint8 并写 ICC。
"""

import hashlib
import struct

import numpy as np
from PIL import Image

# ── 原色/白点/TRC 定义 ────────────────────────────────────────────────────────

_D65 = (0.3127, 0.3290)
_D50 = (0.3457, 0.3585)

_FAMILIES = {
    "srgb": {
        "desc": "LensPilot sRGB IEC61966-2.1",
        "primaries": ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06)),
        "white": _D65,
        "trc": "srgb",
        "gamma": None,
    },
    "display_p3": {
        "desc": "LensPilot Display P3",
        "primaries": ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060)),
        "white": _D65,
        "trc": "srgb",
        "gamma": None,
    },
    "adobe_rgb": {
        "desc": "LensPilot Adobe RGB (1998)",
        "primaries": ((0.64, 0.33), (0.21, 0.71), (0.15, 0.06)),
        "white": _D65,
        "trc": "gamma",
        "gamma": 2.19921875,
    },
    "prophoto": {
        "desc": "LensPilot ProPhoto RGB",
        "primaries": ((0.7347, 0.2653), (0.1596, 0.8404), (0.0366, 0.0001)),
        "white": _D50,
        "trc": "gamma",
        "gamma": 1.8,
    },
}
_TARGETS = tuple(_FAMILIES.keys()) + ("original",)

# ── 色彩数学 ─────────────────────────────────────────────────────────────────

_BRADFORD = np.array([
    [0.8951, 0.2664, -0.1614],
    [-0.7502, 1.7135, 0.0367],
    [0.0389, -0.0685, 1.0296],
], dtype=np.float64)


def _xy_to_xyz(xy, Y=1.0):
    x, y = xy
    return np.array([x / y, 1.0, (1.0 - x - y) / y], dtype=np.float64) * Y


def _rgb_to_xyz_matrix(primaries, white_xy):
    """RGB(1,1,1) → white XYZ；返回 3×3（列 = R/G/B 原色 XYZ）。"""
    cols = np.stack([_xy_to_xyz(p) for p in primaries], axis=1)
    W = _xy_to_xyz(white_xy)
    S = np.linalg.solve(cols, W)
    return cols * S[None, :]


def _bradford_matrix(src_white_xyz, dst_white_xyz):
    cone_src = _BRADFORD @ src_white_xyz
    cone_dst = _BRADFORD @ dst_white_xyz
    D = np.diag(cone_dst / np.where(np.abs(cone_src) > 1e-12, cone_src, 1e-12))
    return np.linalg.inv(_BRADFORD) @ D @ _BRADFORD


_MATRICES = {}   # name -> (rgb_to_xyz_native, xyz_d50_from_native)


def _family_matrices(name):
    if name in _MATRICES:
        return _MATRICES[name]
    fam = _FAMILIES[name]
    M = _rgb_to_xyz_matrix(fam["primaries"], fam["white"])
    white_xyz = _xy_to_xyz(fam["white"])
    d50_xyz = _xy_to_xyz(_D50)
    adapt = _bradford_matrix(white_xyz, d50_xyz)
    _MATRICES[name] = (M, adapt @ M)
    return _MATRICES[name]


def _srgb_decode(x):
    x = np.asarray(x, dtype=np.float64)
    return np.where(x <= 0.04045, x / 12.92,
                    np.power((np.maximum(x, 0.0) + 0.055) / 1.055, 2.4))


def _srgb_encode(x):
    x = np.asarray(x, dtype=np.float64)
    return np.where(x <= 0.0031308, x * 12.92,
                    1.055 * np.power(np.maximum(x, 0.0), 1.0 / 2.4) - 0.055)


def _decode_trc(x, name):
    fam = _FAMILIES[name]
    if fam["trc"] == "srgb":
        return _srgb_decode(x)
    return np.power(np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0), fam["gamma"])


def _encode_trc(x, name):
    fam = _FAMILIES[name]
    x = np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0)
    if fam["trc"] == "srgb":
        return _srgb_encode(x)
    return np.power(x, 1.0 / fam["gamma"])


_CONV = {}   # target -> 3x3 linear sRGB→linear target matrix


def _rgb_to_rgb_matrix(target):
    """线性 sRGB(D65) → 线性 target 的 3×3 矩阵（行向量形式 out = lin @ T.T）。"""
    if target in _CONV:
        return _CONV[target]
    src_M, _ = _family_matrices("srgb")       # native D65
    tgt_M, tgt_M_d50 = _family_matrices(target)
    tgt_white = _xy_to_xyz(_FAMILIES[target]["white"])
    src_white = _xy_to_xyz(_FAMILIES["srgb"]["white"])
    adapt = _bradford_matrix(src_white, tgt_white)
    T = np.linalg.inv(tgt_M) @ adapt @ src_M
    _CONV[target] = T
    return T


# ── ICC v2 生成 ──────────────────────────────────────────────────────────────

def _s15fixed16(v):
    return int(round(float(v) * 65536.0))


def _xyz_tag(x, y, z):
    return b"XYZ " + b"\x00" * 4 + struct.pack(">iii", _s15fixed16(x),
                                                _s15fixed16(y), _s15fixed16(z))


def _text_desc_tag(text):
    data = text.encode("ascii", "replace") + b"\x00"
    # ICC v2 textDescriptionType: sig + reserved + ascii count + ascii + unicode/lang/counts
    body = struct.pack(">I", len(data)) + data
    if len(body) % 4:
        body += b"\x00" * (4 - len(body) % 4)
    # unicode lang code + unicode count (0) + script code + mac count (0)
    body += struct.pack(">II", 0, 0) + b"\x00" * 2 + struct.pack(">I", 0)
    body += struct.pack(">H", 0) + b"\x00" * 2 + b"\x00" * 2
    return b"desc" + b"\x00" * 4 + body


def _text_tag(text):
    data = text.encode("ascii", "replace") + b"\x00"
    if len(data) % 4:
        data += b"\x00" * (4 - len(data) % 4)
    return b"text" + b"\x00" * 4 + data


def _curv_tag(name):
    fam = _FAMILIES[name]
    if fam["trc"] == "srgb":
        n = 1024
        xs = np.linspace(0.0, 1.0, n)
        vals = _srgb_decode(xs)
        table = np.clip(np.rint(vals * 65535.0), 0, 65535).astype(">u2")
        return b"curv" + b"\x00" * 4 + struct.pack(">I", n) + table.tobytes()
    gamma_fixed = int(round(float(fam["gamma"]) * 256.0))
    return b"curv" + b"\x00" * 4 + struct.pack(">IH", 1, gamma_fixed) + b"\x00\x00"


_ICC_CACHE = {}


def icc_for(name):
    """返回目标空间的 ICC profile bytes（缓存）。未知目标抛 ValueError。"""
    name = str(name or "srgb").lower()
    if name == "original":
        name = "srgb"
    if name not in _FAMILIES:
        raise ValueError(f"unknown color space: {name}")
    if name in _ICC_CACHE:
        return _ICC_CACHE[name]
    fam = _FAMILIES[name]
    _, M_d50 = _family_matrices(name)
    d50 = _xy_to_xyz(_D50)
    tags = []
    tags.append((b"desc", _text_desc_tag(fam["desc"])))
    tags.append((b"cprt", _text_tag("Copyright (c) 2026 LensPilot")))
    tags.append((b"wtpt", _xyz_tag(*d50)))
    for sig, col in ((b"rXYZ", 0), (b"gXYZ", 1), (b"bXYZ", 2)):
        tags.append((sig, _xyz_tag(*M_d50[:, col])))
    trc = _curv_tag(name)
    tags.append((b"rTRC", trc))
    tags.append((b"gTRC", trc))
    tags.append((b"bTRC", trc))
    tags.append((b"lumi", _xyz_tag(0.0, 1.0, 0.0)))

    n = len(tags)
    table_len = 4 + n * 12
    offset = 128 + table_len
    entries = []
    blobs = []
    for sig, data in tags:
        pad = (-len(data)) % 4
        entries.append((sig, offset, len(data)))
        blobs.append(data + b"\x00" * pad)
        offset += len(data) + pad
    total = offset
    hdr = bytearray(128)
    hdr[0:4] = struct.pack(">I", total)
    hdr[4:8] = b"lcms"
    hdr[8:12] = struct.pack(">I", 0x02100000)  # v2.1.0
    hdr[12:16] = b"mntr"
    hdr[16:20] = b"RGB "
    hdr[20:24] = b"XYZ "
    hdr[24:36] = struct.pack(">6H", 2026, 1, 1, 0, 0, 0)
    hdr[36:40] = b"acsp"
    hdr[40:44] = b"MSFT"
    hdr[64:68] = struct.pack(">I", 0)  # perceptual
    hdr[68:80] = struct.pack(">iii", _s15fixed16(d50[0]), _s15fixed16(d50[1]),
                             _s15fixed16(d50[2]))
    tbl = struct.pack(">I", n) + b"".join(
        sig + struct.pack(">II", off, sz) for sig, off, sz in entries)
    raw = bytes(hdr) + tbl + b"".join(blobs)
    # profile ID: MD5 of profile with flags(44..47), rendering intent(64..67),
    # profile ID(84..99) zeroed (ICC spec)
    b = bytearray(raw)
    b[44:48] = b"\x00" * 4
    b[64:68] = b"\x00" * 4
    b[84:100] = b"\x00" * 16
    digest = hashlib.md5(bytes(b)).digest()
    raw = raw[:84] + digest + raw[100:]
    _ICC_CACHE[name] = raw
    return raw


def profile_info(name):
    name = str(name or "srgb").lower()
    fam = _FAMILIES.get(name)
    return {"id": name, "name": fam["desc"] if fam else name}


# ── 转换 ─────────────────────────────────────────────────────────────────────

def convert_float(arr, target):
    """float32 sRGB 编码 [0,1] → target 编码 [0,1]（超色域裁剪）。

    返回 (arr_target float32, icc_bytes)。target='srgb' 原样返回。"""
    target = str(target or "srgb").lower()
    if target == "original":
        target = "srgb"
    if target not in _FAMILIES:
        raise ValueError(f"unknown color space: {target}")
    src = np.asarray(arr, dtype=np.float32)
    if target == "srgb":
        return src.copy(), icc_for("srgb")
    lin = _srgb_decode(np.clip(src, 0.0, 1.0)).astype(np.float32)
    T = _rgb_to_rgb_matrix(target).astype(np.float32)
    out_lin = lin @ T.T
    out = _encode_trc(np.clip(out_lin, 0.0, 1.0), target).astype(np.float32)
    return np.clip(out, 0.0, 1.0).astype(np.float32, copy=False), icc_for(target)


def convert_pil(img, target):
    """8-bit PIL RGB → 目标空间 PIL（附目标 ICC），保持 info 其它字段。"""
    target = str(target or "srgb").lower()
    if target == "original":
        target = "srgb"
    if target not in _FAMILIES:
        raise ValueError(f"unknown color space: {target}")
    src_info = {}
    try:
        src_info = dict(img.info)
    except Exception:
        pass
    if img.mode != "RGB":
        img = img.convert("RGB")
    if target == "srgb":
        out = img.copy()
        out.info = src_info
        out.info.pop("icc_profile", None)
        out.info["icc_profile"] = icc_for("srgb")
        return out
    arr = np.asarray(img, dtype=np.float32) / 255.0
    conv, icc = convert_float(arr, target)
    arr8 = np.clip(np.rint(conv * 255.0), 0, 255).astype(np.uint8)
    out = Image.fromarray(arr8, "RGB")
    out.info = src_info
    out.info["icc_profile"] = icc
    return out


def describe(name):
    name = str(name or "srgb").lower()
    if name == "original":
        return "Original ICC"
    if name not in _FAMILIES:
        raise ValueError(f"unknown color space: {name}")
    return _FAMILIES[name]["desc"]
