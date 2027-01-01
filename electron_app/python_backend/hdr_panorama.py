"""hdr_panorama.py — 0.16.0 HDR 全景（包围曝光全景）

把「多个机位 × 每个机位多张包围曝光」合成为一张 16-bit HDR 全景：
  1. 分组：`tiles=[[bracket...], ...]` 显式机位（保持顺序）；或 `paths` +
     `bracket_size`（按拍摄顺序每 N 张一组）；或自动用 hdr_merge.detect_groups。
  2. 逐机位 HDR：复用 hdr_merge._merge_detailed（线性域 RAW/图片解码、
     自动对齐、去鬼影、10-bit 色调映射）→ 临时目录 16-bit TIFF 中间片。
  3. 机位全景：把中间片交给 panorama_merge.merge_panorama（16-bit TIFF 输入
     线性解码保精度；配准/投影/曝光匹配/融合/裁边/16-bit 输出）。
  4. 清理临时中间片；输出 <stem>_hdr_pano.tif/.jpg/.pano.json（配方含
     hdr_tiles 机位信息）；绝不覆盖；进度事件 hdr_panorama_progress；可取消。

命令：
  detect_hdr_panorama_groups  识别可用的包围曝光机位组（只读）
  merge_hdr_panorama          HDR 全景合成
"""

import json
import os
import shutil
import tempfile

import command_registry
from command_registry import command
from service import send_event, send_log
import task_cancel
import hdr_merge
import panorama_merge

_TILES_MIN = 2
_TILES_MAX = 15


def _check_cancel(cancel):
    if cancel and cancel():
        raise RuntimeError("cancelled")


def _emit_progress(task_id, payload):
    try:
        if task_id:
            send_event("hdr_panorama_progress", {"task_id": task_id, **payload})
    except Exception:
        pass


def _prog(cb, phase, done, total, message=""):
    try:
        if cb:
            cb(phase, int(done), int(total), str(message or ""))
    except Exception:
        pass


def _norm_deghost(v):
    try:
        return hdr_merge._normalize_deghost(v)
    except Exception:
        return 0.5


def resolve_tiles(paths=None, tiles=None, bracket_size=None,
                  time_window=2.0, min_ev=0.7, similarity=0.55):
    """把输入归一化为机位组列表 [[path,...], ...]；失败抛 ValueError。"""
    if tiles is not None:
        if not isinstance(tiles, list) or not tiles:
            raise ValueError("tiles 必须是非空的机位组列表")
        out = []
        for t in tiles:
            if not isinstance(t, list) or not t:
                raise ValueError("每个机位必须是非空路径列表")
            grp = []
            for p in t:
                if not isinstance(p, str) or not os.path.isfile(p):
                    raise ValueError(f"文件不存在: {p}")
                grp.append(os.path.abspath(p))
            if len(grp) < 2:
                raise ValueError(f"每个机位至少需要 2 张包围曝光（当前 {len(grp)} 张）")
            if len(grp) > 7:
                raise ValueError(f"每个机位最多 7 张包围曝光（当前 {len(grp)} 张）")
            out.append(grp)
        if len(out) < _TILES_MIN:
            raise ValueError(f"HDR 全景至少需要 {_TILES_MIN} 个机位")
        if len(out) > _TILES_MAX:
            raise ValueError(f"HDR 全景最多 {_TILES_MAX} 个机位")
        return out
    if not isinstance(paths, list) or not paths:
        raise ValueError("缺少 paths 或 tiles")
    valid = [os.path.abspath(p) for p in paths
             if isinstance(p, str) and os.path.isfile(p)]
    if len(valid) != len(paths):
        raise ValueError("存在无效或不存在的文件路径")
    bs = None
    if bracket_size not in (None, "", 0):
        try:
            bs = int(bracket_size)
        except (TypeError, ValueError):
            raise ValueError("bracket_size 必须是 2-7 的整数")
        if bs < 2 or bs > 7:
            raise ValueError("bracket_size 必须是 2-7 的整数")
    if bs:
        if len(valid) % bs != 0:
            raise ValueError(
                f"照片数 {len(valid)} 不能被每机位张数 {bs} 整除")
        out = [valid[i:i + bs] for i in range(0, len(valid), bs)]
    else:
        res = hdr_merge.detect_groups(valid, time_window=time_window,
                                      min_ev=min_ev, similarity=similarity)
        out = [g["paths"] for g in (res.get("groups") or [])]
        if len(out) < _TILES_MIN:
            raise ValueError(
                "自动识别到的包围曝光机位不足 2 组；请按拍摄顺序选择照片并"
                "指定每机位张数（bracket_size），或显式传入 tiles 分组")
    if len(out) < _TILES_MIN:
        raise ValueError(f"HDR 全景至少需要 {_TILES_MIN} 个机位")
    if len(out) > _TILES_MAX:
        raise ValueError(f"HDR 全景最多 {_TILES_MAX} 个机位")
    return out


def _safe_stem(paths):
    stem = os.path.splitext(os.path.basename(paths[0]))[0] or "hdr"
    for ch in '<>:"/\\|?*':
        stem = stem.replace(ch, "_")
    return stem[:60]


def detect_hdr_panorama_groups(paths, time_window=2.0, min_ev=0.7, similarity=0.55):
    """只读识别：返回 {ok, tiles:[{paths,count,ev_range,...}], singles, count}。"""
    if not isinstance(paths, list) or not paths:
        raise ValueError("缺少 paths")
    res = hdr_merge.detect_groups(paths, time_window=time_window, min_ev=min_ev,
                                  similarity=similarity)
    tiles = [{"paths": g["paths"], "count": g.get("count", len(g["paths"])),
              "ev_range": g.get("ev_range"), "ev_source": g.get("ev_source"),
              "camera": g.get("camera")} for g in (res.get("groups") or [])]
    return {"ok": True, "tiles": tiles, "count": len(tiles),
            "singles": res.get("singles") or [],
            "enough": len(tiles) >= _TILES_MIN}


def merge_hdr_panorama(paths=None, tiles=None, bracket_size=None, dest_dir="",
                       align=True, deghost=0.5, projection="auto",
                       auto_crop=True, exposure_match=True, time_window=2.0,
                       min_ev=0.7, similarity=0.55, task_id="",
                       progress_cb=None, cancel_check=None):
    """HDR 全景合成。返回结果 dict；失败抛 RuntimeError/ValueError/PanoramaError。"""
    groups = resolve_tiles(paths=paths, tiles=tiles, bracket_size=bracket_size,
                           time_window=time_window, min_ev=min_ev,
                           similarity=similarity)
    cancel = cancel_check or ((lambda: task_cancel.is_cancelled(task_id))
                              if task_id else None)
    out_dir = os.path.abspath(
        str(dest_dir or "").strip() or os.path.dirname(groups[0][0]))
    tmp = tempfile.mkdtemp(prefix="lp_hdrpano_")
    tile_tifs = []
    tile_info = []
    try:
        stem = _safe_stem(groups[0])
        for i, grp in enumerate(groups):
            _check_cancel(cancel)
            _prog(progress_cb, "hdr", i, len(groups), f"机位 {i + 1}/{len(groups)}")

            def _tile_cb(phase, done, total, message="", _i=i):
                _prog(progress_cb, "hdr", _i, len(groups),
                      f"机位 {_i + 1}/{len(groups)} · {phase} {done}/{total}")

            res = hdr_merge._merge_detailed(
                grp, tmp, align=bool(align), deghost=_norm_deghost(deghost),
                cancel_check=cancel, progress_cb=_tile_cb)
            tif_src = res.get("tiff_path")
            if not tif_src or not os.path.isfile(tif_src):
                raise RuntimeError(f"机位 {i + 1} HDR 融合未产出 TIFF")
            tif_dst = os.path.join(
                tmp, f"{stem}_hdr.tif" if i == 0 else f"{stem}_hdr_t{i + 1}.tif")
            try:
                os.replace(tif_src, tif_dst)
            except OSError:
                shutil.copyfile(tif_src, tif_dst)
                os.remove(tif_src)
            tile_tifs.append(tif_dst)
            tile_info.append({
                "sources": [os.path.basename(p) for p in grp],
                "width": int(res.get("width") or 0),
                "height": int(res.get("height") or 0),
                "warnings": list(res.get("warnings") or []),
            })
            _prog(progress_cb, "hdr", i + 1, len(groups), f"机位 {i + 1}/{len(groups)}")
        _check_cancel(cancel)

        def _pano_cb(phase, done, total, message=""):
            _prog(progress_cb, f"stitch_{phase}", done, total, message)

        result = panorama_merge.merge_panorama(
            tile_tifs, dest_dir=out_dir, projection=projection,
            auto_crop=bool(auto_crop), exposure_match=bool(exposure_match),
            task_id=task_id, progress_cb=_pano_cb)
        # 补充 HDR 全景配方信息（机位/包围来源）
        try:
            rp = result.get("recipe_path")
            if rp and os.path.isfile(rp):
                with open(rp, "r", encoding="utf-8") as f:
                    rec = json.load(f)
                rec["mode"] = "hdr_panorama"
                rec["hdr_tiles"] = tile_info
                rec["sources"] = [s for t in tile_info for s in t["sources"]]
                rec["align"] = bool(align)
                rec["deghost"] = round(float(_norm_deghost(deghost)), 2)
                with open(rp, "w", encoding="utf-8") as f:
                    json.dump(rec, f, ensure_ascii=False, indent=2)
        except Exception as e:
            try:
                send_log(f"hdr_panorama recipe annotate failed: {e}", "warn")
            except Exception:
                pass
        result.update({
            "ok": True, "mode": "hdr_panorama", "bit_depth": 16,
            "tiles_count": len(groups), "hdr_tiles": tile_info,
            "inputs_count": sum(len(g) for g in groups),
            "warnings": list(result.get("warnings") or []) +
                        [w for t in tile_info for w in t.get("warnings", [])],
        })
        return result
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@command("detect_hdr_panorama_groups", "editor",
         "[合成] 识别 HDR 全景可用的包围曝光机位组（每机位 2-7 张不同曝光）。只读。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "time_window": {"type": "number", "description": "包围组时间窗秒数，默认 2"},
             "min_ev": {"type": "number", "description": "最小曝光差 EV，默认 0.7"},
             "similarity": {"type": "number"}},
          "required": ["paths"], "additionalProperties": False})
def handle_detect_hdr_panorama_groups(params):
    paths = (params or {}).get("paths") or []
    try:
        res = detect_hdr_panorama_groups(
            paths, time_window=float(params.get("time_window", 2.0) or 2.0),
            min_ev=float(params.get("min_ev", 0.7) or 0.7),
            similarity=float(params.get("similarity", 0.55) or 0.55))
        return res
    except Exception as e:
        return {"error": f"识别失败: {e}"}


@command("merge_hdr_panorama", "editor",
         "[合成] HDR 全景：多个机位 × 包围曝光 → 逐机位 10-bit HDR 融合 → "
         "16-bit 全景拼接（对齐/投影/融合/裁边），输出 16-bit TIFF + JPEG + 配方，绝不覆盖。",
         params_schema={"type": "object", "properties": {
             "tiles": {"type": "array", "items": {"type": "array",
                        "items": {"type": "string"}},
                        "description": "显式机位分组：[[机位1包围...], [机位2包围...]]"},
             "paths": {"type": "array", "items": {"type": "string"},
                        "description": "平铺照片列表（按拍摄顺序）"},
             "bracket_size": {"type": "integer", "description": "每机位包围张数 2-7"},
             "dest_dir": {"type": "string"},
             "align": {"type": "boolean", "description": "逐机位 HDR 自动对齐（默认 true）"},
             "deghost": {"description": "逐机位去鬼影 false/true/0-100（默认 50）"},
             "projection": {"type": "string", "description": "auto/perspective/cylindrical/spherical"},
             "auto_crop": {"type": "boolean", "description": "自动裁边（默认 true）"},
             "exposure_match": {"type": "boolean", "description": "机位间曝光匹配（默认 true）"},
             "time_window": {"type": "number"},
             "task_id": {"type": "string"}},
          "additionalProperties": False},
         agent_tool=True)
def handle_merge_hdr_panorama(params):
    params = params or {}
    task_id = str(params.get("task_id") or "")
    try:
        def _cb(phase, done, total, message=""):
            _emit_progress(task_id, {
                "phase": phase, "done": done, "total": total,
                "message": message})

        res = merge_hdr_panorama(
            paths=params.get("paths"), tiles=params.get("tiles"),
            bracket_size=params.get("bracket_size"),
            dest_dir=str(params.get("dest_dir") or ""),
            align=bool(params.get("align", True)),
            deghost=_norm_deghost(params.get("deghost", 50)),
            projection=str(params.get("projection") or "auto"),
            auto_crop=bool(params.get("auto_crop", True)),
            exposure_match=bool(params.get("exposure_match", True)),
            time_window=float(params.get("time_window", 2.0) or 2.0),
            task_id=task_id, progress_cb=_cb)
        return res
    except RuntimeError as e:
        if str(e) == "cancelled":
            return {"error": "cancelled", "cancelled": True}
        return {"error": f"HDR 全景失败: {e}"}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        if "cancelled" in str(e).lower() or "取消" in str(e):
            return {"error": "cancelled", "cancelled": True}
        try:
            send_log(f"merge_hdr_panorama failed: {e}", "error")
        except Exception:
            pass
        return {"error": f"HDR 全景失败: {e}"}


def register_handlers():
    command_registry.register_all()
    send_log("hdr_panorama module loaded (IPC via command_registry)", "info")
