"""
photo_editor.py — 编辑器命令层 + 引擎门面（P3-9 拆分后）

原 1300+ 行单文件按职责拆为三层：
  editor_render.py — 渲染引擎（DEFAULT_EDITS/apply 管线/sidecar IO/预览缓存）
  editor_info.py   — 色彩空间 + EXIF 只读信息
  photo_editor.py  — IPC 命令（@command 经统一注册表）+ 向后兼容 re-export

架构不变：edits 存 sidecar JSON（{path}.edit.json），按需应用于预览/导出，
绝不改原图。所有既有 `from photo_editor import X` 引用面保持不变。
"""

import os
import json
import io
import base64
import threading
from PIL import Image, ImageEnhance
import numpy as np

from service import send_event, send_log
from model_loader import _load_image_rgb, make_thumbnail, invalidate_thumbnail
import command_registry
from command_registry import command

# ── 引擎 re-export（向后兼容：tests / reference_match / editor_presets 等既有引用面）──
from editor_render import (  # noqa: F401
    DEFAULT_EDITS, apply_edits, _apply_geometry, _apply_pixel,
    load_edits, save_edits, has_edits, _edit_path, _thumb_path,
    _apply_edits_preview, render_edit_thumbnail, render_preset_thumbnails,
    OperationCancelled,
    _PV_CACHE, _PV_CACHE_MAX, _pv_lock, _pv_stats,
    _pv_file_fingerprint, _pv_geom_key, _load_edit_base,
)
import raw_develop  # noqa: F401 — RAW 原生解码（开发段/尺寸/16-bit）
import preview_cache  # 0.16.0 预览缓存暂存
from editor_info import _detect_color_space, _extract_exif  # noqa: F401

# Batch cancellation: IPC handlers run in a thread pool, so a cancel command can
# arrive while batch_apply_edits / batch_export_edited is looping. Flags are
# keyed by a frontend-generated task_id and consumed at file boundaries.
# 0.12.0：取消标志迁到共享 task_cancel（HDR / RAW 堆栈 / 批量导出共用）；
# _BATCH_CANCEL 保留为兼容别名，旧测试/调用方仍可观察。
import task_cancel  # noqa: E402
_BATCH_CANCEL = task_cancel._cancelled
_BATCH_CANCEL_LOCK = task_cancel._lock

# Full-resolution edited image cache for >6000px chunked detail loading. A
# viewport tile is cut from this image, so a 9000px original is rendered once
# and subsequent pans only pay for a crop/JPEG encode. LRU 1 to bound memory.
_TILE_CACHE = {}
_TILE_CACHE_MAX = 1
_TILE_MAX_SIDE = 12000
_TILE_LOCK = threading.Lock()


def _batch_is_cancelled(task_id):
    return task_cancel.is_cancelled(task_id)


def _batch_clear_cancel(task_id):
    task_cancel.clear(task_id)


@command("cancel_batch_task", "editor",
         "[编辑器] 取消正在运行的批量应用/批量导出任务（下一个文件边界生效）。",
         params_schema={"type": "object", "properties": {
             "task_id": {"type": "string", "description": "批量任务 id"}},
          "required": ["task_id"], "additionalProperties": False})
def handle_cancel_batch_task(params):
    task_id = str(params.get("task_id") or "")
    if not task_id:
        return {"error": "missing task_id"}
    task_cancel.cancel(task_id)
    return {"ok": True, "task_id": task_id}


# ── IPC Handlers（P0-1：经统一命令注册表登记，见 command_registry.py）──

@command("get_edits", "editor",
         "[编辑器] 读取照片当前的非破坏性编辑参数（sidecar 合并默认值）。只读。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"}},
          "required": ["path"], "additionalProperties": False},
         agent_tool=True, workfolder_paths=["path"])
def handle_get_edits(params):
    """Return edit parameters for a photo."""
    path = params.get("path", "")
    if not path or not os.path.exists(path):
        return {"error": "Invalid path"}
    edits = load_edits(path)
    return {"edits": edits, "has_edits": os.path.exists(_edit_path(path))}

@command("apply_edits", "editor",
         "[编辑器] 应用编辑参数渲染照片：preview=true 返回 base64 预览图；"
         "preview=false 导出 <名字>_edited.jpg（绝不改原图）。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"},
             "edits": {"type": "object", "description": "编辑参数 dict（省略则用已保存的）"},
             "preview": {"type": "boolean", "description": "true=预览(默认)；false=导出"},
             "preview_max_side": {"type": "integer", "description": "预览长边像素；默认 800，编辑器高倍放大/1:1 可传 1600-6000"}},
          "required": ["path"], "additionalProperties": False},
         agent_tool=True, workfolder_paths=["path"])
def handle_apply_edits(params):
    """Apply edits and return a preview thumbnail (base64 JPEG, small)."""
    path = params.get("path", "")
    if not path or not os.path.exists(path):
        return {"error": "Invalid path"}

    edits = params.get("edits", {})
    if params.get("preview", True):
        return _apply_edits_preview(path, edits, params.get("preview_max_side", 800))

    try:
        # Merge with saved edits if not explicitly provided（先合并再解码——RAW
        # 开发段要吃 develop 参数）
        full_edits = load_edits(path)
        full_edits.update(edits)
        img, _src_w, _src_h = _load_edit_base(path, full_edits)
        if img is None:
            return {"error": "Failed to load image"}

        result = apply_edits(img, full_edits)

        # Save full-size edited copy
        dirname = os.path.dirname(path)
        basename = os.path.splitext(os.path.basename(path))[0]
        out_path = os.path.join(dirname, f"{basename}_edited.jpg")
        # Preserve EXIF metadata from original
        exif_data = None
        try:
            exif_data = img.info.get('exif')
        except Exception:
            pass
        result.save(out_path, "JPEG", quality=92, optimize=True, exif=exif_data or b'')
        # Invalidate original thumbnail cache so UI picks up changes
        try:
            thumb = make_thumbnail(result, path)
        except Exception:
            thumb = ""
        return {"path": out_path, "thumb": thumb, "edits": full_edits}
    except Exception as e:
        send_log(f"apply_edits failed: {e}", "error")
        return {"error": str(e)}


@command("apply_preset_thumbnails", "editor",
         "[编辑器] 预设卡片墙：一次解码渲染多个预设的小图预览（前端按强度缩放后传入）。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"},
             "base_edits": {"type": "object", "description": "当前编辑参数（缩略图的基准）"},
             "presets": {"type": "array", "items": {"type": "object"},
                         "description": "[{id, edits}] 预设列表，edits 已按强度缩放"},
             "max_side": {"type": "integer", "description": "卡片长边像素，默认 180（96-320）"}},
          "required": ["path", "presets"], "additionalProperties": False},
         agent_tool=False, workfolder_paths=["path"])
def handle_apply_preset_thumbnails(params):
    path = params.get("path", "")
    if not path or not os.path.exists(path):
        return {"error": "Invalid path"}
    return render_preset_thumbnails(path, params.get("base_edits") or {},
                                    params.get("presets") or [],
                                    params.get("max_side", 180))


@command("apply_edits_tile", "editor",
         "[编辑器] 超大原图分块细节：按归一化区域返回当前视口的原生细节图。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string"},
             "edits": {"type": "object"},
             "region": {"type": "array", "items": {"type": "number"},
                        "description": "[x,y,w,h] 归一化 0-1（相对编辑后完整图）"},
             "out_width": {"type": "integer", "description": "输出像素宽"},
             "out_height": {"type": "integer", "description": "输出像素高"}},
          "required": ["path", "region"], "additionalProperties": False})
def handle_apply_edits_tile(params):
    path = params.get("path", "")
    if not path or not os.path.exists(path):
        return {"error": "Invalid path"}
    region = params.get("region") or []
    try:
        x, y, w, h = [float(v) for v in region]
    except (TypeError, ValueError):
        return {"error": "Invalid region"}
    if len(region) != 4 or w <= 0 or h <= 0:
        return {"error": "Invalid region"}

    full_edits = load_edits(path)
    full_edits.update(params.get("edits") or {})
    mtime, size = _pv_file_fingerprint(path)
    key = (path, mtime, size, json.dumps(full_edits, sort_keys=True, default=str))
    with _TILE_LOCK:
        entry = _TILE_CACHE.pop(key, None)
        if entry is not None:
            _TILE_CACHE[key] = entry  # LRU touch
    if entry is None:
        try:
            # RAW 走开发段（max_side 让 LibRaw 只解到 tile 需要的分辨率）
            img, src_w, src_h = _load_edit_base(path, full_edits,
                                                max_side=_TILE_MAX_SIDE)
            if img is None:
                return {"error": "Failed to load image"}
            render_edits = full_edits
            # Cap pathological originals to bound memory; crop coordinates are
            # in post-geometry space (src_* = 开发后全尺寸), so scale them with
            # the decode ratio.
            w0, h0 = src_w, src_h
            scale = min(1.0, _TILE_MAX_SIDE / max(w0, h0)) if max(w0, h0) else 1.0
            if scale < 1.0 and img.size != (max(1, round(w0 * scale)),
                                            max(1, round(h0 * scale))):
                img = img.resize((max(1, round(w0 * scale)), max(1, round(h0 * scale))),
                                 Image.LANCZOS)
                render_edits = dict(full_edits)
                crop = render_edits.get("crop")
                if crop and len(crop) == 4:
                    render_edits["crop"] = [int(c * scale) for c in crop]
            rendered = apply_edits(img, render_edits)
            with _TILE_LOCK:
                _TILE_CACHE[key] = rendered
                while len(_TILE_CACHE) > _TILE_CACHE_MAX:
                    _TILE_CACHE.pop(next(iter(_TILE_CACHE)))
            entry = rendered
        except Exception as e:
            send_log(f"apply_edits_tile failed: {e}", "error")
            return {"error": str(e)}

    try:
        W, H = entry.size
        x = max(0.0, min(1.0, x))
        y = max(0.0, min(1.0, y))
        w = max(0.001, min(1.0 - x, w))
        h = max(0.001, min(1.0 - y, h))
        box = (int(x * W), int(y * H),
               max(int(x * W) + 1, int((x + w) * W)),
               max(int(y * H) + 1, int((y + h) * H)))
        tile = entry.crop(box)
        try:
            out_w = max(16, min(4096, int(params.get("out_width") or 0)))
            out_h = max(16, min(4096, int(params.get("out_height") or 0)))
        except (TypeError, ValueError):
            out_w = out_h = 0
        if out_w and out_h:
            tile = tile.resize((out_w, out_h), Image.LANCZOS)
        buf = io.BytesIO()
        tile.save(buf, format="JPEG", quality=90)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {
            "preview": "data:image/jpeg;base64," + b64,
            "full_width": W, "full_height": H,
            "region": [x, y, w, h],
            "tile_width": tile.size[0], "tile_height": tile.size[1],
        }
    except Exception as e:
        send_log(f"apply_edits_tile crop failed: {e}", "error")
        return {"error": str(e)}


def _journal(op, path, edits=None, count=None):
    """P2-2 追加式编辑日志（best-effort，绝不影响编辑主流程）。"""
    try:
        from edit_journal import append as journal_append
        keys = None
        if edits is not None:
            keys = sorted(k for k, v in (edits or {}).items()
                          if v not in (None, "", 0, 1, False))
        journal_append(op, path, keys=keys, count=count)
    except Exception:
        pass


def _suggested_stats_reusable(path, sug):
    """建议快照的 stats 可否直接复用（P2-4）：有 stats 且照片文件自建议后未被替换。"""
    if not sug or not sug.get("stats"):
        return False
    try:
        return os.path.getmtime(path) <= float(sug.get("ts") or 0) + 2.0
    except OSError:
        return True  # 取不到 mtime 时按可复用处理，避免无谓重算


@command("save_edits", "editor",
         "[编辑器] 把编辑参数持久化到照片 sidecar（不渲染像素；可 reset_edits 撤销）。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"},
             "edits": {"type": "object", "description": "编辑参数 dict"}},
          "required": ["path", "edits"], "additionalProperties": False},
         agent_tool=True, workfolder_paths=["path"])
def handle_save_edits(params):
    """Persist edit parameters to disk."""
    path = params.get("path", "")
    edits = params.get("edits", {})
    if not path:
        return {"error": "Invalid path"}
    ok = save_edits(path, edits)
    if ok:
        _journal("save", path, edits=edits)
        # 0.16.0：保存后异步暂存预览缓存（延迟合并连续自动保存，不阻塞 IPC）
        try:
            preview_cache.stage(path, delay=1.2)
        except Exception:
            pass
        try:  # 记忆层落定（数据飞轮闭环, best-effort 绝不影响保存）
            from edit_memory import (enabled as mem_enabled, load as mem_load,
                                     latest_suggested, settle as mem_settle)
            if mem_enabled():
                st = None
                # 单次 load 复用：快照检索与落定配对共用一份 entries（P2-6b）
                entries = mem_load()
                # P2-4: 建议时算过同一张原图的统计 → 直接复用快照, 不再二次解码
                if not _suggested_stats_reusable(path, latest_suggested(path, entries=entries)):
                    from photo_stats import compute_stats
                    img0 = _load_image_rgb(path)
                    if img0 is not None:
                        st = compute_stats(img0)
                mem_settle(path, edits, stats=st, entries=entries)
        except Exception:
            pass
    # Invalidate thumbnail so it gets regenerated
    try:
        tp = _thumb_path(path)
        if os.path.exists(tp):
            os.remove(tp)
    except Exception:
        pass
    return {"ok": ok}


@command("reset_edits", "editor",
         "[编辑器] 清除照片全部编辑参数，恢复原图状态（删除 sidecar，不可逆）。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"}},
          "required": ["path"], "additionalProperties": False},
         destructive=True)
def handle_reset_edits(params):
    """Remove all edits for a photo (reset to original)."""
    path = params.get("path", "")
    if not path:
        return {"error": "Invalid path"}
    try:
        ep = _edit_path(path)
        if os.path.exists(ep):
            os.remove(ep)
        try:
            import project_store
            project_store.delete_edits(path)
        except Exception:
            pass
        _journal("reset", path)
        # Clean up edited thumbnails + preview cache
        try:
            tp = _thumb_path(path)
            if os.path.exists(tp):
                os.remove(tp)
        except Exception:
            pass
        try:
            preview_cache.delete_path(path)
        except Exception:
            pass
        try:
            invalidate_thumbnail(path)   # 清掉可能残留的编辑后缩略图，回原图
        except Exception:
            pass
        return {"ok": True}
    except Exception as e:
        return {"error": str(e)}


# ── 批量字段分组（0.12.0，与前端 batch-fields.js 同步）────────────────────
# 单张照片专属的键（crop/spots/redeye/masks/auto_tone/wb_reference）绝不能
# 隐式复制给别的照片：旧版 `full_edits.update(edits)` 会把 A 图的裁剪坐标、
# 污点坐标、蒙版和 AI 定调快照套到 B/C 图上，造成错裁/错修。
# fields 缺省 = ["tone"]（安全默认）；需要几何/镜头/蒙版/污点必须显式选择。
_BATCH_FIELD_GROUPS = {
    "tone": {
        "exposure", "contrast", "saturation", "warmth", "shadows", "highlights",
        "whites", "blacks", "sharpen", "noise_reduction",
        "sharpness", "wb_temp", "wb_tint", "lut_file", "log_curve", "denoise",
        "auto_levels", "auto_exposure", "grayscale", "sepia", "srgb", "vibrance",
        "clarity", "texture", "dehaze", "levels", "curves", "hsl",
        "color_grading", "color_wheels", "point_color", "vignette", "grain", "develop",
    },
    "geometry": {
        "rotation", "flip_h", "flip_v", "crop", "rotate_deg",
        "auto_straighten", "perspective",
    },
    "lens": {"optics", "optics_profile", "defringe", "calibration"},
    "masks": {"masks"},
    "spots": {"spots", "redeye"},
}
_BATCH_FIELD_DEFAULT = ("tone",)


def _filter_batch_edits(edits, fields):
    """按分组白名单过滤批量的 edits；未知分组忽略，非法输入返回空 dict。"""
    if not isinstance(edits, dict):
        return {}
    if fields is None:
        fields = _BATCH_FIELD_DEFAULT
    if not isinstance(fields, (list, tuple, set)):
        fields = _BATCH_FIELD_DEFAULT
    allowed = set()
    for g in fields:
        allowed |= _BATCH_FIELD_GROUPS.get(str(g), set())
    return {k: v for k, v in edits.items() if k in allowed}


@command("batch_apply_edits", "editor",
         "[编辑器] 把所选字段分组的编辑参数批量应用到多张照片（写各图 sidecar + 刷新缩略图）。"
         "fields 可选 tone/geometry/lens/masks/spots，缺省只复制 tone；"
         "裁剪/污点/蒙版/AI 定调快照绝不隐式复制。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}, "description": "照片路径列表"},
             "edits": {"type": "object", "description": "编辑参数 dict"},
             "fields": {"type": "array", "items": {"type": "string"},
                        "description": "要复制的字段分组：tone/geometry/lens/masks/spots；缺省 tone"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths", "edits"], "additionalProperties": False},
         destructive=True)
def handle_batch_apply_edits(params):
    """把所选字段分组的编辑参数批量应用到多张照片（保存 sidecar + 刷新缩略图）。

    params: paths(列表,必填) / edits(编辑参数 dict) / fields(分组数组,缺省 tone)
    返回: processed / failed, failed_paths
    """
    paths = params.get("paths") or []
    raw_edits = params.get("edits") or {}
    fields = params.get("fields")
    edits = _filter_batch_edits(raw_edits, fields)
    task_id = str(params.get("task_id") or "")
    if not paths:
        return {"error": "缺少 paths"}
    if raw_edits and not edits:
        return {"error": "没有可批量应用的字段（请至少勾选一个字段分组）"}
    # P2-5 批量轻量落定：entries 预读一次复用；每张不带 stats（审计链完整，
    # 检索自动跳过无 stats 条目），各自配对其此前最近一条 AI 建议（如有）
    mem_settle, mem_entries = None, None
    try:
        from edit_memory import (enabled as _mem_enabled, load as _mem_load,
                                 settle as _mem_settle)
        if _mem_enabled():
            mem_entries = _mem_load()
            mem_settle = _mem_settle
    except Exception:
        mem_settle, mem_entries = None, None
    processed, failed, failed_paths = 0, 0, []
    cancelled = False
    for p in paths:
        if _batch_is_cancelled(task_id):
            cancelled = True
            break
        try:
            if not os.path.exists(p):
                raise FileNotFoundError(p)
            if _batch_is_cancelled(task_id):
                cancelled = True
                break
            full_edits = load_edits(p)
            full_edits.update(edits)
            img, _sw, _sh = _load_edit_base(p, full_edits, max_side=1280)
            if img is None:
                raise ValueError(f"无法加载: {p}")
            # 缩略图级渲染（第 2 项优化）：此处只为刷新缩略图，
            # 不必对全尺寸原图跑完整像素管线（LUT/HSL/降噪等在小图上等价）
            out, _thumb_scale = render_edit_thumbnail(
                img, full_edits, cancel_check=lambda: _batch_is_cancelled(task_id))
            # 持久化编辑参数（save_edits 只存非默认值）
            save_edits(p, full_edits)
            if mem_settle and mem_entries is not None:
                try:
                    mem_settle(p, full_edits, stats=None, entries=mem_entries)
                except Exception:
                    pass
            # 刷新缩略图缓存（0.16.0：写编辑后 thumb 到 previews 内容寻址缓存）
            try:
                invalidate_thumbnail(p)
                preview_cache.put_image(out, p, "thumb", 512, full_edits)
            except Exception:
                pass
            processed += 1
        except OperationCancelled:
            cancelled = True
            break
        except Exception as e:
            failed += 1
            failed_paths.append({"path": p, "error": str(e)})
    _batch_clear_cancel(task_id)
    send_log(f"批量应用编辑{cancelled and '（已取消）' or ''}: {processed} 成功 / {failed} 失败",
             "info" if not failed and not cancelled else "warn")
    if processed:
        _journal("batch", paths[0], edits=edits, count=processed)
    return {"ok": True, "cancelled": cancelled, "processed": processed,
            "failed": failed, "failed_paths": failed_paths[:50],
            "fields": list(fields) if isinstance(fields, (list, tuple, set))
            else list(_BATCH_FIELD_DEFAULT)}


# Preset batch: a look owns tone/style keys, but never the target's geometry,
# spot repairs, lens corrections, or camera calibration. Masks are kept from
# the target when the preset does not define its own (presets with sky masks
# are content-aware looks and do transfer).
_PRESET_KEEP_TARGET = (
    "rotation", "flip_h", "flip_v", "crop", "rotate_deg", "perspective",
    "spots", "redeye", "optics", "calibration", "srgb", "auto_straighten",
)
_PRESET_KEEP_TARGET_IF_ABSENT = ("masks", "log_curve")


def _merge_preset_edits(target, preset, adaptive=None):
    merged = dict(DEFAULT_EDITS)
    merged.update(preset or {})
    for k in _PRESET_KEEP_TARGET:
        merged[k] = target.get(k, DEFAULT_EDITS.get(k))
    for k in _PRESET_KEEP_TARGET_IF_ABSENT:
        if not (preset or {}).get(k) and target.get(k) is not None:
            merged[k] = target.get(k)
    merged["wb_reference"] = ""  # source-photo gray card must not leak
    if adaptive:
        def clamp(v, lo, hi):
            return max(lo, min(hi, v))
        # Baseline normalization combines with the look; style keys stay as-is.
        merged["exposure"] = round(clamp(
            float(merged.get("exposure") or 0) + float(adaptive.get("exposure") or 0),
            -3.0, 3.0), 3)
        merged["contrast"] = round(clamp(
            float(merged.get("contrast") or 1.0) * float(adaptive.get("contrast") or 1.0),
            0.2, 2.0), 3)
        merged["warmth"] = round(clamp(
            float(merged.get("warmth") or 0) + float(adaptive.get("warmth") or 0),
            -1.0, 1.0), 3)
        merged["wb_tint"] = int(round(clamp(
            float(merged.get("wb_tint") or 0) + float(adaptive.get("wb_tint") or 0),
            -100.0, 100.0)))
    return merged


@command("batch_apply_preset", "editor",
         "[编辑器] 把预设批量套用到多张照片（逐张自适应曝光/白平衡，保留各自几何/污点/镜头校正）。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}, "description": "照片路径列表"},
             "preset_edits": {"type": "object", "description": "已按强度缩放的预设参数"},
             "source_stats": {"type": "object", "description": "用户预设的来源照片统计卡（可省略）"},
             "reference_stats": {"type": "object", "description": "参考型预设的目标统计卡（优先于 preset_edits）"},
             "adaptive": {"type": "boolean", "description": "是否先做每张基线归一"},
             "adaptive_strength": {"type": "number", "description": "基线归一/参考匹配强度 0-1.5，默认 1"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths"], "additionalProperties": False},
         destructive=True)
def handle_batch_apply_preset(params):
    """把预设套用到多张照片：逐张统计 → 参考匹配或自适应基线 → 套用 → 保存/刷新缩略图。"""
    paths = params.get("paths") or []
    preset_edits = params.get("preset_edits")
    reference_stats = params.get("reference_stats")
    reference_mode = isinstance(reference_stats, dict) and bool(reference_stats)
    if not paths:
        return {"error": "缺少 paths"}
    if not reference_mode and (not isinstance(preset_edits, dict) or not preset_edits):
        return {"error": "预设为空"}
    if not reference_mode:
        reference_stats = None
    source_stats = params.get("source_stats")
    adaptive = bool(params.get("adaptive"))
    try:
        strength = max(0.0, min(1.5, float(params.get("adaptive_strength") or 1.0)))
    except (TypeError, ValueError):
        strength = 1.0
    task_id = str(params.get("task_id") or "")

    adaptive_fn = None
    if adaptive:
        try:
            from reference_match import adaptive_baseline_edits as adaptive_fn
        except Exception as e:
            send_log(f"batch_apply_preset: adaptive unavailable: {e}", "warn")

    mem_settle, mem_entries = None, None
    try:
        from edit_memory import (enabled as _mem_enabled, load as _mem_load,
                                 settle as _mem_settle)
        if _mem_enabled():
            mem_entries = _mem_load()
            mem_settle = _mem_settle
    except Exception:
        mem_settle, mem_entries = None, None

    processed, failed, failed_paths = 0, 0, []
    cancelled = False
    for p in paths:
        if _batch_is_cancelled(task_id):
            cancelled = True
            break
        try:
            if not os.path.exists(p):
                raise FileNotFoundError(p)
            if _batch_is_cancelled(task_id):
                cancelled = True
                break
            target = load_edits(p)
            img, _sw, _sh = _load_edit_base(p, target, max_side=1280)
            if img is None:
                raise ValueError(f"无法加载: {p}")
            adaptive_edits = {}
            if reference_mode:
                # Reference presets are inherently per-photo: fit the target
                # stats card on this photo instead of using fixed values.
                try:
                    from reference_match import suggest_edits
                    look_edits, _ = suggest_edits(img, reference_stats, strength)
                except Exception as e:
                    raise ValueError(f"参考匹配失败: {e}")
            else:
                look_edits = preset_edits
                if adaptive and adaptive_fn:
                    try:
                        adaptive_edits = adaptive_fn(img, source_stats, strength)
                    except Exception as e:
                        send_log(f"preset adaptive failed ({os.path.basename(p)}): {e}", "warn")
            merged = _merge_preset_edits(target, look_edits, adaptive_edits)
            out, _thumb_scale = render_edit_thumbnail(
                img, merged, cancel_check=lambda: _batch_is_cancelled(task_id))
            save_edits(p, merged)
            if mem_settle and mem_entries is not None:
                try:
                    mem_settle(p, merged, stats=None, entries=mem_entries)
                except Exception:
                    pass
            try:
                invalidate_thumbnail(p)
                preview_cache.put_image(out, p, "thumb", 512, merged)
            except Exception:
                pass
            processed += 1
        except OperationCancelled:
            cancelled = True
            break
        except Exception as e:
            failed += 1
            failed_paths.append({"path": p, "error": str(e)})
    _batch_clear_cancel(task_id)
    send_log(f"批量套用预设{cancelled and '（已取消）' or ''}: {processed} 成功 / {failed} 失败",
             "info" if not failed and not cancelled else "warn")
    if processed:
        _journal("batch", paths[0],
                 edits=preset_edits if not reference_mode else {"reference": True},
                 count=processed)
    return {"ok": True, "cancelled": cancelled, "processed": processed,
            "failed": failed, "failed_paths": failed_paths[:50]}


@command("auto_enhance", "editor",
         "[编辑器] 一键自动增强（直方图拉伸 + 轻锐化 + 微饱和），返回预览与建议参数。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"}},
          "required": ["path"], "additionalProperties": False})
def handle_auto_enhance(params):
    """Auto-enhance: basic histogram stretching + slight sharpen."""
    path = params.get("path", "")
    if not path or not os.path.exists(path):
        return {"error": "Invalid path"}

    try:
        img, _sw, _sh = _load_edit_base(path, load_edits(path), max_side=800)
        if img is None:
            return {"error": "Failed to load image"}

        # Histogram equalization per channel
        arr = np.array(img, dtype=np.float32)
        for c in range(3):
            ch = arr[:, :, c]
            lo, hi = np.percentile(ch, 2), np.percentile(ch, 98)
            if hi - lo > 10:
                ch = np.clip((ch - lo) / (hi - lo) * 255, 0, 255)
            arr[:, :, c] = ch
        img = Image.fromarray(arr.astype(np.uint8))

        # Moderate sharpening
        enhancer = ImageEnhance.Sharpness(img)
        img = enhancer.enhance(1.2)

        # Slight saturation boost
        enhancer = ImageEnhance.Color(img)
        img = enhancer.enhance(1.05)

        # Generate preview
        img.thumbnail((800, 800), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=75)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        # Return suggested edits
        suggested = dict(DEFAULT_EDITS)
        suggested["sharpness"] = 0.3
        suggested["saturation"] = 1.05
        return {"preview": "data:image/jpeg;base64," + b64, "edits": suggested}
    except Exception as e:
        return {"error": str(e)}


def _dedupe_variants(pairs, limit=3):
    """[(label, options|None), ...] → 建议变体列表（参数 JSON 去重，保序取前 limit）。

    P1-1：AI 建议卡的"换个方案"。空/None 丢弃；首项恒为当前已应用方案；
    只剩一个时返回 None（无可切换，UI 不出按钮）。
    """
    seen, out = set(), []
    for label, cand in pairs:
        if not cand:
            continue
        sig = json.dumps(cand, sort_keys=True, ensure_ascii=False)
        if sig in seen:
            continue
        seen.add(sig)
        out.append({"label": label, "options": cand})
    return out[:max(2, int(limit))] if len(out) > 1 else None



def _predict_auto_tone(path, engine, strength):
    """auto_tone_editor 的预测段：distill → auto → suggest 降级链，不改像素。

    返回 (used_engine, options, confidence, warnings, narrative, model_version)。
    预测失败抛 ValueError（调用方转成 {"error": ...}）。
    """
    used_engine = engine
    options, confidence, warnings = {}, 0.0, []
    narrative = None
    model_version = None
    if engine == "distill":
        # lr-v1 蒸馏大脑（用户 LR 修图风格，Qwen3-VL-4B+LoRA）：资产未就绪 /
        # 推理失败 → 降级 auto（再由 auto 分支降级 suggest），绝不隐式下载。
        try:
            from photo_s_plugin_auto_tone.core.lr_distill import get_distill_advisor
            adv = get_distill_advisor()
            if not adv.ready():
                used_engine = "auto"
                warnings.append(f"lr-v1 not ready ({adv.error}), fallback to auto")
            else:
                # 走 _load_image_rgb（RAW → 内嵌预览，与编辑器所见一致）；
                # advise 内部再降到 ≤2048 做诊断与推理
                img_in = _load_image_rgb(path)
                if img_in is None:
                    used_engine = "auto"
                    warnings.append("lr-v1: failed to load image, fallback to auto")
                else:
                    res = adv.advise(img_in, name=os.path.basename(path),
                                     strength=strength)
                    if res.get("options"):
                        options = res["options"]
                        # 学生无置信度头；bench 口径 JSON 100% 合规 → 固定高置信
                        confidence = 0.9
                        model_version = res.get("model_version", "lr-v1")
                        narrative = res.get("narrative")
                    else:
                        used_engine = "auto"
                        warnings.append(
                            f"lr-v1 predict failed ({res.get('error')}), fallback to auto")
        except Exception as e:
            used_engine = "auto"
            warnings.append(f"lr-v1 error: {e}, fallback to auto")

    if used_engine == "auto":
        try:
            import photo_s_plugins
            status = photo_s_plugins.ai_engine_status()
            if not status.get("ready"):
                used_engine = "suggest"
                warnings.append(f"AI engine not ready ({status.get('reason')}), fallback to suggest")
            else:
                from photo_s.engine import ProcessOptions
                from photo_s.hooks import PluginContext
                from photo_s.plugin import find_provider
                provider = find_provider("auto_tone")
                ctx = PluginContext(input_path=path, options=ProcessOptions())
                pred = provider.auto_tone_params(strength, ctx)
                options = pred.get("options") or {}
                confidence = float(pred.get("confidence") or 0.0)
                warnings.extend(pred.get("warnings") or [])
        except Exception as e:
            used_engine = "suggest"
            warnings.append(f"AI predict failed: {e}")

    if used_engine == "suggest":
        try:
            from photo_s.suggest import suggest_file
            s = suggest_file(path, scale=strength)
        except Exception as e:
            raise ValueError(f"predict failed: {e}")
        if not s.get("ok"):
            raise ValueError(s.get("error") or "suggest failed")
        # suggest 产出 ProcessOptions 字段名(ev/highlight_recovery/levels...)，
        # 映射到 9 字段参数协议（apply_auto_tone_params 的词汇表）；无等价项丢弃
        _FIELD_MAP = {"ev": "exposure"}
        options = {_FIELD_MAP.get(k, k): v for k, v in (s.get("suggested") or {}).items()
                   if _FIELD_MAP.get(k, k) in ("exposure", "contrast", "saturation",
                                               "vibrance", "wb_temp", "wb_tint",
                                               "clarity", "texture", "dehaze")}
        for r in (s.get("reasons") or [])[:5]:
            advice = r.get("advice") or ""
            if advice:
                warnings.append(advice)
    return used_engine, options, confidence, warnings, narrative, model_version


@command("auto_tone_editor", "editor",
         "[编辑器/AI] AI 自动修图：lr-v1 蒸馏大脑（用户 LR 风格）优先，降级 auto→suggest；"
         "返回预览与 9 字段参数快照（不改像素，配合 save_edits 持久化）；"
         "个性化记忆参与时附 auto_tone.memory 元信息与建议变体 top-3。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"},
             "engine": {"type": "string", "description": "distill/auto/suggest，默认 auto"},
             "strength": {"type": "number", "description": "0-1 强度，默认 1.0"}},
          "required": ["path"], "additionalProperties": False},
         agent_tool=True, workfolder_paths=["path"])
def handle_auto_tone_editor(params):
    """AI 自动修图：对源文件预测一次 LR 式调色参数，返回预览 + 参数快照。

    engine=distill：lr-v1 蒸馏大脑（用户 LR 修图风格，Qwen3-VL-4B+LoRA +
    P67 Inspector 诊断文字），带决策叙事（scene/reasoning/summary）回传；
    engine=auto：photo_s auto-tone 插件预测 9 字段（权重未就绪自动降级
    suggest，绝不隐式下载 GB 级权重）；engine=suggest：零模型规则层。
    降级链 distill → auto → suggest，任何一层失败自动下落。
    本 handler 不改像素——参数经返回值进 edits 持久化（save_edits），预览/
    导出统一走 apply_edits 的 auto_tone 键应用（全分辨率、可重放）。
    """
    path = params.get("path", "")
    if not path or not os.path.exists(path):
        return {"error": "Invalid path"}
    try:
        strength = max(0.0, min(1.0, float(params.get("strength", 1.0) or 1.0)))
    except (TypeError, ValueError):
        strength = 1.0
    engine = str(params.get("engine", "auto") or "auto").strip().lower()
    if engine not in ("auto", "suggest", "distill"):
        engine = "auto"

    try:
        used_engine, options, confidence, warnings, narrative, model_version = \
            _predict_auto_tone(path, engine, strength)
    except Exception as e:
        return {"error": str(e)}

    # 预览：缩略图上应用参数（快）；全分辨率应用统一走 apply_edits。
    # 解码走开发段基线（RAW），保证预览与最终 apply_edits 所见一致。
    try:
        img, _sw, _sh = _load_edit_base(path, load_edits(path), max_side=800)
        if img is None:
            return {"error": "Failed to load image"}
        # 记忆层（JitRL 式, best-effort）：建议快照 + 同批折扣检索重排
        # （E2 定案: 冻结先验 + 固定 β=0.5; 记忆不足自动回退先验）
        # P2-6 总开关关闭 → 整块旁路（不快照/不重排/不下发 variants）
        mem_info = None
        variants = None
        try:
            from edit_memory import (blend_with_prior, enabled as mem_enabled,
                                     memory_median, suggest as mem_suggest)
            from photo_stats import compute_stats
            if mem_enabled():
                st = compute_stats(img)
                mem_suggest(path, st, options)
                if options:
                    prior_options = options
                    blend = blend_with_prior(options, st,
                                             batch=os.path.dirname(path), beta=0.5)
                    if blend.get("used_memory") and blend.get("params"):
                        options = blend["params"]
                    mem_info = {"used_memory": bool(blend.get("used_memory")),
                                "confidence": blend.get("confidence")}
                    # P1-1 建议变体：当前方案 / 原始 AI 先验 / 纯个人风格中位数
                    med = memory_median(st, batch=os.path.dirname(path))[0]
                    variants = _dedupe_variants(
                        [("memory", options), ("prior", prior_options), ("personal", med)])
        except Exception as e:
            mem_info = {"error": str(e)[:120]}
        small = img.copy()
        small.thumbnail((800, 800), Image.LANCZOS)
        if options:
            from photo_s.autotone import apply_auto_tone_params
            small = apply_auto_tone_params(small, {"options": options})
        buf = io.BytesIO()
        small.save(buf, format="JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        return {"error": str(e)}

    auto_tone = {"engine": used_engine, "options": options,
                 "confidence": round(confidence, 3), "strength": strength,
                 "warnings": warnings}
    if mem_info:
        auto_tone["memory"] = mem_info
    if variants:
        auto_tone["variants"] = variants
    if model_version:
        auto_tone["model_version"] = model_version
    if narrative:
        auto_tone["narrative"] = narrative
    return {"preview": "data:image/jpeg;base64," + b64,
            "auto_tone": auto_tone}


@command("batch_auto_tone", "editor",
         "[编辑器/AI] 整批 AI 定调：逐张预测调色参数并写回 edits（可取消）。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "engine": {"type": "string", "description": "distill/auto/suggest，默认 distill"},
             "strength": {"type": "number", "description": "0-1 强度，默认 1.0"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths"], "additionalProperties": False},
         destructive=True)
def handle_batch_auto_tone(params):
    """逐张预测 AI 定调参数并写入各自 edits（不改裁剪/蒙版/几何）。

    与 auto_tone_editor 共用预测链（distill → auto → suggest）和记忆层；
    每张照片的 auto_tone 快照独立，批量不做"一张参数套全场"。
    """
    paths = params.get("paths") or []
    if not paths:
        return {"error": "缺少 paths"}
    engine = str(params.get("engine", "distill") or "distill").strip().lower()
    if engine not in ("auto", "suggest", "distill"):
        engine = "distill"
    try:
        strength = max(0.0, min(1.0, float(params.get("strength", 1.0) or 1.0)))
    except (TypeError, ValueError):
        strength = 1.0
    task_id = str(params.get("task_id") or "")

    mem_blend = None
    try:
        from edit_memory import blend_with_prior as mem_blend, enabled as _mem_enabled
    except Exception:
        mem_blend = None
        _mem_enabled = lambda: False

    total = len(paths)
    processed, failed, failed_paths = 0, 0, []
    cancelled = False
    for i, p in enumerate(paths):
        if _batch_is_cancelled(task_id):
            cancelled = True
            break
        try:
            if not os.path.exists(p):
                raise FileNotFoundError(p)
            used, options, confidence, warnings, _narr, mv = \
                _predict_auto_tone(p, engine, strength)
            if not options:
                raise ValueError("没有预测到参数")
            target = load_edits(p)
            if not isinstance(target, dict):
                target = {}
            # 记忆层与单张 AI 修图保持一致（best-effort，失败就用先验）
            if mem_blend is not None:
                try:
                    if _mem_enabled():
                        from photo_stats import compute_stats
                        img0, _a, _b = _load_edit_base(p, target, max_side=800)
                        if img0 is not None:
                            blend = mem_blend(options, compute_stats(img0),
                                              batch=os.path.dirname(p), beta=0.5)
                            if blend.get("used_memory") and blend.get("params"):
                                options = blend["params"]
                except Exception:
                    pass
            at = {"engine": used, "options": options,
                  "confidence": round(float(confidence or 0.0), 3),
                  "strength": strength, "warnings": warnings or []}
            if mv:
                at["model_version"] = mv
            target["auto_tone"] = at
            save_edits(p, target)
            try:
                img, _sw, _sh = _load_edit_base(p, target, max_side=1280)
                if img is not None:
                    out, _thumb_scale = render_edit_thumbnail(
                        img, target,
                        cancel_check=lambda: _batch_is_cancelled(task_id))
                    invalidate_thumbnail(p)   # 否则 make_thumbnail 直接复用旧图
                    preview_cache.put_image(out, p, "thumb", 512, target)
            except OperationCancelled:
                raise
            except Exception:
                pass
            processed += 1
        except OperationCancelled:
            cancelled = True
            break
        except Exception as e:
            failed += 1
            failed_paths.append({"path": p, "error": str(e)})
        send_event("batch_tone_progress",
                   {"done": i + 1, "total": total,
                    "path": os.path.basename(p), "ok": processed})
    _batch_clear_cancel(task_id)
    send_log(f"整批 AI 定调{cancelled and '（已取消）' or ''}: "
             f"{processed} 成功 / {failed} 失败",
             "info" if not failed and not cancelled else "warn")
    return {"ok": True, "cancelled": cancelled, "processed": processed,
            "failed": failed, "failed_paths": failed_paths[:50]}


# ── Color space detection ──
@command("get_image_info", "editor",
         "[编辑器] 读取照片的色彩空间 / 尺寸 / EXIF 摘要。只读。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"}},
          "required": ["path"], "additionalProperties": False},
         agent_tool=True, workfolder_paths=["path"])
def handle_get_image_info(params):
    """Return color space and EXIF info for a photo."""
    path = params.get('path', '')
    if not path or not os.path.exists(path):
        return {'error': 'Invalid path'}
    try:
        img = Image.open(path)
        info = {
            'colorSpace': _detect_color_space(img),
            'width': img.width,
            'height': img.height,
        }
        # EXIF (only for JPEG/TIFF, not RAW)
        ext = os.path.splitext(path)[1].lower()
        if ext in ('.jpg', '.jpeg', '.tif', '.tiff', '.heic', '.heif'):
            info['exif'] = _extract_exif(img)
        else:
            info['exif'] = {}
        return info
    except Exception:
        pass
    # RAW 等 PIL 打不开的格式：报告 RAW 原生解码（含 EXIF 转正）后的尺寸——
    # 编辑器的解码基线就是它（raw_develop），前端裁剪/缩放坐标系据此换算。
    if raw_develop.AVAILABLE and raw_develop.is_raw(path):
        dims = raw_develop.raw_dimensions(path)
        if dims:
            info = {
                'colorSpace': 'sRGB',
                'width': dims[0],
                'height': dims[1],
                'exif': {},
                'raw': True,
            }
            # AsShot 色温：手动滑杆初值（LR 的 Temp 滑杆从 AsShot 起步）
            try:
                k = _as_shot_k_cached(path)
                if k:
                    info['asShotKelvin'] = k
            except Exception:
                pass
            return info
    # 开发模块不可用时回退内嵌预览尺寸
    try:
        img = _load_image_rgb(path)
        if img is None:
            return {'error': 'Failed to load image'}
        info = {
            'colorSpace': _detect_color_space(img),
            'width': img.width,
            'height': img.height,
            'exif': {},
        }
        if raw_develop.is_raw(path):
            info['raw'] = True
        return info
    except Exception as e:
        return {'error': str(e)}


# RAW 开发基线的 AsShot 色温记忆（手动滑杆初值）：(path, mtime, size) -> K
_AS_SHOT_K_CACHE = {}
# 蒙版范围预览 LRU（key 含 path 指纹 + 蒙版 JSON + 解码段参数）
_MASK_PREVIEW_CACHE = {}
# 蒙版叠加基图 LRU：已解码 + 几何/镜头校正后的图（涂抹时只重算蒙版数组）
_MASK_BASE_CACHE = {}
_MASK_BASE_CACHE_MAX = 4
# 参与解码/几何/光学基图的 edits 子集（影调不参与，避免每笔全链路重算）
_MASK_DECODER_KEYS = ("develop", "optics", "rotation", "flip_h", "flip_v",
                      "crop", "rotate_deg", "perspective")


def _mask_decoder_subset(edits):
    src = edits if isinstance(edits, dict) else {}
    return {k: src.get(k) for k in _MASK_DECODER_KEYS if k in src}


def _mask_base_image(path, full_edits, max_side):
    """解码 + 几何 + 镜头校正后的蒙版叠加基图（LRU 4，线程安全）。

    与 apply_edits 的可见顺序一致：decode → geometry → optics；影调链不在这里
    跑（蒙版范围叠加是近似显示，亮度/颜色蒙版仍以解码基图估算）。
    """
    mtime, size = _pv_file_fingerprint(path)
    subset = _mask_decoder_subset(full_edits)
    key = (os.path.abspath(path), mtime, size, max_side,
           json.dumps(subset, sort_keys=True, default=str))
    with _pv_lock:
        cached = _MASK_BASE_CACHE.pop(key, None)
        if cached is not None:
            _MASK_BASE_CACHE[key] = cached  # LRU touch
            return cached

    img, sw, sh = _load_edit_base(path, full_edits, max_side=max_side)
    if img is None:
        return None
    scale = min(1.0, max_side / max(sw, sh)) if max(sw, sh) else 1.0
    if scale < 1.0 and img.size != (max(1, round(sw * scale)),
                                    max(1, round(sh * scale))):
        img = img.resize((max(1, round(sw * scale)), max(1, round(sh * scale))),
                         Image.LANCZOS)
    geom_edits = dict(full_edits)
    crop = geom_edits.get("crop")
    if scale < 1.0 and crop and len(crop) == 4:
        geom_edits["crop"] = [int(c * scale) for c in crop]
    try:
        img = _apply_geometry(img.convert("RGB"), geom_edits)
    except Exception:
        pass
    optics = full_edits.get("optics")
    if optics and isinstance(optics, dict):
        try:
            from optics_fix import apply_optics
            img = apply_optics(img, optics)
        except Exception:
            pass
    with _pv_lock:
        _MASK_BASE_CACHE[key] = img
        while len(_MASK_BASE_CACHE) > _MASK_BASE_CACHE_MAX:
            _MASK_BASE_CACHE.pop(next(iter(_MASK_BASE_CACHE)))
    return img



def _as_shot_k_cached(path):
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), int(st.st_mtime), st.st_size)
    except OSError:
        return None
    if key not in _AS_SHOT_K_CACHE:
        _AS_SHOT_K_CACHE[key] = raw_develop.as_shot_kelvin(path)
    return _AS_SHOT_K_CACHE[key]


@command("mask_preview", "editor",
         "[编辑器] 蒙版范围预览：把一个蒙版（含多组件组合）算成红色叠加图，"
         "供前端在画布上显示选中范围。内容型蒙版（主题/天空/背景/亮度/颜色）"
         "同样支持。edits 只需传解码/几何/镜头子集（develop/optics/rotation/"
         "flip/crop/rotate_deg/perspective），叠加与当前预览的裁剪/校正一致。只读。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"},
             "mask": {"type": "object", "description": "蒙版 dict（components 组合，与 edits.masks 元素同构）"},
             "edits": {"type": "object",
                       "description": "解码/几何/光学子集（develop/optics/rotation/flip_h/flip_v/crop/rotate_deg/perspective）"},
             "max_side": {"type": "integer", "description": "预览长边，默认 1024"}},
          "required": ["path", "mask"], "additionalProperties": False},
         agent_tool=False, workfolder_paths=["path"])
def handle_mask_preview(params):
    from local_masks import _mask_array
    path = params.get("path", "")
    mask = params.get("mask") or {}
    if not path or not os.path.exists(path):
        return {"error": "Invalid path"}
    try:
        max_side = max(256, min(2048, int(params.get("max_side") or 1024)))
    except (TypeError, ValueError):
        max_side = 1024
    full_edits = load_edits(path)
    full_edits.update(_mask_decoder_subset(params.get("edits") or {}))
    mtime, size = _pv_file_fingerprint(path)
    decoder_json = json.dumps(_mask_decoder_subset(full_edits),
                              sort_keys=True, default=str)
    key = (path, mtime, size, max_side,
           json.dumps(mask, sort_keys=True, default=str), decoder_json)
    with _pv_lock:
        cached = _MASK_PREVIEW_CACHE.pop(key, None)
        if cached is not None:
            _MASK_PREVIEW_CACHE[key] = cached  # LRU touch
            return {"preview": cached}
    try:
        # 解码走开发段基线（RAW），再对齐几何/镜头——蒙版是在几何+光学之后、
        # 影调链之后应用的，叠加必须与可见画面同一坐标系。
        img = _mask_base_image(path, full_edits, max_side)
        if img is None:
            return {"error": "Failed to load image"}
        img = img.convert("RGB")
        w, h = img.size
        rgb01 = np.asarray(img, np.float32) / 255.0
        mask_arr = _mask_array(h, w, mask, rgb01, pil_img=img)
        if mask_arr is None:
            return {"preview": ""}
        if bool(mask.get("invert")):
            mask_arr = 1.0 - mask_arr
        arr = np.asarray(img, np.float32)
        strength = 0.45 * np.clip(mask_arr, 0.0, 1.0)[..., None]
        red = np.array([255.0, 64.0, 64.0], np.float32)
        out = arr * (1.0 - strength) + red * strength
        ov = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")
        buf = io.BytesIO()
        ov.save(buf, format="JPEG", quality=80)
        data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        with _pv_lock:
            _MASK_PREVIEW_CACHE[key] = data
            while len(_MASK_PREVIEW_CACHE) > 8:
                _MASK_PREVIEW_CACHE.pop(next(iter(_MASK_PREVIEW_CACHE)))
        return {"preview": data}
    except Exception as e:
        return {"error": str(e)}


# ── Batch export (LR 式批量导出) ──

_EXPORT_FORMATS = {
    "JPEG": (".jpg", "JPEG"),
    "PNG": (".png", "PNG"),
    "WEBP": (".webp", "WEBP"),
    "TIFF": (".tif", "TIFF"),
    "TIFF16": (".tif", None),   # RAW 16-bit 直出（pil_fmt None → 走 tifffile 分支）
    "PSD": (".psd", "PSD"),     # 0.14.0 扁平 8-bit PSD（export_formats.save_psd）
    "HEIC": (".heic", "HEIF"),  # 0.14.0 pillow_heif
    "AVIF": (".avif", "AVIF"),  # 0.14.0 pillow_heif
}

_EXPORT_WIN_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)])


def _export_rename_meta(path):
    """导出重命名 token 元数据（年份/日期/相机/镜头/ISO/焦距/快门/光圈）。"""
    meta = {"year": "", "month": "", "day": "", "date": "", "time": "",
            "camera": "", "make": "", "lens": "", "iso": "", "focal": "",
            "shutter": "", "aperture": "",
            "original": os.path.splitext(os.path.basename(path))[0]}

    def clean(s):
        return str(s or "").replace("\x00", "").strip()[:60]

    try:
        from catalog_meta import read_metadata
        m = read_metadata(path) or {}
        meta["camera"] = clean(m.get("camera"))
        meta["lens"] = clean(m.get("lens"))
        iso = m.get("iso")
        meta["iso"] = "".join(ch for ch in str(iso) if ch.isdigit()) if iso else ""
        fl = m.get("focal_length")
        if fl:
            try:
                meta["focal"] = f"{int(round(float(fl)))}mm"
            except (TypeError, ValueError):
                pass
        meta["shutter"] = clean(m.get("shutter"))
        ap = m.get("aperture")
        if ap:
            try:
                meta["aperture"] = f"f{float(ap):g}"
            except (TypeError, ValueError):
                pass
        ts = m.get("date_taken")
        if ts:
            import datetime
            dt = datetime.datetime.fromtimestamp(int(ts))
            meta["year"] = f"{dt.year:04d}"
            meta["month"] = f"{dt.month:02d}"
            meta["day"] = f"{dt.day:02d}"
            meta["date"] = f"{meta['year']}-{meta['month']}-{meta['day']}"
            meta["time"] = f"{dt.hour:02d}-{dt.minute:02d}-{dt.second:02d}"
    except Exception:
        pass
    if not meta["camera"] or not meta["date"] or not meta["make"]:
        try:
            from PIL import Image
            from photo_s.engine import _extract_exif_metadata
            with Image.open(path) as im:
                em = _extract_exif_metadata(im, path)
            for k in ("year", "month", "day", "date", "time", "camera", "make",
                      "iso", "focal"):
                if not meta.get(k) and em.get(k):
                    meta[k] = em[k]
        except Exception:
            pass
    return meta


def _render_export_stem(path, template, seq):
    """按模板渲染导出文件名 stem；净化 Windows 非法字符/保留名/长度。"""
    import re
    tpl = str(template or "").strip()
    if not tpl:
        return os.path.splitext(os.path.basename(path))[0] + "_edit"
    meta = _export_rename_meta(path)
    out = tpl
    for k, v in meta.items():
        out = out.replace("{" + k + "}", str(v or ""))
    out = re.sub(r"\{seq(?::(\d+))?\}",
                 lambda m: str(seq).zfill(int(m.group(1))) if m.group(1)
                 else f"{seq:03d}", out)
    out = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", out)
    out = out.strip().rstrip(". ")
    if not out:
        out = meta["original"] + "_edit"
    if out.split(".")[0].upper() in _EXPORT_WIN_RESERVED:
        out = "_" + out
    return out[:120]


def _export_unique_template_path(dest_dir, stem, ext):
    """模板命名版唯一路径：stem.ext → stem_1.ext（绝不覆盖）。"""
    out = os.path.join(dest_dir, f"{stem}{ext}")
    n = 1
    while os.path.exists(out):
        out = os.path.join(dest_dir, f"{stem}_{n}{ext}")
        n += 1
    return out


def _edits_only_develop(edits):
    """除 develop 外全部参数都等于默认值 → 该照片可走 RAW 16-bit 直出。"""
    for k, v in (edits or {}).items():
        if k == "develop":
            continue
        if k == "edits":
            continue
        if v != DEFAULT_EDITS.get(k):
            return False
    return True


def _save_tiff16(path, edits, out_path, max_edge, cancel_check):
    """RAW → 开发（uint16 sRGB）→ tifffile 直写 16-bit TIFF。

    像素段显示域算子不参与（位深无法无损往返）——调用方须先确认
    edits 只含 develop（_edits_only_develop）。返回字节数。"""
    img8, arr16, err = raw_develop.develop_raw_16bit(
        path, (edits or {}).get("develop"), cancel_check=cancel_check)
    if err or arr16 is None:
        raise ValueError(f"RAW 16-bit 开发失败: {err or 'unknown'}")
    if max_edge and max(arr16.shape[1], arr16.shape[0]) > max_edge:
        w, h = arr16.shape[1], arr16.shape[0]
        scale = max_edge / max(w, h)
        nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
        import cv2   # 打包必带（denoise/scunet 依赖；PIL 放不下 uint16 RGB）
        arr16 = cv2.resize(arr16, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
    import tifffile
    tifffile.imwrite(out_path, arr16, photometric="rgb")
    return os.path.getsize(out_path)


def _export_unique_path(dest_dir, stem, ext):
    """目标路径冲突自动加序号,绝不覆盖已有文件。"""
    out = os.path.join(dest_dir, f"{stem}_edit{ext}")
    n = 1
    while os.path.exists(out):
        out = os.path.join(dest_dir, f"{stem}_edit_{n}{ext}")
        n += 1
    return out


@command("batch_export_edited", "editor",
         "[编辑器] 批量导出：应用各图 sidecar 编辑 + 格式/尺寸/色彩空间/水印，"
         "输出到指定文件夹（同名自动加序号，绝不覆盖已有文件）。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "dest_dir": {"type": "string"},
             "format": {"type": "string",
                        "description": "JPEG/PNG/WEBP/TIFF/TIFF16/PSD/HEIC/AVIF，默认 JPEG"},
             "quality": {"type": "integer", "description": "1-100，默认 90"},
             "max_long_edge": {"type": "integer", "description": "长边封顶，0=原图"},
             "color_space": {"type": "string", "description": "srgb/display_p3/adobe_rgb/prophoto/original"},
             "bit_depth": {"type": "integer", "description": "8/16（16-bit 支持 TIFF/PSD；TIFF16 固定 16）"},
             "watermark": {"type": "object",
                           "description": "{type:'text'|'image', text, path, position, opacity, scale} 或 null"},
             "rename_template": {"type": "string",
                                 "description": "重命名模板（空=原名_edit）；{original} {date} {time} {camera} {lens} {iso} {focal} {shutter} {aperture} {seq} / {seq:4}"},
             "start_seq": {"type": "integer", "description": "重命名起始序号（默认 1）"},
             "output_sharpen": {"type": "object",
                                "description": "{amount: 0..2, media: 'screen'|'matte'|'glossy'} 或 null"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths", "dest_dir"], "additionalProperties": False})
def handle_batch_export_edited(params):
    """批量导出:应用 sidecar 编辑 + 格式/尺寸/色彩空间/水印,输出到指定文件夹。

    params: paths, dest_dir, format(JPEG/PNG/WEBP/TIFF), quality,
            max_long_edge(0=原图), color_space(srgb/original),
            watermark{type:'text'|'image', text/path, position, opacity, scale} 或 None
    """
    paths = params.get("paths") or []
    dest_dir = (params.get("dest_dir") or "").strip()
    task_id = str(params.get("task_id") or "")
    fmt = str(params.get("format") or "JPEG").upper()
    if not paths:
        return {"error": "No photos selected"}
    if not dest_dir:
        return {"error": "No destination folder"}
    if fmt not in _EXPORT_FORMATS:
        return {"error": f"Unsupported format: {fmt}"}
    try:
        quality = max(1, min(100, int(params.get("quality") or 90)))
    except (TypeError, ValueError):
        quality = 90
    try:
        max_edge = max(0, int(params.get("max_long_edge") or 0))
    except (TypeError, ValueError):
        max_edge = 0
    color_space = str(params.get("color_space") or "srgb").lower()
    if color_space not in ("srgb", "original", "display_p3", "adobe_rgb", "prophoto"):
        return {"error": f"Unsupported color space: {color_space}"}
    wm = params.get("watermark") or None
    rename_template = str(params.get("rename_template") or "").strip()
    try:
        start_seq = max(1, min(999999, int(params.get("start_seq") or 1)))
    except (TypeError, ValueError):
        start_seq = 1
    osh = params.get("output_sharpen")
    output_sharpen = osh if isinstance(osh, dict) else None
    try:
        bit_depth = 16 if fmt == "TIFF16" else (16 if int(params.get("bit_depth") or 8) == 16 else 8)
    except (TypeError, ValueError):
        bit_depth = 16 if fmt == "TIFF16" else 8
    if bit_depth == 16 and fmt not in ("TIFF", "TIFF16", "PSD"):
        return {"error": f"16-bit output is not supported for {fmt} (use TIFF or PSD)"}

    try:
        os.makedirs(dest_dir, exist_ok=True)
    except Exception as e:
        return {"error": f"Cannot create destination: {e}"}

    ext, pil_fmt = _EXPORT_FORMATS[fmt]
    total = len(paths)
    exported = 0
    cancelled = False
    errors = []
    notes = []
    files = []

    for i, path in enumerate(paths):
        if _batch_is_cancelled(task_id):
            cancelled = True
            break
        name = os.path.basename(path)
        try:
            if not os.path.isfile(path):
                raise FileNotFoundError(name)
            file_edits = load_edits(path)
            # 0.15.0：16-bit 输出走 float32 管线（任意照片/任意编辑），
            # TIFF16 不再限制 RAW develop-only，也不再回退 8-bit。
            if bit_depth == 16:
                if rename_template:
                    stem = _render_export_stem(path, rename_template,
                                               start_seq + exported)
                    out_path = _export_unique_template_path(dest_dir, stem, ext)
                else:
                    out_path = _export_unique_path(dest_dir,
                                                   os.path.splitext(name)[0], ext)
                from render_float import render_export_float, quantize16
                arr_f, src_info = render_export_float(
                    path, file_edits, max_edge=max_edge,
                    output_sharpen=output_sharpen, watermark=wm,
                    color_space=color_space,
                    cancel_check=lambda: _batch_is_cancelled(task_id))
                icc = None
                if color_space == "original":
                    icc = (src_info or {}).get("icc_profile")
                else:
                    from color_profiles import icc_for
                    icc = icc_for(color_space)
                arr16 = quantize16(arr_f)
                if fmt == "PSD":
                    from export_formats import save_psd
                    save_psd(arr16, out_path, icc_profile=icc, bit_depth=16)
                else:
                    from export_formats import save_tiff16
                    save_tiff16(arr16, out_path, icc_profile=icc)
                exported += 1
                files.append(out_path)
                send_event("batch_export_progress",
                           {"current": i + 1, "total": total, "name": name})
                continue
            img, _sw, _sh = _load_edit_base(path, file_edits)
            if img is None:
                raise ValueError("load failed")
            if _batch_is_cancelled(task_id):
                raise OperationCancelled()
            src_info = dict(img.info)  # LUT 等步骤可能丢 info,留底
            out = apply_edits(img, file_edits,
                              cancel_check=lambda: _batch_is_cancelled(task_id))

            # 尺寸:长边封顶(只缩不放)
            if max_edge and max(out.size) > max_edge:
                w, h = out.size
                scale = max_edge / max(w, h)
                out = out.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                                 Image.LANCZOS)

            # 输出锐化（0.14.0）：缩放后、色彩管理/水印之前；按介质缩放强度
            if output_sharpen:
                try:
                    amt = float(output_sharpen.get("amount") or 0.0)
                    media = str(output_sharpen.get("media") or "screen").lower()
                    factor = {"screen": 1.0, "matte": 1.25, "glossy": 0.8}.get(media, 1.0)
                    if amt > 1e-3:
                        from photo_s.grade import apply_export_sharpen
                        out = apply_export_sharpen(out, amount=min(2.5, amt * factor))
                except Exception as e:
                    send_log(f"batch_export: output sharpen skipped: {e}", "warn")

            # 色彩空间：sRGB 打标 / 宽色域转换 / 保留原始 ICC
            if color_space == "srgb":
                try:
                    from photo_s.adjust import apply_color_management
                    out = apply_color_management(out, srgb=True)
                except Exception as e:
                    send_log(f"batch_export: color mgmt skipped: {e}", "warn")
            elif color_space in ("display_p3", "adobe_rgb", "prophoto"):
                try:
                    from color_profiles import convert_pil
                    out = convert_pil(out, color_space)
                except Exception as e:
                    raise ValueError(f"color space conversion failed: {e}")

            # 水印：文字 / 图片 Logo（图片优先由 type 决定）
            if wm:
                try:
                    wm_type = str(wm.get("type") or
                                  ("image" if wm.get("path") else "text")).lower()
                    position = str(wm.get("position") or "BOTTOM_RIGHT")
                    opacity = max(1, min(100, int(wm.get("opacity") or 60)))
                    margin = max(8, round(min(out.size) * 0.02))
                    if wm_type == "image" and wm.get("path"):
                        from photo_s.watermark import apply_image_watermark
                        logo = str(wm["path"])
                        if not os.path.isfile(logo):
                            send_log(f"batch_export: watermark image missing: {logo}", "warn")
                        else:
                            scale = max(3, min(60, int(wm.get("scale") or 15)))
                            out = apply_image_watermark(
                                out, logo, position=position,
                                scale=scale, opacity=opacity, margin=margin)
                    elif wm.get("text"):
                        from photo_s.watermark import apply_text_watermark
                        font_size = max(18, round(min(out.size) * 0.028))
                        out = apply_text_watermark(
                            out, str(wm["text"]),
                            position=position,
                            font_size=font_size, opacity=opacity,
                            margin=round(font_size * 0.8))
                except Exception as e:
                    send_log(f"batch_export: watermark skipped: {e}", "warn")

            if _batch_is_cancelled(task_id):
                raise OperationCancelled()
            if rename_template:
                stem = _render_export_stem(path, rename_template, start_seq + exported)
                out_path = _export_unique_template_path(dest_dir, stem, ext)
            else:
                out_path = _export_unique_path(
                    dest_dir, os.path.splitext(name)[0], ext)
            save_kw = {}
            if pil_fmt in ("JPEG", "WEBP"):
                save_kw["quality"] = quality
            if pil_fmt == "JPEG":
                save_kw["optimize"] = True
            exif_bytes = out.info.get("exif") or src_info.get("exif")
            if exif_bytes and pil_fmt in ("JPEG", "TIFF", "WEBP"):
                save_kw["exif"] = exif_bytes
            if color_space in ("display_p3", "adobe_rgb", "prophoto"):
                from color_profiles import icc_for
                icc = icc_for(color_space)
            elif color_space == "srgb":
                icc = out.info.get("icc_profile")
            else:
                icc = out.info.get("icc_profile") or src_info.get("icc_profile")
            if icc:
                save_kw["icc_profile"] = icc
            if out.mode not in ("RGB", "L") and pil_fmt in ("JPEG", "PSD", "HEIF", "AVIF"):
                out = out.convert("RGB")
            if fmt in ("PSD", "HEIC", "AVIF"):
                from export_formats import save_export_image
                save_export_image(out, out_path, fmt, quality=quality,
                                  pil_fmt=pil_fmt, save_kw=save_kw,
                                  icc_profile=icc)
            else:
                out.save(out_path, pil_fmt, **save_kw)
            exported += 1
            files.append(out_path)
        except OperationCancelled:
            cancelled = True
            break
        except Exception as e:
            errors.append(f"{name}: {e}")
            send_log(f"batch_export failed for {name}: {e}", "error")
        send_event("batch_export_progress",
                   {"current": i + 1, "total": total, "name": name})

    _batch_clear_cancel(task_id)
    return {
        "ok": True, "cancelled": cancelled, "exported": exported, "failed": len(errors),
        "errors": errors[:20], "dest_dir": dest_dir,
        "notes": notes[:50], "files": files[:200],
    }


def register_handlers():
    # P0-1 统一命令注册表：本域命令已在各 @command 装饰器登记，
    # 这里一次性挂接（含 registry.list 等其它已迁移域，重复注册无害）
    command_registry.register_all()
    send_log("photo_editor module loaded (IPC via command_registry)", "info")
    try:
        from editor_presets import register_preset_handlers
        register_preset_handlers()
    except Exception as e:
        send_log(f"Warning: editor_presets not loaded: {e}", "error")
