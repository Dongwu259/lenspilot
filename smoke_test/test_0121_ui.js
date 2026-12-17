#!/usr/bin/env node
/**
 * smoke_test/test_0121_ui.js — 0.12.1 验收问题修复（F1–F6）渲染层回归
 *
 * 覆盖：
 *   F1 登录/注册弹窗可关闭返回：稍后再说按钮 / Esc / 点遮罩 / 忘记密码 Esc 回登录
 *   F2 模型下载非阻塞：可关闭的小卡片、后台下载按钮、底栏进度 chip、完成后清理
 *   F3 Toast 下移到标题栏下方且点击穿透（撤销链接仍可点击）
 *   F4 <html lang> 随语言切换同步
 *   F5 未选文件夹时「开始筛选」禁用（模型已加载也不启用）
 *   F6 本地首启自动弹引导；跳过引导后不弹模型版本选择框，默认 ONNX 后台加载
 *
 * 用法（需要已 npm install）：
 *   electron_app/node_modules/electron/dist/electron.exe smoke_test/test_0121_ui.js
 */
'use strict';
const { app, BrowserWindow, ipcMain, protocol } = require('electron');
const fs = require('fs');
const os = require('os');
const path = require('path');

const APP = path.resolve(__dirname, '..', 'electron_app');
const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-0121-'));
app.setPath('userData', userData);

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

const calls = [];
const backendPrefsSet = [];
const RESP = {
  get_config: { config: { presets: {}, current_preset: '' } },
  get_backend_pref: { backend: null, cuda_available: false, package_type: 'cpu',
    has_onnx: false, has_pth: false, has_any_model: false, loaded_backend: null },
  set_backend_pref: { ok: true },
  load_model: { model_name: 'resnet18 (onnx)', device: 'CPU', img_size: 224 },
  get_cuda_available: { cuda_available: false },
};
for (const ch of ['select-folder', 'select-save', 'open-folder', 'show-message', 'show-input', 'open-url',
  'show-item-in-folder', 'agent-export-history', 'agent-import-history', 'select-files']) {
  ipcMain.handle(ch, () => null);
}
ipcMain.handle('get-version', () => '0.12.1-test');
ipcMain.handle('get-runtime-env', () => ({ isMsix: false }));
ipcMain.handle('secure-store-set', () => true);
ipcMain.handle('secure-store-get', () => null);
ipcMain.handle('secure-store-delete', () => false);
for (const ch of ['window-minimize', 'window-maximize', 'window-close', 'window-is-maximized', 'relaunch-app']) {
  ipcMain.handle(ch, () => false);
}
ipcMain.handle('restart-backend', () => true);
ipcMain.handle('python-command', (_e, command, params) => {
  calls.push(command);
  if (command === 'set_backend_pref') backendPrefsSet.push(params && params.backend);
  return Object.prototype.hasOwnProperty.call(RESP, command) ? structuredClone(RESP[command]) : {};
});

let win = null;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (code) => win.webContents.executeJavaScript(code, true);
async function until(code, timeout = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    try { if (await js(code)) return true; } catch (_) { /* init */ }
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
    await sleep(2000);

    section('F6 本地首启自动弹出引导');
    check(await js("!!document.getElementById('onboarding-overlay')"), '未登录本地首启自动展示 3 步引导');
    check(await js("typeof Onboarding === 'object' && Onboarding.isOpen() === true"), 'Onboarding.isOpen() 为 true');

    // 后端就绪（引导期间不预加载），跳过引导后应自动按默认 ONNX 后台加载，不弹选择框
    win.webContents.send('python-status', { ready: true, running: true });
    await sleep(200);
    await js("document.querySelector('#onboarding-overlay [data-ob=\"skip\"]').click()");
    await sleep(400);
    check(await js("!document.getElementById('onboarding-overlay') && Onboarding.isOpen() === false"),
      '点「跳过」关闭引导');
    check(await js("localStorage.getItem('onboarding_done') === '1'"), '跳过写入 onboarding_done=1');
    check(await until("PhotoSelect.modelLoaded === true"), '跳过引导后后台自动加载默认模型');
    check(backendPrefsSet.includes('onnx'), '无偏好/无模型时默认写入 ONNX(CPU) 后端偏好');
    check(await js("!document.querySelector('.ps-be-opt')"), '首启未弹出模型版本选择模态框');
    check(await js("[...document.querySelectorAll('.modal-overlay')].filter(el => getComputedStyle(el).display !== 'none' && !el.classList.contains('modal-closing')).length === 0"), '此时没有阻塞式模态框');

    section('F1 登录/注册弹窗可关闭返回');
    check(await js("!document.getElementById('btn-open-login').classList.contains('hidden')"), '未登录时顶部显示「登录」入口');
    await js("document.getElementById('btn-open-login').click()");
    check(await js("!document.getElementById('login-overlay').classList.contains('hidden')"), '点击登录打开弹窗');
    check(await js("!!document.getElementById('btn-login-skip')"), '弹窗内存在「稍后再说」按钮');
    await js("document.getElementById('btn-login-skip').click()");
    check(await js("document.getElementById('login-overlay').classList.contains('hidden')"), '点「稍后再说」关闭弹窗');
    await js("document.getElementById('btn-open-login').click()");
    await js("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))");
    check(await js("document.getElementById('login-overlay').classList.contains('hidden')"), 'Esc 关闭登录弹窗');
    await js("document.getElementById('btn-open-login').click()");
    await js("document.getElementById('login-overlay').click()");
    check(await js("document.getElementById('login-overlay').classList.contains('hidden')"), '点击遮罩关闭登录弹窗');
    await js("document.getElementById('btn-open-login').click(); document.getElementById('btn-forgot-pw').click()");
    check(await js("!document.getElementById('form-forgot').classList.contains('hidden')"), '忘记密码表单打开');
    await js("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))");
    check(await js("!document.getElementById('login-overlay').classList.contains('hidden') && document.getElementById('form-forgot').classList.contains('hidden') && !document.getElementById('form-login').classList.contains('hidden')"),
      '忘记密码时按 Esc 返回登录表单');
    await js("document.getElementById('login-overlay').classList.add('hidden')");

    section('F2 模型下载非阻塞卡片 + 进度 chip');
    await js("App.updateModelDownloadProgress({ pct: 40, downloaded: 18*1048576, total: 45*1048576, file: 'best_model.onnx' })");
    check(await js("!!document.getElementById('model-dl-modal') && document.getElementById('model-dl-modal').classList.contains('model-dl-card')"),
      '下载进度显示为小卡片');
    check(await js("!!document.getElementById('btn-model-dl-bg')"), '卡片提供「后台下载」按钮');
    const cardGeom = await js(`(() => { const m = document.getElementById('model-dl-modal'); const r = m.getBoundingClientRect(); return { w: r.width, h: r.height, vw: innerWidth, vh: innerHeight }; })()`);
    check(cardGeom.w < cardGeom.vw * 0.6 && cardGeom.h < cardGeom.vh * 0.5,
      `进度卡片不占满全屏（${Math.round(cardGeom.w)}×${Math.round(cardGeom.h)}）`);
    await js("document.getElementById('btn-model-dl-bg').click()");
    check(await js("!document.getElementById('model-dl-modal')"), '点「后台下载」隐藏卡片');
    check(await js("!document.getElementById('model-dl-chip').classList.contains('hidden')"), '隐藏卡片后底栏进度 chip 可见');
    await js("App.updateModelDownloadProgress({ pct: 60, downloaded: 27*1048576, total: 45*1048576, file: 'best_model.onnx' })");
    check(await js("!document.getElementById('model-dl-modal')"), '后台下载期间进度事件不再弹出卡片');
    check(await js("document.getElementById('model-dl-chip-text').textContent.includes('60%')"), 'chip 文案更新为 60%');
    await js("document.getElementById('model-dl-chip').click()");
    check(await js("!!document.getElementById('model-dl-modal')"), '点击 chip 重新打开进度卡片');
    await js("App.hideModelDownloadModal(true)");
    await sleep(700);
    check(await js("!document.getElementById('model-dl-modal') && document.getElementById('model-dl-chip').classList.contains('hidden')"),
      '下载完成后卡片与 chip 清理');
    check(await js("App._modelDlActive === false"), '下载状态已重置');

    section('F3 Toast 点击穿透与位置');
    await js("Toast.show('测试提示', 'success')");
    const toastCss = await js(`(() => {
      const c = document.getElementById('toast-container');
      const t = c.querySelector('.toast');
      return { cTop: getComputedStyle(c).top, cPE: getComputedStyle(c).pointerEvents, tPE: getComputedStyle(t).pointerEvents,
        minW: getComputedStyle(t).minWidth };
    })()`);
    check(parseFloat(toastCss.cTop) >= 80, `toast 容器在标题栏与导航栏下方（top=${toastCss.cTop}）`);
    check(toastCss.cPE === 'none' && toastCss.tPE === 'none', 'toast 容器与提示本身点击穿透');
    await js("App.pushUndo('测试操作', async () => {})");
    const linkPE = await js(`(() => { const a = document.querySelector('#toast-container .toast a'); return a ? getComputedStyle(a).pointerEvents : null; })()`);
    check(linkPE === 'auto', '撤销 toast 内的「撤销」链接仍可点击');
    await js("document.getElementById('toast-container').innerHTML = ''");

    section('F4 <html lang> 跟随界面语言');
    await js("I18N.setLang('en'); I18N.applyDOM();");
    check(await js("document.documentElement.lang === 'en'"), '切到 English → html lang=en');
    await js("I18N.setLang('ja'); I18N.applyDOM();");
    check(await js("document.documentElement.lang === 'ja'"), '切到 日本語 → html lang=ja');
    await js("I18N.setLang('zh'); I18N.applyDOM();");
    check(await js("document.documentElement.lang === 'zh-CN'"), '切回 中文 → html lang=zh-CN');

    section('F5 未选文件夹时「开始筛选」禁用');
    await js("if (typeof PhotoSelect !== 'undefined' && !PhotoSelect.initialized) PhotoSelect.init();");
    check(await js("PhotoSelect.modelLoaded === true && !PhotoSelect.sourceFolder && document.getElementById('btn-start-scoring').disabled === true"),
      '模型已加载但未选文件夹 → 按钮禁用');
    await js("PhotoSelect.sourceFolder = 'C:\\\\test\\\\photos'; PhotoSelect._refreshStartButton();");
    check(await js("document.getElementById('btn-start-scoring').disabled === false"), '选择文件夹后按钮启用');
    await js("PhotoSelect.processing = true; PhotoSelect._refreshStartButton();");
    check(await js("document.getElementById('btn-start-scoring').disabled === true"), '评分中按钮禁用');
    await js("PhotoSelect.processing = false; PhotoSelect.sourceFolder = null; PhotoSelect._refreshStartButton();");
    check(await js("document.getElementById('btn-start-scoring').disabled === true"), '清空文件夹后按钮重新禁用');

    section('控制台错误');
    const uncaught = CONSOLE.filter((m) => /Uncaught|is not defined|is not a function/.test(m));
    check(uncaught.length === 0, `无未捕获异常${uncaught.length ? ':\n    ' + uncaught.slice(0, 5).join('\n    ') : ''}`);

    console.log(`\n${'═'.repeat(56)}\n  通过: ${PASSED.length}  失败: ${FAILED.length}`);
    for (const m of FAILED) console.log(`    FAIL: ${m}`);
    console.log(`  ${FAILED.length ? '存在失败 [FAIL]' : '全部通过 [OK]'}\n${'═'.repeat(56)}`);
    app.exit(FAILED.length ? 1 : 0);
  } catch (e) {
    console.error('0.12.1 UI 测试自身异常:', e && e.stack || e);
    console.error('console errors:', CONSOLE.slice(-10));
    app.exit(2);
  }
});
