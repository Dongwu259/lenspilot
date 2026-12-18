"""photo_merge.py — HDR 合成 / 全景拼接（兼容入口）

  handle_merge_hdr  向后兼容包装 → 0.12.0 起由 hdr_merge.py 实现
              （10-bit/RAW 线性/特征对齐/去鬼影/自动分组，命令 merge_hdr 注册在 hdr_merge）。
  merge_panorama  0.13.0 起由 panorama_merge.py 实现（多帧配准/投影/曝光匹配/裁边/16-bit）。
本模块只保留旧 import 面的向后兼容包装。
"""

import os

import command_registry
from command_registry import command
from service import send_log

_HDR_MAX = 7
_PANO_MIN, _PANO_MAX = 2, 15


def _unique_path(dest_dir, stem, ext):
    out = os.path.join(dest_dir, f"{stem}{ext}")
    n = 1
    while os.path.exists(out):
        out = os.path.join(dest_dir, f"{stem}_{n}{ext}")
        n += 1
    return out


def _validated_paths(params, lo, hi, label):
    paths = params.get("paths") or []
    paths = [p for p in paths if isinstance(p, str) and os.path.isfile(p)]
    if len(paths) < lo:
        return None, f"{label}至少需要 {lo} 张有效照片"
    if len(paths) > hi:
        paths = paths[:hi]
    dest_dir = str(params.get("dest_dir") or "").strip() or os.path.dirname(paths[0])
    return (paths, dest_dir), None


def handle_merge_hdr(params):
    """向后兼容入口：旧测试/调用方仍从 photo_merge 取 handle_merge_hdr；
    实际实现已升级为 hdr_merge（10-bit、RAW 线性、特征对齐、去鬼影）。"""
    from hdr_merge import handle_merge_hdr as _new_merge_hdr
    return _new_merge_hdr(params)


@command("merge_panorama", "editor",
         "[工具] 全景拼接（cv2.Stitcher PANORAMA，2-15 张有重叠的照片）。"
         "输出 <dest_dir>/<首文件名>_pano.jpg，绝不覆盖已有文件。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"},
                        "description": "2-15 张有重叠的横移照片（按拍摄顺序）"},
             "dest_dir": {"type": "string", "description": "输出目录，默认首图所在目录"}},
          "required": ["paths"], "additionalProperties": False},
         agent_tool=True)
def handle_merge_panorama(params):
    """0.13.0 起委托 panorama_merge（自动配准/投影/曝光匹配/裁边/16-bit TIFF）。

    旧调用 {paths, dest_dir} 仍返回 {ok, path(=JPEG 预览), count, width, height}，
    并附带 tiff_path / recipe_path / projection_used / warnings。
    """
    from panorama_merge import handle_merge_panorama as _new_merge_panorama
    return _new_merge_panorama(params)


def register_handlers():
    command_registry.register_all()
    send_log("photo_merge module loaded (IPC via command_registry)", "info")
