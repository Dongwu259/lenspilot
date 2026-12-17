# Microsoft Store 上架材料 — LensPilot v0.12.1

> Partner Center 提交流程见文末「操作清单」。素材：`store-logo-300x300.png`、
> `hero-1920x1080-zh/en.png`、`../msix/Assets/`（包内磁贴图标）。截图见「截图」章节（v0.12.1 需重拍）。
> 本次 0.12.1 更新已把简短说明 / 完整描述 / 20 条产品功能 / 更新说明 / 关键词更新到包含 HDR、RAW 堆栈、四色轮、透视校准；更新说明同时列出 0.12.1 验收修复项（商店当前上架为 0.11.0，本次直接提交 0.12.1.0）。

---

## zh-CN（简体中文，主语言）

**产品名称（保留名建议）**：LensPilot

**商店显示名**：LensPilot - AI 摄影师工作流

**简短说明（搜索结果摘要）**：
AI 摄影师工作流软件：智能选片、一键修图、HDR 合成、RAW 堆栈、四色轮调色、透视校准与客户交付。开源免费，AI 全部本地运行，照片不出你的电脑。

**完整描述**：

LensPilot 把摄影师从拷卡到交付的完整流程装进一个桌面应用：导入 → 目录管理 → AI 选片 → AI 修图 → 精修合成 → 客户交付。软件开源免费（GPL-3.0），AI 推理全部在你的电脑上完成，照片像素不经手任何第三方服务器。

【目录管理】
· 导入文件夹建立照片目录库，自动读 EXIF / RAW 元数据；文件夹树、搜索、星级、色标、旗标、关键词、收藏夹
· RAW+JPEG 自动堆叠成一组，RAW 为主图；改名/删除整组处理
· 星级/色标/关键词写回 XMP sidecar，与主流修图软件互通

【AI 选片】
· 理解整组照片的批次风格与光线，同一批照片统一校准评分
· 自动分层：精华 / 可用 / 待淘汰，支持详情对比与快速挑选
· 人脸检测辅助，闭眼、模糊张自动降权

【AI 修图】
· 自研修图模型一键出图：曝光、白平衡、色调、分级等参数自动给出
· 批量应用：整组照片一次统一风格，再逐张微调
· 目录多选「整批 AI 定调」：逐张预测参数、带进度与撤销，保留各自裁剪/蒙版
· 批量粘贴编辑按字段选择（调色 / 几何 / 透视与镜头 / 蒙版 / 污点红眼），默认只复制调色
· 预设卡片墙：悬停即时预览，从你自己的成片中学习风格
· 支持 XMP 预设导入导出，与主流修图软件互通

【专业编辑器】
· RAW 格式支持（Canon / Nikon / Sony / Fuji 等）
· 分阶段修图：构图 → 曝光 → 色彩 → 风格，逐步推进
· 类达芬奇 2×2 四色轮（阴影 / 中间调 / 高光 / 全局 Offset，OKLab 感知空间）+ 八色混色器；保留旧三向分级滑杆
· 透视校准：自动垂直（建筑竖直轮廓 + roll 联合校正）、垂直/水平透视、缩放、自动裁边与构图网格
· 构图候选与自动找平、Compare / Survey 对比模式、缩放到 1600% 检查细节
· 批量导出可中断、断点续传；修图中可单张/多张临时导出并加导出标记

【合成工作区】
· 包围曝光 HDR：自动识别包围组、手持自动对齐、去鬼影、10-bit 精度输出（16-bit TIFF + JPEG 预览）
· RAW / 照片堆栈：平均 / 中值 / 最大值 / 最小值，RAW 原生 16-bit 线性输入，输出 16-bit TIFF + JPEG + 堆栈配方
· 预览与正式合成走同一引擎，进度可取消，绝不覆盖原图

【数字员工 / 自动化】
· 内置本地大模型驱动的 AI 助手，80+ 工具可直接操作软件
· 定时任务、监控文件夹：拷卡目录一有新照片自动进入流水线

【联机拍摄】
· 支持 Canon / Nikon / Sony 等相机联机（Tethered）拍摄，即拍即看

【客户交付】
· 云端相册：客户打开链接即可浏览、批量下载原片或成片
· 免费云空间 2GB、10 个相册；更多空间可订阅云端版（可选，软件功能不受影响）

【隐私与开源】
· AI 推理 100% 本地（ONNX / llama.cpp），离线可用
· 代码以 GPL-3.0 开源：https://github.com/Dongwu259/lenspilot
· 模型权重以 CC BY-NC 4.0 授权，商用需另行授权
· 首次使用会自动下载 AI 模型权重（约 45MB CPU / 130MB GPU，断点续传 + SHA256 校验）

【说明】
· 本商店版本为 CPU 推理版，适用于所有 Windows 10/11 x64 电脑；NVIDIA GPU 加速版请到 GitHub Releases 下载
· 联机拍摄首次使用时需按软件内指引安装相机驱动（Windows 会弹出管理员确认）
· 云端功能需登录免费账号，可完全跳过

**产品功能（20 条，Partner Center「产品功能」字段）**：

1. 目录库导入文件夹即自动索引，读取相机、镜头、ISO、快门、光圈、焦距与拍摄时间。
2. RAW+JPEG 自动堆叠成一组，RAW 为主图，改名、删除与星级都按组处理。
3. 个人星级、色标、旗标、关键词、收藏夹与智能收藏可任意组合筛选。
4. 星级、色标与关键词写回 XMP sidecar，与主流修图软件互通并保留已有修图参数。
5. 拷卡完成自动收录目录，目标文件夹增量重扫，拔盘后照片标记离线且不丢记录。
6. AI 选片按整批光线与风格校准评分，自动分出精华、可用与待淘汰。
7. 评分热力图显示模型关注区域，评分依据看得见。
8. 连拍去重、模糊检测与闭眼检测辅助剔除废片。
9. 目录多选即可整批 AI 定调，逐张预测参数并保留各自裁剪与蒙版。
10. AI 修图一键给出曝光、白平衡、对比度、饱和度、鲜艳度、清晰度、纹理与去雾参数，并支持前后同屏对比拉幕。
11. 预设卡片墙悬停即时预览，支持参考型预设定调与整组套用，XMP 预设可导入导出。
12. RAW 原生解码，白平衡、曝光与高光恢复在 RAW 线性域生效，可导出 16-bit TIFF。
13. 局部调整支持线性、径向、笔刷、亮度、颜色、天空、主体与背景蒙版，并可加选/减选笔刷精修。
14. 镜头校正包含畸变、倍率色差与暗角补偿；污点修复、仿制图章与红眼校正让人像清理不用换软件。
15. 批量导出支持 JPEG/TIFF/PNG、尺寸、色彩空间、文字或图片水印，可中断续跑。
16. 新增「合成」工作区：包围曝光 HDR 一键合成（10-bit 精度、手持自动对齐、去鬼影、自动分组与批量）。
17. RAW/照片堆栈支持平均、中值、最大值、最小值四种模式，RAW 原生 16-bit 线性输入，输出 16-bit TIFF + JPEG 与堆栈配方。
18. 透视校准自动检测建筑竖直轮廓并联合校正 roll，支持垂直/水平透视、透视缩放、自动裁边与构图网格。
19. 调色面板新增类达芬奇 2×2 四色轮（阴影/中间调/高光/全局 Offset，OKLab 感知空间）与升级版八色混色器，保留旧三向滑杆兼容。
20. 联机拍摄、云端相册交付与客户在线选片；AI 全部本地运行，代码 GPL-3.0 开源。

**更新说明（v0.12.1）**：
- 0.12 新功能：新增「合成」工作区——包围曝光 HDR 合成（10-bit 精度，自动对齐、去鬼影、自动分组、批量/进度/取消）与 RAW/照片堆栈（平均/中值/最大值/最小值，RAW 16-bit 线性输入，16-bit TIFF + JPEG 预览）。
- 0.12 新功能：透视校准（自动垂直：建筑竖直轮廓 + roll 联合校正；垂直/水平透视、透视缩放、自动裁边与构图网格）；调色面板类达芬奇 2×2 四色轮（阴影/中间调/高光/全局 Offset，OKLab）与八色混色器，保留旧三向滑杆兼容。
- 0.12 工作流：批量修图修复字段泄漏（默认只复制调色，字段可选）、当前批次持久化、可见撤销记录、临时导出与导出标记、批量导出星级筛选、快捷导入（多选/拖拽/后台元数据）、修图页批量 AI 定调与分页缩略图。
- 0.12.1 修复首次使用体验：登录/注册弹窗可「稍后再说」/Esc/点遮罩返回；首次模型下载改为可后台进行的非阻塞进度卡片与底栏进度指示，不再全屏遮挡；Toast 移到导航栏下方并支持点击穿透，不再挡住窗口关闭与编辑器按钮；本地首次启动自动显示可跳过的三步引导，启动时不再突然弹出模型版本选择框；未选文件夹时禁用「开始筛选」；界面语言切换同步 `<html lang>`。

**关键词（7 个，每个 ≤30 字符）**：
摄影修图 / AI选片 / RAW堆栈 / HDR合成 / 照片调色 / 批量修图 / 透视校准

**类别**：照片和视频（Photo & video）
**子类别**：实用工具 / 工具（若商店后台允许改选「照片编辑」可提升摄影类目发现性；不改不影响提交）

**年龄分级**：问卷全部选"否"，预期分级 3+（Everyone）

---

## en-US（英语）

**Store display name**: LensPilot - AI Photo Workflow

**Short description**:
AI workflow for photographers: smart culling, one-click retouching, HDR merging, RAW stacking, color wheels, perspective calibration and client delivery. Free & open source. All AI runs locally — your photos never leave your PC.

**Description**:

LensPilot puts the whole photographer workflow — import, catalog, AI culling, AI retouching, fine editing, compositing and client delivery — into one desktop app. It is free and open source (GPL-3.0), and every AI inference runs on your own machine: photo pixels are never uploaded to any third-party server.

[Catalog]
· Import folders into a searchable library with EXIF/RAW metadata; folder tree, search, ratings, color labels, flags, keywords, collections
· RAW+JPEG pairs stack automatically with the RAW as master; rename/delete as a group
· Ratings, labels and keywords sync to XMP sidecars, interoperable with mainstream editors

[AI Culling]
· Understands batch style and lighting across the whole shoot, calibrating scores consistently
· Auto tiers: keep / maybe / reject, with detail compare and rapid selection
· Face detection helps down-weight closed eyes and blur

[AI Retouching]
· A custom retouching model suggests exposure, white balance, tone and grading in one click
· Batch apply: unify a whole shoot, then fine-tune per photo
· Batch AI tone from the catalog: per-photo parameters with progress and undo, keeping each photo's crop and masks
· Batch paste edits by field group (tone / geometry / perspective & lens / masks / spots), tone-only by default
· Preset card wall with hover preview; learn a look from your own finished work
· XMP preset import/export, interoperable with mainstream editors

[Pro Editor]
· RAW support (Canon / Nikon / Sony / Fuji and more)
· Stage-wise editing: crop → exposure → color → style
· DaVinci-style 2×2 color wheels (shadows / midtones / highlights / global offset in OKLab) plus an 8-range color mixer; legacy 3-way sliders kept compatible
· Perspective calibration: auto-vertical (building verticals + roll correction), vertical/horizontal perspective, scale, auto crop and composition grid
· Crop candidates with auto-level, Compare / Survey modes, up to 1600% zoom
· Interruptible batch export with resume; temporary single/multi export and export marks while editing

[Compose]
· Exposure-bracket HDR merge: auto bracket grouping, handheld auto alignment, deghosting, 10-bit output (16-bit TIFF + JPEG preview)
· RAW/photo stacking: average / median / maximum / minimum, native 16-bit linear RAW input, 16-bit TIFF + JPEG + stack recipe
· Preview and final merge share one engine; progress is cancelable and source files are never overwritten

[Digital Employee / Automation]
· A local-LLM assistant with 80+ tools that operate the app for you
· Scheduled tasks and watch folders: new files enter the pipeline automatically

[Tethered Shooting]
· Canon / Nikon / Sony tethered capture with instant preview

[Client Delivery]
· Cloud albums: clients open a link to browse and bulk-download
· Free 2GB cloud storage and 10 albums; more via optional subscription (app features are never locked)

[Privacy & Open Source]
· 100% local AI (ONNX / llama.cpp), works offline
· GPL-3.0 source: https://github.com/Dongwu259/lenspilot
· Model weights under CC BY-NC 4.0; commercial use requires a license
· First run downloads model weights (~45MB CPU / 130MB GPU, resumable, SHA256-verified)

[Notes]
· This store build is the CPU edition for all Windows 10/11 x64 PCs; the NVIDIA GPU build is on GitHub Releases
· Tethered shooting needs a camera driver install on first use (Windows UAC prompt)
· Cloud features need a free account and can be skipped entirely

**Product features (20)**

1. Import a folder into the catalog and get camera, lens, ISO, shutter, aperture, focal length and capture time indexed automatically.
2. RAW+JPEG pairs stack automatically with the RAW as master; rename, delete and rate the pair as one.
3. Combine personal star ratings, color labels, flags, keywords, collections and smart collections in any filter.
4. Ratings, labels and keywords sync to XMP sidecars, interoperable with mainstream editors while preserving existing develop settings.
5. Card copies are imported automatically; rescans are incremental and offline photos keep their records.
6. AI culling calibrates scores across the whole shoot and tiers photos into picks, maybes and rejects.
7. A score heatmap shows where the model looked, so every score has a visible reason.
8. Burst dedup, blur detection and closed-eye detection help remove unusable frames.
9. Select several photos in the catalog and run batch AI tone, predicting parameters per photo while keeping each crop and mask.
10. One click of AI Edit returns exposure, white balance, contrast, saturation, vibrance, clarity, texture and dehaze parameters, with a before/after split view.
11. The preset card wall previews on hover, applies one look to a whole shoot, learns a look from a reference image, and imports/exports XMP presets.
12. Native RAW decoding applies white balance, exposure and highlight recovery in the RAW linear domain, with 16-bit TIFF export.
13. Local adjustments include linear, radial, brush, luminance, color, sky, subject and background masks, with add/subtract brush refinement.
14. Lens correction covers distortion, lateral chromatic aberration and vignetting; spot healing, clone stamp and red-eye correction keep portrait cleanup inside the app.
15. Batch export supports JPEG/TIFF/PNG, size, color space and text or image watermarks, and can be interrupted and resumed.
16. New Compose workspace: exposure-bracket HDR merge with 10-bit precision, handheld auto alignment, deghosting, auto grouping and batch processing.
17. RAW/photo stacking with average, median, maximum and minimum modes, native 16-bit linear RAW input, and 16-bit TIFF + JPEG output with a stack recipe.
18. Perspective calibration detects building verticals and roll, with vertical/horizontal perspective, scale, auto crop and composition grid.
19. DaVinci-style 2×2 color wheels (shadows / midtones / highlights / global offset in OKLab) plus an upgraded 8-range color mixer, with legacy 3-way sliders kept compatible.
20. Tethered shooting, cloud album delivery and client online proofing; all AI runs locally and the code is GPL-3.0 open source.

**What's new (v0.12.1)**:
- New in 0.12: Compose workspace — exposure-bracket HDR merge (10-bit precision, auto alignment, deghost, auto grouping, batch with progress/cancel) and RAW/photo stacking (average/median/maximum/minimum, native 16-bit linear RAW, 16-bit TIFF + JPEG preview).
- New in 0.12: Perspective calibration (auto vertical with building verticals + roll, vertical/horizontal perspective, scale, auto crop and composition grid); DaVinci-style 2×2 color wheels (shadows/midtones/highlights/global offset in OKLab) and an upgraded 8-range color mixer, keeping legacy 3-way sliders compatible.
- Improved in 0.12: batch editing fixes (tone-only default with selectable field groups), persistent current batch, visible undo history, temporary export and export marks with star filters, faster drag/multi-folder import with background metadata, batch AI tone on the retouch page and paginated grids.
- Fixed in 0.12.1: the login/register overlay can be dismissed via "Not now", Esc or clicking the backdrop; the first-run AI model download is now a closable, non-blocking progress card with a status-bar progress chip (no full-screen blocker); toasts moved below the title bar and navigation bar and pass clicks through so window/editor buttons are never blocked; first launch in local mode shows the skippable 3-step onboarding and no longer pops up a model-version dialog (defaults to ONNX CPU in the background); "Start Culling" stays disabled until a folder is selected; switching UI language now updates `<html lang>`.

**Keywords**: photo editing / AI culling / RAW stacking / HDR merge / color grading / batch edit / perspective fix

**Category**: Photo & video
**Subcategory**: Utilities & tools (Photo editing if editable in Partner Center; optional)

---

---

## 其他许可条款 / Additional license terms

**zh-CN（Partner Center「其他许可条款」字段）**：

本应用代码以 GNU GPL-3.0-or-later 授权，源码：https://github.com/Dongwu259/lenspilot 。
AI 模型权重以 CC BY-NC 4.0 授权：非商业用途免费，商业用途需另行授权（联系方式见仓库 LICENSE-WEIGHTS.txt）。
云端服务（账号、相册存储与交付）适用服务条款 https://studio.dwphoto.top/tos 与隐私政策 https://studio.dwphoto.top/privacy 。
随附的第三方开源组件分别适用其各自许可证，详见安装目录与源码仓库。

**en-US（Additional license terms）**：

The application code is licensed under GNU GPL-3.0-or-later; source: https://github.com/Dongwu259/lenspilot .
AI model weights are licensed under CC BY-NC 4.0: free for non-commercial use; commercial use requires a separate license (contact details in LICENSE-WEIGHTS.txt in the repository).
Cloud services (accounts, album storage and delivery) are governed by the Terms of Service at https://studio.dwphoto.top/tos and the Privacy Policy at https://studio.dwphoto.top/privacy .
Bundled third-party open-source components remain under their respective licenses; see the installation directory and the source repository.

---

## Microsoft Store 徽标 / Badge

- **官方徽标生成器**（用你的 Product ID）：https://apps.microsoft.com/badge?pid=9P3Q56PMRHBB
- **商店详情页**（上架后生效）：https://apps.microsoft.com/detail/9P3Q56PMRHBB
- 只使用生成器下载的官方 PNG/PDF 素材；不要自行绘制、改色、拉伸或旋转；屏幕显示高度 ≥32px，留白优先 ¼ 徽标高度；「Microsoft Store」保持英文不翻译。
- 生成器可输出静态 `<a><img></a>` 或 `<ms-store-badge>` Web Component（自动适配浅色/深色）。

## Partner Center 操作清单（v0.12.0 更新）

### 先要拿到的 3 个值（Partner Center → 应用和服务 → 你的应用 → 应用标识）

| 字段 | 示例 | 用途 |
|---|---|---|
| Package/Identity/Name | `12345Dongwu259.LensPilot` | 填 `appx-identity.json` 的 `identityName` |
| Package/Identity/Publisher | `CN=8A4F3C2E-...` | 填 `publisher`（必须逐字符一致） |
| Publisher display name | `Dongwu259` | 填 `publisherDisplayName` |

拿到后：改 `electron_app/packaging/msix/appx-identity.json` → `cd electron_app && build-win-store.bat` → 产物 `package\LensPilot_0.12.0.0_x64.msix`（未签名，商店上传用；**不要**对商店包自签名）。

### 表单字段速查

| Partner Center 页面 | 填什么 |
|---|---|
| 应用名称（保留） | `LensPilot`；被占用时备选 `LensPilot Photo` / `LensPilot Studio` |
| 显示名称 | 保留名：`Lenspilot灵摄`（**包清单 `Properties/DisplayName` 与 `VisualElements DisplayName` 必须逐字一致**，否则上传报「使用了你未保留的显示名称」） |
| 定价 | 免费；无试用；**无应用内购买**（云端订阅在网页端购买，商店包内不售卖、不引导站内购买） |
| **包含购买（非 Microsoft 商务）** | 是 —— 与上面的云端订阅口径一致（桌面版允许外部购买） |
| 市场 | 全部市场；商店一览语言只加 **中文 + 英文**（应用 UI 另含日语，不影响） |
| 类别 | 照片和视频 → 实用工具 / 工具（用户选定；若可选「照片编辑」发现性更好） |
| 隐私问题「是否访问/收集/传输个人信息」 | **建议选「是」**：隐私政策明确写有账号邮箱、云端照片与元数据、服务日志、使用统计；选「否」会与政策冲突，审核易被打回。URL：`https://studio.dwphoto.top/privacy` |
| 支持联系方式 | `1634103640@qq.com` |
| 网站 | `https://studio.dwphoto.top` |
| 版权 | `Copyright © 2026 钱东吴` |
| 系统要求 | Windows 10 2004 (19041)+ x64；内存 4GB 最低 / 8GB 推荐；DirectX 未指定；**专用 GPU 内存选「未指定」**；相机不勾；键盘+鼠标；磁盘约 2GB（含模型） |
| 年龄分级 | IARC 问卷无暴力/成人/赌博项；若有「用户内容/分享」问项需如实选「是」（云端相册链接给客户交付，无公开社区/聊天），预期 3+ ~ 7+ |
| 安装到备用驱动器 | 是（MSIX 由 Windows 管理安装位置） |
| 上传数据到 OneDrive | **否** —— 应用没有 OneDrive 集成（导出到被同步的本地文件夹不算） |
| 进行录制（Win10/11） | **否** —— 应用不录音/录屏/录像 |
| 包内能力 | 已声明 `runFullTrust` + `internetClient`；无额外受限能力；允许商店签名 |
| 认证备注 | 用下方英文段落 + 审核账号（只填私有备注，绝不入库） |

### 提交流程（v0.12.0 更新已上架应用）

1. **Partner Center**：应用和服务 → `Lenspilot灵摄` → 提交更新（新建提交）。
2. **软件包**：上传 `D:\lenspilot\package\LensPilot_0.12.1.0_x64.msix`（设备家族 Windows.Desktop；架构 x64；包含 0.12.0 全部功能 + 0.12.1 验收修复；无需再上传 0.12.0 的 MSIX）。
3. **商店一览**：zh-CN 与 en-US 分别更新下列字段（其余字段沿用首次提交，不改）：
   - **简短说明 / Short description** → 用上文 0.12.1 版本
   - **完整描述 / Description** → 用上文 0.12.1 版本（含「合成工作区」「四色轮与透视」）
   - **产品功能（20 条）/ Product features (20)** → 用上文 0.12.1 版本
   - **更新说明 / What's new** → 用上文「更新说明（v0.12.1）」/「What's new (v0.12.1)」
   - **关键词 / Keywords** → 用上文 0.12.1 版本
4. **截图**：上传用 0.12.1 修复版重拍的中文/英文各 10 张 PNG 1920×1080（见「截图」章节；现有 5 张为 0.11.0 旧界面，全部替换）。
5. **其他字段**：定价、市场、隐私问卷、年龄分级、系统要求、能力等保持不变。
6. **认证备注**（英文，私有）：沿用下方段落；如审核员问及新功能，可用「HDR merging, stacking, perspective correction and color wheels run entirely locally with no additional downloads or accounts.」回答。测试账号密码只填 Partner Center 私有备注，**绝不写入仓库或文档**。
7. **提交认证**：一般 24–48 小时；被拒按报告修复后重新提交。

### 认证备注（英文，直接粘贴）

> LensPilot is a free open-source (GPL-3.0) desktop app for photographers, packaged as MSIX (desktop bridge, full trust). All app features work fully offline and without any account. On first use it downloads its AI scoring model (~45MB, CPU edition) from the developer's own server over HTTPS; the download runs in the background and never blocks the app. The built-in AI assistant uses a local LLM bundled with the app and needs no API key. HDR merging, stacking, perspective correction and color wheels run entirely locally with no additional downloads or accounts. Tethered shooting (optional, in-app guided) triggers a standard Windows UAC prompt to install a camera driver (libwdi/WinUSB); without a camera or driver the app degrades to folder-watch mode and everything else works. Cloud album delivery needs a free account (2GB storage) — it is optional, and no paid content is gated inside the app. This store build does not self-update: updates are delivered through Microsoft Store.
>
> Test account for review (free tier, cloud features): admin@pilot.com / （填你的审核密码）

### 已确认（首版提交，0.12.1 更新沿用）

- 全部市场；商店一览只加中文 + 英文；显示名 `Lenspilot灵摄`；Identity：`8DBD4893.Lenspilot` / `CN=790EAA29-BECD-41CC-8403-19746060F17A` / 发布者显示名 `东吴摄影`。
- 类别：照片和视频 → 实用工具 / 工具；定价免费；包含购买（非 Microsoft 商务）= 是；隐私问卷按已提交内容；年龄分级按已提交内容。
- 首次提交（0.11.0）已通过认证上架（Store ID `9P3Q56PMRHBB`）；0.12.1 为更新提交，包含 0.12.0 全部新功能与 0.12.1 验收修复，重点是新文案、新截图与 `LensPilot_0.12.1.0_x64.msix` 包版本。

## 商店图片（Partner Center 字段对应）

生成脚本：`python packaging/store-assets/gen-store-art.py` → 输出到 `packaging\store-assets\store-art\`

| Partner Center 字段 | 文件 | 规格 |
|---|---|---|
| 商店徽标（1:1） | `logo-300.png` / `logo-150.png` / `logo-71.png` | 300×300 / 150×150 / 71×71 PNG |
| 招贴画（9:16） | `poster-720x1080-zh.png` / `-en.png` | 720×1080 PNG |
| 酷图（1:1 Box art） | `boxart-1080x1080-zh.png` / `-en.png` | 1080×1080 PNG |

- 中文版标题：`Lenspilot灵摄`（与保留名逐字一致）；英文版：`Lenspilot`
- 深色底 + 蓝紫渐变品牌线；中文用微软雅黑粗体，英文用 Segoe UI Bold
- 均为 RGB PNG，无透明通道，符合商店图片要求

## 截图（v0.12.1 重拍：中文 / 英文各 10 张，PNG 1920×1080）

> **现有截图已过时**：`D:\lenspilot-release\tmp\store_shots\screenshots_{zh,en}\` 下的 5 张生成于 2026-12-13（v0.11.0 界面），顶部导航还没有「修图」「合成」，编辑器面板没有四色轮/透视校准，也没有 HDR/堆栈新功能。**0.12.1 商店更新需要使用 0.12.1 修复版重拍新截图**（商店最多 10 张，全部替换）。
>
> 新截图输出：`D:\lenspilot-release\tmp\store_shots_0121\screenshots_zh\` 与 `screenshots_en\`（脚本在 `store_shots.js` 基础上扩展；**不要**沿用旧目录覆盖旧版以便对比）。
>
> 规格：1920×1080、PNG、RGB 无透明通道、单张 <50MB；zh-CN 与 en-US 各一套，UI 语言随商店语言完整切换，隐藏首启引导/模型下载/登录弹窗/个人路径，使用有权的 demo 素材且**不提交到公开仓库**。

| 顺序 | 文件 | 画面（0.12.0 亮点前置） |
|---|---|---|
| 1 | `01_catalog.png` | 素材库：新顶部导航（含修图/合成）+ 24 张网格 + 文件夹树 + 检查器（星级/色标/关键词/EXIF） |
| 2 | `02_retouch_batch.png` | 修图工作区：批次网格 + 多选工具栏（粘贴编辑/AI 定调/标记导出/撤销记录） |
| 3 | `03_color_wheels.png` | 编辑器：2×2 四色轮（阴影/中间调/高光/Offset）+ 八色混色器（彩色 demo 图） |
| 4 | `04_perspective.png` | 编辑器：建筑/廊柱透视校准「自动垂直」+ 构图网格（建筑 demo 图） |
| 5 | `05_hdr_compose.png` | 合成页 HDR：包围曝光分组卡片 + 预览信息 + 结果卡片 |
| 6 | `06_stack_compose.png` | 合成页 RAW 堆栈：模式选择 + 候选 + 预览/结果（16-bit TIFF + JPEG） |
| 7 | `07_ai_cull_heat.png` | AI 选片：评分完成、分数直方图、精选阈值、热力图（0.12.1 修复版录制） |
| 8 | `08_editor_compare.png` | 编辑器：AI 定调前后同屏对比拉幕 + 参数面板 |
| 9 | `09_mask_sky.png` | 编辑器：天空蒙版 + 蒙版强度/调整面板 |
| 10 | `10_batch_export.png` | 批量导出：导出标记汇总 +「仅已标记」/最低星级筛选 + 待导出列表与导出设置入口 |

- 拍摄要点：先清空/隔离 data 或预置模型，跳过首启引导；避免 toast 刚出现时截图（0.12.1 已把 toast 移到导航栏下方并点击穿透，但商店截图中不要出现遮挡）；HDR 需要 3 张不同曝光 demo 图、堆栈 5 张同机位 demo 图、透视需要建筑竖线明显的 demo 图、色轮需要高饱和彩色 demo 图。
- 截图顺序按「素材库 → 修图工作区 → 四色轮 → 透视 → HDR → 堆栈 → AI 选片 → 前后对比 → 蒙版 → 导出」，把 0.12.0 新功能放在前 6 张。

## 常见审核风险预案

- **"应用下载可执行内容"**：模型权重是数据文件（.onnx/.gguf）而非可执行代码，Auto-tone 运行时随包内置；如被问，回复认证备注第 1 条。
- **"UAC 提权"**：联机拍摄驱动安装是可选功能，走标准 UAC 弹窗，属桌面桥（Full Trust）允许范围。
- **"账号要求"**：登录完全可选，审核员不登录即可用全部本地功能。
- **GPL 分发**：微软商店开发者协议 4(c) 明确 GPL 应用可上架（商店条款不对 GPL 软件额外设限）；源码链接已在一览与描述中给出。
