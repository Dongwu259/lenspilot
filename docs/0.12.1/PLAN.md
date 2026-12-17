# LensPilot 0.12.1 开发计划 — 首次使用验收问题修复

- 计划日期：2026-12-17
- 输入：`docs/0.12.0/ACCEPTANCE_REPORT.md`（独立子代理首次使用验收：226 项，224 PASS / 2 FAIL / 0 SKIP，0 商店发布阻断）
- 版本目标：`0.12.1` 补丁版本（修 UI/引导体验，不扩功能范围，不改编辑/合成/解码等核心算法）
- 原则：每个问题先写清复现与根因，再改代码；所有修复项都有自动化/真机验收标准；全量回归通过后再打包发布。

---

## 0. 问题总表

| 编号 | 优先级 | 验收项 | 问题摘要 | 主要涉及文件 |
|---|---|---|---|---|
| F1 | P0 | 4.6（FAIL） | 登录/注册全屏弹窗无跳过/返回/关闭入口；Esc、点遮罩无效；只能点窗口 ✕ 退出整个应用 | `src/index.html`、`src/js/app.js`、`src/css/style.css`、i18n |
| F2 | P0 | 1.4e（FAIL） | 首次模型下载全屏模态框没有按钮，不能取消/跳过，下载期间整个界面被遮挡 | `src/js/app.js`、`src/js/photo-select.js`、`src/css/style.css`、i18n |
| F3 | P0（高优先非阻断） | 日志复现 | 右上角 Toast 覆盖并拦截窗口 ✕、顶部导入/登录、编辑器右上按钮约 4–5 秒 | `src/css/style.css`、`src/js/toast.js`、`src/js/app.js` |
| F4 | P1 | 3.3 | 切换英文/日文后 `<html lang>` 仍为 `zh-CN` | `src/js/i18n.js`、`src/index.html` |
| F5 | P1 | 选片页观察 | 未选文件夹时「开始筛选」按钮未禁用（点击后有提示，非静默） | `src/js/photo-select.js`、`src/index.html` |
| F6 | P1 | 1.6 / 1.4a–1.4e | 本地模式首次启动不自动展示引导；首启约 2s 后突然弹「选择 AI 模型版本」模态框 | `src/js/app.js`、`src/js/onboarding.js`、`src/js/photo-select.js` |
| F7 | P2（观察项） | 1.4 | 小数据量导入时两阶段进度条中间态不可见（毫秒级完成，非缺陷） | `src/js/catalog.js`（可选） |
| F8 | P2（测试补充） | §2 未覆盖范围 | 登录/注册、云端、AI 助手对话、AI 选片实际评分未走完整路径（受验收约束未测，非缺陷） | `smoke_test/`、验收脚本 |

> 说明：0.12.0 已通过商店发布前验收，无阻断；如果商店先上传现有 `LensPilot_0.12.0.0_x64.msix`，本计划作为之后的 0.12.1 更新；如果希望把 F1–F3 一起带入商店首版，则需把版本号升到 `0.12.1` / MSIX `0.12.1.0` 后重打包再上传。

---

## 1. P0 修复项

### F1 登录/注册弹窗可返回应用（验收项 4.6，FAIL）

**现状 / 根因**
- `#login-overlay`（`src/index.html`）只提供 `.login-window-controls` 的最小化/关闭窗口按钮；没有任何「稍后再说 / 返回 / 跳过」按钮。
- 打开入口只有 `classList.remove('hidden')`（`src/js/app.js` 的 `setupAuth` / `#btn-open-login`，以及 `file-browser.js`、`index.html` 内联 onclick 的登录按钮），没有关闭 helper。
- 无 `Escape` 键盘监听、无遮罩点击关闭逻辑；点窗口右上角 ✕ 调用 `window.api.closeWindow()` 会直接退出应用。

**修复设计**
1. 新增统一的 `App.closeLoginOverlay()`：给 `#login-overlay` 加 `hidden`，清空 `#login-error`，隐藏 loading spinner，不退出应用、不改变当前页面与本地模式。
2. 弹窗内增加明确入口 `#btn-login-skip`（文案「稍后再说（本地使用）」/ Not now / 後で），放在弹窗右上或表单底部；点击调用 `closeLoginOverlay()`。
3. 点击遮罩关闭：`login-overlay` 上监听 click，仅当 `e.target === overlay` 时关闭。
4. 键盘关闭：`document` keydown `Escape`，当 `#login-overlay` 可见且没有正在提交的 loading 状态时调用 `closeLoginOverlay()`；不要影响其他页面 Esc 逻辑（如命令面板/裁剪）。
5. 保留窗口最小化/关闭按钮；用户主动点窗口 ✕ 仍退出应用（正常桌面行为），但登录弹窗本身有清晰返回路径。
6. 从云端锁定页/云端文件页打开登录时，关闭后仍停留在原页面并保留锁定层与提示，不自动跳转。
7. i18n：新增 `loginLater`（及如需要 `loginLaterTip`），三语齐全并加入 `smoke_test/_check_i18n_keys.js`。

**涉及文件**：`src/index.html`、`src/js/app.js`、`src/css/style.css`、`src/js/i18n-data-{zh,en,ja}.js`、`smoke_test/_check_i18n_keys.js`。

**验收标准**
- 首页点「登录」→ 分别用「稍后再说」、`Esc`、点击遮罩三种方式都能关闭弹窗回到原页面，应用进程不退出。
- 登录/注册/忘记密码三个表单切换后，关闭行为一致；正在登录提交时 Esc 不打断请求。
- 从「云端」「云端文件」锁定页打开登录并关闭，仍显示锁定层与登录按钮。
- 全程无 console 错误、无 raw i18n key。

---

### F2 首次模型下载不阻塞使用（验收项 1.4e，FAIL）

**现状 / 根因**
- 首次取消模型版本选择后，`PhotoSelect.preloadModel()` 触发 `load_model`；后端下载过程中发 `model_download_progress` 事件。
- `App.showModelDownloadModal()`（`src/js/app.js`）创建 `#model-dl-modal`：`position:fixed; inset:0; z-index:9999` 的全屏遮罩，内部只有文字/进度条，**0 个按钮**，下载完成前拦截一切导航与窗口按钮。
- 下载实际在 Python 后端独立进行，前端单纯被模态框挡住；慢网络下阻塞时长不可控。

**修复设计（推荐：后台下载 + 状态指示，彻底去掉阻断式全屏遮罩）**
1. 将 `#model-dl-modal` 改为**非阻塞小浮层**：
   - 外层不拦截点击（`pointer-events:none`，去掉全屏半透明遮罩或仅小卡片区可交互）；卡片 `pointer-events:auto`，位置放在右上/中上不覆盖标题栏按钮。
   - 卡片内提供「后台下载」按钮（`#btn-model-dl-bg`）与关闭 ✕；点击后隐藏卡片并置 `App._modelDlDismissed = true`，下载继续。
   - 不要求后端提供取消下载（取消会引入断点/清理复杂度）；「跳过」= 不阻塞当前操作 + 后台继续下载。
2. 新增顶部/状态栏轻量指示 `#model-dl-chip`（例如底栏或 titlebar 下方）：显示「AI 模型下载中 xx%」；点击可重新展开进度卡片；下载完成/失败后更新状态并自动收起（完成 toast「AI 模型已就绪」，失败 toast + 可在选片页重试）。
3. `hideModelDownloadModal`/`model_download_done`/`model_loaded`/`model_error` 兼容浮层已关闭的情况：只清理/更新状态，不依赖 DOM 存在。
4. 下载期间所有导航、导入、素材库、修图、设置按钮均可正常点击（与 F3 Toast 修复一起验证点击穿透）。
5. 选片页已有模型状态文案/进度条（`PhotoSelect.onModelDownloadProgress`）保留，作为第二展示位。
6. i18n：`appModelDlBackground`（后台下载）、`appModelDlChip`（下载中 {pct}%）、`appModelDlReadyToast` 等三语新增。

**涉及文件**：`src/js/app.js`（`showModelDownloadModal` / `updateModelDownloadProgress` / `hideModelDownloadModal`、`setupBackendEvents` 事件处理）、`src/js/photo-select.js`、`src/index.html`（chip 容器）、`src/css/style.css`、`src/js/i18n-data-{zh,en,ja}.js`、`smoke_test/_check_i18n_keys.js`。

**验收标准**
- 清空 userdata 首启 → 进入模型下载阶段时：页面可导航/可点按钮，没有全屏遮挡；「后台下载」可隐藏卡片且下载继续；顶部/状态栏 chip 显示进度并在完成时消失。
- 下载完成、失败、重试三种事件路径都不留死浮层、不产生 console 错误。
- 慢网模拟（延时/限速或 mock 事件）下仍可操作；下载完成后选片页模型状态正确就绪。

---

### F3 Toast 不覆盖、不拦截窗口与编辑器按钮（高优先非阻断）

**现状 / 根因**
- `#toast-container` 为 `position:fixed; top:16px; right:16px; z-index:10001`，位于 32px 标题栏与顶部按钮之上；容器与 `.toast` 默认可接收鼠标事件。
- 验收日志中 `elementFromPoint` 命中 `toast-container`，导致导出完成/堆栈完成等 toast 出现后约 3.7–5 秒内点击窗口 ✕、顶部控件、编辑器右上按钮无效。

**修复设计**
1. `#toast-container` 移到标题栏与导航栏下方：`top: 88px`（标题栏 32px + 导航栏 48px + 间距 8px），`right: 16px`；宽度限制 `max-width: min(420px, calc(100vw - 32px))`。
2. 让点击穿透：`#toast-container { pointer-events: none; }`；`.toast { pointer-events: none; }`；仅交互子元素恢复 `.toast a, .toast button, .toast .toast-action { pointer-events: auto; }`（撤销 toast 的「撤销」链接仍可点击）。
3. 保持现有动画与 3.76s/5s 自动消失逻辑；必要时给 `.toast` 增加 `max-width` 与文字换行，避免遮挡过大。
4. 检查 `App.pushUndo` 手工创建的 undo toast（含 `<a>` 撤销）与 `Toast.show` 生成的 toast 均符合以上规则；其他直接往 `toast-container` 塞节点的位置一并确认。
5. 不改变 z-index（toast 仍应显示在其他浮层之上，但可穿透点击）。

**涉及文件**：`src/css/style.css`、`src/js/toast.js`、`src/js/app.js`（undo toast 如需要加 class）。

**验收标准**
- 触发各类 toast（预设应用、粘贴编辑、导出完成、堆栈完成、撤销 toast）后立即用 `document.elementFromPoint` 检查窗口 ✕、顶部按钮、编辑器右上按钮的中心命中目标必须是按钮本身，不是 `toast-container`/`.toast`。
- 撤销 toast 上的「撤销」链接仍可正常点击并执行撤销。
- toast 视觉位置在导航栏下方，不遮挡窗口控制与顶部导航按钮。

---

## 2. P1 修复项

### F4 `<html lang>` 随界面语言同步（验收项 3.3）

- **现状**：`I18N.setLang(lang)` 只更新 `current`/localStorage 并调用 `applyDOM()`；`document.documentElement.lang` 初始为 `zh-CN` 后不再变化。
- **修复**：在 `I18N` 增加 `LANG_ATTR = { zh: 'zh-CN', en: 'en', ja: 'ja' }`；`setLang()` 与 `applyDOM()`（或初始化时）设置 `document.documentElement.lang = LANG_ATTR[this.current] || 'zh-CN'`；进入应用首次 `applyDOM` 时也同步（兼容已保存语言偏好）。
- **验收**：设置页切换 English → `<html lang="en">`；切日本語 → `ja`；切回中文 → `zh-CN`；重启后保持匹配；辅助技术/语义正确，无 console 错误。

### F5 未选文件夹时禁用「开始筛选」（选片页观察项）

- **现状**：`#btn-start-scoring` 初始 disabled，但 `PhotoSelect.preloadModel()` 加载成功后无条件 `UI.setButton('btn-start-scoring', true)`，导致没有文件夹也可点；`startScoring()` 里虽有 `!this.sourceFolder` 提示，但按钮状态不准确。
- **修复**：
  1. 新增 `PhotoSelect._refreshStartButton()`：仅当 `modelLoaded && !!sourceFolder && !processing && !_loadingModel` 时启用，否则 disabled；保留 `startScoring()` 内的防御性 toast。
  2. 替换所有直接 `UI.setButton('btn-start-scoring', true/false)` 的位置：`preloadModel()` 成功/失败、扫描/选文件夹/清空、评分开始/取消/完成/失败、页面进入等。
  3. 无文件夹时给按钮加 `title`/提示文案（i18n 已有 `psSelectFolderDot` 类提示可复用或新增）。
- **验收**：首启完成模型加载但未选文件夹时按钮 disabled；选择文件夹后启用；清空文件夹/取消后按状态恢复；点击仍能开始评分；无模型/加载中保持 disabled。

### F6 本地首启引导 + 去掉首启突兀模型选择弹窗（1.6 / 1.4a–1.4e）

- **现状**：
  - `App.init` 中 `_maybeOpenOnboarding()` 里有 `if (!this.user) return false;`，本地模式（不登录）首启永远不会自动显示 3 步向导；但向导本身没有云端步骤（步骤=拷卡目录、模型后端、试评文件夹），设置页「重新打开」可正常使用。
  - 本地首启约 2 秒后 `PhotoSelect.preloadModel()` 发现无模型/无偏好，弹 `_showBackendPicker` 模态框；用户刚看到首页就被打断。
- **修复设计**：
  1. **本地首启自动展示引导**：去掉 `_maybeOpenOnboarding()` 的 `this.user` 限制（`Onboarding.shouldShow()` 仍只对未完成用户返回 true，完成/跳过写 `onboarding_done=1`）；`init` 的 `showOnboarding` 抑制 preload 逻辑保留；登录后不重复弹。更新 `app.js` 顶部注释（向导不含云端步骤，本地/云端均首启一次）。
  2. **模型版本选择只在引导/主动切换中出现**：启动时自动预加载不再弹 `_showBackendPicker`。`PhotoSelect.preloadModel(opts)` 支持 `autoDefault`：无偏好且无模型时默认 `onnx`（CPU，商店版唯一/通用）写入偏好并静默后台下载（使用 F2 非阻塞进度指示）；用户可在引导第 2 步选择 GPU，或在选片页点「切换模型后端」主动选择。保留 `_showBackendPicker` 给 `switchBackend` 与引导使用。
  3. 引导第 2 步选好后端后保存偏好，关闭引导后的 `preloadModel()` 直接按偏好加载/下载；跳过引导则在关闭时自动按默认 CPU ONNX 后台预加载（非阻塞），不弹模态框。
  4. 引导第 1 步仍要求填写拷卡目录才能「下一步」，但「跳过」始终可用；可补充一句「可稍后在设置中修改」。
- **涉及文件**：`src/js/app.js`、`src/js/onboarding.js`、`src/js/photo-select.js`、i18n（若新增文案）。
- **验收**：
  - 全新 userdata、未登录启动：2s 内自动弹 3 步引导；可完整走完或「跳过」；关闭后不弹任何模型选择模态框；模型按 CPU 默认后台下载（F2 非阻塞指示）并可正常用于选片。
  - 在引导第 2 步选 GPU（GPU 包且 CUDA 可用）后，选片页设备/后端正确。
  - 已完成引导用户重启不再弹引导、不再弹模型选择；设置页「重新打开」仍可打开。
  - 登录云账号首启同样只弹一次引导。

---

## 3. P2 / 观察项与测试补充

### F7 小数据量导入进度中间态（观察项，可选）
10 张小图导入在毫秒级完成，进度条中间态不可见但 toast/后台元数据提示正常。不视为缺陷；若顺手优化，仅在后台元数据补全时保持 toast 可见（或在素材库顶部显示 `元数据补全中 N/M`）至少 600ms，**不要人为拖慢导入**。默认不改。

### F8 验收覆盖补充（非缺陷）
以下路径在原验收中因避免真实账号/真实数据而未测，0.12.1 回归时补充本地可验证部分：
- 登录/注册/忘记密码 UI 流程（F1 关闭路径 + 空表单校验），不连生产账号；可用本地 mock/拦截请求或仅验证 UI 交互。
- 云端未登录锁定层已有覆盖；登录后的云上传/云相册保持手工冒烟（使用测试账号与脱敏数据，不写仓库）。
- AI 助手无 Key 空状态已覆盖；可选配置假 Key 验证错误提示；不在仓库写真实 Key。
- AI 选片实际评分：用 10 张小图在 GPU 包跑一次 `score_photos`，验证结果网格/分数/热力图正常（验收阶段未选文件夹只测了空状态）。

---

## 4. 实施顺序与验证计划

### 4.1 顺序
1. **F3 Toast**（CSS/JS 小改，先解除所有 UI 测试的点击拦截干扰）。
2. **F1 登录弹窗关闭**（含 i18n）。
3. **F2 模型下载非阻塞**（含 chip/进度状态）。
4. **F4 `<html lang>`**、**F5 开始筛选按钮状态**。
5. **F6 本地首启引导 + 去掉自动模型选择弹窗**（最后改，避免和 F2 竞态；需要更新既有验收预期）。
6. F7/F8 按时间决定。

### 4.2 新增/更新测试
- 新增 CDP 真机验证脚本（建议 `D:\lenspilot-release\verify_0121_ui.js`，独立 userdata 与临时素材）：
  - F1：打开登录 → 按钮/Esc/遮罩三种关闭；窗口未退出；云端锁定页打开→关闭仍在原页。
  - F2：清空 userdata 首启取消/跳过 → 下载阶段点击导航可用；后台下载按钮隐藏卡片；chip 进度与完成消失；无全屏遮挡。
  - F3：触发 toast 后对标题栏 ✕、顶部按钮、编辑器右上按钮做 `elementFromPoint` 断言；撤销 toast 链接可点。
  - F4：切换语言后检查 `<html lang>`。
  - F5：模型加载后无文件夹按钮 disabled；选文件夹 enabled。
  - F6：本地首启自动弹引导；跳过/完成后再无模型选择弹窗；重启不重复。
- 更新 `smoke_test/_check_i18n_keys.js`（新增 key 三语齐全）、`test_command_consistency.py`（无后端命令变更）、相关 JS/Electron 测试。
- 重跑 0.12.0 全量验收脚本的受影响阶段（stage1、stage3、stage4、stage7），并把 F1/F2 的 FAIL 改为 PASS；截图更新。

### 4.3 发布前检查（若发布 0.12.1）
- 版本号：`electron_app/package.json` 0.12.1、`installer-win-{cpu,gpu}.iss`、`build-win-*.bat`、`packaging/msix/appx-identity.json` → `0.12.1.0`、`listing.md` / 站点文案。
- 构建 CPU/GPU 安装包与未签名 MSIX；执行打包版后端校验（CPU/GPU 各 18 项）。
- 本地测试全过 → git commit/push → GitHub Release v0.12.1 + 官网 update_site → Partner Center 上传 MSIX 更新（或若商店尚未上传 0.12.0，可直接用 0.12.1.0）。

### 4.4 风险与注意
- 登录弹窗 inline onclick 打开入口分散在 `index.html`、`file-browser.js`、`app.js`，关闭 helper 要统一且不破坏页面上下文。
- Toast `pointer-events:none` 后确认撤销链接、未来可能加入的 toast 按钮仍可点击；不要误伤拖拽/框选。
- F2/F6 涉及 `preloadModel` 的异步时序与 `model_loaded`/`model_download_done`/`model_error` 事件，必须用清空 userdata 的真机场景验证；不要在 `_loadingModel` 并发时重复启动下载。
- 引导自动弹出后，原来验收「本地首启无欢迎页」的预期需更新为「本地首启自动 3 步引导（可跳过）」。
- 0.12.1 只修体验问题，不动 `.edit.json`、渲染管线、HDR/堆栈/透视/色轮算法，避免引入功能回退。

## 5. 明确不做（0.12.1 之外 /  backlog）
- 全景拼接合入合成页标签（0.12.0 中为说明性占位；全景仍从修图页入口，后续版本再整合）。
- 新的修图功能/模型能力（lr-v1 仍为长期研究线，不宣传、不进包）。
- 引入复杂的模型下载取消/断点管理（F2 用后台继续即可）。
