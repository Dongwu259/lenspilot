# LensPilot 0.12.1 进度 / 交接

- 日期：2026-12-17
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
- 待补：0.12.1 打包版 CPU/GPU 后端校验（18 项 ×2）、真机 CDP 验收（F1–F6 + 原验收 stage1/3/4/7 回归）、MSIX 校验。

## 版本与文档

- 版本号已升至 0.12.1：`package.json`、`installer-win-{cpu,gpu}.iss`、`build-win-{cpu,gpu}.bat`、`packaging/msix/appx-identity.json`（`0.12.1.0`）。
- `docs/0.12.1/CHANGELOG.md`、`D:\lenspilot-release\release-notes-v0.12.1.md` 已写。
- `electron_app/packaging/store-assets/listing.md` 已更新为 v0.12.1（简短说明/完整描述/20 功能保持 0.12 新功能；更新说明合并 0.12.0 功能 + 0.12.1 修复；MSIX 操作步骤改为 `LensPilot_0.12.1.0_x64.msix`；截图章节改为 v0.12.1 使用 0.12.1 修复版重拍）。
- `D:\lenspilot-release\publish.py` 已改 TAG/资产/标题 v0.12.1；`update_site.py` 已改 VER/PREV 0.12.1/0.12.0 及 0.12.1 修复版 changelog 条目。
- 构建脚本 `D:\lenspilot-release\build-all.bat` 已启动 0.12.1 三件套构建（CPU → MSIX → GPU）。

## 构建注意（重要）

- 构建过程中发现 F3 的 `top:44px` 仍会视觉覆盖导航栏（标题栏 32 + 导航栏 48 = 80），已将 CSS 改为 `top:88px`。CPU 安装包与 MSIX 在改动前已完成，**GPU 阶段会按新源码重建 app.asar/GPU 安装包；构建结束后必须重跑 `build-win-cpu.bat` 再跑 `build-win-store.bat`**，确保 CPU 安装包、MSIX、GPU 安装包三件套都包含 `top:88px` 的最终源码。最后核对 `app.asar` 内 style.css 或版本号与构建时间。

## 待办

1. 等构建结束，重跑 CPU + MSIX（保证三件套为新 CSS），校验产物大小/哈希/MSIX identity，执行打包版后端校验。
2. 用 0.12.1 修复版重跑真机验收（`D:\lenspilot-release\verify_0121_ui.js` 待写/或复用 acceptance stage + 新测试）并更新验收记录。
3. 用 `D:\lenspilot-release\store_shots_0121.js` 重拍 zh/en 各 10 张 1920×1080 截图（脚本已写好、素材已生成在 `tmp/store_shots_0121/assets/`；待 0.12.1 GPU 包完成后运行并逐张检查）。
4. 派发独立子代理按 `D:\lenspilot-release\promo-video-plan-v3.md` 重拍宣传片（使用 0.12.1 修复版、现有 `E:\flybh\lenspilot_promo` 工作区）。
5. GitHub Release v0.12.1（`publish.py`）、官网 `update_site.py --apply` + deploy-client、更新 memory/最终汇报。
