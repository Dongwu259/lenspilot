# Microsoft Store 上架材料 — LensPilot v0.11.0

> Partner Center 提交流程见文末「操作清单」。素材：`store-logo-300x300.png`、
> `hero-1920x1080-zh/en.png`、`../msix/Assets/`（包内磁贴图标）。截图见「截图清单」。

---

## zh-CN（简体中文，主语言）

**产品名称（保留名建议）**：LensPilot

**商店显示名**：LensPilot - AI 摄影师工作流

**简短说明（搜索结果摘要）**：
AI 摄影师工作流软件：智能选片、一键修图、批量调色、客户交付。开源免费，AI 全部本地运行，照片不出你的电脑。

**完整描述**：

LensPilot 把摄影师从拷卡到交付的完整流程装进一个桌面应用：导入 → 目录管理 → AI 选片 → AI 修图 → 精修 → 客户交付。软件开源免费（GPL-3.0），AI 推理全部在你的电脑上完成，照片像素不经手任何第三方服务器。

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
· 预设卡片墙：悬停即时预览，从你自己的成片中学习风格
· 支持 XMP 预设导入导出，与主流修图软件互通

【专业编辑器】
· RAW 格式支持（Canon / Nikon / Sony / Fuji 等）
· 分阶段修图：构图 → 曝光 → 色彩 → 风格，逐步推进
· 构图候选与自动找平、Compare / Survey 对比模式、缩放到 1600% 检查细节
· 批量导出可中断、断点续传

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
· 首次使用会自动下载 AI 模型权重（约 50MB，断点续传 + SHA256 校验）

【说明】
· 本商店版本为 CPU 推理版，适用于所有 Windows 10/11 x64 电脑；NVIDIA GPU 加速版请到 GitHub Releases 下载
· 联机拍摄首次使用时需按软件内指引安装相机驱动（Windows 会弹出管理员确认）
· 云端功能需登录免费账号，可完全跳过

**更新说明（v0.11.0 首发版本）**：
首个 Microsoft Store 版本：目录管理（RAW+JPEG 堆叠）、AI 选片、AI 修图（含整批 AI 定调）、专业编辑器、数字员工、客户交付全功能开放。开源版移除了所有功能限制，云端存储为可选订阅。

**关键词（7 个，每个 ≤30 字符）**：
摄影修图 / AI选片 / RAW编辑 / 照片调色 / 摄影师工具 / 批量修图 / XMP预设

**类别**：照片和视频（Photo & video）
**子类别**：照片编辑

**年龄分级**：问卷全部选"否"，预期分级 3+（Everyone）

---

## en-US（英语）

**Store display name**: LensPilot - AI Photo Workflow

**Short description**:
AI workflow for photographers: smart culling, one-click retouching, batch color grading, and client delivery. Free & open source. All AI runs locally — your photos never leave your PC.

**Description**:

LensPilot puts the whole photographer workflow — import, catalog, AI culling, AI retouching, fine editing, client delivery — into one desktop app. It is free and open source (GPL-3.0), and every AI inference runs on your own machine: photo pixels are never uploaded to any third-party server.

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
· Preset card wall with hover preview; learn a look from your own finished work
· XMP preset import/export, interoperable with mainstream editors

[Pro Editor]
· RAW support (Canon / Nikon / Sony / Fuji and more)
· Stage-wise editing: crop → exposure → color → style
· Crop candidates with auto-level, Compare / Survey modes, up to 1600% zoom
· Interruptible batch export with resume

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
· First run downloads model weights (~50MB, resumable, SHA256-verified)

[Notes]
· This store build is the CPU edition for all Windows 10/11 x64 PCs; the NVIDIA GPU build is on GitHub Releases
· Tethered shooting needs a camera driver install on first use (Windows UAC prompt)
· Cloud features need a free account and can be skipped entirely

**What's new (v0.11.0)**:
First Microsoft Store release: catalog management with RAW+JPEG stacks, AI culling, AI retouching (including batch AI tone), pro editor, digital employee and client delivery, all unlocked. The open-source edition has no feature gates; cloud storage is an optional subscription.

**Keywords**: photography / AI culling / RAW editor / photo grading / retouching / batch edit / XMP presets

**Category**: Photo & video

---

## Partner Center 操作清单（v0.11.0 首次发布）

### 先要拿到的 3 个值（Partner Center → 应用和服务 → 你的应用 → 应用标识）

| 字段 | 示例 | 用途 |
|---|---|---|
| Package/Identity/Name | `12345Dongwu259.LensPilot` | 填 `appx-identity.json` 的 `identityName` |
| Package/Identity/Publisher | `CN=8A4F3C2E-...` | 填 `publisher`（必须逐字符一致） |
| Publisher display name | `Dongwu259` | 填 `publisherDisplayName` |

拿到后：改 `electron_app/packaging/msix/appx-identity.json` → `cd electron_app && build-win-store.bat` → 产物 `package\LensPilot_0.11.0.0_x64.msix`（未签名，商店上传用；**不要**对商店包自签名）。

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

### 提交流程

1. **注册开发者账号**：https://developer.microsoft.com/microsoft-store → 个人账号一次性 $19；实名完成后才能提交。
2. **保留应用名称**：新建应用 → 保留 `LensPilot` → 复制上面 3 个标识值。
3. **重新打包**：填 identity → `build-win-store.bat` → 得到未签名 `0.11.0.0` MSIX。
4. **提交 → 软件包**：上传 MSIX；设备家族选 Windows.Desktop；架构 x64。
5. **商店一览**：按上文 zh-CN / en-US 填写；上传 store-logo-300x300.png、hero-1920x1080、截图（≥1 张，建议 4–8 张）。
6. **属性**：类别=照片和视频；声明应用含 GPL-3.0 开源代码并给源码链接；可访问性按默认。
7. **年龄分级**：问卷全部「否」。
8. **认证备注**（英文，私有）：见下方；测试账号密码只放这里。
9. **提交认证**：一般 24–48 小时；被拒按报告修复后重新提交（包版本号会自动 +1）。

### 认证备注（英文，直接粘贴）

> LensPilot is a free open-source (GPL-3.0) desktop app for photographers, packaged as MSIX (desktop bridge, full trust). All app features work fully offline and without any account. On first use it downloads its AI scoring model (~45MB, CPU edition) from the developer's own server over HTTPS; the built-in AI assistant uses a local LLM bundled with the app and needs no API key. Tethered shooting (optional, in-app guided) triggers a standard Windows UAC prompt to install a camera driver (libwdi/WinUSB); without a camera or driver the app degrades to folder-watch mode and everything else works. Cloud album delivery needs a free account (2GB storage) — it is optional, and no paid content is gated inside the app. This store build does not self-update: updates are delivered through Microsoft Store.
>
> Test account for review (free tier, cloud features): admin@pilot.com / （填你的审核密码）

### 首次发布前还需要你确认的 2 件事

1. **Identity 三个值**：Partner Center 保留名后复制给我，我改 identity 并重打 MSIX（约 5 分钟）。
2. **隐私问题改选「是」**：当前你选的是「否」，但这与隐私政策里的账号/云端照片/日志/统计条款冲突，建议提交前改掉。

已确认：全部市场；商店一览只加中英文；显示名 `Lenspilot灵摄`；截图由我生成 5 张 1920×1080。

## 截图（已生成 5 张，1920×1080）

路径：`D:\lenspilot-release\tmp\store_shots\shots_1920\`（JPEG q93，约 180–230KB/张）

| 文件 | 画面 |
|---|---|
| `01_catalog.jpg` | 目录管理：24 张网格 + 文件夹树 + 检查器（5 星 / EXIF / 关键词） |
| `02_cull_heat.jpg` | AI 选片：24/24 评分完成、分数直方图、精选阈值、首卡热力图 |
| `03_editor_compare.jpg` | 编辑器：AI 修图参数卡 + 前后同屏对比拉幕 |
| `04_mask_sky.jpg` | 蒙版：天空蒙版 v2 红色范围 + 蒙版强度/调整面板 |
| `05_export.jpg` | 批量导出：格式/质量/尺寸/色彩空间/水印/目标文件夹 |

> 截图使用真人 demo 素材（用户自己的作品），**未提交到公开仓库**；Partner Center 上传这 5 个文件即可。
> 规格：1920×1080、JPEG、单张 <50MB，满足桌面应用 ≥1366×768 的要求。

## 常见审核风险预案

- **"应用下载可执行内容"**：模型权重是数据文件（.onnx/.gguf）而非可执行代码，Auto-tone 运行时随包内置；如被问，回复认证备注第 1 条。
- **"UAC 提权"**：联机拍摄驱动安装是可选功能，走标准 UAC 弹窗，属桌面桥（Full Trust）允许范围。
- **"账号要求"**：登录完全可选，审核员不登录即可用全部本地功能。
- **GPL 分发**：微软商店开发者协议 4(c) 明确 GPL 应用可上架（商店条款不对 GPL 软件额外设限）；源码链接已在一览与描述中给出。
