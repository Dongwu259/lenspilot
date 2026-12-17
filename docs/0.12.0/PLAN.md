# LensPilot 0.12.0 开发总计划（已拍板）

> 更新：2026-12-17。基线：`D:\lenspilot` v0.11.0（Store 9P3Q56PMRHBB 已上架）。
> 本文件是 0.12.0 的唯一需求/方案事实源；进度见同目录 `PROGRESS.md`，更新说明见 `CHANGELOG.md`。
> 所有实现工作在 `D:\lenspilot\electron_app`；`D:\auto_photo_selection` 是 studio-server 工作区，不混改。

## 0. 已拍板的决策（2026-12-17 用户确认）

| 决策项 | 结论 |
|---|---|
| 交互设计 | 全部批准；UI 改动力度采用 **方案 B：工作流收敛** |
| RAW 堆栈 | 采用推荐范围：平均 / 中值 / 最大值（可选最小值）+ 自动对齐，RAW 原生 16-bit 线性输入 |
| HDR | **只需要 10-bit**（不做 32-bit/线性 DNG；输出 10-bit 级别精度） |
| 透视校准 | v1 做自动校准（自动垂直 + 垂直/水平/旋转/缩放滑杆 + 自动裁边） |
| 色轮 | 升级现有颜色分级/HSL 为色轮+混色器，**保留旧滑杆**与旧数据兼容 |
| 默认导入 | 只导入素材库，不自动进入修图/批次 |
| 发布 | 全部功能完成 + 本地测试通过后，直接发大版本 **0.12.0**；更新内容用 Markdown 文件说明 |
| 问题清单 | 交互报告第三节全部 13 项 + 用户新意见 1–4 全部修复 |
| 过程要求 | 所有计划和内容先落本地文件，分步完成，随时可应对上下文压缩（本目录三份文件） |

## 1. 用户新意见（2026-12-17，全部纳入 Phase 0）

1. **修图接力新增拷卡文件夹直达选项**：不经过 AI 选片，从拷卡目标文件夹（或拷卡页）直接进入修图；拷卡目标未设置时允许当场选目录。
2. **导航发现性**：“选片 / 云端文件 / 照片编辑”不能都藏在“选片”下拉里。按 B 方案：顶部导航收敛为 **首页 | 素材库 | 修图 | 合成 | 交付 | AI ▾ | 设置**；“修图”成为顶级入口（Phase 0 先做基础调整，后续阶段完成合并）。
3. **临时导出 + 修图页标记**：
   - 修图过程中可单张/多张临时导出（不依赖批量导出页清单）；
   - 修图页/编辑器增加“标记导出”按钮，被标记照片自动出现在“批量导出”页面；
   - 批量导出页支持“加入已标记照片”，并支持按星级筛选（≥N 星）与仅看标记。
4. **修图信息批量处理 / 复制粘贴 / 撤销审计**：
   - 检查已有修图信息的批量应用、复制/粘贴、选择性字段复制；
   - 检查撤销是否覆盖所有操作，补上缺失的 undo；
   - 增加**可见的撤销记录**（全局可撤销历史面板 + 编辑器已有历史面板）。

## 2. 现状核对结论（v0.11.0）

| 需求/问题 | 现状 | 差距 |
|---|---|---|
| HDR 包围曝光 | `photo_merge.py:41` + `photo_s/hdr.py:32`，Mertens 融合 + AlignMTB（仅整数平移），2–7 张，输出 `_hdr.jpg`；照片编辑页有按钮 | 不读 RAW、无旋转/视差对齐、无去鬼影、无自动分组、无 10-bit/16-bit 输出、无进度/取消/批量 |
| RAW 堆栈 | 没有。DAM 的“RAW+JPEG 堆叠”只是同 stem 配对 | 需要全新 `stack_merge.py` |
| 色轮混色器 | `color_grading` 三区滑杆 + 8 色域 HSL；`apply_color_grading` 在 HSV 中做色相归拢 | 无色轮 UI、无 Lift/Gamma/Gain/Offset、无 OKLab/线性域算法 |
| 透视/镜头校准 | `optics_fix.py` 畸变/色差/暗角；`dng_lens.py` DNG 档案；`rotate_deg` / 自动扶正 | 无透视变换、无自动垂直、无自动裁边 |
| 批量应用参数 | `photo-edit.js:4529 _batchApply` 全量发送 `_readEdits()`；`photo_editor.py:359 handle_batch_apply_edits` 整份合并 | **会泄漏 crop/spots/redeye/masks/auto_tone 到其他照片** |
| 工作台持久化 | `workbench.js` 只持久化 ratings/candidates | 照片集/选择/活动照片重启丢失 |
| 目录 ↔ 工作台 | 两套选中；目录“在编辑器打开”只开单张，不传目录列表/选择 | 批量作用域可能与预期不符，存在旧选择残留 |
| 导入 | `catalog_add_root` 同步扫描+元数据；`list_images_in_folder` 另一条路径；单目录对话框；无拖拽 | 大目录导入阻塞、双份清单、不能拖拽/多选/最近 |
| 照片编辑网格 | `render()` 全量 innerHTML；缩略图 30 张/批串行 | 大文件夹卡顿 |
| 批量 AI | 仅目录页“整批 AI 定调” | 修图页/编辑器无法直接批量 AI 定调 |
| 导出入口 | 目录/照片编辑/批量导出页/云端 4 处 | 无临时导出、无导出标记、无星级筛选 |
| 撤销 | 全局 `App.pushUndo` 只有 toast 5 秒 + Ctrl+Z，无可见历史；`pasteEdits`、目录批量元数据等未接入 | 不满足可见记录与全覆盖 |

## 3. 目标交互设计（方案 B：工作流收敛，已批准）

### 3.1 顶部导航

`首页 | 素材库 | 修图 | 合成 | 交付 | AI ▾ | 设置`

- 顶部常驻：`导入 ▾`、`当前批次 N/M ▾`、`撤销记录`、活动中心、命令面板。
- 拍摄能力（SD 拷卡 / 联机拍摄）收进 `导入 ▾` 与素材库快捷入口。
- 旧页面 `file-browser`（本地部分已废弃，仅云端）并入交付/云端相册；`editor-workspace` 与 `修图` 合并；旧 page id 保留别名重定向，测试可逐步迁移。

### 3.2 新交互流程图

```
[导入 ▾ / 拖拽文件夹]
      │（默认只导入素材库；两阶段：先出网格，后台补 EXIF/XMP）
      ▼
素材库（目录页）
  ├─ 即时网格，筛选/搜索/星级/关键词/收藏
  ├─ 多选 → 操作条：加入当前批次并修图 | 合成… | AI选片 | 导出…
  └─ 双击 → 修图（单张模式，胶片带 = 当前批次）
      （拷卡完成/拷卡页另增：直接进入修图，不经过选片）

修图（合并 照片编辑 + 编辑工作区 + 编辑器浮层）
  ├─ 左：当前批次面板（网格/胶片带/筛选） 中：画布或网格 右：工具面板
  ├─ 网格模式（批量）：
  │    作用域条：「已选 N / 共 M」 全选可见 / 取消 / 反选
  │    批量操作：预设▾(自适应) | AI定调 | 复制字段▾ | 导出 | 标记导出
  │    “复制字段”弹层：☑ 调色  ☐ 几何  ☐ 透视与镜头  ☐ 蒙版  ☐ 污点/红眼
  │    默认只勾调色；crop/spots/redeye/masks/auto_tone 绝不隐式复制
  ├─ 单张模式（画布）：
  │    工具条：调色 | 几何 | 局部 | 修复 | 历史 | 版本
  │    顶部：自动 | AI修图 | 对比 | 标记导出 | 导出当前 | 批量应用▾ | 重置
  │    调色：色轮(2×2 四轮) + 混色器(HSL 8色) + 旧滑杆兼容 + 预设墙 + 示波器
  │    几何：裁剪/水平校正/垂直透视/水平透视/自动垂直/自动裁边 + 镜头校正
  └─ 当前批次持久化，重启恢复

合成（新工作区）
  ├─ 标签：包围曝光 HDR | RAW 堆栈 | 全景拼接
  ├─ ① 添加素材（当前批次/素材库/文件夹/拖拽）
  ├─ ② 自动识别分组（HDR：时间+EV+画面相似度；堆栈：时间/文件夹）
  ├─ ③ 参数（对齐/去鬼影；平均/中值/最大值/对齐；输出格式 10-bit HDR / 16-bit TIFF / JPEG）
  ├─ ④ 预览 → 开始（队列进度/取消） → 结果进入当前批次/素材库 → 可选打开修图

交付（批量导出 + 云端交付）
  ├─ 批量导出：来源=工作台/选文件/选文件夹/已标记照片；筛选=仅标记/星级≥N
  │            格式/尺寸/色彩/水印；临时导出单张/多张复用同一弹窗
  └─ 云端上传/相册交付（需登录）

AI ▾：AI助手 / 数字员工 / 自动化
设置
```

### 3.3 编辑器工具分组

- **调色**：基础（曝光/对比/饱和度/色温/色调/阴影/高光/清晰度/纹理/去雾/自然饱和/锐度/降噪/自动项）、色阶/曲线、HSL → 混色器、颜色分级 → 四轮色轮（保留旧三区滑杆入口）、校准、暗角/颗粒、PhotoS（白平衡/LUT/LOG/黑白/复古/sRGB/自动扶正）、预设墙、示波器。
- **几何**：裁剪、旋转/翻转、水平校正、垂直/水平透视、自动垂直、自动裁边、镜头校正（畸变/色差/暗角/DNG 镜头档案）。
- **局部**：蒙版（渐变/径向/笔刷/亮度/颜色/天空/主体/背景）。
- **修复**：污点修复/仿制/红眼。
- **历史 / 版本**：保留持久历史与命名版本。
- 标记导出、导出当前、批量应用（带字段选择）位于顶部动作条。

## 4. 四项新功能规格（已拍板）

### 4.1 HDR 包围曝光（10-bit，自动对齐 + 去鬼影）

- 新增 `python_backend/image_align.py`（共享对齐）、`python_backend/hdr_merge.py`、扩展 `raw_develop.py` 线性 RAW 解码。
- 输入：JPEG/PNG/TIFF/RAW（rawpy 16-bit，camera WB，no_auto_bright，按 EXIF 方向转正），按 EXIF 快门/光圈/ISO 计算 EV 排序；缺 EXIF 用亮度估算。
- 对齐：降采样灰度+CLAHE → AKAZE/ORB/SIFT + ratio test + RANSAC 相似变换（必要时单应）→ 全分辨率 warp + 有效 mask；失败回退 AlignMTB 并明确警告。
- 去鬼影：以中间曝光为参考，按 EV 归一后检测局部差异，降低不一致像素权重；提供强度参数。
- 融合输出：**10-bit/通道**（内部 float 合成后量化 10-bit；交付用 16-bit TIFF 容器/10-bit 输出，UI 明确标 10-bit；不做 32-bit/DNG），可另存 JPEG 预览；命名 `<stem>_hdr`，绝不覆盖；保留参考帧 EXIF。
- 自动分组：拍摄时间窗（2–3s）+ 同相机 + 画面结构相似度 + 至少 2 个不同 EV（≥0.7EV）；缺 EXIF 用文件名 EV token 兜底；UI 可手动拆分/合并组；一键“合并全部组”。
- 命令：`detect_bracket_groups`、`merge_hdr`（向后兼容旧参数 + 新参数）、`merge_hdr_batch`（进度/取消）；登记白名单/longCmds/命令一致性测试。
- 验收：手持 3–5 张（位移+旋转）对齐无重影；去鬼影可开关对比；自动分组准确；RAW 可合成；输出 10-bit；UI 合成工作区可完成一键流程。

### 4.2 RAW 照片堆栈

- 新增 `python_backend/stack_merge.py`，复用 `image_align.py` + `raw_develop.decode_linear()`。
- 模式：`average`（降噪/长曝光）、`median`（去移动物/降噪）、`maximum`（星轨/光绘）、`minimum`（可选）；星轨模式默认不对齐；其他默认对齐。
- 解码：RAW 原生 16-bit 线性（camera WB、no_auto_bright），JPEG 反 gamma 线性；尺寸/相机不一致拒绝；曝光差 >0.3EV 警告并可选归一。
- 内存：平均/最大/最小流式累加；中值按预算内存栈或水平分块；上限默认 64 帧；支持取消。
- 输出：16-bit TIFF + JPEG 预览，`<stem>_stack`，保留首帧 EXIF；可选存 `.stack.json` 配方（P2）。
- 命令：`stack_photos`、`stack_preview`；进度/取消；登记白名单/longCmds。
- 验收：合成帧测试均值降噪、中值去物、最大值轨迹、对齐误差、分块一致性、16-bit 读取、取消；20 张 24MP RAW 内存 <4GB。

### 4.3 色轮混色器（升级现有 HSL，保留旧滑杆）

- 新增 edit key `color_wheels`：`shadows/midtones/highlights/offset` 每项 `[hue, sat, lum]`；旧 `color_grading` 保留语义不变。
- 引擎 `photo_s/color_wheels.py`：sRGB→线性→OKLab，按亮度软分区 mask，a/b 平面加色度、L 做亮度；offset 全图；色域裁剪；identity 严格返回原图；1024px 预览目标 <200ms。
- 兼容：仅有旧 `color_grading` 时色轮 UI 由旧值初始化；首次色轮编辑写 `color_wheels` 并清旧 key；旧预设/LR XMP 走旧路径渲染；`_PRESET_KEEP_TARGET` 不含 look key。
- 混色器：沿用 `hsl` 8 色域；UI 升级为 8 色块 + 色相/饱和/明度渐变滑杆 + 单色重置。
- UI：2×2 四色轮（暗部/中间调/亮部/全局），角度=色相、半径=饱和，下方亮度滑杆；双击复位；保留旧三向滑杆入口（折叠区/切换）。
- 验收：identity/方向性/亮度单调/offset/旧预设兼容/强度缩放/预览导出一致/性能/UI 拖动截图。

### 4.4 透视与镜头校准（v1 自动校准）

- 新增 `python_backend/perspective_fix.py`，edit key `perspective: {vertical, horizontal, scale, auto_crop}`；旋转复用 `rotate_deg`。
- 模型：EXIF 焦距（缺失默认 28mm）→ K；vertical→pitch、horizontal→yaw，与 roll 合成 R；`H = K R⁻¹ K⁻¹`；`warpPerspective`。
- 自动裁边：低分辨率有效 mask 求最大内接轴对齐矩形，映射回全分辨率，无黑边；`scale` 可微调；关闭则保留全画面并明示。
- 自动垂直：长边 ~1000px 灰度 + LSD/Canny+Hough；近竖直长线段 → RANSAC 消失点（≥3 强线、内点≥60%、残差<0.5°）；水平线估 roll；输出建议值供按钮应用；失败提示。
- 管线顺序：rotation/flip → rotate_deg → perspective(warp+auto_crop) → crop → 像素段。同步 `_PRESET_GEOMETRY_KEYS`、`_MASK_DECODER_KEYS`、`_PRESET_KEEP_TARGET`、tile/preview/缩略图缩放。
- UI：几何工具面板（裁剪/水平/垂直/水平透视/自动垂直/自动裁边 + 镜头校正），引导网格覆盖层。
- 验收：合成梯形建筑图自动垂直残差达标；无黑边；预览/导出/蒙版/裁剪坐标一致；撤销/重置；命令一致性与 i18n。

## 5. 问题清单（全部修复）与落点

| # | 问题 | 修复方案 | 阶段 |
|---|---|---|---|
| 1 | 批量应用泄漏单张参数 | 前后端字段分组；默认只复制调色；复制字段弹层；后端支持 fields 过滤并防护 | Phase 0 |
| 2 | “批量应用”文案/实现不一致 | 统一为“应用到已选 N 张”，title 同步；无选择时提示 | Phase 0 |
| 3 | 工作台不持久化 | `workbench.js` 持久化当前批次（photos/selection/active/source/suggested），重启恢复 | Phase 0 |
| 4 | 目录与工作台脱节/旧选择残留 | 目录“加入批次并修图”传完整列表+选择；从目录/双击打开编辑器传当前列表+选择并 setPhotos；统一选择 | Phase 0 |
| 5 | 预设无法传播镜头/透视/字段选择 | 复制字段选择器 + 批量预设保留目标几何但可从字段弹层单独复制；新增键加入 keep-target | Phase 0 / 1 |
| 6 | 导入两套路径/阻塞/单目录/无拖拽 | 快捷导入：多选目录、拖拽、两阶段（先列表后后台 EXIF/XMP）、最近目录；默认只导入素材库 | Phase 0 |
| 7 | 个人星级两套 | Workbench 星级与目录同步双向（目录改星→工作台；工作台改星批量回写 catalog_set_meta，路径匹配目录时）；文档说明 | Phase 0 |
| 8 | 批量 AI 入口分散 | 修图页/编辑器批量工具条加“AI 定调”；目录保留；共用 batch_auto_tone + 撤销 | Phase 0 |
| 9 | 修图网格大列表卡顿 | 修图页分页/加载更多 + 缩略图并发限流；目录已有分页 | Phase 0 |
| 10 | 导出入口 4 处/清单重复 | 临时导出（单张/多张）、标记导出、批量导出页支持标记/星级筛选；统一走 BatchExport 弹窗 | Phase 0 |
| 11 | 启动页缺修图 | `setting-start-page` 增加修图/批量导出等选项 | Phase 0 |
| 12 | 照片编辑 vs 编辑工作区重复 | B 方案合并为“修图”；旧 page id 别名重定向 | Phase 0 基础 / Phase 4 清理 |
| 13 | 导航命名/发现性 | 顶部导航改：素材库/修图/合成/交付；选片下拉改名或拆分；导入收进 导入▾ | Phase 0 基础 / 后续完善 |
| 新1 | 拷卡文件夹直达修图 | 照片编辑页“从拷卡目录接力”无路径时选目录；拷卡页新增“直接进入修图”按钮 | Phase 0 |
| 新2 | 编辑导出难发现 | 修图成为顶级导航；交付/导出独立入口；旧“选片”下拉调整 | Phase 0 |
| 新3 | 临时导出 + 标记 + 星级筛选 | 编辑器“标记导出/导出当前”；网格标记按钮；Workbench.exportMarks 持久化；批量导出页“加入已标记”+仅标记/星级筛选 | Phase 0 |
| 新4 | 复制粘贴/撤销全覆盖/可见记录 | 粘贴编辑加字段选择+撤销；目录批量元数据/重命名等接入撤销；顶部“撤销记录”面板（可撤销到任意条）；编辑器历史面板保留 | Phase 0 |

## 6. 开发阶段

### Phase 0 — 现有功能修复 + 工作流地基（先做）
- P0-1 批量字段泄漏修复 + 复制/粘贴字段选择 + 粘贴撤销
- P0-2 Workbench 当前批次持久化 + 目录/编辑器/拷卡接力选择统一（含拷卡直达修图）
- P0-3 快捷导入（多选/拖拽/两阶段/最近/默认只进素材库）
- P0-4 临时导出 + 导出标记 + 批量导出页标记/星级筛选 + 批量 AI 定调入口
- P0-5 撤销审计：补齐遗漏操作，增加可见“撤销记录”面板
- P0-6 修图页网格分页/缩略图并发；启动页选项；导航基础调整（修图顶级入口等）
- P0-7 测试与 i18n：Python smoke + 命令一致性 + `_check_i18n_keys.js` + 新测试

### Phase 1 — 合成基础 + HDR(10-bit) + 透视校准
- 共享 `image_align.py` + RAW 线性解码；`hdr_merge.py`（对齐/去鬼影/自动分组/10-bit/批量）；`perspective_fix.py`（自动垂直/自动裁边/UI）；“合成”工作区 HDR 标签；几何工具面板整合。

### Phase 2 — RAW 堆栈
- `stack_merge.py` + 合成页“RAW 堆栈”标签 + 16-bit TIFF/JPEG + 分块内存 + 进度/取消。

### Phase 3 — 色轮混色器
- `photo_s/color_wheels.py` + 四色轮 UI + 混色器 UI + 旧滑杆/旧预设兼容 + 迁移。

### Phase 4 — 收尾 + 0.12.0 发布
- 清理旧页面别名、全量回归、版本号 `0.12.0`、更新 `CHANGELOG.md`、打包/商店/官网（按用户指令：本地测试通过后直接大版本发布）。

## 7. 关键文件与验证命令

- 后端：`python_backend/{photo_editor.py,editor_render.py,photo_merge.py,raw_develop.py,catalog.py,catalog_db.py,service.py}`；新增 `image_align.py,hdr_merge.py,stack_merge.py,perspective_fix.py,photo_s/color_wheels.py,photo_s/perspective_fix.py`。
- 前端：`src/js/{workbench.js,photo-edit.js,photo-edit-page.js,catalog.js,batch-export.js,photo-select.js,copy-card.js,app.js,activity-center.js,batch-fields.js(新),..}`；`src/index.html`,`src/css/style.css`；`src/js/i18n-data-{zh,en,ja}.js`。
- Electron：`main.js`（IPC select-folders / dropped paths）、`preload.js`（webUtils.getPathForFile）、`python_service.js`（longCmds）。
- 测试：仓库根 `smoke_test/`（Python 测试与 `test_command_consistency.py`、`_check_i18n_keys.js`、`test_batch_export.py`、`test_catalog.py` 等）；新测试随功能加入同目录。
- 常用验证（在 `D:\lenspilot` 下）：
  - `python smoke_test/test_command_consistency.py`
  - `node smoke_test/_check_i18n_keys.js`
  - `python smoke_test/test_catalog.py`、`python smoke_test/test_batch_export.py` 等
  - 相关新增单测（见 PROGRESS.md 每步记录）
- 约束：不删除/不移动用户照片；导出绝不覆盖同名文件；新命令必须同步 `@command`、`main.js ALLOWED_COMMANDS`、`python_service.js longCmds`、i18n 三语；不将 Store 测试账号/密钥/SMTP 授权码写入仓库；保持既有测试通过。

## 8. 风险

- 对齐：视差/风动/水面/大角度移动超出模型能力 → 明确警告与回退。
- RAW 堆栈内存：必须流式/分块并实测 Windows 打包环境。
- 透视与既有编辑：crop/spots/masks/tile/preview/缩略图坐标一致性需逐项测试；旧 sidecar 无 perspective 键默认不变。
- 色轮性能与 gamut：1024px 预览预算；旧预设兼容测试。
- UI 收敛回归：分阶段、旧 page id 别名、i18n 全量 key 检查。
