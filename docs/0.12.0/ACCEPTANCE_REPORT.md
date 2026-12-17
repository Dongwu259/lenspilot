# LensPilot 0.12.0 Windows 打包版 独立交互验收报告

- 报告日期：2026-12-17
- 验收角色：独立验收测试代理（以「第一次安装并使用 LensPilot 0.12.0 的普通用户」视角）
- 被测应用：`D:\lenspilot\package\win-unpacked\LensPilot.exe`（GPU 发行包，商店/安装包同源；`window.api.getVersion()` = `0.12.0`；`resources\build-id.json` = `5da72fa986e12f52`）
- 运行环境：Windows 10.0.26200 x64；窗口 1200×800；Node v24.15.0；Python 3.13.2 / Pillow 12.2.0
- 独立数据目录：`D:\lenspilot-release\tmp\acceptance-0.12\userdata`（首次启动前清空，模拟全新安装；二次启动复用）
- 调试通道：独立 CDP 端口 `9651`（`--remote-debugging-port=9651`）；只操控本次启动的进程树
- 测试素材：`D:\lenspilot-release\tmp\acceptance-0.12\素材 验收 #1\`（路径含中文/空格/`#`）
  - 根目录：`building.jpg`(748×578)、`color_test.jpg`(1600×1067，Pillow 生成)、`hdr_0/1/2.jpg`(540×360)
  - 子目录 `stack\`：`stack_0..4.jpg`(420×300)；共 10 张
- 测试脚本：`D:\lenspilot-release\tmp\acceptance-0.12\`（`cdp.js`、`stage1.js`…`stage7.js`、`fs_dialog_set.ps1`、`run-all.ps1`）
- 截图/裁剪对比/日志/导出：`shots\`(99 张)、`clips\`、`logs\`、`export-out\`
- 干净全量回归时间：2026-12-17 20:17:14 – 20:22:09（UTC+8；日志为 UTC 12:17–12:22）
- 约束遵守：未修改 `D:\lenspilot` 源码、未提交 git、未使用 `D:\auto_photo_selection` 的真实用户照片、未登录账号、未做云端上传、未删除用户磁盘文件（仅清理本验收临时目录内自己生成的测试产物）

---

## 1. 最终结论

**总体结果：224 PASS / 2 FAIL / 0 SKIP（共 226 个检查项，7 个阶段）；console 未捕获错误 0，浏览器 Log error 0，raw i18n key 泄漏 0。**

- **是否存在「商店发布阻断」：无。**
  - 无崩溃/卡死/白屏；无核心功能不可用；无按钮无响应到无法继续；无输出文件缺失/损坏；无英文 raw key；无 console 报错；无数据损坏。
  - 首次启动、导入、素材库、修图（含透视/色轮/混色器）、批量粘贴与导出、HDR、RAW 堆栈、交付/云端提示、AI 页面空状态、设置、命令面板、工作台、重启持久化均实测通过；HDR/堆栈/导出文件均用 Pillow 校验可正常打开且位深/尺寸/配方符合预期。
- **2 个 FAIL 均为非阻断的用户体验缺陷（不是功能阻断）：**
  1. 登录/注册弹窗没有「跳过/返回/关闭」入口，Esc 与点击遮罩均无效，只能点窗口 ✕ 退出整个应用（4.6）。
  2. 首次启动取消模型版本选择后，「首次使用，正在下载 AI 模型」全屏模态框不可取消/跳过，下载期间（本机 45MB 用时约 5.7s）整个界面被遮罩挡住（1.4e）。
- **另发现 1 个高优先级非阻断 UI 问题（测试日志中复现，未单列为检查项）：**
  3. 右上角 Toast（提示条）会覆盖并拦截窗口右上角关闭按钮、顶部操作区以及编辑器右上按钮（约 4–5 秒），期间点击「关闭/保存/导出」等会被 toast 容器吃掉。
- **最终建议：建议上传微软商店（无阻断）。** 上述 3 项建议在上传前或发布后首个补丁尽快修复（尤其登录弹窗无法返回与 Toast 遮挡窗口关闭按钮，容易在商店首评中被用户感知）。其余为轻微问题（见 §4）。

---

## 2. 验收方式与 Computer Use 限制说明

- ZCode Computer Use 仅有浏览器标签页后端，无法直接操控 Electron 原生窗口/原生文件框。本验收通过 Electron Chromium CDP 作为等价手段：
  - 全程使用 `Input.dispatchMouseEvent` / `Input.dispatchKeyEvent` / `Input.insertText` / `Input.dispatchDragEvent` 在真实可见控件上点击、拖拽、滚轮/键盘输入、拖入真实文件夹路径；`Page.captureScreenshot` 截图；`Runtime.evaluate` 仅做只读状态检查/读取文本/几何定位/断言。
  - 未调用 `ComposePage.addPaths`、`PhotoEdit._setTool`、`App.setPage` 等内部方法代替用户操作；页面切换均点击顶部导航/下拉菜单/按钮，打开编辑器均单击/双击卡片，确认框/关闭/撤销/导出均真实点击控件。
  - `Runtime.enable` + `Log.enable` 捕获未捕获异常、`console.error` 与浏览器级错误日志。
- **原生 Windows 对话框限制与替代方式（如实记录，未伪造点击）：**
  - 全局导入：使用 CDP `Input.dispatchDragEvent` 拖入真实文件夹路径 `...\素材 验收 #1`，触发了全局拖拽遮罩与真实 HTML5 drop 导入（等价于从资源管理器拖入文件夹）。
  - 批量导出目标文件夹：原生「选择文件夹」对话框由 PowerShell UIA/Win32 助手 `fs_dialog_set.ps1` 设置路径并点击「选择文件夹」按钮（日志：`DIALOG_FOUND name=选择文件夹 · VALUE_SET_WIN32 · BUTTON_CLICK_POSTED`），随后弹窗 `#pex-dest` 回填正确、真实点击「开始导出」完成导出。不是 CDP 点击原生对话框。
  - 合成页「选择照片/选择文件夹」、修图页「选取照片/文件夹」、选片页「浏览…」原生对话框未自动化；这些场景改用「当前批次」、素材库多选「加入批次并修图」、全局拖拽导入等真实 UI 路径覆盖。
- **未执行/未覆盖（避免误报通过）：**
  - 未登录账号、未做云上传/云备份/云端文件浏览/账号设置（按要求）；云端/云端文件仅验证未登录提示与布局。
  - AI 助手仅验证无 Key/模型待下载状态与空状态文案；未配置 API Key、未下载 Qwen3-VL、未进行对话。
  - AI 选片未实际执行评分（未选文件夹；仅验证模型加载状态、空状态与未选文件夹提示）。
  - 首次引导中的「试评文件夹」未执行（在设置页走完 3 步并跳过）；本地模式首次启动不自动弹引导（见 §4 说明）。
  - 离线/慢网下首次模型下载失败后的恢复路径未测。

---

## 3. 分阶段 PASS/FAIL 统计

| 阶段 | 覆盖范围 | 检查项 | PASS | FAIL | SKIP | console 错误 | raw i18n |
|---|---|---:|---:|---:|---:|---:|---:|
| stage1 | 首次冷启动/模型选择与下载/首页/顶部导航全量/设置/新手引导/命令面板/登录注册/关闭 | 81 | 79 | 2 | 0 | 0 | 0 |
| stage2 | 全局拖拽导入/素材库元数据/搜索筛选/双击打开编辑器 | 25 | 25 | 0 | 0 | 0 | 0 |
| stage3 | 修图页与编辑器/滑杆/预设/复制/撤销重做/历史/裁剪/透视校准/四色轮/混色器/sidecar | 35 | 35 | 0 | 0 | 0 | 0 |
| stage4 | 复制/粘贴字段弹层/撤销记录/标记导出/批量导出筛选/导出弹窗/原生框/导出文件校验 | 24 | 24 | 0 | 0 | 0 | 0 |
| stage5 | 合成 HDR（分组/预览/进度/合成/产物）+ RAW 堆栈（模式/预览/进度/合成/产物） | 29 | 29 | 0 | 0 | 0 | 0 |
| stage6 | 选片/云端/云端文件/AI助手/数字员工/自动化/设置/命令面板/工作台芯片 | 19 | 19 | 0 | 0 | 0 | 0 |
| stage7 | 同 userdata 二次启动/启动页/工作台/评分/标记/元数据/编辑/sidecar/正常退出 | 13 | 13 | 0 | 0 | 0 | 0 |
| **合计** | | **226** | **224** | **2** | **0** | **0** | **0** |

原始逐项结果：`D:\lenspilot-release\tmp\acceptance-0.12\logs\all-results.json`（及各 `results-stageN.json`、`stageN.out.txt`）。
两次 FAIL：

| 编号 | 检查项 | 结果 | 说明 |
|---|---|---|---|
| 1.4e | 模型下载模态框可跳过/取消（不阻塞首次使用） | **FAIL** | 遮罩内可点击按钮数 0；下载期间全屏遮罩阻挡导航与关闭。本次 45MB 用时 5.7s 完成并加载 `resnet18 (onnx)` CPU，属非阻断 UX 问题 |
| 4.6 | 登录/注册弹窗可不登录关闭并返回应用（跳过/关闭/返回按钮或 Esc） | **FAIL** | 仅窗口控制「最小化/关闭」；Esc 后仍打开、点遮罩后仍打开；点 ✕ 会关闭整个应用；无返回/跳过入口 |

---

## 4. 逐项验收结果（按验收范围 1–9）

### 1) 首次启动与引导 —— PASS（含 2 个非阻断 UX FAIL）

- 冷启动（空 userdata）：CDP 目标 436ms 出现；后端 2.88s 就绪，状态「已连接」；版本 `0.12.0`；默认落在首页，无白屏/卡死/崩溃（1.1–1.4）。
- 首次启动约 2s 后自动弹出「选择 AI 模型版本」模态框（ONNX Runtime CPU ≈45MB / PyTorch GPU ≈130MB），中文文案清晰无 raw key；点「取消」可关闭并默认 CPU（1.4a–1.4c，截图 `shots\01_first_launch_model_picker.png`）。
  - 取消后进入「首次使用，正在下载 AI 模型」全屏进度模态框（`#model-dl-modal`），显示 0→44MB 进度；本次 5.7s 完成，模型 `resnet18 (onnx)` / CPU 加载成功（1.4d，截图 `shots\01c_model_download_modal.png`、`shots\01d_first_launch_home_after_model.png`）。
  - **FAIL 1.4e**：该下载模态框内可点击按钮数 0，不能取消/跳过/最小化，下载中全屏遮罩阻止一切导航与关闭。慢网络下首启会被长时间阻塞。**复现**：清空 userdata → 启动 → 模型选择框点「取消」→ 观察全屏下载遮罩内无任何按钮、点击导航无响应 → 等下载完成后自动进入可用状态。
- 首次启动未登录直接进入本地模式（有顶部「登录」入口，无阻塞登录/协议弹窗）；首页 Hero/8 个快捷卡片/9 个顶部导航文案完整、中文渲染正确、无横向溢出/导航换行（1.5–1.7，截图 `shots\01d_first_launch_home_after_model.png`）。
- 无 raw i18n key；无 console 错误（1.8–1.9）。
- 欢迎/引导/协议：
  - 本地模式首次启动**没有**欢迎页或协议弹窗；「新手引导」按代码设计仅在登录后自动出现（1.6 与代码注释一致）。
  - 通过设置页「新手引导 → 重新打开」真实按钮验证向导：3 步（拷卡目录 → 模型后端 → 试评文件夹）文案清晰、可前进、可「跳过」关闭并写入 `onboarding_done=1`（3.6–3.10，截图 `shots\18_onboarding_step1.png`、`19_onboarding_step2.png`、`20_onboarding_step3.png`）。
  - 登录/注册弹窗：登录表单（邮箱/手机/密码/忘记密码）与注册页（用户协议、隐私政策链接、同意勾选）文案清晰，空提交提示「请输入邮箱」（4.1–4.5，截图 `shots\24_login_overlay.png`、`25_register_overlay.png`、`26_login_validation.png`）。
  - **FAIL 4.6**：登录/注册弹窗无「跳过/返回/关闭」按钮；Esc、点击遮罩均无效；顶部仅有窗口控制（最小化/✕），点 ✕ 直接退出应用。**复现**：首页点右上「登录」→ 按 Esc / 点遮罩 / 找返回按钮 → 均无法回到应用 → 只能点右上 ✕ 退出重开。建议增加「稍后再说/返回」按钮并支持 Esc/遮罩关闭。
- 退出：正常点击窗口 ✕ 退出码 0（5.2）。

### 2) 顶部导航全量 —— PASS

- 逐一点击 9 个顶级导航与 3 个下拉分组、共 14 个页面入口，全部成功打开、无白屏、无新增 console 错误、无 raw i18n key：
  - 首页 / 素材库 / 修图 / 合成 / 选片 / 设置
  - 拍摄 ▾ → 联机拍摄、拷卡（下拉子项顺序：联机拍摄、拷卡）
  - 交付 ▾ → 批量导出、云端、云端文件
  - AI智能 ▾ → AI助手、数字员工、自动化
- 每个页面均有截图（`shots\02_nav_home.png`…`15_nav_automation.png`、`02_subnav_*.png`）。
- 空/未登录状态清晰：
  - 云端：锁定层「登录后可使用云端备份与交付」+「请先登录账号」+ 上传按钮禁用（2c，`shots\11b_cloud_not_logged_in.png`）。
  - 云端文件：锁定层「登录后可浏览云端文件与相册」（2d，`shots\12b_cloud_files_not_logged_in.png`）。
  - 修图/合成/导出/选片等空状态均有中文引导（`shots\03_nav_catalog_empty.png`、`04_nav_photo_edit_empty.png`、`05_nav_compose_empty.png`、`06_nav_photo_select.png`、`10_nav_batch_export.png`）。
  - 拍摄/联机拍摄：无相机时界面正常（未接相机/未执行实拍，页面可打开、布局无溢出，`shots\08_nav_copy_card.png`、`09_nav_tethered.png`）。

### 3) 导入与素材库 —— PASS（25/25）

- **全局拖拽导入**：CDP 拖入真实文件夹 `...\素材 验收 #1` 时出现全局遮罩「释放以导入文件夹到素材库 · 仅导入素材库，不会自动进入修图；支持同时拖入多个文件夹」（1.1，`shots\30_global_drop_overlay.png`）；释放后自动跳转素材库并导入 10 张（含子目录 `stack\` 5 张），toast「已加入素材库 10 张（10 张后台读取元数据）」（1.2–1.3，`shots\31_catalog_imported.png`）。
  - 说明（如实记录）：10 张均为本地小图，导入在毫秒级完成，`cat-import-bar` 两阶段进度条的中间态未被轮询捕获；toast 已体现后台补全阶段，缩略图 10/10 加载成功（1.4–1.5）。
- 选中 `building.jpg`：检查器显示文件名、拍摄日期、分辨率 748×578、大小 31.0KB；卡片选中态正确（2.1，`shots\32_catalog_selected.png`）。
- 元数据：
  - 打 3 星 → 卡片显示 ★★★，`Catalog.items` rating=3（2.2）。
  - 色标红色 → 卡片出现红点、检查器红色高亮（2.3）。
  - 旗标「已选」→ 卡片对勾旗标（2.4）。
  - 关键词「验收关键词」回车 → 生成标签、输入框清空（2.5，`shots\33_catalog_metadata.png`）。
- 搜索/筛选：
  - 搜索 `hdr` → 3 张 hdr；搜索关键词「验收关键词」→ 仅 `building.jpg`；清空恢复 10 张（3.1–3.3）。
  - 星级筛选 ★3+ → 仅 `building.jpg`；色标筛选「红」→ 仅 `building.jpg`；旗标筛选「已选」→ 仅 `building.jpg`；恢复后 10 张（3.4–3.6，`shots\34_catalog_filtered.png`）。
- 双击 `building.jpg` 卡片打开编辑器：预览 748×578 加载成功，胶片带 10 张且选中 `building.jpg`（✓/★3），无 raw key/console 错误；关闭后返回素材库，工作台芯片显示「工作台 10 · 已选 1」（4.1–4.5，`shots\35_editor_open_from_catalog.png`、`36_catalog_after_edit_close.png`）。
- 全程 console 错误 0（5.1）。

### 4) 修图工作流 —— PASS（35/35）

- 修图页：10 张网格缩略图 10/10 加载，`building.jpg` 预选中，选中计数「已选 1」、芯片「工作台 10 · 已选 1」（1.1，`shots\40_retouch_page.png`）。
- 编辑器打开 `building.jpg`：预览 748×578、胶片带 10 张、当前项 ✓/★3、导航「2 / 10」、上一张/下一张、工具标题「工具：调色」、导出标记文案（2.1，`shots\41_editor_building_open.png`）。
- 基础调整（真实鼠标拖动 range 滑杆 + 像素级前后对比）：
  - 曝光拖至 1.6EV：标签 `1.6`、`edits.exposure=1.6`；预览裁剪对比 mean_abs=49.37、变化像素 90.2%（3.1）。
  - 对比度拖至 1.4：标签 `1.4`、`edits.contrast=1.4`；对比再变化 2.7%（3.2，`shots\42_basic_adjusted.png`）。
- 预设：展开预设墙（19 个内置预设）→ 点击「青橙调色」→ 当前预设显示「青橙调色」、toast「已应用预设: 青橙调色」、`edits` 变化 `vibrance/clarity/color_grading/curves`，预览 mean_abs=22.18、90.2% 像素变化（4.1–4.2，`shots\43_preset_applied.png`）。
- 复制编辑：写入 `PhotoEdit._clipboard`，含 exposure/contrast/perspective 等，不含 crop 等单张字段（5.1）。
- 撤销/重做：撤销回退 `vibrance/clarity/color_grading/curves`，重做完全恢复（6.1–6.2）。
- 编辑器「历史」面板：列出「自然饱和度、清晰度、颜色分级」「对比度」「曝光」3 步（7.1，`shots\44_history_panel.png`）。
- 裁剪：点击裁剪工具 → 裁剪条/裁剪框（559×432）/比例按钮（自由/原始/3:2/4:3/16:9/1:1/4:5）+ 透视校准区显示；选 16:9 → 拖拽 SE 手柄 → 应用裁剪：`crop=[75,58,523,294]`，退出裁剪模式（8.1–8.2，`shots\45_crop_tool.png`、`46_crop_applied.png`）。
- 透视校准（建筑图）：
  - 「自动垂直」：检测到 18 条线，vertical=32（8.0°），输出尺寸 728×514，toast「自动垂直完成：垂直透视 8.0°（检测 18 条线）」「几何变更,裁剪已重置」；透视信息本地化并显示输出尺寸（9.1–9.2，`shots\47_perspective_auto.png`）。
  - 勾选「网格」：`#pe-persp-grid.show`（9.3，`shots\48_perspective_grid.png`）。
  - 「自动裁边」取消 → 输出 778×617，恢复 → 728×514（9.4）。
  - 拖动「水平透视」→ 35（8.8°），输出 640×492（9.5，`shots\49_perspective_horizontal.png`）。
  - 点击聚焦「垂直透视」+ 方向键微调 → -2（-0.5°），`edits.perspective.vertical` 同步（9.6，`shots\50_perspective_vertical.png`）。
  - 透明信息文案无 raw key（9.7）。
  - 关闭编辑器后 `building.jpg.edit.json` 写入成功：`exposure=1.6, contrast=1.4, vibrance=0.1, clarity=0.1, color_grading{...}, curves{...}, rotate_deg=-3, perspective{vertical:-2, horizontal:35, scale:1, auto_crop:true}`（10.1，`shots\51_building_after_close.png`）。
- 彩色图 `color_test.jpg`（1600×1067，预览 800×534）：
  - 四色轮 2×2（阴影/中间调/高光/全局 Offset），色盘已绘制（1484 彩色采样）（11.2，`shots\53_color_wheels_before.png`）。
  - 拖拽阴影色轮至 315°：`color_wheels.shadows=[315.6,0.937,0]`，读数 `H 316° · S 94% · L 0.0`，标记移动；预览 mean_abs=3.59、19.7% 像素变化（11.3，`shots\54_color_wheels_dragged.png`）。
  - 阴影明度滑杆 → 42（0.42），标签 0.4（11.4，`shots\55_color_wheel_lum.png`）。
  - 色轮复位 ↺ → 清除 shadows，读数/标记复位（11.5）。
  - 「旧滑杆」展开 → 显示旧三向颜色分级（阴影/中间调/高光 × 色相/饱和度/明度）（11.6，`shots\56_legacy_sliders.png`）。
  - 混色器：选蓝色块 → 拖动色相 → 24°，`edits.hsl.blue=[24,0,0]`；预览相对色轮步骤 mean_abs=5.02、27.3% 像素变化（11.7，`shots\57_hsl_blue.png`）。
  - 单色重置 → 清除 `hsl.blue`，滑杆归零（11.8）。
  - 拖拽中间调色轮 → `color_wheels.midtones=[359.9,0.739,0]`（11.9，`shots\58_color_final.png`）；关闭后 `color_test.jpg.edit.json` 写入 `color_wheels.midtones`，blue 已清空（11.11）。
- 无 raw key、console 错误 0（11.10、12.1）。
- 预览实际变化证据（`clips\` 裁剪对比，`logs\clip-diffs.json`）：

| 对比 | 结果 |
|---|---|
| 基础 → 曝光 1.6 | mean_abs 49.37，变化像素 90.2% |
| 曝光 → 对比度 1.4 | mean_abs 1.24，变化像素 2.7% |
| 对比度 → 青橙调色预设 | mean_abs 22.18，变化像素 90.2% |
| 裁剪 523×294 → 自动垂直 728×515 | 几何/输出尺寸改变（另见透视 640×492） |
| 色轮基准 → 阴影色轮 | mean_abs 3.59，变化像素 19.7% |
| 阴影色轮 → 混色器蓝 H24° | mean_abs 5.02，变化像素 27.3% |
| 色轮基准 → 中间调色轮 | mean_abs 15.22，变化像素 77.9% |

### 5) 批量修图与导出 —— PASS（24/24）

- 复制 `building` 编辑到剪贴板（含曝光/对比度/透视；不含 crop）（1.1）。
- 修图页勾选 3 张（`stack_0.jpg`/`stack_1.jpg`/`hdr_0.jpg`），「粘贴编辑」可用（2.1，`shots\60_retouch_multi_selected.png`）。
- 点击「粘贴编辑」弹出字段选择弹层：标题「粘贴编辑到已选 3 张」，5 组（调色/几何/镜头校正/蒙版/污点红眼），**默认仅勾选「调色」**，其余未选，无 raw key（2.2–2.3，`shots\61_batch_fields_modal.png`）。
- 直接确认（默认只调色）：toast「已批量应用: 成功 3 张, 失败 0」「已粘贴编辑参数到 3 张，点击撤销」；`stack_0/stack_1` sidecar 写入 `exposure=1.6, contrast=1.4, curves, clarity=0.1, vibrance=0.1, color_grading`，**未**写入 perspective/crop/rotate_deg（几何不泄漏）（2.4–2.5，`shots\62_after_paste.png`）。
- 全局「撤销记录」：芯片可见（计数 1），点击打开面板，列出「已粘贴编辑参数到 3 张，点击撤销 · 20:20:12」；关闭按钮可用；无 raw key（3.1–3.2，`shots\63_undo_panel.png`）。
- 修图页标记导出 3 张：`building.jpg`、`stack_0.jpg`、`stack_1.jpg`（Workbench.exportMarks=3）（4.1）。
- 批量导出页（交付 ▾ → 批量导出）：
  - 空列表提示与「已标记 3 张」显示（5.1，`shots\64_batch_export_empty.png`）。
  - 最低星级 ★3+ + 「加入已标记照片」→ 仅加入 `building.jpg ★3`（未评级的已标记照片被过滤）（5.2）。
  - 星级恢复「全部」+ 再加入已标记 → 3 张（`building ★3 / stack_0 / stack_1`）（5.3，`shots\65_batch_export_marked.png`）。
  - 清空 → 勾选「仅已标记」+「加入工作台照片」→ 仅加入已标记的 `stack_0/stack_1`，未标记的 `hdr_0` 被排除（5.4，`shots\66_batch_export_only_marked.png`）。
  - 取消筛选、清空、重新加入已标记 → 3 张（5.5）。
- 导出弹窗：显示「已选 3」、JPEG、原始尺寸、sRGB、无水印、目标位置空、开始导出按钮；无 raw key（6.1–6.2，`shots\67_export_modal.png`）。
- 原生「选择文件夹」对话框由 PowerShell UIA/Win32 设置 `D:\lenspilot-release\tmp\acceptance-0.12\export-out` 并确认；弹窗 `#pex-dest` 正确回填（6.3，`shots\68_export_dest_set.png`）。
- 点击「开始导出」：toast「导出完成: 成功 3, 失败 0」，弹窗关闭，生成 3 个文件（6.4，`shots\69_export_done.png`）。
- 导出文件校验（Pillow，`logs\final-file-checks.json`）：
  - `export-out\building_edit.jpg`：652×564 JPEG RGB，23,034 B（源 748×578；已应用透视/裁剪/调色，正常打开）
  - `export-out\stack_0_edit.jpg`：420×300 JPEG RGB，3,472 B；与原图 mean_abs=46.75（粘贴调色实际生效）
  - `export-out\stack_1_edit.jpg`：420×300 JPEG RGB，3,522 B
- 无 raw key、console 错误 0（7.1–7.2）。

### 6) 合成工作区 —— PASS（29/29）

**HDR（包围曝光 HDR 标签）**
- 三个标签：包围曝光 HDR / RAW 堆栈 / 全景拼接；HDR 默认可见（1.1，`shots\70_compose_hdr_empty.png`）。
- 「当前批次」加入工作台 10 张候选（缩略图 10/10，计数 10）（1.3，`shots\71_compose_hdr_candidates.png`）。
- 自动识别分组：1 组 3 张 `hdr_0/1/2.jpg`（EXIF 曝光差 4.1 EV、相似度 0.82、间隔 2.0s；其余 7 张列为未分组）；开始合成/预览按钮启用（1.4–1.5，`shots\72_compose_hdr_grouped.png`）。
- 预览：540×360，`对齐: similarity · 各帧曝光倍率(对数): -1.5/0.0/1.3 · 10-bit 预览`（1.6，`shots\73_compose_hdr_preview.png`）。
- 点击「开始合成」→ 确认框「将合成 1 组（共 3 张）为 10-bit HDR；输出文件夹：默认」（1.7–1.8，`shots\74_compose_hdr_confirm.png`）→ 确认后进度提示「第 0/1 组…」「第 1/1 组…」（1.10）→ 结果卡片「组 1 合成完成 10-bit 540×360 …\hdr_0_hdr.tif」+ toast「合成完成：成功 1 组 / 失败 0 组」（1.9，`shots\75_compose_hdr_result.png`）。
- 产物校验：`素材 验收 #1\hdr_0_hdr.tif`（540×360 RGB TIFF，BitsPerSample 16/16/16，1,166,672 B）；`hdr_0_hdr.jpg`（540×360，32,451 B）；原图 `hdr_0/1/2.jpg` 未被覆盖（1.11–1.12）。

**RAW 堆栈**
- 素材库搜索 `stack_` → 5 张；Ctrl 多选 5 张 →「加入批次并修图」→ 修图页 5 张 `stack_0..4.jpg`，工作台 5（2.1–2.3）。
- 合成 → RAW 堆栈标签：4 种模式（平均/中值/最大值/最小值），默认平均 + 对齐（3.1，`shots\76_compose_stack_empty.png`）；「当前批次」加入 5 张（缩略图 5/5）（3.3，`shots\77_compose_stack_candidates.png`）。
- 模式切换：最大值 → `alignChecked=false`（默认取消对齐）；切回中值 → `alignChecked=true`（恢复默认对齐）（3.4–3.5，`shots\78_compose_stack_max_mode.png`）。
- 预览：420×300，中值，16-bit 预览，对齐 affine，曝光倍率 0.0，警告「特征匹配不足，已使用 ECC 仿射对齐（置信度 0.89）」（3.6，`shots\79_compose_stack_preview.png`）。
- 开始合成 → 确认框「将 5 张照片以「中值」模式堆叠为 16-bit TIFF + JPEG；输出文件夹：默认」（3.7，`shots\79b_compose_stack_confirm.png`）→ 进度提示「准备中…」「解码/对齐准备 0/10」（3.9）→ 结果卡片「中值 16-bit 420×300 5 张 …\stack_0_stack.tif」+ 同样警告文案 + toast「堆栈完成：5 张 · 中值」（3.8，`shots\80_compose_stack_result.png`）。
- 产物校验（`logs\final-file-checks.json`）：
  - `stack\stack_0_stack.tif`：420×300 RGB TIFF，BitsPerSample 16/16/16，756,272 B
  - `stack\stack_0_stack.jpg`：420×300，19,800 B
  - `stack\stack_0_stack.stack.json`：version 1，mode `median`，align `true`，count 5，width 420，height 300，reference_index 2，align_methods `affine/affine/reference/affine/affine`，sources `stack_0..4.jpg`，含 warnings
- 无 raw key、console 错误 0（4.1–4.2）。

### 7) 选片 / 交付 / AI / 设置 / 全局控件 —— PASS（19/19）

- 选片页：模型状态 `resnet18 (onnx)`、设备 `CPU`、安装包 `GPU 版（含 PyTorch 运行时）`；空文件夹提示「暂无结果 · 选择文件夹并开始筛选，或重开已评过的文件夹秒出结果」；未选文件夹点「开始筛选」弹提示「请先选择照片文件夹。」（1.1–1.2，`shots\81_photo_select_state.png`）。
  - 说明：因首次启动已自动下载并加载 ONNX 模型，未出现「无模型」停驻状态；无模型首次体验由 §1 的模型选择/下载流程覆盖。轻微 UX：未选文件夹时「开始筛选」按钮未禁用（点击后有提示，非静默）。
- 云端页未登录：锁定层「登录后可使用云端备份与交付（配额由服务端决定）」+ 状态「请先登录账号」+ 上传禁用；无 raw key、无横向溢出（2.1–2.2，`shots\82_cloud_not_logged_in.png`）。
- 云端文件页未登录：锁定层「登录后可浏览云端文件与相册」+ 登录按钮；无 raw key、无横向溢出（2.3–2.4，`shots\83_cloud_files_not_logged_in.png`）。
- AI助手：无 Key/模型未下载时显示「Qwen3-VL 2B 待下载」「让 AI 帮你处理照片 · 选择一个照片文件夹…」与输入框；无 raw key、无横向溢出（3.1–3.2，`shots\84_ai_agent_no_key.png`）。
- 数字员工：模板（初筛管线 / Lightroom 两轮筛选）、自主度、工作文件夹、目标描述、空运行记录提示；无 raw key（3.3–3.4，`shots\85_digital_employee.png`）。
- 自动化：策略选择、自动拷卡/自动AI选片/自动上传/交付时机/定时任务/立即执行与停止/就绪状态；无 raw key（3.5–3.6，`shots\86_automation.png`）。
- 设置页：启动页面改为素材库 → `select=catalog`、`App.loadPrefs().startPage=catalog`；版本文字 `v0.12.0`，安装包徽标「GPU 版」（4.1，`shots\87_settings_start_page.png`）。
  - 另在 stage1 已验证主题深色切换/还原、界面语言 English/中文切换、启动页偏好读写（3.1–3.5）；轻微：切到英文后 `<html lang>` 仍为 `zh-CN`。
- 命令面板：点击工具栏按钮打开并聚焦输入；输入「素材库」→ 仅 1 项结果；Enter 执行跳转素材库；Ctrl+K 再次打开、Esc 关闭（5.1–5.2，`shots\88_command_palette.png`）。
- 工作台芯片：「工作台 5 · 已选 5」可见；点击进入修图页并带入 5 张 stack（5.3，`shots\89_workbench_chip_nav.png`）。
- console 错误 0（6.1）。

### 8) 持久化与二次启动 —— PASS（13/13）

同一 `userdata` 正常关闭后重启（启动页由设置改为「素材库」）：
- 重启后端就绪；不再弹模型选择/下载；无卡死/白屏（1.1）。
- 启动页面生效：直接打开素材库，10 张照片与根目录/子目录 `stack 5` 可正常读取（1.2，`shots\90_relaunch_catalog_startpage.png`）。
- 工作台批次/选择恢复：5 张 `stack_0..4.jpg`、已选 5、芯片「工作台 5 · 已选 5」（2.1，`shots\91_relaunch_workbench_restored.png`）。
- 导出标记（3 张：`building.jpg`、`stack_0.jpg`、`stack_1.jpg`）与 `building` 3 星评分从本地元数据恢复（2.2）。
- 素材库元数据：`building.jpg` 3 星、红色标、已选旗标、关键词「验收关键词」全部保留（3.1，`shots\92_relaunch_catalog_meta.png`）。
- 修图页批次 5 张/已选 5 恢复；打开 `stack_0.jpg` 自动加载已保存调色（exposure=1.6、contrast=1.4、color_grading、vibrance/clarity，且无透视/裁剪）（4.1，`shots\93_relaunch_stack0_edit_persisted.png`）。
- sidecar 完整可读：`building`（曝光 1.6/对比 1.4/rotate_deg -3/perspective -2,35）、`stack_0`（调色）、`color_test`（`color_wheels.midtones` 色轮持久化）均保留（5.1）。
- 设置改回启动页「首页」并写入偏好；主题 light、语言 zh、版本 v0.12.0（6.1）。
- 全程无 raw key、console 错误 0；点击标题栏 ✕ 正常退出（退出码 0，837ms）（7.1–8.1）。

### 9) 整体质量 —— PASS（无阻断）

- 7 个阶段全部 `errors=[]`（Runtime.exceptionThrown + console.error）且 browser Log error=0；无 dialog 弹窗/崩溃日志；后端每次均成功连接，退出干净。
- 所有页面/面板/弹窗/确认框 i18n 扫描均为 0 泄漏。
- 输出/导出文件全部可被 Pillow 正常打开；HDR TIFF/堆栈 TIFF 均为 16-bit RGB TIFF（BitsPerSample 16,16,16）；堆栈配方 JSON 合法。
- 视觉抽查截图：整体布局正常，无遮挡/错位；唯一系统性视觉/交互问题是右上角 Toast 遮挡顶部控件（见下）。

---

## 5. 缺陷与观察清单（区分阻断等级）

### 商店发布阻断
- **无。**

### 非阻断 · 建议优先修复
1. **登录/注册弹窗无法返回（验收项 4.6，FAIL）**
   - 现象：点击「登录」进入全屏弹窗后，无跳过/关闭/返回按钮；Esc、点击遮罩均无效；仅窗口控制「最小化/关闭」，点 ✕ 会退出整个应用。
   - 复现：首页 → 右上「登录」→ Esc / 点遮罩 → 仍停留；只能点 ✕ 退出重开。
   - 证据：`shots\24_login_overlay.png`、`25_register_overlay.png`、`26_login_validation.png`；`logs\results-stage1.json` 4.6。
2. **首次模型下载全屏遮罩不可取消/跳过（验收项 1.4e，FAIL）**
   - 现象：取消模型版本选择后弹出「首次使用，正在下载 AI 模型」遮罩（z-index 9999，内部 0 个按钮），下载完成前无法操作任何界面。本次 45MB 用时 5.7s；慢网络下阻塞时间更长。
   - 复现：清空 userdata → 启动 → 模型选择框点「取消」→ 观察下载遮罩（无按钮）→ 等完成自动消失。
   - 证据：`shots\01c_model_download_modal.png`；`logs\results-stage1.json` 1.4d/1.4e。
3. **右上角 Toast 覆盖并拦截窗口控制/顶部按钮（日志复现，未单列检查项）**
   - 现象：操作提示 toast 出现在右上角，覆盖标题栏 ✕ 与顶部导入/后端/登录、编辑器右上「保存编辑/导出」等按钮区域；toast 容器会吃掉点击，约 4–5 秒后消失。
   - 复现：应用预设 / 粘贴编辑 / 导出完成 / 堆栈完成 → 立即点击窗口右上角 ✕ 或编辑器右上按钮 → 命中 `toast-container` 而非按钮，点击无效。
   - 证据：`logs\stage4.out.txt`（`TARGET COVERED #btn-close ... hit={"tag":"DIV","id":"toast-container","text":"导出完成: 成功 3, 失败 0"}`）、`logs\stage5.out.txt`（同现象，堆栈完成 toast）；截图 `shots\43_preset_applied.png`、`48_perspective_grid.png`、`63_undo_panel.png`、`69_export_done.png`。
   - 备注：测试中因此出现过关闭窗口点击被拦截，自动化等待 toast 消失后才正常关闭；普通用户同样会感知「右上角按钮点不动」。

### 轻微 / 体验优化（可后续修）
4. **切换英文后 `<html lang>` 仍为 `zh-CN`**（界面文案已正常变为英文；无障碍/语义小问题）。证据：`logs\results-stage1.json` 3.3。
5. **选片页未选文件夹时「开始筛选」按钮未禁用**；点击后 toast「请先选择照片文件夹。」（有清晰提示，不静默）。证据：`shots\81_photo_select_state.png`、`results-stage1` 无、`results-stage6.json` 1.1b。
6. **本地模式首次启动不展示欢迎/引导**：Onboarding 仅在登录云账号后自动弹出（代码注释如此设计）；普通本地用户只能从设置页「重新打开」看到三步向导（该向导本身实测正常、可跳过）。如面向首次用户，可考虑本地首启也给出轻量欢迎或引导入口。
7. **小数据量导入时两阶段进度条中间态不可见**：10 张小图毫秒级完成，toast 提示「10 张后台读取元数据」；大目录/慢盘下进度条逻辑存在但本次未观察到中间态（未判失败）。
8. **首次启动自动弹「选择 AI 模型版本」模态框**（约 2s 后）：虽有取消且默认 CPU，但在用户刚看到首页时突然弹出略显突兀；可改为首次进入选片/修图时再询问。

---

## 6. 关键证据文件索引

### 截图（`D:\lenspilot-release\tmp\acceptance-0.12\shots\`，共 99 张）
- 首次启动/引导/登录：`01_first_launch_model_picker.png`、`01c_model_download_modal.png`、`01d_first_launch_home_after_model.png`、`18_onboarding_step1.png`、`19_onboarding_step2.png`、`20_onboarding_step3.png`、`24_login_overlay.png`、`25_register_overlay.png`、`26_login_validation.png`
- 顶部导航：`02_nav_home.png` … `15_nav_automation.png`、`02_subnav_shooting.png`、`02_subnav_deliver.png`、`02_subnav_ai-smart.png`、`11b_cloud_not_logged_in.png`、`12b_cloud_files_not_logged_in.png`
- 导入与素材库：`30_global_drop_overlay.png`、`31_catalog_imported.png`、`32_catalog_selected.png`、`33_catalog_metadata.png`、`34_catalog_filtered.png`、`35_editor_open_from_catalog.png`
- 修图：`40_retouch_page.png`、`41_editor_building_open.png`、`42_basic_adjusted.png`、`43_preset_applied.png`、`44_history_panel.png`、`45_crop_tool.png`、`46_crop_applied.png`、`47_perspective_auto.png`、`48_perspective_grid.png`、`49_perspective_horizontal.png`、`50_perspective_vertical.png`、`53_color_wheels_before.png`、`54_color_wheels_dragged.png`、`55_color_wheel_lum.png`、`56_legacy_sliders.png`、`57_hsl_blue.png`、`58_color_final.png`
- 批量与导出：`60_retouch_multi_selected.png`、`61_batch_fields_modal.png`、`62_after_paste.png`、`63_undo_panel.png`、`64_batch_export_empty.png`、`65_batch_export_marked.png`、`66_batch_export_only_marked.png`、`67_export_modal.png`、`68_export_dest_set.png`、`69_export_done.png`
- 合成：`70_compose_hdr_empty.png`、`72_compose_hdr_grouped.png`、`73_compose_hdr_preview.png`、`74_compose_hdr_confirm.png`、`75_compose_hdr_result.png`、`76_compose_stack_empty.png`、`78_compose_stack_max_mode.png`、`79_compose_stack_preview.png`、`79b_compose_stack_confirm.png`、`80_compose_stack_result.png`
- 选片/交付/AI/设置/全局：`81_photo_select_state.png`、`82_cloud_not_logged_in.png`、`83_cloud_files_not_logged_in.png`、`84_ai_agent_no_key.png`、`85_digital_employee.png`、`86_automation.png`、`87_settings_start_page.png`、`88_command_palette.png`、`89_workbench_chip_nav.png`
- 重启持久化：`90_relaunch_catalog_startpage.png`、`91_relaunch_workbench_restored.png`、`92_relaunch_catalog_meta.png`、`93_relaunch_stack0_edit_persisted.png`

### 其他证据
- 逐项结果汇总：`D:\lenspilot-release\tmp\acceptance-0.12\logs\all-results.json`（226 项，含每项 detail）
- 分阶段结果与日志：`logs\results-stage1..7.json`、`logs\stage1..7.out.txt`、`logs\app-stage1..7.log`
- 像素变化对比：`clips\*.png` 与 `logs\clip-diffs.json`
- 输出文件校验：`logs\final-file-checks.json`
- 实际导出：`export-out\building_edit.jpg`（652×564）、`export-out\stack_0_edit.jpg`（420×300）、`export-out\stack_1_edit.jpg`（420×300）
- 合成产物：`素材 验收 #1\hdr_0_hdr.tif/.jpg`；`素材 验收 #1\stack\stack_0_stack.tif/.jpg/.stack.json`
- 测试素材与 sidecar：`素材 验收 #1\*.edit.json`、`building.xmp`、`素材 验收 #1\stack\*.edit.json`

---

## 7. 复跑方式

- 一键复跑（会清理并重建 `acceptance-0.12` 内测试产物/userdata/shots/clips/export-out/logs，再顺序执行 stage1→stage7）：
  ```powershell
  powershell -ExecutionPolicy Bypass -File D:\lenspilot-release\tmp\acceptance-0.12\run-all.ps1
  ```
- 或分阶段：`node D:\lenspilot-release\tmp\acceptance-0.12\stageN.js`（N=1..7；stage1 会清空并重建 `userdata`；各阶段均通过标题栏 ✕ 正常关闭应用，若被 toast 短暂遮挡会自动等待其消失后重试）。
- 依赖：Node 24（内置 WebSocket/fetch）、Python 3 + Pillow（输出校验）、Windows PowerShell（仅用于原生文件夹选择框自动化 `fs_dialog_set.ps1`）。
- 注意：需保持 `D:\lenspilot\package\win-unpacked\LensPilot.exe` 存在且无其他 LensPilot 实例占用测试 userdata；脚本只结束自己启动的进程树。
