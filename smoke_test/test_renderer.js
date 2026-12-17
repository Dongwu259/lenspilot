#!/usr/bin/env node
/**
 * smoke_test/test_renderer.js — 渲染层（index.html + app.js + photo-select.js）接线回归
 *
 * 用 Electron 加载真实页面和真实 preload，但把主进程 IPC 全部打桩（不启动 Python、
 * 不碰用户数据、不弹窗）。覆盖「后端掉线」相关的 UI 修复：
 *
 *   1. 新增文案三语齐全（GPU 回退 / 后端启动失败 / 连续崩溃 / 校准失败）
 *   2. 后端进程退出 → 前端丢掉「模型已加载」缓存并显示原因；恢复后自动重新加载模型
 *   3. 模型以 CPU 回退加载 → 页面有明确提示，而不是只显示一个 CPU
 *   4. 审美偏好校准：RAW/HEIC 用后端缩略图显示（原图 Chromium 解不了），
 *      record_comparison 返回 {error} 时不再计为成功
 *   5. 状态栏点击可手动重连后端
 *   6. 应用内更新：安装包由主进程下载（URL/校验值选择、进度、安装按钮、失败原因）
 *
 * 用法（需要已 npm install）：
 *   node_modules/electron/dist/electron.exe smoke_test/test_renderer.js
 */
'use strict';
const { app, BrowserWindow, ipcMain, protocol } = require('electron');
const fs = require('fs');
const os = require('os');
const path = require('path');

const APP = path.resolve(__dirname, '..', 'electron_app');
const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-renderer-'));
app.setPath('userData', userData);          // 绝不触碰真实用户数据

// 与 main.js 一致：local-image:// 是特权 scheme。这里对任何路径都回一张 1×1 PNG，
// 这样「原图」算作加载成功 —— 前端的 onerror 缩略图兜底不会被误触发。
protocol.registerSchemesAsPrivileged([{
  scheme: 'local-image',
  privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, bypassCSP: false },
}]);
const PNG_1PX = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');

const PASSED = [], FAILED = [], CONSOLE = [];
const ok = (m) => { PASSED.push(m); console.log(`  [OK] ${m}`); };
const check = (c, m) => { (c ? ok(m) : (FAILED.push(m), console.log(`  [FAIL] ${m}`))); };
const section = (t) => console.log(`\n── ${t}`);

// ── IPC 打桩 ──
const calls = [];
let comparisonReply = null;
let recordReply = { ok: true, comparisons: 1 };
const RESP = {
  get_config: { config: { presets: { '微单照片+视频': { photo_scan_path: 'DCIM', video_scan_path: 'DCIM' } },
    current_preset: '微单照片+视频' } },
  get_backend_pref: { backend: 'pytorch', cuda_available: true, torch_importable: true, package_type: 'gpu',
    has_onnx: false, has_pth: true, has_any_model: true, loaded_backend: null },
  load_model: { model_name: 'resnet18 (pytorch)', device: 'CPU', img_size: 224,
    fallback_reason: 'CUDA error: no kernel image is available for execution on the device' },
  get_calibration_status: { calibration_ready: false, calibration_pairs: 0, elo_comparisons: 0,
    elo_rated: 0, feature_samples: 0, feedback_keeps: 0, feedback_rejects: 0 },
};
for (const ch of ['select-folder', 'select-save', 'open-folder', 'show-message', 'show-input', 'open-url',
  'show-item-in-folder', 'agent-export-history', 'agent-import-history']) {
  ipcMain.handle(ch, () => null);
}
// 应用内更新：下载在主进程完成，这里打桩它的返回（路径）与进度事件
const dlCalls = [], installs = [];
let dlReply = { path: 'C:\Temp\lenspilot-update\LensPilot-Setup-9.9.9.exe' };
ipcMain.handle('download-update', (e, params) => {
  dlCalls.push(params);
  if (dlReply && dlReply.reject) throw new Error(dlReply.reject);
  e.sender.send('update-download-progress', { loaded: 100e6, total: 200e6 });   // 50%
  return new Promise((resolve) => setTimeout(() => {                        // 稍后才下完
    e.sender.send('update-download-progress', { loaded: 200e6, total: 200e6 });
    resolve({ path: dlReply.path, size: 200e6 });
  }, 400));
});
ipcMain.handle('install-and-quit', (_e, p) => { installs.push(p); return true; });
ipcMain.handle('select-files', () => []);
ipcMain.handle('get-version', () => '0.0.0-test');
ipcMain.handle('get-runtime-env', () => ({ isMsix: false }));
ipcMain.handle('secure-store-set', () => true);
ipcMain.handle('secure-store-get', () => null);
ipcMain.handle('secure-store-delete', () => false);
for (const ch of ['window-minimize', 'window-maximize', 'window-close', 'window-is-maximized', 'relaunch-app']) {
  ipcMain.handle(ch, () => false);
}
let restarts = 0;
ipcMain.handle('restart-backend', () => { restarts++; return true; });
ipcMain.handle('python-command', (_e, command, params) => {
  calls.push(command);
  if (command === 'get_comparison_pair') return comparisonReply;
  if (command === 'record_comparison') return recordReply;
  return Object.prototype.hasOwnProperty.call(RESP, command) ? structuredClone(RESP[command]) : {};
});

let win = null;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (code) => win.webContents.executeJavaScript(code, true);
async function until(code, timeout = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    try { if (await js(code)) return true; } catch (_) { /* page still initialising */ }
    await sleep(100);
  }
  return false;
}

app.whenReady().then(async () => {
  try {
    protocol.handle('local-image', () => new Response(PNG_1PX, { headers: { 'content-type': 'image/png' } }));
    win = new BrowserWindow({
      show: false, width: 1280, height: 800,
      webPreferences: { preload: path.join(APP, 'preload.js'), contextIsolation: true,
        sandbox: true, nodeIntegration: false, webSecurity: true },
    });
    win.webContents.on('console-message', (_e, level, message) => {
      if (level >= 2) CONSOLE.push(message);
    });
    await win.loadFile(path.join(APP, 'src', 'index.html'));
    await sleep(2500);
    // 0.12.1: 本地首启会自动打开引导；本测试关注后端/更新，先跳过引导（不触发预加载）
    await js("if (typeof Onboarding !== 'undefined' && Onboarding.isOpen()) { Onboarding.close({ deferPreload: true }); }");
    await sleep(200);

    section('页面加载与新增接线');
    check(await js("typeof PrefCompare === 'object' && typeof App.retryBackend === 'function' && typeof App.showBackendProblem === 'function'"),
      'PrefCompare / App.retryBackend / App.showBackendProblem 已定义');
    check(await js("typeof document.getElementById('nav-status').onclick === 'function'"), '状态栏可点击（手动重连）');

    section('新增文案三语');
    for (const lang of ['zh', 'en', 'ja']) {
      const r = await js(`(() => { I18N.setLang(${JSON.stringify(lang)});
        return ['psGpuFallback','backendStartFail','backendCrashed','backendGiveUp','backendRetryHint','prefRecordFail','prefInvalidFolder']
          .map(k => I18N._data[${JSON.stringify(lang)}][k]).map(s => !!s && s !== 'undefined'); })()`);
      check(r.every(Boolean), `${lang}: 7 个新增 key 均有文案`);
    }
    await js("I18N.setLang('zh')");

    section('后端掉线 → 原因可见、恢复后自动重载模型');
    win.webContents.send('python-status', { ready: true, running: true });
    await until("typeof PhotoSelect !== 'undefined' && PhotoSelect.modelLoaded === true");
    check(await js("document.getElementById('model-device-text').textContent === 'CPU'"), '回退加载后设备显示为 CPU');
    check(await until("document.getElementById('score-log') && document.getElementById('score-log').textContent.includes('回退 CPU')"),
      '日志中有「GPU 推理不可用，已回退 CPU」提示（而不是静默变成 CPU）');

    win.webContents.send('python-status', { running: false, exitCode: 3221225477 });
    await sleep(300);
    check(await js("App.backendReady === false && PhotoSelect.modelLoaded === false"), '进程退出：backendReady=false 且丢弃 modelLoaded 缓存');
    check(await js("(document.getElementById('backend-text').title || '').includes('正在自动重启')"), '状态栏提示崩溃并自动重启');
    win.webContents.send('python-status', { running: false, failed: true, reason: 'too_many_crashes' });
    await sleep(300);
    check(await js("(document.getElementById('backend-text').title || '').includes('连续崩溃')"), '连续崩溃：提示已停止自动重启');
    await js("document.getElementById('nav-status').click()");
    await sleep(200);
    check(restarts === 1, '点击状态栏触发 restart-backend');

    // 后端恢复（新的进程 → ready）→ 页面必须重新加载模型，而不是沿用旧的「已加载」
    const loadsBefore = calls.filter((c) => c === 'load_model').length;
    win.webContents.send('python-status', { ready: true, running: true });
    check(await until("PhotoSelect.modelLoaded === true"), '恢复 ready 后模型重新加载成功');
    check(calls.filter((c) => c === 'load_model').length === loadsBefore + 1, '恢复后重新预加载模型（load_model 被再次调用）');

    section('审美偏好校准');
    comparisonReply = {
      photo_a: { path: 'D:\\Raw 库\\_DSC0001.ARW', filename: '_DSC0001.ARW', score: 5.2, thumb: 'C:\\cache\\a.jpg' },
      photo_b: { path: 'D:\\Raw 库\\IMG_0002.JPG', filename: 'IMG_0002.JPG', score: 4.1, thumb: 'C:\\cache\\b.jpg' },
    };
    await js("PhotoSelect.sourceFolder = 'D:\\\\Raw 库'; PrefCompare.state.comparisons = 0; PrefCompare.show()");
    check(await until("document.getElementById('pref-img-a').src.startsWith('local-image://')"),
      '校准弹层加载到对比对');
    check(await js("new URL(document.getElementById('pref-img-a').src).searchParams.get('p') === 'C:\\\\cache\\\\a.jpg'"),
      'RAW 原图用后端缩略图显示（原图 Chromium 解不了）');
    check(await js("new URL(document.getElementById('pref-img-b').src).searchParams.get('p') === 'D:\\\\Raw 库\\\\IMG_0002.JPG'"),
      'JPEG 仍显示原图');

    await js("PrefCompare.choose('a')");
    await until("PrefCompare.state.animating === false");
    await sleep(700);
    check(await js("PrefCompare.state.comparisons === 1"), 'record_comparison 成功 → 计数 +1');

    recordReply = { error: 'profile corrupted' };     // 先改桩，再触发（choose 会等 IPC 返回）
    await js("PrefCompare.choose('b')");
    await sleep(300);
    check(await js("PrefCompare.state.comparisons === 1"), 'record_comparison 返回 {error} → 不计为成功');

    section('应用内更新：安装包在主进程下载');
    const updateBar = "document.getElementById('update-bar')";
    await js("localStorage.setItem('model_type', 'pytorch')");
    const downloading = js("App.downloadUpdate({ version: '9.9.9', modelChanged: false,"
      + " desktopUpdateUrlGPU: 'https://github.com/acme/app/releases/latest/download/LensPilot-Win-GPU-Setup-9.9.9.exe',"
      + " desktopUpdateUrl: 'https://studio.dwphoto.top/downloads/LensPilot-Win-CPU-Setup-9.9.9.exe',"
      + " desktopSha256GPU: 'ABCD'.repeat(16), desktopSha256: '0011'.repeat(16) })");
    check(await until(`${updateBar}.textContent.includes('200 MB') && document.getElementById('status-bar').textContent.includes('50%')`),
      '下载中：更新条显示总大小，状态栏显示进度');
    await downloading;
    check(dlCalls.length === 1 && dlCalls[0].url.endsWith('/LensPilot-Win-GPU-Setup-9.9.9.exe')
      && dlCalls[0].sha256 === 'abcd'.repeat(16), 'GPU 用户：GPU 包地址 + 小写校验值交给 download-update');
    check(await js("!!document.getElementById('btn-install-update')"), '下载完成 → 更新条出现「安装」');
    await js("document.getElementById('btn-install-update').click()");
    check(installs.length === 1 && installs[0] === 'C:\Temp\lenspilot-update\LensPilot-Setup-9.9.9.exe',
      '点「安装」→ install-and-quit 收到主进程返回的路径');

    dlReply = { reject: 'SHA-256 校验失败：下载的文件与发布值不一致，已丢弃' };
    await js("App.downloadUpdate({ version: '9.9.9', modelChanged: false,"
      + " desktopUpdateUrlGPU: 'https://github.com/acme/app/releases/latest/download/LensPilot-Win-GPU-Setup-9.9.9.exe',"
      + " desktopSha256GPU: 'ABCD'.repeat(16) })");
    check(await js(`!!document.getElementById('btn-retry-update') && ${updateBar}.textContent.includes('SHA-256 校验失败')`),
      '下载/校验失败 → 更新条显示原因和「重试」');

    dlReply = { path: 'C:\Temp\lenspilot-update\LensPilot-Win-CPU-Setup-9.9.9.exe' };
    await js("localStorage.setItem('model_type', 'onnx')");
    await js("App.downloadUpdate({ version: '9.9.9', modelChanged: false,"
      + " desktopUpdateUrlGPU: 'https://github.com/acme/app/releases/latest/download/LensPilot-Win-GPU-Setup-9.9.9.exe',"
      + " desktopUpdateUrl: 'https://studio.dwphoto.top/downloads/LensPilot-Win-CPU-Setup-9.9.9.exe',"
      + " desktopSha256GPU: 'ABCD'.repeat(16), desktopSha256: '0011'.repeat(16) })");
    check(dlCalls.length === 3 && dlCalls[2].url.endsWith('/LensPilot-Win-CPU-Setup-9.9.9.exe')
      && dlCalls[2].sha256 === '0011'.repeat(16), 'CPU 用户：CPU 包地址 + 对应校验值');
    const appSrc = fs.readFileSync(path.join(APP, 'src', 'js', 'app.js'), 'utf8');
    check(!appSrc.includes('readAsDataURL') && !appSrc.includes('saveTempFile'),
      '页面不再把安装包读成 base64 走 IPC（>402MB 会静默写出空文件）');
    await js(`${updateBar}.classList.remove('show')`);

    section('控制台错误');
    const uncaught = CONSOLE.filter((m) => /Uncaught|is not defined|is not a function/.test(m));
    check(uncaught.length === 0, `无未捕获异常${uncaught.length ? ':\n    ' + uncaught.slice(0, 5).join('\n    ') : ''}`);

    console.log(`\n${'═'.repeat(56)}\n  通过: ${PASSED.length}  失败: ${FAILED.length}`);
    for (const m of FAILED) console.log(`    FAIL: ${m}`);
    console.log(`  ${FAILED.length ? '存在失败 [FAIL]' : '全部通过 [OK]'}\n${'═'.repeat(56)}`);
    app.exit(FAILED.length ? 1 : 0);
  } catch (e) {
    console.error('渲染层冒烟测试自身异常:', e && e.stack || e);
    console.error('console errors:', CONSOLE.slice(-10));
    app.exit(2);
  }
});
