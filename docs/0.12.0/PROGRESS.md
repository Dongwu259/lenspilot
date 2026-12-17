# 0.12.0 Progress / 上下文压缩交接

> 每完成一个子任务就更新本文件：状态、改动文件、验证结果、下一步。
> 上下文压缩后先读 `PLAN.md` 和本文件，再继续当前 `IN PROGRESS` 项。

## 当前状态（2026-12-17）

- 阶段：**Phase 4 完成：0.12.0 全部功能 + 测试 + CPU/Store/GPU 构建 + GitHub Release + 官网更新均已完成**
- 已落地：Phase 0 原有功能修复（P0-1 ~ P0-7）+ Phase 1（共享对齐 / RAW 线性解码 / 10-bit HDR 合成 / 透视校准 / 合成工作区 / 编辑器透视面板）+ Phase 2（RAW/照片堆栈 平均/中值/最大/最小、16-bit TIFF、分块内存）+ Phase 3（四色轮 OKLab 引擎、混色器 UI 升级、旧 color_grading 兼容）
- 已提交 git：`1b06ef8 release(0.12.0): 合成工作区 HDR/RAW堆栈、四色轮混色器、透视校准与批量工作流修复`（已 push 到 origin/main）
- 基线：`D:\lenspilot` 分支 `main`，`47e23e0`

## Phase 0 清单（已完成）

| 项 | 状态 | 改动 / 验证 |
|---|---|---|
| P0-1 批量字段泄漏修复 + 复制/粘贴字段选择 + 粘贴撤销 | ✅ 完成 | 新增 `src/js/batch-fields.js` + `#batch-fields-modal` + CSS；`photo_editor.py` `_BATCH_FIELD_GROUPS/_filter_batch_edits`（缺省只允许 tone，裁剪/污点/蒙版/auto_tone 不隐式复制，`fields` 显式选择）；`photo-edit.js _batchApply` 字段弹层 + 传 `fields`；`photo-edit-page.js pasteEdits` 字段弹层 + 进度/取消 + `App.pushUndo`；`_copyEdits` 额外剔除 masks/auto_tone/wb_reference；i18n 三语；`smoke_test/test_batch_fields.py`(6 项) + `test_batch_fields_js.mjs`(18 项) 通过 |
| P0-2 Workbench 当前批次持久化 + 选择统一 + 拷卡直达修图 | ✅ 完成 | `workbench.js` 新增 `lp_workbench_batch_v1`（photos/selection/active/source/suggested 重启恢复）与 `exportMarks`；`PhotoEditPage.onPageEnter` 先 `loadMeta`；`Catalog._openEditorFor` 从目录/双击/右键/预览/堆叠打开编辑器时带当前列表+选中集并 `setPhotos`；`relayFromBrowser` 置选择；`relayFromCopy` 优先 `last_copy_dest` 否则 copy_target_path 否则选目录；新增 `relayFromFolder`；拷卡页新增“拷卡文件夹直接进入修图”按钮；`smoke_test/test_workbench_persist.mjs`(12 项) 通过 |
| P0-3 快捷导入（多选/拖拽/两阶段/最近/默认只进素材库） | ✅ 完成 | `main.js` 新增 `select-folders`、`inspect-paths`；`preload.js` 新增 `selectFolders/getPathForFile(webUtils)/inspectPaths`；`catalog.py` 新增 `_fast_list_rows/_enrich_root/_fast_scan`（fast=true 立即返回最小行 mtime=0，后台线程补 EXIF/XMP，完成发 `catalog_import_done`，锁所有权转移；嵌套子目录返回 nested+folder）；前端 `Catalog.quickImportFolders` 队列 + 阶段进度（list/enrich）+ done 刷新；`App` 顶部“导入”按钮 + 最近目录菜单 + 全局拖拽遮罩（默认只进素材库，不进修图）；`smoke_test/test_catalog_quick_import.py`(15 项) 通过 |
| P0-4 临时导出 + 导出标记 + 批量导出筛选 + 修图页批量 AI 定调 | ✅ 完成 | 编辑器顶部新增“标记导出”“导出当前…”；`_exportCurrent` 保存后打开 BatchExport 临时导出当前图；网格卡片新增标记按钮 + “仅标记导出”筛选；`Workbench.exportMarks` 持久化；批量导出页新增“加入已标记照片”、加入时筛选（仅已标记 / 最低星级）、列表项星标与快速标记按钮；修图页新增“AI 定调”批量按钮（`batch_auto_tone` 独立预测 + 进度/取消 + 撤销 + 缩略图刷新）；i18n 三语 |
| P0-5 撤销审计 + 可见撤销记录面板 | ✅ 完成 | `app.js`：`pushUndo` 更新 UI、`undoTo(index)` 支持连同之后多条撤销、`_initUndoUI/_renderUndoUI`、顶部 `#undo-chip` + `#undo-panel`（最新在上、时间、逐条/回退到某条、清空记录）；`pasteEdits`/`batchAiTone`/目录 `_applyMeta`（rating/label/flag/keywords）/重命名/收藏夹 add/remove 全部接入 undo；编辑器原有本地 undo/redo + 历史面板保留；i18n 三语 |
| P0-6 网格分页/缩略图并发 + 启动页 + 导航调整 | ✅ 完成 | `photo-edit-page.js` 300 张/页 + “加载更多”按钮 + 切换筛选/批次重置；`_loadThumbs` 3 并发 40 张/批、只加载可见页并原地更新缩略图；`setting-start-page` 增加素材库/修图/批量导出等；顶部导航改为 `首页 / 拍摄▾ / 素材库 / 修图 / 选片 / 交付▾(批量导出/云端/云端文件) / AI智能▾ / 设置`；移除“编辑工作区”导航入口，修图页新增“全屏修图”按钮打开旧 workspace 页；删除/移动重复入口 |
| P0-7 测试与 i18n | ✅ 完成 | `test_command_consistency.py` 0 failure；`_check_i18n_keys.js` 323 keys ×3 语言齐 + 额外脚本核对 2466 keys 无缺失无重复；新增测试：`test_batch_fields.py`、`test_batch_fields_js.mjs`、`test_workbench_persist.mjs`、`test_catalog_quick_import.py`；回归通过：`test_catalog.py`(57)、`test_catalog_stack.py`(20)、`test_batch_thumb.py`、`test_batch_export.py`(10)、`test_p2_memory_mgmt.py`、`test_grade_edits.py`(17)、`test_p2_xmp.py` |
| 附带修复 | ✅ | `catalog_set_meta` 支持 `paths` 按路径定位（修图页打星同步回目录+XMP）；工作台星级与目录同步；`pepFilterMarked`、`pepPasteUndo` 等；`test_p0_upgrade.py` 基线本来就失败（`len(desc)==10` 实际 16，因后续版本新增命令；非本次引入，发布前需更新该旧测试） |

## Phase 1 清单（已完成，2026-12-17）

| 项 | 状态 | 改动 / 验证 |
|---|---|---|
| P1-1 共享对齐 `image_align.py` | 完成 | AKAZE→ORB 特征 + CLAHE，BF ratio test，RANSAC 相似变换，必要时升级单应（误差/角点门控）；无特征回退 ECC 仿射 → 相位相关平移；`warp_array/warp_roi/warp_valid_mask/warp_mask_roi`（ROI 分块合成，内存友好）；`rescale_homography` 预览↔全尺寸；`align_images` 列表入口；矩阵 `src→ref` 3×3 |
| P1-2 `raw_develop` 线性解码 | 完成 | 新增 `decode_linear(path, cancel_check=None, half_size=False)`：rawpy `no_auto_bright=True/output_bps=16/gamma=(1,1)/output_color=sRGB/use_camera_wb=True/Clip`，按 EXIF orientation 转正，不做 18% 基线/EV/软肩/gamma；`load_linear(path)` 通用入口（RAW 原生线性；JPEG/PNG/TIFF 反 sRGB 到 uint16 线性，TIFF16 走 tifffile 回退）；`srgb_to_linear/linear_to_srgb` |
| P1-3 `hdr_merge.py`（10-bit） | 完成 | 线性域解码→对齐（默认 align=True）→预览重叠区亮度比估曝光倍率→良好曝光权重 + 裁切/暗部惩罚 + 参考帧去鬼影→预览中位亮度映射 18% 灰锚点→分块（512 行）全分辨率融合→软肩 sRGB→10-bit 量化（1024 电平）→16-bit TIFF 容器 + JPEG 预览（`<stem>_hdr.tif/.jpg` 绝不覆盖）；保留参考帧 EXIF（JPEG）；返回 `bit_depth=10`、`tiff_path`、`align_methods`、`scales`、`warnings` |
| P1-4 自动分组 + 命令 | 完成 | `detect_groups`：时间窗(默认 3s，缺失用 mtime)+同相机+24×24 场景 NCC 相似度+曝光差（EXIF EV / 文件名 EV token / 亮度兜底，min_ev 0.7）、2–7 张/组、按暗→亮排序、无特征/无关照片归 singles；命令 `detect_bracket_groups`、`merge_hdr`（向后兼容旧参数，`deghost` 支持 bool/0-100，拒绝非 10-bit）、`merge_hdr_preview`（低分辨率 data URL 不写文件）、`merge_hdr_batch`（groups 或 paths 自动识别，进度事件 `hdr_merge_progress`，取消 `task_id`）；`photo_merge.handle_merge_hdr` 保留兼容包装 |
| P1-5 `perspective_fix.py` | 完成 | `perspective:{vertical,horizontal,scale,auto_crop}`（±100→±25°，scale 0.5–2.0）；K 内参焦距 EXIF（缺失 28mm，`_load_edit_base` 挂 `img.info["lp_focal_mm"]`）；`H=K·R⁻¹·K⁻¹`（R=Ry(yaw)@Rx(pitch)）+ 中心缩放；`apply_perspective` 在 rotate_deg 后、crop 前 warp，auto_crop 时输出最大内接矩形（低分辨率 mask + 最大矩形直方图算法，384px 网格 + lru_cache），无裁边保留全画面黑边；`perspective_metrics` 输出精确尺寸/裁边矩形；`perspective_auto`：LSD→Canny+Hough 近竖直长线段（过滤画布边缘伪线），以校正后线段偏离竖直的加权中位角为目标搜索俯仰角；近水平线估 roll，命令层先按 roll 旋转再估 vertical（返回 `roll_deg` + `roll_applied`）；失败可读提示 |
| P1-6 渲染管线集成 | 完成 | `DEFAULT_EDITS["perspective"]=None`；`editor_render._apply_geometry` 接入透视；`_pv_geom_key` 含 perspective；`_PRESET_GEOMETRY_KEYS`/`_PRESET_KEEP_TARGET`/`_MASK_DECODER_KEYS` 含 perspective；批量字段 geometry 组已含（Phase 0）；旧 sidecar 无该键行为不变；`task_cancel.py` 统一取消位（photo_editor/HDR/后续堆栈共用） |
| P1-7 前端“合成”工作区 | 完成 | 顶部导航新增顶级“合成”（首页/拍摄/素材库/修图/合成/选片/交付/AI/设置）；新增 `#page-compose` + `src/js/compose.js`：HDR 标签（添加当前批次/选择照片/文件夹、候选缩略图、勾选手动合并为一组、自动识别分组、组卡片[启用/预览/移除/曝光差/相似度/时间间隔/相机]、未分组提示、对齐/去鬼影/输出文件夹、低分辨率预览 + 信息、开始合成进度/取消、结果卡片 + 在资源管理器显示/进入修图）；RAW 堆栈/全景标签占位（Phase 2/后续）；`app.js setPage` 路由 compose；CSS 适配；导航栏防换行/横向滚动修复 |
| P1-8 编辑器透视 UI | 完成 | 几何（裁剪）面板新增“透视校准”区：自动垂直按钮、自动裁边、网格覆盖层、重置、垂直/水平透视滑杆（显示°）、透视缩放（100–200%）、输出尺寸/状态提示；`photo-edit.js` 读写 `edits.perspective`、`_geoKey/_refreshGeoDims` 调 `perspective_metrics` 精确换算裁剪空间、`_applyCrop` 前 await 精确尺寸、自动垂直应用 roll→rotate_deg + vertical、修改几何清裁剪、`_geometryEdits/_maskDecoderEdits/_savePreset` 同步；网格层 z-index 在裁剪遮罩之上；`pe-straighten` 补 input 实时标签/预览 |
| P1-9 测试 / 真机走查 | 完成 | `smoke_test/test_phase1_hdr_persp.py` 80 项全通过；`test_command_consistency.py` 0 failure（69 命令）；i18n `_check_i18n_keys.js` 411 keys×3 齐；相关回归 `test_raw_develop(24)`, `test_p4_optics`, `test_grade_edits(17)`, `test_batch_fields(6)`, `test_p1_preview_cache`, `test_p2_masks`, `test_editor_presets(8)`, `test_p6_merge`, `test_batch_export(10)` 全通过；真机 CDP `D:\lenspilot-release\tmp\verify_phase1_ui.js` 全通过（合成页分组→预览→合成落盘 TIFF+JPEG→结果卡片；编辑器自动垂直 8.0°+roll -3.0°、水平透视、网格、sidecar 持久化；无 console 错误）；截图 `D:\lenspilot-release\tmp\phase1_ui\shots` |

## Phase 2 清单（已完成，2026-12-17）

| 项 | 状态 | 改动 / 验证 |
|---|---|---|
| P2-1 `stack_merge.py` | 完成 | 模式 `average/median/maximum/minimum`（别名 mean/avg/max/min 等）；2–64 张；RAW 用 `raw_develop.load_linear`（原生 16-bit 线性）+ 普通图反 sRGB；尺寸不一致 / 相机不一致（EXIF camera 双方都有值时）拒绝；帧间曝光差 >0.3EV 警告（EXIF EV 或亮度），`normalize_exposure=true` 时按参考帧亮度中位比归一（scales 回传）；`align=None` 时 maximum 默认 False、其余 True；参考帧取中间帧 |
| P2-2 对齐与内存策略 | 完成 | 复用 `image_align`（特征→ECC→相位相关）预览估变换并换算全分辨率；average/maximum/minimum 分块（512 行）流式累加（acc float32，不保留源帧）；median 按预算 `LP_STACK_MEMORY_MB`（默认 1800MB）选择：内存栈（uint16 np.partition 中值）或水平分块（每块重新解码，逐块中值；分块与内存栈逐像素一致，单测覆盖）；median 对齐用 BORDER_REPLICATE 避免边缘无效 mask |
| P2-3 输出 | 完成 | 线性合并 → 预览锚点（中位亮度→18% 线性灰，夹 0.05–20）→ 软肩 → sRGB → 16-bit TIFF（完整 16-bit，非 10-bit 量化）+ JPEG 预览（保留首帧 EXIF）+ `<base>.stack.json` 配方（mode/align/scales/sources 等）；命名 `<stem>_stack.tif/.jpg/.stack.json`，冲突自动编号，绝不覆盖 |
| P2-4 命令与进度 | 完成 | 命令 `stack_photos`、`stack_preview`（低分辨率 data URL 不写文件）；进度事件 `stack_progress{task_id,phase:decode/merge/write,done,total,message}`；取消用共享 `task_cancel`（预置取消位测试 + 清理）；`main.js` 白名单 / `python_service.js` longCmds / `service.py` 模块加载已接入 |
| P2-5 合成页 RAW 堆栈标签 | 完成 | `#compose-stack-panel` 替换占位：① 添加当前批次/照片/文件夹/清空 + 候选缩略图 ② 模式卡片（平均/中值/最大值/最小值 + 说明）③ 自动对齐（最大值默认取消，勾选后不覆盖用户手动） / 曝光归一 / 输出文件夹 / 说明 ④ 预览（显示尺寸/模式/16-bit/对齐方式/曝光倍率/警告）+ 开始合成进度/取消 + 结果卡片（16-bit 徽标/帧数/定位/进入修图）；`compose.js` 扩展 stack 状态与事件 `stack_progress`；CSS `.compose-modes/.compose-mode`；i18n 三语 |
| P2-6 测试 / 走查 | 完成 | 新增 `smoke_test/test_phase2_stack.py` 47 项全通过（平均降噪误差对比、median 去移动物、maximum 星轨全保留、minimum 去亮斑、对齐清晰度高于未对齐、maximum 默认不对齐、16-bit TIFF >1024 电平、首帧 EXIF、配方、防覆盖、曝光警告+scales、尺寸/相机/参数校验、预览不写文件、进度事件、取消、中值分块与内存栈逐像素一致）；`test_command_consistency.py` 0 failure（71 命令）；真机 CDP 走查扩展通过（堆栈标签添加 5 张→最大模式自动取消对齐→中值预览→合成落盘 TIFF+JPEG+配方）；截图 `D:\lenspilot-release\tmp\phase1_ui\shots`（09–11） |

## Phase 3 清单（已完成，2026-12-17）

| 项 | 状态 | 改动 / 验证 |
|---|---|---|
| P3-1 `photo_s/color_wheels.py` | 完成 | 编辑键 `color_wheels={shadows/midtones/highlights/offset: [hue,sat,lum]}`；sRGB→线性→OKLab；OKLab L 软分区 mask（shadows+midtones+highlights 单位分解，无硬边）；`sat` 沿 hue 在 a/b 平面加 `_CHROMA_GAIN=0.12`（支持负值反向），`lum` 加 `_LUM_GAIN=0.22`，offset 全图权重 1；回 OKLab→线性 sRGB→clip [0,1]→sRGB；identity 严格返回原 Image；RGBA alpha / img.info 保留；LUT 加速（sRGB decode/encode、cbrt 16385 点，误差 ≤1 电平）；1024×1024 四轮全开实测 ~0.16–0.20s |
| P3-2 渲染管线 / 兼容 | 完成 | `DEFAULT_EDITS["color_wheels"]=None`；`editor_render._apply_pixel` 在旧 `color_grading` 之后应用 `apply_color_wheels`（旧数据无键行为不变；两者同时存在都生效）；批量字段 tone 已含 `color_wheels`；`_PRESET_KEEP_TARGET` 不含 look key；旧预设 color_grading 仍走旧 grade 路径 |
| P3-3 编辑器四色轮 UI | 完成 | 调色 (LR) 段原“颜色分级”升级为 2×2 四色轮（阴影/中间调/高光/全局 Offset）：Canvas 自绘色相/饱和度色盘（角度=色相、半径=饱和度）、可拖拽标记、每轮明度滑杆、读数 `H/S/L`、双击/↺ 复位；`pe-cg-legacy-toggle` 折叠“旧滑杆”保留原三向 `color_grading` 控件；仅旧 `color_grading` 时色轮 UI 由旧值初始化，首次色轮编辑写 `color_wheels` 并清旧键，旧滑杆编辑则走旧路径；`_scalePresetEdits` 支持 color_wheels Amount 缩放 |
| P3-4 混色器升级 | 完成 | HSL 段升级为“混色器”：8 色块（`pe-mixer-block` 26×22）+ 色相/饱和/明度渐变滑杆 + 单色重置按钮 `pe-hsl-reset-color`；继续使用原 `hsl` 8 色域数据与引擎 `apply_hsl`（完全兼容） |
| P3-5 测试 / 走查 | 完成 | 新增 `smoke_test/test_phase3_color_wheels.py` 36 项全通过（identity/normalize、0/90/180/270° 方向性、正负饱和度、三区局部性、offset 全局、灰阶亮度单调、四轮叠加/RGBA/info/极端参数/不修改输入、渲染管线一致、旧 color_grading 兼容、sidecar、批量字段、预设合并、性能）；`test_p3_preset_scale.mjs` 扩展 color_wheels 缩放通过；i18n 448 keys×3；真机 CDP 走查全部通过（四色轮渲染/拖拽=315° 0.8、明度/复位、旧 color_grading 初始化与首次色轮编辑迁移、旧滑杆展开、混色器滑杆与单色重置、sidecar 持久化；无 console 错误）；截图 `D:\lenspilot-release\tmp\phase1_ui\shots\12_editor_color_wheels.png`、`13_editor_color_wheels_legacy.png` |

## Phase 4 清单（已完成，2026-12-17）

| 项 | 状态 | 改动 / 验证 |
|---|---|---|
| P4-1 过时测试修复 + 全量回归 | 完成 | 更新 `test_p0_upgrade.py`（不再硬编码 10 条命令；校验必需命令、0.12 新命令登记、schema/agent_tool 子集）；安全 Python 测试 36 项全部通过（含新三阶段测试、目录/RAW/预览缓存/蒙版/镜头/预设/导出/校准/DNG/基线合并等）；曲线前后端一致性 `node test_curve_parity.mjs | python test_p0_curve_parity.py` 通过（最大偏差 1/255）；JS 测试 `test_batch_fields_js.mjs`(18)、`test_workbench_persist.mjs`(12)、`test_p3_preset_scale.mjs`、`test_python_service.js`(8)、Electron `test_renderer.js`(26)、`test_update_download.js`(29) 通过；`test_command_consistency.py` 0 failure（71 命令）；`_check_i18n_keys.js` 448 keys×3 齐；所有 JS `node --check` 通过；`test_update_download.js`/`test_renderer.js` 需用 electron.exe 运行（非 node），renderer 已用 electron 运行通过 |
| P4-2 版本号 / 更新说明 | 完成 | `electron_app/package.json` 0.12.0；`installer-win-cpu.iss`/`installer-win-gpu.iss` AppVersion/SetupName 0.12.0；`build-win-cpu.bat`/`build-win-gpu.bat` 版本与输出名 0.12.0；`packaging/msix/appx-identity.json` 0.12.0.0；三个 build 脚本添加 0.12 新模块 hidden imports（hdr_merge/image_align/stack_merge/perspective_fix/task_cancel/photo_s.color_wheels）；`packaging/store-assets/listing.md` 更新 v0.12.0 更新说明（中/英）；`docs/0.12.0/CHANGELOG.md` 定为正式版；生成 `D:/lenspilot-release/release-notes-v0.12.0.md`；`publish.py`（v0.12.0/资产名/标题）、`update_site.py`（0.12.0/0.11.0 + 0.12 changelog 条目）、`build-all.bat` 已更新 |
| P4-3 打包与发布 | 完成 | `build-all.bat` 全流程成功（CPU 18:55 / MSIX 18:56 / GPU 19:16）：`LensPilot-Win-CPU-Setup-0.12.0.exe` 345,608,862 B sha256 `a9d05cc1…7bf268`；`LensPilot-Win-GPU-Setup-0.12.0.exe` 1,738,354,530 B sha256 `0564084f…dc6b66e`；`LensPilot_0.12.0.0_x64.msix` 499,902,761 B sha256 `955b54b8…c1c66a8b`（清单版本 0.12.0.0，待 Partner Center 上传）；打包后端 `verify_phase012_bundle.py` 对 CPU（build-resources）与 GPU（win-unpacked）各 18 项全通过（71 命令、HDR/堆栈/透视/色轮产物）；app.asar 含 compose.js/batch-fields.js 且 package.json=0.12.0；源码 commit `1b06ef8` 已 push origin/main；GitHub Release v0.12.0 已发布（CPU+GPU 资产上传并校验 sha256）；官网 `studio-server/public`（version.json/landing/docs/pricing/changelog）已更新并 commit `b06bcdf`、deploy-client 部署 182/182 文件成功，生产 `https://studio.dwphoto.top/version.json` 已返回 0.12.0；GitHub Release 地址 `https://github.com/Dongwu259/lenspilot/releases/tag/v0.12.0`（CPU/GPU 公共下载均 HTTP 200）；MSIX 需在 Partner Center 手动上传（商店分发） |

## 已发现的关键代码事实（继续维护）


- 色轮：`photo_s/color_wheels.py` `apply_color_wheels/normalize_color_wheels`；`edits.color_wheels`；前端 `PhotoEdit._wheels/_legacyColorMode`、`_applyColorStateFromEdits`（_setSliders 统一同步）、`_setWheelState/_resetWheel/_wheelsFromLegacy`；旧 `_grading`/`color_grading` 路径保留；混色器仍写 `edits.hsl`。


- 堆栈：`stack_merge.py`（`stack_photos/preview_stack/_prepare_stack/_write_outputs`）；命令 `stack_photos/stack_preview`；进度事件 `stack_progress`；输出 `path`=JPEG 预览、`tiff_path`=16-bit TIFF、`recipe_path`=`<base>.stack.json`；`median_strip_mode` 标识中值分块；`_MEMORY_BUDGET` 可用环境变量 `LP_STACK_MEMORY_MB` / monkeypatch 测试；默认参考帧为中间帧。合成页 stack 状态在 `ComposePage.stackCandidates/stackMode/_stackBusy` 等。


- 合成/HDR：`hdr_merge.py`（`detect_groups/_merge_detailed/preview_merge`）；命令 `detect_bracket_groups/merge_hdr/merge_hdr_preview/merge_hdr_batch`；进度事件 `hdr_merge_progress{task_id,phase,group,groups,done,total,...}`；取消统一 `task_cancel.py`（`cancel_batch_task` 写共享取消位）；输出 10-bit 量化 TIFF（`round(q10*65535/1023)`）+ JPEG，`path`=JPEG、`tiff_path`=TIFF。
- 对齐：`image_align.py` `estimate_transform` 返回 `{matrix,method,ok,inliers,matches,warning}`，matrix 为 src→ref 3×3；`warp_roi/warp_mask_roi` 用于分块；`rescale_homography(H, src_scale, dst_scale)` 公式 `diag(1/dst)·H·diag(src)`。
- 线性解码：`raw_develop.load_linear(path)`（RAW 原生线性 / 普通图反 sRGB）；`decode_linear` 供 RAW 专用。
- 透视：`perspective_fix.py`；编辑键 `perspective={vertical,horizontal,scale,auto_crop}`；`_MAX_TILT_DEG=25`；管线顺序 rotation/flip→rotate_deg→perspective→crop→pixel；焦距在 `_load_edit_base` 写入 `img.info["lp_focal_mm"]`；前端几何尺寸以 `perspective_metrics` 为准（存 `_geoOutDims/_geoDimsKey`）。
- 合成 UI：`src/js/compose.js` `ComposePage`；`#page-compose`；nav data-page="compose"；`hdr_merge_progress` 监听更新页面进度条；预览用 `merge_hdr_preview`。
- 导航：`#navbar` 右侧控件变多后必须保持 `.nav-tab{white-space:nowrap}` + `.nav-tabs{overflow-x:auto;min-width:0}`（0.12.0 已修，勿回退）。


- 批量应用：`photo-edit.js _batchApply()`；`photo_editor.py handle_batch_apply_edits` 已按 `fields` 白名单过滤；`_BATCH_FIELD_GROUPS` 与 `src/js/batch-fields.js GROUPS` 需同步维护。新增 edit key（`color_wheels` 已在 tone；`perspective` 已在 geometry）时两边都要加。
- Workbench：`lp_workbench_batch_v1`（当前批次）+ `lp_workbench_meta_v1`（ratings/candidates/exportMarks）。
- 快捷导入：`catalog.py _fast_scan/_enrich_root`；`catalog_import_progress` phase=list/enrich/scan/done；fast 同步无 pending 不发 `catalog_import_done`，由命令返回处理；有 pending 由后台线程发事件，前端 `_importCmdPending/_importDoneSeen` 处理竞态。
- 导航：旧 `editor-workspace` 仍保留页面（修图页“全屏修图”进入），旧 `culling` 组已拆；`photo-select` 顶部直达；`交付` 组含 `batch-export/cloud/file-browser`。
- 撤销：全局 `App._undoStack`（20 条）+ `App.undoTo(i)`；编辑器每照片 `_undoStacks/_redoStacks` + 历史工具。
- 测试位置：`D:\lenspilot\smoke_test\`；`_check_i18n_keys.js` 需要在 `D:\lenspilot\electron_app` 目录运行（脚本用相对路径 `src/js`）。

## 下一步（0.12.0 已发布，验收已完成）

1. **独立验收已完成**（2026-12-17）：`docs/0.12.0/ACCEPTANCE_REPORT.md`，226 项 224 PASS / 2 FAIL / 0 SKIP，无商店发布阻断；2 个 FAIL 为登录弹窗无法返回、首启模型下载全屏遮罩不可跳过，另有 Toast 遮挡点击等非阻断体验问题。
2. **0.12.1 补丁开发计划已写入**：`docs/0.12.1/PLAN.md`（F1–F8：登录弹窗关闭、模型下载非阻塞、Toast 穿透/位置、`<html lang>`、开始筛选禁用、本地首启引导与去掉首启模型选择弹窗等），待用户确认/排期实施。
3. **Microsoft Store 0.12.0 更新材料已更新到 `listing.md`**：zh/en 文案（简短说明/完整描述/20 条产品功能/更新说明/关键词）已覆盖 0.12 新功能；**现有 5 张商店截图为 0.11.0 旧界面，需按 listing.md「截图」章节重拍中英各 10 张 1920×1080 PNG**；认证备注已补充本地合成/透视/色轮说明。
4. **宣传片需重制**：现有 88s 成片为 v0.9.2/旧界面；新方案与录屏清单见 `D:\lenspilot-release\promo-video-plan-v3.md`（90s 分镜 + 15s/30s 切片、0.12 新功能镜头、红线和验收清单）。
5. **Partner Center 手动操作**：上传 `D:\lenspilot\package\LensPilot_0.12.0.0_x64.msix`（或修完 F1–F3 后打 0.12.1.0 再上传）、粘贴新文案、替换新截图、提交认证。
6. 可选真机补测：全局拖拽导入、撤销记录面板、批量导出筛选（验收已覆盖）；全景工作流整合进合成页留待后续版本。

## 已知待办 / 注意

- 真机 CDP 已覆盖：合成页（HDR/堆栈）、编辑器透视与四色轮、旧滑杆/混色器；Phase 0 的全局拖拽导入、撤销记录面板、批量导出筛选仍建议发布前再过一遍真机。
- `test_update_download.js` 需用 `electron_app/node_modules/electron/dist/electron.exe` 运行（与 `test_renderer.js` 一样），不是 `node`。
