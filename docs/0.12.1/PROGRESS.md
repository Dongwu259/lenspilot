# LensPilot 0.12.1 进度 / 交接

- 日期：2026-12-18
- 目标：修复 `docs/0.12.0/ACCEPTANCE_REPORT.md` 的 F1–F6 体验问题；打包 0.12.1；用 0.12.1 重拍商店中英文截图 10 张；宣传片重制交给独立子代理（方案 `D:\lenspilot-release\promo-video-plan-v3.md`）。

## 已完成代码修复

| 项 | 状态 | 说明 |
|---|---|---|
| F1 登录/注册弹窗可关闭 | 完成 | `index.html` 新增 `#btn-login-skip`（`loginLater` 三语）；`App.openLoginOverlay()/closeLoginOverlay()`；`setupLoginUI` 绑定按钮 / 点击遮罩 / Esc（忘记密码 Esc 返回登录表单）；`file-browser.js` 401 路径改用 `openLoginOverlay()`。 |
| F2 模型下载非阻塞 | 完成 | `app.js` `#model-dl-modal` 改为 `.model-dl-card` 小卡片（无全屏遮罩），提供「后台下载」按钮；状态栏 chip `#model-dl-chip`（`model-dl-chip-text` / `model-dl-chip-fill`）显示进度、点击重开；完成后清理 + toast `appModelDlReadyToast`；旧的 `_modelDlDismissed/_modelDlActive` 状态处理重复事件。 |
| F3 Toast 遮挡/拦截 | 完成 | `style.css` `#toast-container` 移到 `top:88px`（标题栏 32 + 导航栏 48 + 8），`pointer-events:none`；`.toast` 穿透，`.toast a/button/.toast-action` 恢复可点击（撤销链接可点）。 |
| F4 html lang | 完成 | `i18n.js` 新增 `_langAttr`，`applyDOM()` 顶部设置 `document.documentElement.lang`（zh→zh-CN/en→en/ja→ja）。 |
| F5 开始筛选禁用 | 完成 | `photo-select.js` 新增 `_refreshStartButton()`（`modelLoaded && sourceFolder && !processing && !_loadingModel`），替换 preloadModel/switchBackend/openFolder/browse/start/cancel/score_done/model_loaded/onModelDownloadProgress 等直接 setButton。 |
| F6 本地首启引导/模型选择 | 完成 | `app.js` `_maybeOpenOnboarding()` 去掉 `this.user` 限制（本地首启自动 3 步引导，可跳过）；`photo-select.js` `preloadModel()` 不再弹 `_showBackendPicker`，无偏好默认 `onnx` 并写入偏好，在引导第 2 步或选片页「切换模型后端」主动选择；`modelLoaded=false` 时刷新按钮。 |
| i18n | 完成 | 新 key：`loginLater`、`appModelDlBackground`、`appModelDlChip`、`appModelDlChipTitle`、`appModelDlReadyToast`；`smoke_test/_check_i18n_keys.js` 已登记，453 keys × zh/en/ja 全部齐。 |

## 测试

- 新增 `smoke_test/test_0121_ui.js`（Electron 渲染层）：F1–F6 共 37 项全部通过。
- `smoke_test/test_renderer.js`：26 项通过（已在首启自动引导后关闭，避免误挡模型预加载）。
- `test_update_download.js` 29 项通过；`test_batch_fields_js.mjs` 18 项通过；`test_p3_preset_scale.mjs` 通过；i18n 453 项通过；`test_command_consistency.py` 0 failure（71 命令）；`test_p0_upgrade.py` 通过。
- 打包版真机验证 `D:\lenspilot-release\verify_0121_ui.js`（0.12.1 最终 CPU win-unpacked，真实后端 + CDP）：**18/18 PASS**（版本 0.12.1、本地首启引导、跳过引导自动 ONNX 加载且无选择框、登录弹窗按钮/Esc/遮罩关闭、模型下载小卡片+后台下载+chip、Toast top=88 且穿透、撤销链接可点、html lang、开始筛选禁用、0 console 错误）。
- 打包版后端校验 `D:\lenspilot-release\tmp\verify_phase012_bundle.py`（最终 CPU service.exe）：**18 passed, 0 failed**（71 命令、HDR 10-bit、堆栈、透视 8.1°、color_wheels、打包后服务正常）。
- MSIX 校验：`LensPilot_0.12.1.0_x64.msix` Manifest Version=`0.12.1.0`、Identity=`8DBD4893.Lenspilot`、DisplayName=`Lenspilot灵摄`、Windows.Desktop；`resources/app.asar` 内 version=0.12.1、style.css 含 `top:88px`、model-dl-card；无 `win-unpacked/data` 残留（168 个 data 条目均为 cv2 数据文件）。CPU/MSIX 均从 clean CPU backend 重建；GPU 安装包构建日志无 `win-unpacked\data` 条目（10,145 条压缩记录）。

## 构建产物（最终，全部包含 top:88px 最终源码）

| 产物 | 大小 | SHA-256 |
|---|---:|---|
| `D:\lenspilot\package\LensPilot-Win-CPU-Setup-0.12.1.exe` | 345,613,328 | `f347f32656908f8c4e71670ff9043a9b10e3cc323aefcaa13a5f8e5de15aaa63` |
| `D:\lenspilot\package\LensPilot-Win-GPU-Setup-0.12.1.exe` | 2,059,345,711 | `cd8a5ff40503b236bad4ac767b2ce99458fd3d818096624d2e4c7198f041e642` |
| `D:\lenspilot\package\LensPilot_0.12.1.0_x64.msix` | 499,901,971 | （商店上传用，未签名） |

- 说明：GPU 安装包 0.12.1 为 ~2.1GB（比 0.12.0 的 ~1.7GB 大，因 GPU 构建重建并包含完整 CUDA llama-server 运行时；`update_site.py` 已按实际大小写入官网，`release-notes-v0.12.1.md` 已改为约 2.1GB）。
- 为腾出 D 盘空间，旧版本 0.9.0/0.9.1/0.9.2/0.10.0/0.11.0 安装包与 MSIX 已移动到 `E:\lenspilot-archive\package\`（未删除）；0.12.0/0.12.1 保留在 `D:\lenspilot\package\`。
- 构建提速：GPU 构建完成后，CPU/MSIX 使用从 0.12.1 MSIX 提取的同一 CPU backend（`E:\lenspilot-archive\cpu_service_0121`）+ clean-before-build + `npm run build` + iscc + `build-win-store.bat` 重建，确保三件套都是最终源码与干净 CPU 后端。

## 版本与文档

- 版本号已升至 0.12.1：`package.json`、`installer-win-{cpu,gpu}.iss`、`build-win-{cpu,gpu}.bat`、`packaging/msix/appx-identity.json`（`0.12.1.0`）。
- `docs/0.12.1/CHANGELOG.md`、`D:\lenspilot-release\release-notes-v0.12.1.md` 已写。
- `electron_app/packaging/store-assets/listing.md` 已更新为 v0.12.1（简短说明/完整描述/20 功能保持 0.12 新功能；更新说明合并 0.12.0 功能 + 0.12.1 修复；MSIX 操作步骤改为 `LensPilot_0.12.1.0_x64.msix`；截图章节改为 v0.12.1 使用 0.12.1 修复版重拍）。
- `D:\lenspilot-release\publish.py` 已改 TAG/资产/标题 v0.12.1；`update_site.py` 已改 VER/PREV 0.12.1/0.12.0 及 0.12.1 修复版 changelog 条目。
- 构建脚本 `D:\lenspilot-release\build-all.bat` 已完成 0.12.1 三件套构建（CPU → MSIX → GPU），随后按最终源码重建 CPU + MSIX。

## 商店截图（已完成）

- 脚本：`D:\lenspilot-release\store_shots_0121.js`（使用 `tmp/store_shots_0121/cdp.js`，Electron CDP `Emulation.setDeviceMetricsOverride` 固定 1920×1080）。
- 输出：`D:\lenspilot-release\tmp\store_shots_0121\screenshots_zh\` 与 `screenshots_en\`，各 10 张 PNG 1920×1080（约 50KB–1.1MB），文件名与 `listing.md` 截图清单一致：
  `01_catalog.png`、`02_retouch_batch.png`、`03_color_wheels.png`、`04_perspective.png`、`05_hdr_compose.png`、`06_stack_compose.png`、`07_ai_cull_heat.png`、`08_editor_compare.png`、`09_mask_sky.png`、`10_batch_export.png`。
- 素材：`tmp/store_shots_0121/assets/`（24 张 demo 照片含 color/sky/building/portrait；HDR 3 张 `hdr_demo/lake-2ev.jpg|lake_0ev.jpg|lake+2ev.jpg`；堆栈 5 张 `stack_demo/stack_0..4.jpg`；建筑图由真实 demo 照片施加受控透视生成，用于自动垂直演示）。
- 拍摄时避开了首启引导/模型下载/登录弹窗/toast；08/09 关闭了透视图层网格与 AI 卡片残留；中英文界面全量切换；console 错误 0。
- 截图使用 0.12.1 修复版（GPU 包 UI 与 CPU 商店包同源；脚本运行于 0.12.1 win-unpacked）。

## 发布

- GitHub Release v0.12.1 **已发布**：https://github.com/Dongwu259/lenspilot/releases/tag/v0.12.1 （release id 486672593；CPU asset 896702049，GPU asset 896749045；首次 GPU 上传 504 超时后自动重试成功，492s；公共下载 CPU/GPU 均 HTTP 200）。源码 `main` 已 push 到 `513596b`，tag v0.12.1 已移到 `513596b`。
- 官网已更新并部署：`update_site.py --apply --date 2026-12-18` 写入 5 个页面（含 0.12.1 修复版 changelog 条目，CPU ~346MB / GPU ~2.1GB 实际大小与新 sha256）；studio-server 提交 `a839e42`；`deploy-client.py --host 118.178.108.84 --port 24` 部署 182/182 成功；生产 `https://studio.dwphoto.top/version.json` 返回 `0.12.1`，landing 含 v0.12.1 无 v0.12.0。
- 微软商店：`D:\lenspilot\package\LensPilot_0.12.1.0_x64.msix` 已就绪（未签名），文案/截图见 `listing.md`，待用户手动在 Partner Center 上传提交。
- 宣传片重制 **已完成**（独立 general-purpose 子代理，使用 0.12.1 修复版 + `E:\flybh\lenspilot_promo`）：`out\LensPilot_0.12.1_90s_1920x1080.mp4`（90s，84.5MiB）、`LensPilot_0.12.1_90s_1080x1920.mp4`（90s，81.7MiB）、`LensPilot_0.12.1_15s_1080x1920.mp4`（15s，21.7MiB）、`LensPilot_0.12.1_30s_1920x1080.mp4`（30s，39.1MiB）、`LensPilot_0.12.1_30s_1080x1920.mp4`（30s，39.7MiB）；新版 8 段 60fps 桌面录屏 `rec\rec_0121_*.mp4`（catalog/pick/wb/editor/color/persp/hdr/stack），时间线 `web\timeline{_15,_30}.json`、模板 `web\long_0121.js/html`、音床 `audio\long_bed_0121.wav` 等；旧 v0.9.2 成片已归档到 `out\v092_archive\`；QA 抽帧 `out\_qa_0121\`。未上传/发布。限制：CPU 包 AI 修图显示规则层建议（视频跳切掉提示条，未宣称 lr-v1）；云端段复用既有脱敏手机/网页相册片段；demo 素材为 JPEG 无 ARW/HEIC，字幕未宣称。

## 待办

1. 用户在 Microsoft Partner Center 手动上传 `LensPilot_0.12.1.0_x64.msix`，粘贴 `listing.md` v0.12.1 文案与认证备注，上传 `tmp/store_shots_0121/screenshots_{zh,en}/` 各 10 张截图并提交认证。
2. 如需要，把新宣传片上传到 B站/抖音/官网/GitHub README；目前仅在本地 `E:\flybh\lenspilot_promo\out\`（未发布）。
