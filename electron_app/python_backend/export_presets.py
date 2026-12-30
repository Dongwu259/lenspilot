"""export_presets.py — 0.14.0 导出预设（内置 + 用户保存）

存储：<userData>/export_presets.json（原子写；损坏回退内置预设）。
内置预设为代码常量，不落盘、不可删除。
"""

import json
import os
import tempfile
import uuid

import command_registry
from command_registry import command
from service import send_log
from utils import get_user_data_dir

MAX_USER_PRESETS = 30
MAX_NAME_LEN = 40
_FORMATS = {"JPEG", "PNG", "WEBP", "TIFF", "TIFF16", "PSD", "HEIC", "AVIF"}
_MEDIA = {"screen", "matte", "glossy"}
_COLOR_SPACES = {"srgb", "original", "display_p3", "adobe_rgb", "prophoto"}

BUILTIN_PRESETS = [
    {
        "id": "builtin-web-jpeg",
        "name": "网络交付 JPEG 2048",
        "builtin": True,
        "settings": {
            "format": "JPEG", "quality": 88, "max_long_edge": 2048,
            "color_space": "srgb", "watermark": None,
            "rename_template": "", "start_seq": 1,
            "output_sharpen": {"amount": 0.5, "media": "screen"},
        },
    },
    {
        "id": "builtin-client-jpeg",
        "name": "客户成片 JPEG 4096",
        "builtin": True,
        "settings": {
            "format": "JPEG", "quality": 95, "max_long_edge": 4096,
            "color_space": "srgb", "watermark": None,
            "rename_template": "", "start_seq": 1,
            "output_sharpen": {"amount": 0.75, "media": "screen"},
        },
    },
    {
        "id": "builtin-print-tiff",
        "name": "归档 TIFF",
        "builtin": True,
        "settings": {
            "format": "TIFF", "quality": 90, "max_long_edge": 0,
            "color_space": "srgb", "watermark": None,
            "rename_template": "", "start_seq": 1,
            "output_sharpen": {"amount": 1.0, "media": "matte"},
        },
    },
]
_BUILTIN_IDS = {p["id"] for p in BUILTIN_PRESETS}


def _store_path():
    return os.path.join(get_user_data_dir(), "export_presets.json")


def _clamp_int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _sanitize_settings(s):
    if not isinstance(s, dict):
        raise ValueError("settings 应为对象")
    fmt = str(s.get("format") or "JPEG").upper()
    if fmt not in _FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}")
    cs = str(s.get("color_space") or "srgb").lower()
    if cs not in _COLOR_SPACES:
        cs = "srgb"
    try:
        bd = 16 if int(s.get("bit_depth") or 8) == 16 else 8
    except (TypeError, ValueError):
        bd = 8
    if fmt == "TIFF16":
        bd = 16
    elif fmt not in ("TIFF", "PSD"):
        bd = 8
    out = {
        "format": fmt,
        "quality": _clamp_int(s.get("quality"), 1, 100, 90),
        "max_long_edge": _clamp_int(s.get("max_long_edge"), 0, 20000, 0),
        "color_space": cs,
        "bit_depth": bd,
        "watermark": None,
        "rename_template": str(s.get("rename_template") or "")[:160],
        "start_seq": _clamp_int(s.get("start_seq"), 1, 999999, 1),
        "output_sharpen": None,
    }
    wm = s.get("watermark")
    if isinstance(wm, dict) and wm:
        t = str(wm.get("type") or ("image" if wm.get("path") else "text")).lower()
        if t not in ("text", "image"):
            t = "text"
        w = {
            "type": t,
            "position": str(wm.get("position") or "BOTTOM_RIGHT"),
            "opacity": _clamp_int(wm.get("opacity"), 1, 100, 60),
        }
        if t == "image":
            w["path"] = str(wm.get("path") or "")[:1024]
            w["scale"] = _clamp_int(wm.get("scale"), 3, 60, 15)
        else:
            w["text"] = str(wm.get("text") or "")[:200]
        out["watermark"] = w
    osh = s.get("output_sharpen")
    if isinstance(osh, dict):
        try:
            amt = float(osh.get("amount") or 0.0)
        except (TypeError, ValueError):
            amt = 0.0
        amt = max(0.0, min(2.0, amt))
        media = str(osh.get("media") or "screen").lower()
        if media not in _MEDIA:
            media = "screen"
        if amt > 1e-3:
            out["output_sharpen"] = {"amount": round(amt, 3), "media": media}
    return out


def _load_user():
    p = _store_path()
    if not os.path.isfile(p):
        return []
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        send_log(f"export_presets: load failed: {e}", "warn")
        return []
    presets = data.get("presets") if isinstance(data, dict) else []
    out = []
    for it in presets if isinstance(presets, list) else []:
        if not isinstance(it, dict):
            continue
        try:
            settings = _sanitize_settings(it.get("settings") or {})
        except Exception:
            continue
        name = str(it.get("name") or "").strip()[:MAX_NAME_LEN]
        if not name:
            continue
        out.append({
            "id": str(it.get("id") or uuid.uuid4().hex[:10]),
            "name": name, "builtin": False, "settings": settings,
        })
        if len(out) >= MAX_USER_PRESETS:
            break
    return out


def _save_user(presets):
    p = _store_path()
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".lp_exp_", suffix=".json",
                               dir=os.path.dirname(p) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"presets": presets}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise


def list_all():
    return [dict(b) for b in BUILTIN_PRESETS] + _load_user()


@command("list_export_presets", "editor",
         "[导出] 列出导出预设（内置 3 个 + 用户保存）。",
         params_schema={"type": "object", "properties": {}})
def handle_list_export_presets(params):
    return {"ok": True, "presets": list_all()}


@command("save_export_preset", "editor",
         "[导出] 保存/更新导出预设（按 id 更新已有用户预设；上限 30 个）。",
         params_schema={"type": "object", "properties": {
             "id": {"type": "string"},
             "name": {"type": "string"},
             "settings": {"type": "object"}},
          "required": ["name", "settings"], "additionalProperties": False})
def handle_save_export_preset(params):  # noqa: D401
    name = str(params.get("name") or "").strip()[:MAX_NAME_LEN]
    if not name:
        return {"error": "预设名称不能为空"}
    try:
        settings = _sanitize_settings(params.get("settings") or {})
    except ValueError as e:
        return {"error": str(e)}
    presets = _load_user()
    pid = str(params.get("id") or "").strip()
    if pid in _BUILTIN_IDS:
        return {"error": "内置预设不可修改"}
    preset = None
    if pid:
        for it in presets:
            if it["id"] == pid:
                it["name"] = name
                it["settings"] = settings
                preset = it
                break
    if preset is None:
        if len(presets) >= MAX_USER_PRESETS:
            return {"error": f"最多保存 {MAX_USER_PRESETS} 个导出预设"}
        preset = {"id": "u" + uuid.uuid4().hex[:10], "name": name,
                  "builtin": False, "settings": settings}
        presets.append(preset)
    try:
        _save_user(presets)
    except Exception as e:
        return {"error": str(e)}
    return {"ok": True, "preset": preset}


@command("delete_export_preset", "editor",
         "[导出] 删除用户导出预设（内置预设不可删除）。",
         params_schema={"type": "object", "properties": {
             "id": {"type": "string"}},
          "required": ["id"], "additionalProperties": False})
def handle_delete_export_preset(params):
    pid = str(params.get("id") or "").strip()
    if pid in _BUILTIN_IDS:
        return {"error": "内置预设不可删除"}
    presets = _load_user()
    left = [it for it in presets if it["id"] != pid]
    deleted = len(left) != len(presets)
    if deleted:
        try:
            _save_user(left)
        except Exception as e:
            return {"error": str(e)}
    return {"ok": True, "deleted": deleted}


def register_handlers():
    command_registry.register_all()
    send_log("export_presets module loaded (IPC via command_registry)", "info")
