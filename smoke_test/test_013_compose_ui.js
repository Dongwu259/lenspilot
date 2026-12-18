#!/usr/bin/env node
/**
 * smoke_test/test_013_compose_ui.js — 0.13.0 全景拼接渲染层回归
 *
 * 覆盖：
 *   1. 合成页「全景拼接」面板替换占位，四步控件齐全
 *   2. openPanorama 预填候选/排序；少于 2 张禁用；上移/下移/移除/清空
 *   3. 投影切换 / 自动裁边 / 曝光匹配；变更使预览失效
 *   4. 自动识别全景组 → 渲染组卡片 → 使用此组回填候选
 *   5. 按拍摄时间排序（detect_panorama_groups photos 顺序）
 *   6. 预览：请求参数、显示预览图与信息（预计尺寸/投影/焦距/重叠/警告）
 *   7. 开始合成：请求参数、进度/结果卡渲染（路径/尺寸/16-bit）
 *   8. 取消调用 cancel_batch_task；错误码本地化
 *   9. 修图页「全景拼接」按钮 → 切到合成页全景页签并预填
 *   10. 无 console 未捕获错误
 *
 * 用法（需要已 npm install）：
 *   electron_app/node_modules/electron/dist/electron.exe smoke_test/test_013_compose_ui.js
 */
'use strict';
const { app, BrowserWindow, ipcMain, protocol } = require('electron');
const fs = require('fs');
const os = require('os');
const path = require('path');

const APP = path.resolve(__dirname, '..', 'electron_app');
const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-013-'));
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

const panoCalls = [];
const PATHS = ['C:\\tmp\\pano_c.jpg', 'C:\\tmp\\pano_a.jpg', 'C:\\tmp\\pano_b.jpg'];
const RESP = {
  get_config: { config: { presets: {}, current_preset: '' } },
  get_backend_pref: { backend: null, cuda_available: false, package_type: 'cpu',
    has_onnx: false, has_pth: false, has_any_model: false, loaded_backend: null },
  set_backend_pref: { ok: true },
  load_model: { model_name: 'resnet18 (onnx)', device: 'CPU', img_size: 224 },
  get_cuda_available: { cuda_available: false },
  get_thumbnails: { thumbs: {} },
  detect_panorama_groups: {
    ok: true,
    photos: [{ path: PATHS[1], time: 100 }, { path: PATHS[2], time: 101 }, { path: PATHS[0], time: 102 }],
    groups: [{ id: 1, paths: [PATHS[1], PATHS[2], PATHS[0]], count: 3, overlap_min: 0.42,
      focal_mm: 35, time_span: 2.0, camera: 'Canon R5' }],
    warnings: [],
  },
  merge_panorama_preview: {
    ok: true, preview: 'data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2Q==',
    width: 900, height: 360, est: { width: 4000, height: 1500 },
    projection_used: 'cylindrical', focal_mm: 35, focal_src: 'exif',
    overlap_min: 0.42, count: 3, warnings: ['部分照片重叠较低（最低 18%）'],
  },
  merge_panorama: {
    ok: true, path: 'C:\\tmp\\pano_a_pano.jpg', tiff_path: 'C:\\tmp\\pano_a_pano.tif',
    recipe_path: 'C:\\tmp\\pano_a_pano.pano.json', width: 4000, height: 1500, count: 3,
    projection_used: 'cylindrical', warnings: [], bit_depth: 16,
  },
  cancel_batch_task: { ok: true },
};
for (const ch of ['select-folder', 'select-save', 'open-folder', 'show-message', 'show-input', 'open-url',
  'show-item-in-folder', 'agent-export-history', 'agent-import-history', 'select-files']) {
  ipcMain.handle(ch, () => null);
}
ipcMain.handle('get-version', () => '0.13.0-test');
ipcMain.handle('get-runtime-env', () => ({ isMsix: false }));
ipcMain.handle('secure-store-set', () => true);
ipcMain.handle('secure-store-get', () => null);
ipcMain.handle('secure-store-delete', () => false);
for (const ch of ['window-minimize', 'window-maximize', 'window-close', 'window-is-maximized', 'relaunch-app']) {
  ipcMain.handle(ch, () => false);
}
ipcMain.handle('restart-backend', () => true);
ipcMain.handle('python-command', (_e, command, params) => {
  if (/pano|merge_panorama|detect_panorama/.test(command) || command === 'cancel_batch_task') {
    panoCalls.push({ command, params: JSON.parse(JSON.stringify(params || {})) });
  }
  return Object.prototype.hasOwnProperty.call(RESP, command) ? structuredClone(RESP[command]) : {};
});

let win = null;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const js = (code) => win.webContents.executeJavaScript(code, true);
async function until(code, timeout = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    try { if (await js(code)) return true; } catch (_) { /* init */ }
    await sleep(80);
  }
  return false;
}

app.whenReady().then(async () => {
  try {
    protocol.handle('local-image', () => new Response(PNG_1PX, { headers: { 'content-type': 'image/png' } }));
    win = new BrowserWindow({
      show: false, width: 1440, height: 900,
      webPreferences: { preload: path.join(APP, 'preload.js'), contextIsolation: true,
        sandbox: true, nodeIntegration: false, webSecurity: true },
    });
    win.webContents.on('console-message', (_e, level, message) => {
      if (level >= 2) CONSOLE.push(message);
    });
    await win.loadFile(path.join(APP, 'src', 'index.html'));
    await sleep(1800);

    // 跳过首启引导 & 让后端就绪，避免阻塞
    if (await js("!!document.querySelector('#onboarding-overlay [data-ob=\"skip\"]')")) {
      await js("document.querySelector('#onboarding-overlay [data-ob=\"skip\"]').click()");
      await sleep(300);
    }
    win.webContents.send('python-status', { ready: true, running: true });
    await sleep(300);
    await js("Modal.showConfirm = async () => true; true");

    section('1. 全景面板结构（替换占位）');
    check(await js("!!document.getElementById('compose-pano-panel')"), '存在 #compose-pano-panel');
    check(await js("!document.querySelector('#compose-pano-panel .compose-placeholder')"), '占位内容已移除');
    for (const id of ['compose-pano-candidates', 'compose-pano-detect', 'compose-pano-groups',
      'compose-pano-projections', 'compose-pano-autocrop', 'compose-pano-expmatch',
      'compose-pano-preview-btn', 'compose-pano-start', 'compose-pano-cancel', 'compose-pano-results']) {
      check(await js(`!!document.getElementById('${id}')`), `控件存在 #${id}`);
    }
    check(await js("document.querySelectorAll('#compose-pano-projections .compose-mode').length === 4"),
      '投影方式 4 个按钮（自动/圆柱/球面/平面）');

    section('2. openPanorama / 候选排序与删除');
    await js(`ComposePage.openPanorama(${JSON.stringify(PATHS)})`);
    await sleep(200);
    check(await js("ComposePage._tab === 'pano' && !document.getElementById('compose-pano-panel').classList.contains('hidden')"),
      '切到全景页签并显示面板');
    check(await js("ComposePage.panoCandidates.length === 3 && document.getElementById('compose-pano-cand-count').textContent === '3'"),
      '预填 3 张候选并更新计数');
    check(await js("document.querySelectorAll('#compose-pano-candidates .pano-cand').length === 3"),
      '渲染 3 张候选卡片');
    check(await js("!document.getElementById('compose-pano-start').disabled && !document.getElementById('compose-pano-preview-btn').disabled"),
      '≥2 张时候选启用预览/开始按钮');
    // 上移/下移
    await js("document.querySelector('.pano-cand[data-pi=\"0\"] [data-pact=\"down\"]').click()");
    await sleep(100);
    check(await js("ComposePage.panoCandidates.map(c => c.name).join(',') === 'pano_a.jpg,pano_c.jpg,pano_b.jpg'"),
      '下移交换候选顺序');
    await js("document.querySelector('.pano-cand[data-pi=\"1\"] [data-pact=\"up\"]').click()");
    await sleep(100);
    check(await js("ComposePage.panoCandidates.map(c => c.name).join(',') === 'pano_c.jpg,pano_a.jpg,pano_b.jpg'"),
      '上移恢复顺序');
    await js("document.querySelector('.pano-cand[data-pi=\"2\"] [data-pact=\"remove\"]').click()");
    await sleep(100);
    check(await js("ComposePage.panoCandidates.length === 2"), '移除候选后剩 2 张');
    await js("document.querySelector('.pano-cand[data-pi=\"0\"] [data-pact=\"remove\"]').click()");
    await sleep(100);
    check(await js("ComposePage.panoCandidates.length === 1 && document.getElementById('compose-pano-start').disabled && document.getElementById('compose-pano-preview-btn').disabled"),
      '只剩 1 张时禁用预览/开始');
    await js(`ComposePage.openPanorama(${JSON.stringify(PATHS)})`);
    await sleep(150);

    section('3. 参数切换与预览失效');
    await js("document.querySelector('#compose-pano-projections [data-pmode=\"spherical\"]').click()");
    check(await js("ComposePage.panoProjection === 'spherical' && document.querySelector('#compose-pano-projections [data-pmode=\"spherical\"]').classList.contains('active')"),
      '切换投影为球面并高亮');
    await js("document.getElementById('compose-pano-autocrop').checked = false; document.getElementById('compose-pano-autocrop').dispatchEvent(new Event('change'))");
    await js("document.getElementById('compose-pano-expmatch').checked = false; document.getElementById('compose-pano-expmatch').dispatchEvent(new Event('change'))");
    check(await js("ComposePage._panoParams().projection === 'spherical' && ComposePage._panoParams().auto_crop === false && ComposePage._panoParams().exposure_match === false"),
      '参数读取正确（球面/关裁边/关曝光匹配）');
    await js("document.querySelector('#compose-pano-projections [data-pmode=\"auto\"]').click(); document.getElementById('compose-pano-autocrop').checked = true; document.getElementById('compose-pano-expmatch').checked = true; true");

    section('4. 自动识别全景组 / 使用此组');
    panoCalls.length = 0;
    await js("document.getElementById('compose-pano-detect').click()");
    await until("ComposePage.panoGroups.length === 1", 4000);
    check(await js("ComposePage.panoGroups.length === 1 && document.querySelectorAll('#compose-pano-groups .compose-group').length === 1"),
      '识别并渲染 1 个全景组');
    check(panoCalls.some(c => c.command === 'detect_panorama_groups' && c.params.paths.length === 3),
      'detect_panorama_groups 请求含 3 张候选');
    check(await js("document.querySelector('#compose-pano-groups .compose-group-meta').textContent.includes('42%') && document.querySelector('#compose-pano-groups .compose-group-meta').textContent.includes('35mm')"),
      '组卡片显示重叠率与焦距');
    await js("document.querySelector('#compose-pano-groups [data-pgact=\"use\"]').click()");
    await sleep(150);
    check(await js("ComposePage.panoGroups.length === 0 && ComposePage.panoCandidates.map(c => c.name).join(',') === 'pano_a.jpg,pano_b.jpg,pano_c.jpg'"),
      '「使用此组」按组顺序回填候选并清空组列表');

    section('5. 按拍摄时间排序');
    await js(`ComposePage.openPanorama(${JSON.stringify([PATHS[0], PATHS[1], PATHS[2]])})`);
    await sleep(120);
    await js("document.getElementById('compose-pano-sort-time').click()");
    await until("ComposePage.panoCandidates[0].name === 'pano_a.jpg'", 3000);
    check(await js("ComposePage.panoCandidates.map(c => c.name).join(',') === 'pano_a.jpg,pano_b.jpg,pano_c.jpg'"),
      '按 detect 返回的拍摄时间重排候选');

    section('6. 预览');
    panoCalls.length = 0;
    await js("document.querySelector('#compose-pano-projections [data-pmode=\"cylindrical\"]').click()");
    await js("document.getElementById('compose-pano-preview-btn').click()");
    await until("ComposePage._panoPreviewBusy === false && !document.getElementById('compose-pano-preview-img').classList.contains('hidden')", 4000);
    const prevCall = panoCalls.find(c => c.command === 'merge_panorama_preview');
    check(!!prevCall && prevCall.params.paths.length === 3 && prevCall.params.projection === 'cylindrical'
      && prevCall.params.auto_crop === true && prevCall.params.exposure_match === true
      && typeof prevCall.params.task_id === 'string' && prevCall.params.task_id.startsWith('panoprev-'),
      'merge_panorama_preview 请求参数正确');
    check(await js("document.getElementById('compose-pano-preview-img').src.startsWith('data:image/jpeg;base64,')"),
      '预览图 data URL 已显示');
    const infoText = await js("document.getElementById('compose-pano-preview-info').textContent");
    check(infoText.includes('4000×1500') && infoText.includes('圆柱') && infoText.includes('35mm') && infoText.includes('42%') && infoText.includes('18%'),
      `预览信息含预计尺寸/投影/焦距/重叠/警告（${infoText.slice(0, 80)}）`);
    // 修改参数 → 预览失效
    await js("document.querySelector('#compose-pano-projections [data-pmode=\"spherical\"]').click()");
    check(await js("document.getElementById('compose-pano-preview-img').classList.contains('hidden') && document.getElementById('compose-pano-preview-info').textContent === ''"),
      '切换投影后清除旧预览');

    section('7. 开始合成 / 结果卡');
    panoCalls.length = 0;
    await js("document.getElementById('compose-pano-start').click()");
    await until("!ComposePage._panoBusy && document.querySelectorAll('#compose-pano-results .compose-result-item').length === 1", 5000);
    const mergeCall = panoCalls.find(c => c.command === 'merge_panorama');
    check(!!mergeCall && mergeCall.params.paths.length === 3 && mergeCall.params.projection === 'spherical'
      && typeof mergeCall.params.task_id === 'string' && mergeCall.params.task_id.startsWith('pano-'),
      'merge_panorama 请求参数正确');
    check(await js("document.getElementById('compose-pano-results').textContent.includes('4000×1500') && document.getElementById('compose-pano-results').textContent.includes('16-bit') && document.getElementById('compose-pano-results').textContent.includes('pano_a_pano.tif')"),
      '结果卡显示尺寸/16-bit/TIFF 路径');
    check(await js("document.getElementById('compose-pano-progress').classList.contains('hidden')"),
      '完成后隐藏进度条');

    section('8. 取消 / 错误码本地化');
    panoCalls.length = 0;
    await js("ComposePage._panoBusy = true; ComposePage._panoActiveTask = 't-cancel-1'; ComposePage._updatePanoUI(); true");
    await js("document.getElementById('compose-pano-cancel').click()");
    await sleep(200);
    const cancelCall = panoCalls.find(c => c.command === 'cancel_batch_task');
    check(!!cancelCall && cancelCall.params.task_id === 't-cancel-1', '取消调用 cancel_batch_task');
    await js("ComposePage._panoBusy = false; ComposePage._panoActiveTask = ''; ComposePage._updatePanoUI(); true");
    await js("I18N.setLang('en'); I18N.applyDOM();");
    check(await js("ComposePage._panoErrText({ error: '拼接失败', code: 'disconnected' }).includes('overlap')"),
      '英文界面错误码映射为本地化文案');
    await js("I18N.setLang('zh'); I18N.applyDOM();");

    section('9. 修图页按钮跳转预填');
    await js(`PhotoEditPage._compareSel = new Set(${JSON.stringify([PATHS[0], PATHS[1]])}); PhotoEditPage._merge('pano'); true`);
    await sleep(300);
    check(await js("App.currentPage === 'compose' && ComposePage._tab === 'pano' && ComposePage.panoCandidates.length === 2"),
      '修图页「全景拼接」→ 合成页全景页签并预填 2 张');

    section('10. 控制台错误');
    const uncaught = CONSOLE.filter((m) => /Uncaught|is not defined|is not a function/.test(m));
    check(uncaught.length === 0, `无未捕获异常${uncaught.length ? ':\n    ' + uncaught.slice(0, 5).join('\n    ') : ''}`);

    console.log(`\n${'═'.repeat(56)}\n  PASS: ${PASSED.length}  FAIL: ${FAILED.length}`);
    for (const m of FAILED) console.log(`    FAIL: ${m}`);
    console.log(`  ${FAILED.length ? '存在失败 [FAIL]' : '全部通过 [OK]'}\n${'═'.repeat(56)}`);
    app.exit(FAILED.length ? 1 : 0);
  } catch (e) {
    console.error('0.13.0 compose UI 测试自身异常:', e && e.stack || e);
    console.error('console errors:', CONSOLE.slice(-10));
    app.exit(2);
  }
});
