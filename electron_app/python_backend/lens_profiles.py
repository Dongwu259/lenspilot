"""lens_profiles.py — 自动镜头校正档案库（0.15.0）

档案来源（用户自行导入，不内置第三方数据库）：
  - JSON：LensPilot canonical schema（精确）
  - Adobe LCP (.lcp)：XMP/XML，stCamera 命名空间（系数按模型近似映射）
  - Lensfun XML (.xml)：<lens><calibration> 子集（近似映射）
  - DNG 内嵌 OpcodeList（读取时自动识别，见 dng_lens.py）
匹配：按 EXIF 机身/镜头/焦距/光圈打分 → 返回 canonical 档案快照（sidecar 存
edits["optics_profile"]，渲染不依赖外部档案文件）。

命令：list_lens_profiles / import_lens_profile / delete_lens_profile /
      match_lens_profile。
"""

import glob
import hashlib
import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET

import command_registry
from command_registry import command
from service import send_log
from utils import get_user_data_dir

MAX_LIBRARY = 500
MAX_FILE_BYTES = 8 * 1024 * 1024
_LIB_DIRNAME = "lens_profiles"


def _lib_dir():
    d = os.path.join(get_user_data_dir(), _LIB_DIRNAME)
    os.makedirs(d, exist_ok=True)
    return d


def _num(v, default=None):
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return default
        return f
    except (TypeError, ValueError):
        return default


def _clamp(v, lo, hi, default=0.0):
    f = _num(v, default)
    return max(lo, min(hi, f)) if f is not None else default


def _trip(v):
    """字典/列表 → {k1,k2,k3}（缺省 0）。"""
    if isinstance(v, dict):
        return {"k1": _clamp(v.get("k1"), -2, 2), "k2": _clamp(v.get("k2"), -2, 2),
                "k3": _clamp(v.get("k3"), -2, 2)}
    if isinstance(v, (list, tuple)):
        vals = list(v) + [0, 0, 0]
        return {"k1": _clamp(vals[0], -2, 2), "k2": _clamp(vals[1], -2, 2),
                "k3": _clamp(vals[2], -2, 2)}
    return {"k1": 0.0, "k2": 0.0, "k3": 0.0}


def _pair(v):
    if isinstance(v, (list, tuple)):
        vals = list(v) + [0, 0]
        return [round(_clamp(vals[0], -1, 1, 0.0), 6),
                round(_clamp(vals[1], -1, 1, 0.0), 6)]
    return [0.0, 0.0]


def canonicalize(rec, source="json", default_name=""):
    """任意候选记录 → canonical profile dict（失败抛 ValueError）。"""
    if not isinstance(rec, dict):
        raise ValueError("镜头档案必须为对象")
    name = str(rec.get("name") or rec.get("lens") or default_name or "").strip()[:120]
    if not name:
        raise ValueError("镜头档案缺少名称/镜头型号")
    lens = str(rec.get("lens") or rec.get("lens_model") or name or "").strip()[:120]
    make = str(rec.get("make") or rec.get("camera_make") or "").strip()[:80]
    model = str(rec.get("model") or rec.get("camera_model") or "").strip()[:80]
    prof = {
        "id": "",
        "name": name,
        "source": str(rec.get("source") or source)[:16],
        "make": make,
        "model": model,
        "lens": lens,
        "focal_min": _num(rec.get("focal_min")),
        "focal_max": _num(rec.get("focal_max")),
        "aperture_min": _num(rec.get("aperture_min")),
        "aperture_max": _num(rec.get("aperture_max")),
        "distortion": _trip(rec.get("distortion")),
        "tca": {
            "r": _pair((rec.get("tca") or {}).get("r") if isinstance(rec.get("tca"), dict) else None),
            "b": _pair((rec.get("tca") or {}).get("b") if isinstance(rec.get("tca"), dict) else None),
        },
        "vignette": _trip(rec.get("vignette")),
        "crop_factor": _num(rec.get("crop_factor"), 1.0) or 1.0,
    }
    if rec.get("focal") is not None:
        f = _num(rec.get("focal"))
        if f:
            prof["focal_min"] = prof["focal_min"] or f
            prof["focal_max"] = prof["focal_max"] or f
    if rec.get("aperture") is not None:
        a = _num(rec.get("aperture"))
        if a:
            prof["aperture_min"] = prof["aperture_min"] or a
            prof["aperture_max"] = prof["aperture_max"] or a
    key = json.dumps({k: prof[k] for k in ("make", "model", "lens", "distortion",
                                           "tca", "vignette")},
                     sort_keys=True, ensure_ascii=True)
    prof["id"] = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return prof


# ── 解析器 ───────────────────────────────────────────────────────────────────

def _local(tag):
    return str(tag).split("}")[-1].lower() if tag is not None else ""


def _attrs(node):
    return {_local(k): v for k, v in node.attrib.items()}


def _find_val(node, *names):
    """在节点属性/子节点文本里按本地名（小写）查找第一个数值。"""
    names = [n.lower() for n in names]
    a = _attrs(node)
    for n in names:
        if n in a:
            v = _num(a[n])
            if v is not None:
                return v
    for ch in list(node):
        if _local(ch.tag) in names and ch.text:
            v = _num(ch.text)
            if v is not None:
                return v
    return None


def _find_text(node, *names):
    names = [n.lower() for n in names]
    a = _attrs(node)
    for n in names:
        if n in a and str(a[n]).strip():
            return str(a[n]).strip()
    for ch in list(node):
        if _local(ch.tag) in names and ch.text and ch.text.strip():
            return ch.text.strip()
    return ""


def _parse_lcp(path):
    """Adobe LCP（XMP/stCamera）→ canonical profiles（近似映射）。"""
    data = open(path, "rb").read()
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("LCP 文件超过 8MB 上限")
    root = ET.fromstring(data)
    out = []
    # 顶层候选：带 stCamera:ProfileName 的节点（rdf:Description 等）
    for node in root.iter():
        pname = _find_text(node, "ProfileName")
        lname = _find_text(node, "LensPrettyName", "Lens")
        if not pname and not lname:
            continue
        make = _find_text(node, "Make")
        model = _find_text(node, "Model", "CameraPrettyName")
        # 在子树中寻找 PerspectiveModel / VignetteModel / CA 模型
        dist = {"k1": 0.0, "k2": 0.0, "k3": 0.0}
        vig = {"k1": 0.0, "k2": 0.0, "k3": 0.0}
        tca = {"r": [0.0, 0.0], "b": [0.0, 0.0]}
        found = False
        for sub in node.iter():
            lname_tag = _local(sub.tag)
            if lname_tag in ("perspectivemodel", "fisheyemodel", "rdf:description") or \
                    _attrs(sub).get("radialdistortparam1") is not None or \
                    _find_val(sub, "RadialDistortParam1") is not None:
                k1 = _find_val(sub, "RadialDistortParam1")
                # 只有本节点自身带参数时才消费（避免祖先/后代重复）
                a = _attrs(sub)
                if k1 is not None and (lname_tag in ("perspectivemodel", "fisheyemodel")
                                       or "radialdistortparam1" in a):
                    dist = {"k1": _clamp(k1, -2, 2),
                            "k2": _clamp(_find_val(sub, "RadialDistortParam2"), -2, 2, 0.0),
                            "k3": _clamp(_find_val(sub, "RadialDistortParam3"), -2, 2, 0.0)}
                    found = True
            if lname_tag == "vignettemodel" or "vignettemodelparam1" in _attrs(sub):
                v1 = _find_val(sub, "VignetteModelParam1")
                if v1 is not None:
                    # LCP 暗角是衰减 1/(1+r²(α1+...))；取补偿增益一阶近似 -α
                    vig = {"k1": _clamp(-v1, -2, 2),
                           "k2": _clamp(-(_find_val(sub, "VignetteModelParam2") or 0.0), -2, 2),
                           "k3": _clamp(-(_find_val(sub, "VignetteModelParam3") or 0.0), -2, 2)}
                    found = True
            if lname_tag in ("chromaticredgreenmodel", "chromaticbluegreenmodel"):
                k = "r" if "red" in lname_tag else "b"
                a = _attrs(sub)
                sf = _find_val(sub, "ScaleFactor") if "scalefactor" in a else None
                if sf is not None:
                    tca[k][0] = _clamp(sf - 1.0, -0.1, 0.1)
                rp1 = _find_val(sub, "RadialDistortParam1") if "radialdistortparam1" in a else None
                if rp1 is not None:
                    tca[k][1] = _clamp(rp1, -0.1, 0.1)
                found = True
        if not found:
            continue
        rec = {
            "name": lname or pname, "lens": lname or pname, "make": make, "model": model,
            "source": "lcp", "distortion": dist, "tca": tca, "vignette": vig,
        }
        # 焦距/光圈（可能不存在）
        focal = _find_val(node, "FocalLength")
        ap = _find_val(node, "ApertureValue")
        if focal:
            rec["focal_min"] = rec["focal_max"] = focal
        if ap:
            rec["aperture_min"] = rec["aperture_max"] = ap
        out.append(rec)
    return out


def _parse_lensfun(path):
    """Lensfun XML → canonical profiles（每个 <lens> 一条，取第一条 calibration 参数）。"""
    data = open(path, "rb").read()
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Lensfun XML 超过 8MB 上限")
    root = ET.fromstring(data)
    out = []
    for lens in root.iter():
        if _local(lens.tag) != "lens":
            continue
        model = _find_text(lens, "model")
        maker = _find_text(lens, "maker")
        if not model:
            continue
        dist = {"k1": 0.0, "k2": 0.0, "k3": 0.0}
        vig = {"k1": 0.0, "k2": 0.0, "k3": 0.0}
        tca = {"r": [0.0, 0.0], "b": [0.0, 0.0]}
        focal_vals = []
        ap_vals = []
        found = False
        for cal in lens.iter():
            lname = _local(cal.tag)
            a = _attrs(cal)
            if lname == "distortion":
                if a.get("model") in ("ptlens", "poly3", "poly5", None) or \
                        any(k in a for k in ("a", "k1")):
                    k1 = _num(a.get("a", a.get("k1")), 0.0) or 0.0
                    k2 = _num(a.get("b", a.get("k2")), 0.0) or 0.0
                    k3 = _num(a.get("c", a.get("k3")), 0.0) or 0.0
                    if any(abs(x) > 1e-8 for x in (k1, k2, k3)):
                        dist = {"k1": _clamp(k1, -2, 2), "k2": _clamp(k2, -2, 2),
                                "k3": _clamp(k3, -2, 2)}
                        found = True
                f = _num(a.get("focal"))
                if f:
                    focal_vals.append(f)
            elif lname == "tca":
                vr = _num(a.get("vr"), 0.0) or 0.0
                vb = _num(a.get("vb"), 0.0) or 0.0
                cr = _num(a.get("cr"), 0.0) or 0.0
                cb = _num(a.get("cb"), 0.0) or 0.0
                if any(abs(x) > 1e-8 for x in (vr, vb, cr, cb)):
                    tca = {"r": [_clamp(vr, -0.1, 0.1), _clamp(cr, -0.1, 0.1)],
                           "b": [_clamp(vb, -0.1, 0.1), _clamp(cb, -0.1, 0.1)]}
                    found = True
                f = _num(a.get("focal"))
                if f:
                    focal_vals.append(f)
            elif lname == "vignetting":
                k1 = _num(a.get("k1"), 0.0) or 0.0
                k2 = _num(a.get("k2"), 0.0) or 0.0
                k3 = _num(a.get("k3"), 0.0) or 0.0
                if any(abs(x) > 1e-8 for x in (k1, k2, k3)):
                    vig = {"k1": _clamp(-k1, -2, 2), "k2": _clamp(-k2, -2, 2),
                           "k3": _clamp(-k3, -2, 2)}
                    found = True
                f = _num(a.get("focal"))
                ap = _num(a.get("aperture"))
                if f:
                    focal_vals.append(f)
                if ap:
                    ap_vals.append(ap)
        if not found:
            continue
        rec = {"name": f"{maker} {model}".strip(), "lens": model, "make": maker,
               "model": "", "source": "lensfun", "distortion": dist,
               "tca": tca, "vignette": vig}
        if focal_vals:
            rec["focal_min"], rec["focal_max"] = min(focal_vals), max(focal_vals)
        if ap_vals:
            rec["aperture_min"], rec["aperture_max"] = min(ap_vals), max(ap_vals)
        out.append(rec)
    return out


def _parse_json(path):
    recs = json.loads(open(path, encoding="utf-8").read())
    if isinstance(recs, dict) and isinstance(recs.get("profiles"), list):
        recs = recs["profiles"]
    if isinstance(recs, dict):
        recs = [recs]
    if not isinstance(recs, list):
        raise ValueError("JSON 镜头档案必须是对象、数组或 {profiles:[...]}")
    return recs


# ── 库管理 ───────────────────────────────────────────────────────────────────

def _iter_files():
    d = _lib_dir()
    out = []
    for p in sorted(glob.glob(os.path.join(d, "*.json"))):
        out.append(p)
    return out


def _load_library():
    out = []
    for p in _iter_files():
        try:
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
            prof = canonicalize(rec, source=rec.get("source") or "json")
            prof["id"] = os.path.splitext(os.path.basename(p))[0]
            out.append(prof)
        except Exception:
            continue
    return out


def _save_profile(prof):
    d = _lib_dir()
    dest = os.path.join(d, prof["id"] + ".json")
    fd, tmp = tempfile.mkstemp(prefix=".lp_lens_", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(prof, f, ensure_ascii=False, indent=1)
        os.replace(tmp, dest)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise
    return dest


def list_profiles():
    out = []
    for p in _load_library():
        out.append({
            "id": p["id"], "name": p["name"], "source": p["source"],
            "make": p["make"], "model": p["model"], "lens": p["lens"],
            "focal_min": p["focal_min"], "focal_max": p["focal_max"],
            "aperture_min": p["aperture_min"], "aperture_max": p["aperture_max"],
        })
    return out


def import_profile(path):
    path = str(path or "")
    if not path or not os.path.isfile(path):
        return {"error": "Invalid path"}
    ext = os.path.splitext(path)[1].lower()
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return {"error": "镜头档案超过 8MB 上限"}
        if ext == ".json":
            recs = _parse_json(path)
        elif ext == ".lcp":
            recs = _parse_lcp(path)
        elif ext == ".xml":
            recs = _parse_lensfun(path)
        else:
            return {"error": "仅支持 .json / .lcp / Lensfun .xml 镜头档案"}
    except ET.ParseError as e:
        return {"error": f"XML 解析失败: {e}"}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": f"解析失败: {e}"}
    if not recs:
        return {"error": "未识别到可用的镜头档案（需要畸变/色差/暗角系数）"}
    profs = []
    errors = []
    for i, rec in enumerate(recs):
        try:
            prof = canonicalize(rec, source=rec.get("source") or ext.lstrip("."),
                                default_name=f"Lens Profile {i + 1}")
            profs.append(prof)
        except Exception as e:
            errors.append(str(e))
    existing = _load_library()
    have_ids = {p["id"] for p in existing}
    if len(have_ids | {p["id"] for p in profs}) > MAX_LIBRARY:
        return {"error": f"镜头档案库最多 {MAX_LIBRARY} 条"}
    imported = 0
    skipped = 0
    saved = []
    try:
        for prof in profs:
            if prof["id"] in have_ids:
                skipped += 1
                continue
            _save_profile(prof)
            have_ids.add(prof["id"])
            imported += 1
            saved.append({"id": prof["id"], "name": prof["name"]})
    except Exception as e:
        return {"error": f"保存失败: {e}"}
    return {"ok": True, "imported": imported, "skipped": skipped,
            "profiles": saved, "errors": errors[:10]}


def delete_profile(pid):
    pid = str(pid or "").strip()
    if not pid or "/" in pid or "\\" in pid or ".." in pid:
        return {"error": "Invalid id"}
    p = os.path.join(_lib_dir(), pid + ".json")
    if not os.path.isfile(p):
        return {"ok": True, "deleted": False}
    try:
        os.remove(p)
        return {"ok": True, "deleted": True}
    except Exception as e:
        return {"error": str(e)}


# ── 匹配 ─────────────────────────────────────────────────────────────────────

def _norm(s):
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _score_profile(prof, camera, lens, focal, aperture):
    score = 0.0
    cam_n = _norm(camera)
    lens_n = _norm(lens)
    p_cam = _norm(prof.get("model"))
    p_make = _norm(prof.get("make"))
    p_lens = _norm(prof.get("lens") or prof.get("name"))
    if cam_n and (p_cam or p_make):
        if p_cam and (p_cam == cam_n or p_cam in cam_n or cam_n in p_cam):
            score += 40
        elif p_make and p_make in cam_n:
            score += 15
        else:
            score -= 25
    elif not cam_n:
        score += 0
    if lens_n and p_lens:
        if p_lens == lens_n:
            score += 50
        elif p_lens in lens_n or lens_n in p_lens:
            score += 30
        else:
            # token overlap fallback
            toks = [t for t in re.split(r"[^a-z0-9]+", str(lens).lower()) if len(t) > 1]
            hit = sum(1 for t in toks if t in p_lens)
            score += 20 * (hit / max(1, len(toks)))
            if hit == 0:
                score -= 20
    elif not lens_n and p_lens:
        score += 5
    if focal:
        fmin = prof.get("focal_min")
        fmax = prof.get("focal_max")
        if fmax is None:
            fmax = fmin
        if fmin is not None and fmax is not None:
            if fmin - 2 <= focal <= fmax + 2:
                score += 15
            else:
                score -= 15
    if aperture:
        amin = prof.get("aperture_min")
        amax = prof.get("aperture_max")
        if amax is None:
            amax = amin
        if amin is not None and amax is not None:
            if amin - 0.3 <= aperture <= amax + 0.3:
                score += 5
            else:
                score -= 5
    return score


def _embedded_dng_profile(path):
    if os.path.splitext(path)[1].lower() != ".dng":
        return None
    try:
        import dng_lens
        p = dng_lens.read_profile(path)
        if not p.get("distortion") and not p.get("vignette"):
            return None
        k = list(p.get("distortion") or [0, 0, 0]) + [0, 0, 0]
        v = list(p.get("vignette") or [0, 0, 0]) + [0, 0, 0]
        prof = canonicalize({
            "name": "DNG 内嵌镜头档案",
            "lens": os.path.splitext(os.path.basename(path))[0],
            "source": "dng",
            "distortion": {"k1": k[0], "k2": k[1], "k3": k[2]},
            "vignette": {"k1": -v[0], "k2": -v[1], "k3": -v[2]},
        }, source="dng")
        return prof
    except Exception:
        return None


def match_profile(path, library=None):
    """按 EXIF 匹配镜头档案 → {ok, found, profile?, alternatives, reason}。"""
    path = str(path or "")
    if not path or not os.path.isfile(path):
        return {"error": "Invalid path"}
    try:
        from catalog_meta import read_metadata
        meta = read_metadata(path) or {}
    except Exception:
        meta = {}
    camera = str(meta.get("camera") or "").strip()
    lens = str(meta.get("lens") or "").strip()
    focal = _num(meta.get("focal_length"))
    aperture = _num(meta.get("aperture"))
    embedded = _embedded_dng_profile(path)
    if embedded is not None:
        return {"ok": True, "found": True, "profile": embedded,
                "embedded": True, "alternatives": [],
                "score": 100, "reason": "DNG 内嵌镜头档案"}
    profs = library if library is not None else _load_library()
    ranked = []
    for prof in profs:
        sc = _score_profile(prof, camera, lens, focal, aperture)
        ranked.append((sc, prof))
    ranked.sort(key=lambda x: -x[0])
    alts = [{"id": p["id"], "name": p["name"], "score": round(s, 1)}
            for s, p in ranked[:5]]
    if not ranked or ranked[0][0] < 25 or (not lens and not camera):
        reason = "EXIF 缺少镜头/机身信息" if (not lens and not camera) else "未找到匹配的镜头档案"
        return {"ok": True, "found": False, "alternatives": alts,
                "reason": reason, "meta": {"camera": camera, "lens": lens,
                                           "focal": focal, "aperture": aperture}}
    best = dict(ranked[0][1])
    best["focal"] = focal
    best["aperture"] = aperture
    return {"ok": True, "found": True, "profile": best,
            "alternatives": alts, "score": round(ranked[0][0], 1),
            "meta": {"camera": camera, "lens": lens, "focal": focal,
                     "aperture": aperture}}


# ── IPC 命令 ────────────────────────────────────────────────────────────────

@command("list_lens_profiles", "editor",
         "[镜头档案] 列出用户导入的镜头档案（JSON/LCP/Lensfun）。",
         params_schema={"type": "object", "properties": {}})
def handle_list_lens_profiles(params):
    return {"ok": True, "profiles": list_profiles(), "count": len(list_profiles())}


@command("import_lens_profile", "editor",
         "[镜头档案] 导入镜头档案（.json / Adobe .lcp / Lensfun .xml），保存为规范化快照。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string"}},
          "required": ["path"], "additionalProperties": False})
def handle_import_lens_profile(params):
    return import_profile(params.get("path", ""))


@command("delete_lens_profile", "editor",
         "[镜头档案] 删除已导入的镜头档案。",
         params_schema={"type": "object", "properties": {
             "id": {"type": "string"}},
          "required": ["id"], "additionalProperties": False})
def handle_delete_lens_profile(params):
    return delete_profile(params.get("id", ""))


@command("match_lens_profile", "editor",
         "[镜头档案] 按 EXIF 自动匹配镜头档案（DNG 内嵌优先，其次用户档案库）。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string"}},
          "required": ["path"], "additionalProperties": False},
         workfolder_paths=["path"])
def handle_match_lens_profile(params):
    return match_profile(params.get("path", ""))


def register_handlers():
    command_registry.register_all()
    send_log("lens_profiles module loaded (IPC via command_registry)", "info")
