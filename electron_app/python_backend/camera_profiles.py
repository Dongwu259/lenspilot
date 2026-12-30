"""camera_profiles.py — DCP 相机配置文件（0.15.0）

DCP = Adobe Camera Profile，容器是带魔数 0x4352 ('CR') 的 TIFF 变体：
  字节 0..1 字节序 II/MM；2..3 magic 0x4352；4..7 IFD 偏移（相对 BOM 起点）。
解析核心子集（DNG 规范标签）：
  UniqueCameraModel(50708) ProfileName(50736) ProfileCopyright(50934)
  ColorMatrix1/2(50721/50722) ForwardMatrix1/2(50964/50965)
  CalibrationIlluminant1/2(50778/50779)
  ProfileToneCurve(50940)  ProfileHueSatMap*(50937-50939，v1 仅解析)
  BaselineExposureOffset(50935)
未知标签忽略并列入 unsupported；损坏/越界返回可读错误。

存储：<userData>/camera_profiles/<hash>.dcp（用户自行导入；不内置第三方档案）。
命令：list_camera_profiles / import_camera_profile / delete_camera_profile。
"""

import hashlib
import os
import struct

import numpy as np

import command_registry
from command_registry import command
from service import send_log
from utils import get_user_data_dir

DEFAULT_ID = "builtin:neutral"
MAX_DCP_BYTES = 4 * 1024 * 1024
_MAX_PROFILES = 64

_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8,
               11: 4, 12: 8}
_TAG_NAMES = {
    50708: "UniqueCameraModel", 50736: "ProfileName", 50934: "ProfileCopyright",
    50721: "ColorMatrix1", 50722: "ColorMatrix2",
    50964: "ForwardMatrix1", 50965: "ForwardMatrix2",
    50778: "CalibrationIlluminant1", 50779: "CalibrationIlluminant2",
    50940: "ProfileToneCurve", 50937: "ProfileHueSatMapDims",
    50938: "ProfileHueSatMapData1", 50939: "ProfileHueSatMapData2",
    50935: "BaselineExposureOffset", 50718: "DefaultScale",
}
_SUPPORTED = set(_TAG_NAMES) | {0}  # 0 非标签占位


def _profile_dir():
    d = os.path.join(get_user_data_dir(), "camera_profiles")
    os.makedirs(d, exist_ok=True)
    return d


def _parse_tiff_dcp(data):
    """DCP 容器 → {tag: (type, count, values_or_str)}；越界抛 ValueError。"""
    if len(data) < 8:
        raise ValueError("文件过小，不是 DCP")
    bom = data[:2]
    if bom == b"II":
        endian = "<"
    elif bom == b"MM":
        endian = ">"
    else:
        raise ValueError("不是 DCP（缺少 TIFF 字节序标记）")
    magic = struct.unpack(endian + "H", data[2:4])[0]
    if magic != 0x4352 and data[2:4] not in (b"CR", b"RC"):
        raise ValueError("不是 DCP（魔数不是 0x4352）")
    ifd_off = struct.unpack(endian + "I", data[4:8])[0]
    if ifd_off < 8 or ifd_off + 2 > len(data):
        raise ValueError("DCP IFD 偏移越界")
    n = struct.unpack(endian + "H", data[ifd_off:ifd_off + 2])[0]
    if n > 4096:
        raise ValueError("DCP IFD 条目数量异常")
    out = {}
    pos = ifd_off + 2
    for _ in range(n):
        if pos + 12 > len(data):
            raise ValueError("DCP IFD 条目不完整")
        tag, typ, count = struct.unpack(endian + "HHI", data[pos:pos + 8])
        pos += 12
        if typ not in _TYPE_SIZES and typ != 13:
            continue
        size = _TYPE_SIZES.get(typ, 4) * count
        if size > len(data):
            raise ValueError(f"DCP 标签 {tag} 数据越界")
        if size <= 4:
            raw = data[pos - 4:pos - 4 + size]
        else:
            off = struct.unpack(endian + "I", data[pos - 4:pos])[0]
            if off + size > len(data):
                raise ValueError(f"DCP 标签 {tag} 偏移越界")
            raw = data[off:off + size]
        if typ == 2:
            out[tag] = (typ, count, raw.split(b"\x00", 1)[0].decode("utf-8", "replace"))
        elif typ in (5, 10):
            vals = []
            for i in range(count):
                num, den = struct.unpack(endian + ("II" if typ == 5 else "ii"),
                                         raw[i * 8:(i + 1) * 8])
                vals.append(float(num) / float(den) if den else 0.0)
            out[tag] = (typ, count, vals)
        elif typ == 11:
            out[tag] = (typ, count, list(struct.unpack(endian + f"{count}f", raw)))
        elif typ == 12:
            out[tag] = (typ, count, list(struct.unpack(endian + f"{count}d", raw)))
        elif typ == 3:
            out[tag] = (typ, count, list(struct.unpack(endian + f"{count}H", raw)))
        elif typ == 4:
            out[tag] = (typ, count, list(struct.unpack(endian + f"{count}I", raw)))
        else:
            out[tag] = (typ, count, list(raw))
    return out


def parse_dcp_bytes(data):
    """解析 DCP bytes → (meta, profile, unsupported)。失败抛 ValueError。"""
    if len(data) > MAX_DCP_BYTES:
        raise ValueError("DCP 文件超过 4MB 上限")
    tags = _parse_tiff_dcp(data)

    def _ascii(t):
        v = tags.get(t)
        return v[2].strip() if v and isinstance(v[2], str) else ""

    def _mat(t):
        v = tags.get(t)
        if not v or not isinstance(v[2], (list, tuple)):
            return None
        vals = [float(x) for x in v[2]]
        if len(vals) != 9:
            raise ValueError(f"DCP 矩阵标签 {_TAG_NAMES.get(t, t)} 需要 9 个值")
        return np.asarray(vals, dtype=np.float64).reshape(3, 3)

    profile = {
        "unique_camera_model": _ascii(50708),
        "name": _ascii(50736) or os.path.splitext(_ascii(50708))[0] or "DCP Profile",
        "copyright": _ascii(50934),
        "color_matrix1": _mat(50721),
        "color_matrix2": _mat(50722),
        "forward_matrix1": _mat(50964),
        "forward_matrix2": _mat(50965),
        "illuminant1": None,
        "illuminant2": None,
        "tone_curve": None,
        "huesat_dims": None,
        "huesat_data": None,
        "baseline_exposure": 0.0,
    }
    for t, key in ((50778, "illuminant1"), (50779, "illuminant2")):
        v = tags.get(t)
        if v and isinstance(v[2], list) and v[2]:
            profile[key] = int(v[2][0])
    v = tags.get(50940)
    if v and isinstance(v[2], list) and len(v[2]) >= 4:
        arr = [float(x) for x in v[2]]
        if len(arr) % 2:
            raise ValueError("DCP ProfileToneCurve 需要成对的 x,y 值")
        pts = np.asarray(arr, dtype=np.float64).reshape(-1, 2)
        if np.any(np.diff(pts[:, 0]) <= 0):
            raise ValueError("DCP ProfileToneCurve 的 x 必须严格递增")
        profile["tone_curve"] = pts.tolist()
    v = tags.get(50937)
    if v and isinstance(v[2], list) and len(v[2]) >= 3:
        dims = [int(x) for x in v[2][:3]]
        profile["huesat_dims"] = dims
        data = tags.get(50938)
        if data and isinstance(data[2], list):
            need = dims[0] * dims[1] * dims[2] * 3
            if len(data[2]) == need:
                profile["huesat_data"] = [float(x) for x in data[2]]
    v = tags.get(50935)
    if v and isinstance(v[2], list) and v[2]:
        profile["baseline_exposure"] = float(v[2][0])
    if (profile["color_matrix1"] is None and profile["color_matrix2"] is None
            and profile["forward_matrix1"] is None and profile["forward_matrix2"] is None):
        raise ValueError("DCP 不含 ColorMatrix 或 ForwardMatrix，无法用于色彩转换")
    unsupported = []
    for tag in tags:
        if tag not in _TAG_NAMES and tag not in (0,):
            unsupported.append(str(tag))
    if profile["huesat_data"] is not None:
        unsupported.append("ProfileHueSatMap(parsed, not applied)")
    meta = {
        "name": profile["name"],
        "camera_model": profile["unique_camera_model"],
        "copyright": profile["copyright"],
        "has_forward_matrix": profile["forward_matrix1"] is not None,
        "has_tone_curve": profile["tone_curve"] is not None,
        "has_huesat": profile["huesat_data"] is not None,
    }
    return meta, profile, unsupported


def parse_dcp_file(path):
    with open(path, "rb") as f:
        data = f.read(MAX_DCP_BYTES + 1)
    if len(data) > MAX_DCP_BYTES:
        raise ValueError("DCP 文件超过 4MB 上限")
    return parse_dcp_bytes(data)


# ── 应用（相机线性 RGB → 线性 sRGB） ─────────────────────────────────────────

def _linear_srgb_matrix(profile):
    """返回 3×3：相机线性 RGB（列向量）→ 线性 sRGB(D65)。"""
    from color_profiles import _family_matrices, _bradford_matrix, _xy_to_xyz, _D50
    srgb_M, _ = _family_matrices("srgb")       # linear sRGB → XYZ D65
    if profile.get("forward_matrix1") is not None:
        M_dcp = np.asarray(profile["forward_matrix1"], dtype=np.float64)
    elif profile.get("color_matrix1") is not None:
        M_dcp = np.asarray(profile["color_matrix1"], dtype=np.float64)
    else:
        raise ValueError("DCP 无可用矩阵")
    d50 = _xy_to_xyz(_D50)
    d65 = _xy_to_xyz((0.3127, 0.3290))
    adapt = _bradford_matrix(d50, d65)
    return np.linalg.inv(srgb_M) @ adapt @ M_dcp


def matrix_to_linear_srgb(camera_rgb, profile):
    """float32 HxWx3 相机线性 RGB → 线性 sRGB（未 clamp/未 tone curve）。"""
    arr = np.asarray(camera_rgb, dtype=np.float32)
    T = _linear_srgb_matrix(profile).astype(np.float32)
    # out = arr @ T.T  (arr 作为行向量，T 列向量映射)
    return (arr @ T.T).astype(np.float32)


def apply_tone_curve(lin_srgb, profile):
    pts = profile.get("tone_curve")
    if not pts:
        return lin_srgb
    from photo_s.float_ops import _curve_eval
    # _curve_eval 接受 0..255 控制点与 0..1 输入
    scaled = [[float(x) * 255.0, float(y) * 255.0] for x, y in pts]
    arr = np.clip(lin_srgb, 0.0, 1.0).astype(np.float32)
    out = np.empty_like(arr)
    for c in range(3):
        out[..., c] = _curve_eval(scaled, arr[..., c])
    return out


# ── 档案库（userData/camera_profiles） ───────────────────────────────────────

_PROFILE_CACHE = {}


def _user_files():
    d = _profile_dir()
    out = []
    try:
        for name in os.listdir(d):
            if name.lower().endswith(".dcp"):
                p = os.path.join(d, name)
                if os.path.isfile(p):
                    out.append((name[:-4], p))
    except Exception:
        pass
    return sorted(out)


def _load_one(pid, path):
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
        cached = _PROFILE_CACHE.get(pid)
        if cached and cached[0] == key:
            return cached[1], cached[2], cached[3]
        meta, profile, unsupported = parse_dcp_file(path)
        _PROFILE_CACHE[pid] = (key, meta, profile, unsupported)
        return meta, profile, unsupported
    except Exception as e:
        return None, None, [str(e)]


def list_profiles():
    out = [{
        "id": DEFAULT_ID, "name": "Neutral（默认）", "camera_model": "",
        "builtin": True, "hash": "", "size": 0,
        "has_forward_matrix": False, "has_tone_curve": False,
    }]
    for pid, path in _user_files():
        meta, _profile, unsupported = _load_one(pid, path)
        if not meta:
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        out.append({
            "id": pid, "name": meta["name"],
            "camera_model": meta["camera_model"], "builtin": False,
            "hash": pid, "size": size,
            "has_forward_matrix": meta["has_forward_matrix"],
            "has_tone_curve": meta["has_tone_curve"],
            "unsupported": unsupported[:10],
        })
    return out


def resolve_profile(profile_id):
    """profile_id → parsed profile dict；builtin/缺失返回 None。"""
    pid = str(profile_id or "").strip()
    if not pid or pid == DEFAULT_ID:
        return None
    if not pid or "/" in pid or "\\" in pid or ".." in pid:
        return None
    p = os.path.join(_profile_dir(), pid + ".dcp")
    if not os.path.isfile(p):
        # id 也可能来自旧 importer 的 hash? 只支持 hash 文件名
        return None
    _meta, profile, _uns = _load_one(pid, p)
    return profile


def import_profile(path):
    path = str(path or "")
    if not path or not os.path.isfile(path):
        return {"error": "Invalid path"}
    if os.path.splitext(path)[1].lower() not in (".dcp",):
        return {"error": "仅支持 .dcp 相机配置文件"}
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_DCP_BYTES + 1)
        if len(data) > MAX_DCP_BYTES:
            return {"error": "DCP 文件超过 4MB 上限"}
        meta, profile, unsupported = parse_dcp_bytes(data)
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": f"解析失败: {e}"}
    digest = hashlib.sha1(data).hexdigest()[:16]
    files = _user_files()
    if digest not in {pid for pid, _ in files} and len(files) >= _MAX_PROFILES:
        return {"error": f"最多保存 {_MAX_PROFILES} 个相机配置"}
    dest_dir = _profile_dir()
    dest = os.path.join(dest_dir, digest + ".dcp")
    try:
        if not os.path.exists(dest):
            tmp = dest + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, dest)
    except Exception as e:
        return {"error": f"保存失败: {e}"}
    _PROFILE_CACHE.pop(digest, None)
    profile["id"] = digest
    return {"ok": True, "id": digest, "meta": meta, "unsupported": unsupported}


def delete_profile(pid):
    pid = str(pid or "").strip()
    if not pid or pid == DEFAULT_ID:
        return {"error": "内置配置不可删除"}
    if "/" in pid or "\\" in pid or ".." in pid:
        return {"error": "Invalid id"}
    p = os.path.join(_profile_dir(), pid + ".dcp")
    if not os.path.isfile(p):
        return {"ok": True, "deleted": False}
    try:
        os.remove(p)
        _PROFILE_CACHE.pop(pid, None)
        return {"ok": True, "deleted": True}
    except Exception as e:
        return {"error": str(e)}


# ── IPC 命令 ────────────────────────────────────────────────────────────────

@command("list_camera_profiles", "editor",
         "[相机配置] 列出可用 DCP 相机配置文件（内置 Neutral + 用户导入）。",
         params_schema={"type": "object", "properties": {}})
def handle_list_camera_profiles(params):
    return {"ok": True, "profiles": list_profiles()}


@command("import_camera_profile", "editor",
         "[相机配置] 导入 .dcp 相机配置文件（用户自行导入，不内置第三方档案）。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string"}},
          "required": ["path"], "additionalProperties": False})
def handle_import_camera_profile(params):
    return import_profile(params.get("path", ""))


@command("delete_camera_profile", "editor",
         "[相机配置] 删除用户导入的 DCP 相机配置文件（内置不可删）。",
         params_schema={"type": "object", "properties": {
             "id": {"type": "string"}},
          "required": ["id"], "additionalProperties": False})
def handle_delete_camera_profile(params):
    return delete_profile(params.get("id", ""))


def register_handlers():
    command_registry.register_all()
    send_log("camera_profiles module loaded (IPC via command_registry)", "info")
