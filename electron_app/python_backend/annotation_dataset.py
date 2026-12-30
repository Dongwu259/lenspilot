"""annotation_dataset.py — 导出标记数据集（0.15.0，后端内部能力）

把照片的编辑参数（.edit.json sidecar / 中央项目库）打包成可供修图模型训练
使用的标记数据集，不暴露 WebUI：

  dest_dir/
    manifest.jsonl          每行一张照片：路径/哈希/完整 edits/原始非默认
                            edits/EXIF 元数据/目录元数据/复制文件相对路径
    dataset.json            数据集元信息（schema/count/options/时间）
    sidecars/...            include_sidecars=true 时导出的 .edit.json 副本
    images/...              include_images=true 时导出的原图副本（默认关）

来源优先级：sidecar `.edit.json` > 中央项目库 project.lpcat > 无编辑。
命令：export_annotation_dataset（后端/CLI/服务协议可直接调用；无 UI 入口）。
"""

import hashlib
import json
import os
import shutil
import time

import command_registry
from command_registry import command
from service import send_event, send_log
import task_cancel

DATASET_SCHEMA = "lenspilot.annotation.v1"


def _app_version():
    try:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "package.json")
        with open(p, encoding="utf-8") as f:
            v = json.load(f).get("version")
        if v:
            return str(v)
    except Exception:
        pass
    return "0.15.0"


def _is_cancelled(task_id):
    try:
        return bool(task_id) and task_cancel.is_cancelled(task_id)
    except Exception:
        return False


def _under(path, root):
    try:
        p = os.path.normcase(os.path.abspath(path))
        r = os.path.normcase(os.path.abspath(root))
        return p == r or p.startswith(r + os.sep)
    except Exception:
        return False


def _read_sidecar(path):
    sc = path + ".edit.json"
    if not os.path.isfile(sc):
        return None, None, False
    try:
        with open(sc, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data, sc, True
        return None, sc, True
    except Exception:
        return None, sc, True   # present but corrupt


def _collect_candidates(params):
    """返回 ([(abs_path, rel_path)], include_unannotated)。"""
    include_unannotated = bool(params.get("include_unannotated"))
    paths = params.get("paths") or []
    source_dir = str(params.get("source_dir") or "").strip()
    seen = {}
    order = []

    def add(p, rel):
        if not isinstance(p, str) or not p.strip():
            return
        ap = os.path.abspath(p)
        key = os.path.normcase(ap)
        if key in seen:
            return
        seen[key] = True
        order.append((ap, rel.replace("\\", "/")))

    if paths:
        for p in paths:
            if isinstance(p, str) and p.strip():
                add(p, os.path.basename(p))
    if source_dir:
        sd = os.path.abspath(source_dir)
        if os.path.isdir(sd):
            for root, dirs, files in os.walk(sd):
                dirs[:] = [d for d in dirs if d.lower() not in (".lenspilot",)]
                for f in files:
                    fl = f.lower()
                    full = os.path.join(root, f)
                    if fl.endswith(".edit.json"):
                        img = full[:-len(".edit.json")]
                        add(img, os.path.relpath(img, sd))
                    elif include_unannotated:
                        # 延迟 import：utils.IMAGE_EXTS 在 service 初始化后才就绪
                        try:
                            from utils import IMAGE_EXTS
                            ext = os.path.splitext(fl)[1]
                            if ext in IMAGE_EXTS:
                                add(full, os.path.relpath(full, sd))
                        except Exception:
                            pass
            try:
                import project_store
                for p in project_store.list_paths(prefix=sd):
                    add(p, os.path.relpath(p, sd))
            except Exception:
                pass
    if not paths and not source_dir:
        try:
            import project_store
            for p in project_store.list_paths():
                add(p, os.path.basename(p))
        except Exception:
            pass
    return order, include_unannotated


def _safe_rel(rel):
    rel = str(rel or "").replace("\\", "/")
    parts = [x for x in rel.split("/") if x not in ("", ".", "..")]
    if not parts:
        parts = ["photo"]
    out = "/".join(parts)
    # Windows 非法文件名净化（保留目录分隔）
    bad = '<>:"|?*'
    segs = []
    for seg in out.split("/"):
        seg = "".join("_" if (ord(c) < 32 or c in bad) else c for c in seg).strip().rstrip(". ")
        segs.append(seg or "_")
    return "/".join(segs)


def _unique_rel(rel, used):
    base, ext = os.path.splitext(rel)
    cand = rel
    n = 1
    while os.path.normcase(cand) in used:
        cand = f"{base}_{n}{ext}"
        n += 1
    used.add(os.path.normcase(cand))
    return cand


def _clean_meta(m):
    if not isinstance(m, dict):
        return None
    keys = ("width", "height", "camera", "lens", "iso", "aperture",
            "shutter", "focal_length", "date_taken", "date_src")
    out = {k: m.get(k) for k in keys if m.get(k) is not None}
    return out or None


def _catalog_meta(path):
    try:
        import catalog_db
        item = catalog_db.photo_get_by_path(path)
        if not item:
            return None
        keys = ("id", "rating", "label", "flag", "keywords", "title", "caption",
                "creator", "copyright", "location")
        return {k: item.get(k) for k in keys if item.get(k) is not None}
    except Exception:
        return None


def export_annotation_dataset(params):
    from editor_render import DEFAULT_EDITS

    dest_dir = str(params.get("dest_dir") or "").strip()
    if not dest_dir:
        return {"error": "dest_dir required"}
    dest_dir = os.path.abspath(dest_dir)
    if os.path.exists(dest_dir) and not os.path.isdir(dest_dir):
        return {"error": "dest_dir is not a directory"}
    overwrite = bool(params.get("overwrite"))
    include_images = bool(params.get("include_images"))
    include_sidecars = bool(params.get("include_sidecars", True))
    include_metadata = bool(params.get("include_metadata", True))
    task_id = str(params.get("task_id") or "")
    manifest_path = os.path.join(dest_dir, "manifest.jsonl")
    dataset_path = os.path.join(dest_dir, "dataset.json")
    if os.path.exists(manifest_path) and not overwrite:
        return {"error": "目标目录已有 manifest.jsonl（设置 overwrite=true 覆盖）"}
    try:
        os.makedirs(dest_dir, exist_ok=True)
        if include_images:
            os.makedirs(os.path.join(dest_dir, "images"), exist_ok=True)
        if include_sidecars:
            os.makedirs(os.path.join(dest_dir, "sidecars"), exist_ok=True)
    except Exception as e:
        return {"error": f"Cannot create destination: {e}"}

    try:
        import project_store
    except Exception:
        project_store = None

    cands, include_unannotated = _collect_candidates(params)
    total = len(cands)
    errors = []
    skipped = missing = exported = with_edits = 0
    cancelled = False
    used_img = set()
    used_sc = set()
    lines = []

    tmp_manifest = manifest_path + ".tmp"
    try:
        fout = open(tmp_manifest, "w", encoding="utf-8")
    except Exception as e:
        return {"error": f"Cannot write manifest: {e}"}

    try:
        for i, (path, rel) in enumerate(cands):
            if _is_cancelled(task_id):
                cancelled = True
                break
            name = os.path.basename(path)
            raw, sidecar, sidecar_present = _read_sidecar(path)
            source = "sidecar" if raw is not None else "none"
            if raw is None:
                if sidecar_present:
                    errors.append(f"{name}: sidecar 解析失败，已尝试项目库")
                if project_store is not None:
                    raw = project_store.get_raw_edits(path)
                    if raw is not None:
                        source = "project"
            has_edits = bool(raw)
            if not has_edits and not include_unannotated:
                skipped += 1
                if i % 50 == 0:
                    send_event("annotation_export_progress",
                               {"current": i + 1, "total": total,
                                "exported": exported, "name": name})
                continue
            if not os.path.isfile(path):
                missing += 1
                skipped += 1
                continue
            raw = raw if isinstance(raw, dict) else {}
            full = dict(DEFAULT_EDITS)
            full.update(raw)
            try:
                st = os.stat(path)
                size, mtime = st.st_size, int(st.st_mtime)
            except OSError:
                size, mtime = None, None
            meta = None
            if include_metadata:
                try:
                    import catalog_meta
                    meta = _clean_meta(catalog_meta.read_metadata(path))
                except Exception:
                    meta = None
            cat = _catalog_meta(path)
            sample_rel = _safe_rel(rel)
            copied = {}
            if include_images:
                img_rel = _unique_rel(sample_rel, used_img)
                dst = os.path.join(dest_dir, "images", *img_rel.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    shutil.copy2(path, dst)
                    copied["image"] = "images/" + img_rel
                except Exception as e:
                    errors.append(f"{name}: copy image failed: {e}")
            if include_sidecars and raw:
                sc_rel = _unique_rel(sample_rel + ".edit.json", used_sc)
                dst = os.path.join(dest_dir, "sidecars", *sc_rel.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    if sidecar_present and sidecar and os.path.isfile(sidecar):
                        shutil.copy2(sidecar, dst)
                    else:
                        tmp = dst + ".tmp"
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(raw, f, ensure_ascii=False, indent=1)
                        os.replace(tmp, dst)
                    copied["sidecar"] = "sidecars/" + sc_rel
                except Exception as e:
                    errors.append(f"{name}: copy sidecar failed: {e}")
            try:
                raw_key = json.dumps(raw, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"))
                edits_hash = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()
            except Exception:
                edits_hash = ""
            rec = {
                "schema": DATASET_SCHEMA,
                "index": i,
                "path": path,
                "relative_path": sample_rel,
                "name": name,
                "ext": os.path.splitext(name)[1].lower(),
                "exists": True,
                "size": size,
                "mtime": mtime,
                "has_edits": has_edits,
                "source": source,
                "edits_hash": edits_hash,
                "edits": full,
                "edits_raw": raw,
                "metadata": meta,
                "catalog": cat,
                "copied": copied,
            }
            try:
                fout.write(json.dumps(rec, ensure_ascii=False,
                                      separators=(",", ":")) + "\n")
            except Exception as e:
                errors.append(f"{name}: manifest encode failed: {e}")
                skipped += 1
                continue
            exported += 1
            if has_edits:
                with_edits += 1
            if i % 20 == 0 or i == total - 1:
                send_event("annotation_export_progress",
                           {"current": i + 1, "total": total,
                            "exported": exported, "name": name})
    finally:
        try:
            fout.close()
        except Exception:
            pass
        task_cancel.clear(task_id) if task_id else None

    if cancelled:
        try:
            os.remove(tmp_manifest)
        except Exception:
            pass
        return {"ok": True, "cancelled": True, "exported": exported,
                "total": total, "skipped": skipped, "missing": missing,
                "errors": errors[:30]}

    try:
        os.replace(tmp_manifest, manifest_path)
    except Exception as e:
        try:
            os.remove(tmp_manifest)
        except Exception:
            pass
        return {"error": f"Cannot finalize manifest: {e}"}

    doc = {
        "schema": DATASET_SCHEMA,
        "created_at": int(time.time()),
        "app_version": _app_version(),
        "dest_dir": dest_dir,
        "total": total,
        "exported": exported,
        "with_edits": with_edits,
        "skipped": skipped,
        "missing": missing,
        "options": {
            "include_images": include_images,
            "include_sidecars": include_sidecars,
            "include_metadata": include_metadata,
            "include_unannotated": bool(params.get("include_unannotated")),
        },
    }
    try:
        tmp = dataset_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, dataset_path)
    except Exception as e:
        errors.append(f"dataset.json write failed: {e}")

    send_log(f"[标记数据集] 导出 {exported}/{total} 张 → {dest_dir}", "info")
    return {
        "ok": True, "cancelled": False,
        "dest_dir": dest_dir,
        "manifest": manifest_path,
        "dataset": dataset_path,
        "total": total, "exported": exported, "with_edits": with_edits,
        "skipped": skipped, "missing": missing,
        "errors": errors[:30],
    }


@command("export_annotation_dataset", "dataset",
         "[数据集] 导出标记数据集（manifest.jsonl + dataset.json + 可选 sidecars/原图），"
         "供修图模型训练/标注；来源 .edit.json sidecar 或中央项目库。后端内部能力，无 WebUI 入口。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"},
                       "description": "显式照片路径列表（缺省扫描 source_dir 或项目库）"},
             "source_dir": {"type": "string", "description": "递归扫描目录（*.edit.json + 项目库）"},
             "dest_dir": {"type": "string", "description": "数据集输出目录（必填）"},
             "include_images": {"type": "boolean", "description": "复制原图到 images/（默认 false）"},
             "include_sidecars": {"type": "boolean", "description": "复制 .edit.json 到 sidecars/（默认 true）"},
             "include_metadata": {"type": "boolean", "description": "包含 EXIF 元数据（默认 true）"},
             "include_unannotated": {"type": "boolean", "description": "包含没有编辑记录的照片（默认 false）"},
             "overwrite": {"type": "boolean", "description": "覆盖已有 manifest.jsonl（默认 false）"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["dest_dir"], "additionalProperties": False})
def handle_export_annotation_dataset(params):
    try:
        return export_annotation_dataset(params or {})
    except Exception as e:
        return {"error": str(e)}


def register_handlers():
    command_registry.register_all()
    send_log("annotation_dataset module loaded (IPC via command_registry)", "info")
