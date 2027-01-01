#!/usr/bin/env node
/**
 * smoke_test/test_016_ui.js — 0.16.0 渲染层回归
 *
 * 覆盖：设置页预览缓存统计/清理；蒙版曲线/色轮；Point Color UI/读写/预设缩放；
 * Guided Upright 引导线/Transform 控件与读写；合成页 HDR 全景 tab/列表/参数/提交；
 * 新控件存在、无 console error / 未捕获异常。
 */
'use strict';
const { app, BrowserWindow, ipcMain, protocol } = require('electron');
const fs = require('fs');
const os = require('os');
const path = require('path');

const APP = path.resolve(__dirname, '..', 'electron_app');
const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-016-'));
app.setPath('userData', userData);

protocol.registerSchemesAsPrivileged([{
  scheme: 'local-image',
  privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, bypassCSP: false },
}]);
const PNG_1PX = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');

const PASSED = [], FAILED = [], CONSOLE = [];
const ok = (m) => { PASSED.push(m); console.log(`  [OK] ${m}`); };
const check = (c, m, detail) => {
  if (c) ok(m);
  else { FAILED.push(m + (detail ? ' :: ' + detail : '')); console.log(`  [FAIL] ${m}${detail ? ' :: ' + detail : ''}`); }
};
const section = (t) => console.log(`\n── ${t}`);

const calls = [];
const BASE = {
  get_config: { config: { presets: {}, current_preset: '' } },
  get_backend_pref: { backend: null, cuda_available: false, package_type: 'cpu',
    has_onnx: false, has_pth: false, has_any_model: false, loaded_backend: null },
  set_backend_pref: { ok: true },
  load_model: { model_name: 'resnet18 (onnx)', device: 'CPU', img_size: 224 },
  get_cuda_available: { cuda_available: false },
  get_thumbnails: { thumbs: {} },
  get_edits: { edits: {}, has_edits: false },
  save_edits: { ok: true },
  get_cache_info: { count: 2, size: 2048 * 1024 },
};
for (const ch of ['select-folder', 'select-save', 'open-folder', 'show-message', 'show-input', 'open-url',
  'show-item-in-folder', 'agent-export-history', 'agent-import-history', 'select-files']) {
  ipcMain.handle(ch, () => null);
}
ipcMain.handle('get-version', () => '0.16.0-test');
ipcMain.handle('get-runtime-env', () => ({ isMsix: false }));
ipcMain.handle('secure-store-set', () => true);
ipcMain.handle('secure-store-get', () => null);
ipcMain.handle('secure-store-delete', () => false);
for (const ch of ['window-minimize', 'window-maximize', 'window-close', 'window-is-maximized', 'relaunch-app']) {
  ipcMain.handle(ch, () => false);
}
ipcMain.handle('restart-backend', () => true);
ipcMain.handle('python-command', (_e, command, params) => {
  calls.push({ command, params: JSON.parse(JSON.stringify(params || {})) });
  if (command === 'preview_cache_stats') {
    return { ok: true, count: 3, bytes: 1048576,
      by_kind: { thumb: { count: 1, bytes: 1048576 }, preview: { count: 1, bytes: 0 }, detail: { count: 1, bytes: 0 } },
      other: { develop: { count: 1, bytes: 2097152 }, thumbs: { count: 1, bytes: 524288 }, raw_embedded: { count: 0, bytes: 0 } },
      total_bytes: 3670016 };
  }
  if (command === 'preview_cache_clear') return { ok: true, deleted: 4, freed_bytes: 3670016 };
  if (command === 'merge_hdr_panorama') {
    return { ok: true, path: 'C:\\tmp\\hp.jpg', tiff_path: 'C:\\tmp\\hp.tif', width: 1600, height: 640,
      tiles_count: 2, count: 6, warnings: [], mode: 'hdr_panorama', bit_depth: 16,
      recipe_path: 'C:\\tmp\\hp.pano.json' };
  }
  return Object.prototype.hasOwnProperty.call(BASE, command) ? structuredClone(BASE[command]) : {};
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
    await js("window.__errs=[]; window.addEventListener('error', e => window.__errs.push(String(e.error && e.error.stack || e.message))); window.addEventListener('unhandledrejection', e => window.__errs.push('rej: ' + String(e.reason && e.reason.stack || e.reason))); true");
    if (await js("!!document.querySelector('#onboarding-overlay [data-ob=\"skip\"]')")) {
      await js("document.querySelector('#onboarding-overlay [data-ob=\"skip\"]').click()");
      await sleep(300);
    }
    win.webContents.send('python-status', { ready: true, running: true });
    await sleep(300);

    section('1. 新控件结构');
    for (const id of ['pe-ma-curve-toggle', 'pe-ma-curve-canvas', 'pe-ma-wheels-toggle', 'pe-ma-wheels',
      'pe-pc-picker', 'pe-pc-eyedrop', 'pe-pc-add', 'pe-pc-list', 'pe-pc-clear',
      'pe-persp-guide-v', 'pe-persp-guide-h', 'pe-persp-guide-clear', 'pe-persp-offset-x',
      'pe-persp-offset-y', 'pe-persp-aspect', 'pe-guide-layer',
      'compose-hdrpano-panel', 'compose-hp-start', 'compose-hp-bracket-size', 'compose-hp-projections',
      'btn-clear-preview-cache', 'setting-preview-cache-info']) {
      check(await js(`!!document.getElementById('${id}')`), `存在 #${id}`);
    }
    check(await js("!!document.querySelector('#compose-tabs [data-tab=\"hdrpano\"]')"), '合成页存在 HDR 全景 tab');

    section('2. 设置页预览缓存');
    await js("Modal.showConfirm = async () => true; App.toast = () => {}; App.updateCacheInfo(); true");
    await sleep(400);
    check(await js("document.getElementById('setting-preview-cache-info').textContent.includes('1.0') && document.getElementById('setting-preview-cache-info').textContent.includes('3.5')"),
      '设置页显示预览/开发/缩略图统计', await js("document.getElementById('setting-preview-cache-info').textContent"));
    calls.length = 0;
    await js("document.getElementById('btn-clear-preview-cache').click(); true");
    await sleep(400);
    check(calls.some(c => c.command === 'preview_cache_clear' && c.params.scope === 'all'),
      '点击清空调用 preview_cache_clear(scope=all)');

    section('3. 蒙版曲线 / 色轮');
    await js(`(() => {
      PhotoEdit._bind();
      PhotoEdit._path = 'C:\\\\tmp\\\\a.jpg'; PhotoEdit._edits = {};
      PhotoEdit._masks = [{ id: 1, type: 'linear', invert: false, amount: 1.0,
        params: { x1: 0, y1: 0.5, x2: 0, y2: 1 }, adjustments: { exposure: 0.2 } }];
      PhotoEdit._maskSel = 0; PhotoEdit._maskCompSel = 0;
      PhotoEdit._maskSyncEditor();
      return true;
    })()`);
    await js("document.getElementById('pe-ma-curve-toggle').click(); true");
    check(await js("!document.getElementById('pe-ma-curve-wrap').classList.contains('hidden')"), '蒙版曲线面板可展开');
    await js("document.getElementById('pe-ma-wheels-toggle').click(); true");
    await sleep(150);
    check(await js("!document.getElementById('pe-ma-wheels-wrap').classList.contains('hidden') && document.querySelectorAll('#pe-ma-wheels .pe-wheel-card').length === 4"),
      '蒙版色轮面板 4 区渲染');
    await js(`(() => {
      PhotoEdit._masks[0].adjustments.curves = { rgb: [[0,0],[128,190],[255,255]] };
      PhotoEdit._setMaskWheel('shadows', 200, 0.4, 0.1);
      PhotoEdit._renderMaskCurve(); PhotoEdit._syncMaskWheelsUI();
      return true;
    })()`);
    let me = await js("PhotoEdit._readEdits().masks[0].adjustments");
    check(me.curves && me.curves.rgb && me.curves.rgb[1][1] === 190, '蒙版 curves 写入 _readEdits', JSON.stringify(me));
    check(me.color_wheels && me.color_wheels.shadows && me.color_wheels.shadows[1] === 0.4,
      '蒙版 color_wheels 写入 _readEdits', JSON.stringify(me.color_wheels));
    // 从 edits 回填（_setSliders）
    await js("PhotoEdit._setSliders(PhotoEdit._defaultEdits()); true");
    check(await js("PhotoEdit._masks.length === 0"), '默认 edits 清空蒙版状态');
    await js(`(() => {
      const e = PhotoEdit._defaultEdits();
      e.masks = [{ id: 2, type: 'linear', amount: 1, params: { x1: 0, y1: 0.4, x2: 0, y2: 0.6 },
        adjustments: { curves: { rgb: [[0,0],[100,150],[255,255]] }, color_wheels: { highlights: [40, 0.3, -0.1] } } }];
      PhotoEdit._setSliders(e);
      return true;
    })()`);
    check(await js("PhotoEdit._masks.length === 1 && PhotoEdit._readEdits().masks[0].adjustments.color_wheels.highlights[1] === 0.3"),
      'sidecar/edits 回填蒙版曲线色轮');

    section('4. Point Color');
    await js("PhotoEdit._setSliders(PhotoEdit._defaultEdits()); true");
    await js(`(() => {
      const e = PhotoEdit._defaultEdits();
      e.point_color = [{ rgb: [62, 155, 143], hue: 120, sat: 0.5, lum: -0.2, range: 0.15 }];
      PhotoEdit._setSliders(e);
      return true;
    })()`);
    let pc = await js("PhotoEdit._readEdits().point_color");
    check(Array.isArray(pc) && pc.length === 1 && pc[0].rgb[0] === 62 && pc[0].hue === 120,
      'point_color 状态回填与读取', JSON.stringify(pc));
    check(await js("document.querySelectorAll('#pe-pc-list .pe-pc-card').length === 1"), '点颜色目标卡片渲染');
    await js("document.getElementById('pe-pc-picker').value = '#c83c3c'; document.getElementById('pe-pc-add').click(); true");
    pc = await js("PhotoEdit._readEdits().point_color");
    check(pc.length === 2 && pc[1].rgb[0] === 200 && pc[1].rgb[1] === 60 && pc[1].rgb[2] === 60,
      '取色器添加目标', JSON.stringify(pc[1]));
    await js(`(() => {
      const sl = document.querySelector('#pe-pc-list input[data-pk="sat"]');
      sl.value = '40'; sl.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    pc = await js("PhotoEdit._readEdits().point_color");
    check(Math.abs(pc[0].sat - 0.4) < 1e-6, '点颜色饱和度滑杆更新', String(pc[0].sat));
    const scaled = await js("PhotoEdit._scalePresetEdits({ point_color: [{ rgb: [1,2,3], hue: 100, sat: 0.8, lum: -0.4, range: 0.2 }] }, 0.5).point_color");
    check(scaled && Math.abs(scaled[0].sat - 0.4) < 1e-6 && Math.abs(scaled[0].hue - 50) < 1e-6,
      '预设 Amount 缩放 point_color', JSON.stringify(scaled));
    await js("document.getElementById('pe-pc-clear').click(); true");
    check(await js("PhotoEdit._readEdits().point_color === null"), '点颜色清空');
    // 预览取色
    await js(`(() => {
      window.__sampleRgb = [10, 20, 30];
      PhotoEdit._maskSampleColor = () => window.__sampleRgb;
      const img = document.getElementById('pe-preview-img');
      Object.defineProperty(img, 'naturalWidth', { configurable: true, value: 400 });
      Object.defineProperty(img, 'naturalHeight', { configurable: true, value: 300 });
      img.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 300, right: 400, bottom: 300 });
      document.getElementById('pe-pc-eyedrop').click();
      const wrap = document.getElementById('pe-img-wrap');
      wrap.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: 100, clientY: 75 }));
      return true;
    })()`);
    pc = await js("PhotoEdit._readEdits().point_color");
    check(pc && pc.length === 1 && pc[0].rgb[1] === 20, '预览取色添加目标', JSON.stringify(pc));

    section('5. Guided Upright / Transform');
    await js(`(() => {
      PhotoEdit._setSliders(PhotoEdit._defaultEdits());
      PhotoEdit._guides = [{ type: 'v', x1: 0.2, y1: 0.1, x2: 0.25, y2: 0.9 },
        { type: 'h', x1: 0.1, y1: 0.4, x2: 0.9, y2: 0.42 }];
      const set = (id, v) => { const el = document.getElementById(id); el.value = String(v); el.dispatchEvent(new Event('input')); };
      set('pe-persp-offset-x', 20); set('pe-persp-offset-y', -10); set('pe-persp-aspect', 10);
      PhotoEdit._syncPerspUI();
      return true;
    })()`);
    let pe = await js("PhotoEdit._readPerspectiveEdits()");
    check(pe && pe.guides && pe.guides.length === 2 && Math.abs(pe.offset_x - 0.2) < 1e-6
      && Math.abs(pe.offset_y + 0.1) < 1e-6 && Math.abs(pe.aspect - 1.1) < 1e-6,
      '引导线 + Transform 读写', JSON.stringify(pe));
    check(await js("document.getElementById('pe-persp-offset-x-val').textContent === '20%' && document.getElementById('pe-persp-aspect-val').textContent === '110%'"),
      'Transform 数值标签更新');
    // 回填
    await js(`(() => {
      const e = PhotoEdit._defaultEdits();
      e.perspective = { vertical: 0, horizontal: 0, scale: 1, auto_crop: true,
        offset_x: -0.15, aspect: 0.95, guides: [{ type: 'v', x1: 0.1, y1: 0.1, x2: 0.2, y2: 0.9 }] };
      PhotoEdit._setSliders(e);
      return true;
    })()`);
    pe = await js("PhotoEdit._readPerspectiveEdits()");
    check(pe && pe.guides.length === 1 && Math.abs(pe.offset_x + 0.15) < 1e-6 && Math.abs(pe.aspect - 0.95) < 1e-6
      && await js("document.getElementById('pe-persp-guide-h').classList.contains('active') === false"),
      'perspective 回填 guides/transform');
    // 引导线绘制模式
    await js("PhotoEdit._guideSetMode('v'); true");
    check(await js("PhotoEdit._guideMode === 'v' && !document.getElementById('pe-guide-layer').classList.contains('hidden') && document.getElementById('pe-persp-guide-v').classList.contains('active')"),
      '引导线绘制模式激活');
    await js("PhotoEdit._guideSetMode('v'); true");
    check(await js("PhotoEdit._guideMode === null && document.getElementById('pe-guide-layer').classList.contains('hidden')"),
      '再次点击退出引导线模式');
    await js("PhotoEdit._resetPerspective(); true");
    pe = await js("PhotoEdit._readPerspectiveEdits()");
    check(pe === null && await js("PhotoEdit._guides.length === 0"), '重置透视清空引导线与 Transform');

    section('6. 合成页 HDR 全景');
    await js("App.setPage('compose'); true");
    await sleep(300);
    await js("document.querySelector('#compose-tabs [data-tab=\"hdrpano\"]').click(); true");
    check(await js("!document.getElementById('compose-hdrpano-panel').classList.contains('hidden')"),
      'HDR 全景 tab 切换显示面板');
    const six = ['a1.jpg', 'a2.jpg', 'a3.jpg', 'b1.jpg', 'b2.jpg', 'b3.jpg'].map(n => 'C:\\tmp\\hp\\' + n);
    await js(`ComposePage.hpAddPaths(${JSON.stringify(six)}); true`);
    check(await js("ComposePage.hpCandidates.length === 6 && document.getElementById('compose-hp-cand-count').textContent === '6'"),
      'HDR 全景添加 6 张素材');
    check(await js("ComposePage._hpTileInfo().valid && ComposePage._hpTileInfo().tiles === 2"),
      '每机位 3 张 → 2 机位合法');
    await js("(() => { const s=document.getElementById('compose-hp-bracket-size'); s.value='4'; s.dispatchEvent(new Event('change',{bubbles:true})); return true; })()");
    check(await js("!ComposePage._hpTileInfo().valid && document.getElementById('compose-hp-start').disabled"),
      '6 张不能被 4 整除 → 禁用开始');
    await js("(() => { const s=document.getElementById('compose-hp-bracket-size'); s.value='3'; s.dispatchEvent(new Event('change',{bubbles:true})); return true; })()");
    await js("(() => { const b=document.querySelector('#compose-hp-projections [data-hpmode=\"cylindrical\"]'); b.click(); return true; })()");
    check(await js("ComposePage.hpProjection === 'cylindrical' && document.querySelector('#compose-hp-projections [data-hpmode=\"cylindrical\"]').classList.contains('active')"),
      '投影选择切换');
    await js("ComposePage.hpSortName(); true");
    check(await js("ComposePage.hpCandidates[0].name === 'a1.jpg'"), '按文件名排序');
    calls.length = 0;
    await js("ComposePage.hpStart(); true");
    await sleep(700);
    const hpCall = calls.find(c => c.command === 'merge_hdr_panorama');
    check(!!hpCall && hpCall.params.paths.length === 6 && hpCall.params.bracket_size === 3
      && hpCall.params.projection === 'cylindrical', 'hpStart 请求参数正确', JSON.stringify(hpCall && { n: hpCall.params.paths.length, bs: hpCall.params.bracket_size, p: hpCall.params.projection }));
    check(await js("document.querySelectorAll('#compose-hp-results .compose-result-item').length === 1 && document.getElementById('compose-hp-results').textContent.includes('1600×640')"),
      'HDR 全景结果卡片渲染');

    section('7. 溢出提示（clipping）');
    check(await js("!!document.getElementById('pe-clip-toggle') && !!document.getElementById('pe-clip-stats') && !!document.getElementById('pe-clip-layer')"),
      '溢出提示控件与叠加层存在');
    const clipInfo = await js(`(() => {
      const d = new Uint8ClampedArray(4 * 4 * 4);
      for (let i = 0; i < 16; i++) { d[i*4]=128; d[i*4+1]=128; d[i*4+2]=128; d[i*4+3]=255; }
      d[0]=255; d[1]=255; d[2]=255;        // 高光溢出
      d[4]=0; d[5]=0; d[6]=0;              // 阴影溢出
      PhotoEdit._refreshClip({ w: 4, h: 4, data: d });
      return { hiN: PhotoEdit._clipStats.hiN, loN: PhotoEdit._clipStats.loN,
        text: document.getElementById('pe-clip-stats').textContent };
    })()`);
    check(clipInfo.hiN === 1 && clipInfo.loN === 1 && clipInfo.text.includes('6.3'),
      '溢出统计：高光/阴影各 6.3%', JSON.stringify(clipInfo));
    await js(`(() => {
      const img = document.getElementById('pe-preview-img');
      Object.defineProperty(img, 'naturalWidth', { configurable: true, value: 400 });
      Object.defineProperty(img, 'naturalHeight', { configurable: true, value: 300 });
      img.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 300, right: 400, bottom: 300 });
      document.getElementById('pe-clip-toggle').click();
      return true;
    })()`);
    check(await js("PhotoEdit._clipShow === true && !document.getElementById('pe-clip-layer').classList.contains('hidden') && localStorage.getItem('pe_clip_show') === '1'"),
      '打开溢出叠加层并记忆偏好');
    await js("document.getElementById('pe-clip-toggle').click(); true");
    check(await js("PhotoEdit._clipShow === false && document.getElementById('pe-clip-layer').classList.contains('hidden')"),
      '再次点击关闭溢出叠加层');

    section('8. 控制台错误');
    const errs = await js("window.__errs || []");
    check(CONSOLE.length === 0, `无 console error（${CONSOLE.length}）`, CONSOLE.slice(0, 3).join(' | '));
    check(errs.length === 0, `无未捕获异常（${errs.length}）`, errs.slice(0, 3).join(' | '));
  } catch (e) {
    FAILED.push('FATAL ' + String(e && e.stack || e));
    console.log('FATAL', e);
  } finally {
    const pass = PASSED.length, fail = FAILED.length;
    console.log(`\n════════════════════════════════════════════════════════`);
    console.log(`  PASS: ${pass}  FAIL: ${fail}`);
    console.log(fail ? '  存在失败' : '  全部通过 [OK]');
    console.log(`════════════════════════════════════════════════════════`);
    try { win.destroy(); } catch (_) {}
    app.exit(fail ? 1 : 0);
  }
});
