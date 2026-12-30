#!/usr/bin/env node
/**
 * smoke_test/test_014_editor_ui.js — 0.14.0 编辑深度 / 导出 / 元数据渲染层回归
 *
 * 覆盖：
 *   1. 新控件存在（whites/blacks/锐化4/降噪4/LR 写入/污点移除/导出预设/元数据输入）
 *   2. `_readEdits` 产出 whites/blacks/sharpen/noise_reduction 且清零旧键
 *   3. `_setSliders` 旧 sharpness/denoise 种子迁移与新对象回填
 *   4. 局部蒙版 14 项（含 whites/blacks/tint）
 *   5. LR 写入按钮（已有 crs → 确认；调用 export_lr_xmp）
 *   6. 污点 remove 模式选中/绘制/保存
 *   7. 导出 modal：预设应用/保存、格式 PSD/HEIC/AVIF、重命名/序号/输出锐化参数、notes
 *   8. 目录 UI：元数据输入提交、关键词 `/` 归一化、层级树渲染/父级过滤
 *   9. 无 console 未捕获错误
 *
 * 用法：
 *   electron_app/node_modules/electron/dist/electron.exe smoke_test/test_014_editor_ui.js
 */
'use strict';
const { app, BrowserWindow, ipcMain, protocol } = require('electron');
const fs = require('fs');
const os = require('os');
const path = require('path');

const APP = path.resolve(__dirname, '..', 'electron_app');
const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-014-'));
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
let exportCalls = [];
let presetList = [
  { id: 'builtin-web-jpeg', name: '网络交付 JPEG 2048', builtin: true,
    settings: { format: 'JPEG', quality: 88, max_long_edge: 2048, color_space: 'srgb',
      watermark: null, rename_template: '', start_seq: 1,
      output_sharpen: { amount: 0.5, media: 'screen' } } },
];
let catalogMetaCalls = [];
const BASE = {
  get_config: { config: { presets: {}, current_preset: '' } },
  get_backend_pref: { backend: null, cuda_available: false, package_type: 'cpu',
    has_onnx: false, has_pth: false, has_any_model: false, loaded_backend: null },
  set_backend_pref: { ok: true },
  load_model: { model_name: 'resnet18 (onnx)', device: 'CPU', img_size: 224 },
  get_cuda_available: { cuda_available: false },
  get_thumbnails: { thumbs: {} },
};

for (const ch of ['select-folder', 'select-save', 'open-folder', 'show-message', 'show-input', 'open-url',
  'show-item-in-folder', 'agent-export-history', 'agent-import-history', 'select-files']) {
  ipcMain.handle(ch, () => null);
}
ipcMain.handle('get-version', () => '0.14.0-test');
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
  if (command === 'list_export_presets') return { ok: true, presets: structuredClone(presetList) };
  if (command === 'save_export_preset') {
    const p = { id: 'u-test1', name: params.name, builtin: false, settings: params.settings };
    presetList = presetList.filter(x => x.id !== p.id).concat([p]);
    return { ok: true, preset: p };
  }
  if (command === 'delete_export_preset') {
    presetList = presetList.filter(x => x.id !== params.id);
    return { ok: true, deleted: true };
  }
  if (command === 'export_lr_xmp') {
    return { ok: true, path: 'C:\\tmp\\a.xmp', created: false, replaced_existing: true,
      written: ['Exposure2012', 'Whites2012'], unsupported: ['masks'], error: null };
  }
  if (command === 'import_lr_develop') {
    return { ok: true, edits: { exposure: 0.2 }, matched: ['exposure'], unmatched: [], sidecar: 'C:\\tmp\\a.xmp' };
  }
  if (command === 'batch_export_edited') {
    exportCalls.push(JSON.parse(JSON.stringify(params || {})));
    return { ok: true, cancelled: false, exported: params.paths.length, failed: 0,
      errors: [], dest_dir: params.dest_dir, files: params.paths.map(p => params.dest_dir + '\\out.psd'),
      notes: ['a.jpg: 非 RAW 或含显示域编辑，输出 8-bit TIFF（16-bit 仅支持 RAW develop-only）'] };
  }
  if (command === 'catalog_set_meta') {
    catalogMetaCalls.push(JSON.parse(JSON.stringify(params || {})));
    const ids = params.photo_ids || [];
    return { ok: true, updated: ids.length, xmp_written: ids.length, siblings: 0, errors: [],
      items: ids.map(id => Object.assign(
        { id, path: 'C:\\tmp\\a.jpg', name: 'a.jpg', rating: 0, label: '', flag: 0, keywords: [] },
        params.title !== undefined ? { title: params.title } : {},
        params.caption !== undefined ? { caption: params.caption } : {},
        params.creator !== undefined ? { creator: params.creator } : {},
        params.copyright !== undefined ? { copyright: params.copyright } : {},
        params.location !== undefined ? { location: params.location } : {},
      )) };
  }
  if (command === 'catalog_photos') {
    return { ok: true, items: [], total: 0, limit: 200, offset: 0 };
  }
  if (command === 'catalog_photo') return { ok: true, photo: catalogDummy };
  return Object.prototype.hasOwnProperty.call(BASE, command) ? structuredClone(BASE[command]) : {};
});
const catalogDummy = {
  id: 7, path: 'C:\\tmp\\catalog_a.jpg', name: 'catalog_a.jpg', ext: '.jpg', online: 1,
  rating: 2, label: '', flag: 0, keywords: ['地点|江苏|苏州'], thumb: '',
  title: '原标题', caption: '原说明', creator: '原作者', copyright: '原版权', location: '原地点',
};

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
    for (const id of ['pe-whites', 'pe-blacks', 'pe-sharpen-amount', 'pe-sharpen-radius',
      'pe-sharpen-detail', 'pe-sharpen-masking', 'pe-nr-luminance', 'pe-nr-color',
      'pe-nr-detail', 'pe-nr-contrast', 'pe-lr-export']) {
      check(await js(`!!document.getElementById('${id}')`), `存在 #${id}`);
    }
    check(await js("!document.getElementById('pe-sharpness') && !document.getElementById('pe-denoise')"),
      '旧 pe-sharpness/pe-denoise 已由细节子节取代');
    check(await js("!!document.querySelector('#pe-spot-bar [data-sm=\"remove\"]')"), '污点条含「移除」按钮');
    check(await js("!!document.getElementById('pex-preset') && !!document.getElementById('pex-rename-template') && !!document.getElementById('pex-out-sharpen')"),
      '导出 modal 含预设/重命名/输出锐化控件');
    check(await js("['PSD','HEIC','AVIF'].every(v => [...document.getElementById('pex-format').options].some(o => o.value === v))"),
      '导出格式含 PSD/HEIC/AVIF');
    check(await js("!!document.getElementById('cat-meta-title') && !!document.getElementById('cat-bulk-meta-apply')"),
      '目录检查器含元数据输入与批量应用按钮');

    section('2. 编辑器读写与旧值迁移');
    await js("PhotoEdit._bind(); PhotoEdit._path='C:\\\\tmp\\\\a.jpg'; PhotoEdit._isRaw=false; PhotoEdit._edits={}; true");
    check(await js("PhotoEdit._defaultEdits().sharpen === null && PhotoEdit._defaultEdits().noise_reduction === null && 'whites' in PhotoEdit._defaultEdits()"),
      '_defaultEdits 含新键');
    await js(`(() => {
      const set = (id, v) => { const el = document.getElementById(id); el.value = String(v); el.dispatchEvent(new Event('input')); };
      set('pe-whites', 3); set('pe-blacks', -2);
      set('pe-sharpen-amount', 80); set('pe-sharpen-radius', 15); set('pe-sharpen-detail', 40); set('pe-sharpen-masking', 20);
      set('pe-nr-luminance', 30); set('pe-nr-color', 20); set('pe-nr-detail', 60); set('pe-nr-contrast', 10);
    })()`);
    const ed = await js("PhotoEdit._readEdits()");
    check(ed.whites === 0.3 && ed.blacks === -0.2, '_readEdits whites/blacks');
    check(ed.sharpen && ed.sharpen.amount === 80 && ed.sharpen.radius === 1.5 && ed.sharpen.detail === 40 && ed.sharpen.masking === 20 && ed.sharpness === 0,
      '_readEdits sharpen 对象且旧 sharpness 清零');
    check(ed.noise_reduction && ed.noise_reduction.luminance === 30 && ed.noise_reduction.color === 20 && ed.noise_reduction.detail === 60 && ed.noise_reduction.contrast === 10 && ed.denoise === 0,
      '_readEdits noise_reduction 对象且旧 denoise 清零');
    check(await js("document.getElementById('pe-sharpen-radius-val').textContent === '1.5' && document.getElementById('pe-whites-val').textContent === '0.3'"),
      '滑杆数值显示格式（radius/10、whites/10）');

    // 旧 sidecar 种子迁移
    await js(`PhotoEdit._setSliders(Object.assign(PhotoEdit._defaultEdits(), { sharpness: 0.4, denoise: 6 }))`);
    check(await js("document.getElementById('pe-sharpen-amount').value === '60' && document.getElementById('pe-sharpen-radius').value === '8' && document.getElementById('pe-sharpen-detail').value === '25'"),
      '旧 sharpness 0.4 → 锐化 amount 60 / radius 0.8 / detail 25');
    check(await js("document.getElementById('pe-nr-luminance').value === '30' && document.getElementById('pe-nr-color').value === '0' && document.getElementById('pe-nr-detail').value === '50'"),
      '旧 denoise 6 → 明亮度 30 / 颜色 0 / 细节 50');
    await js(`PhotoEdit._setSliders(Object.assign(PhotoEdit._defaultEdits(), {
      sharpen: { amount: 90, radius: 1.3, detail: 35, masking: 12 },
      noise_reduction: { luminance: 22, color: 11, detail: 45, contrast: 8 } }))`);
    check(await js("document.getElementById('pe-sharpen-amount').value === '90' && document.getElementById('pe-sharpen-radius').value === '13' && document.getElementById('pe-nr-contrast').value === '8'"),
      '_setSliders 回填新对象到滑杆');
    // 预设缩放支持新对象
    const sc = await js("PhotoEdit._scalePresetEdits({ sharpen: {amount: 100, radius: 1.2, detail: 30, masking: 10}, noise_reduction: {luminance: 40, color: 20, detail: 50, contrast: 10} }, 0.5)");
    check(sc.sharpen && sc.sharpen.amount === 50 && sc.sharpen.radius === 1.2 && sc.noise_reduction.luminance === 20 && sc.noise_reduction.color === 10,
      '_scalePresetEdits 缩放 sharpen/noise_reduction');

    // 局部蒙版 14 项
    check(await js("PhotoEdit._maskAdjDefs.length === 14 && ['whites','blacks','tint'].every(k => PhotoEdit._maskAdjDefs.some(d => d.key === k))"),
      '_maskAdjDefs 14 项含 whites/blacks/tint');
    check(await js("document.querySelectorAll('#pe-ma-sliders .pe-ma-row').length === 14"),
      '蒙版滑杆已渲染 14 行');

    section('3. LR 写入 XMP');
    await js("window.__confirmCalls = 0; Modal.showConfirm = async () => { window.__confirmCalls++; return true; }; true");
    calls.length = 0;
    await js("document.getElementById('pe-lr-export').click()");
    await until("window.__confirmCalls >= 1", 3000);
    await sleep(250);
    const exportCall = calls.find(c => c.command === 'export_lr_xmp');
    check(!!exportCall && exportCall.params.path === 'C:\\tmp\\a.jpg' && exportCall.params.edits && typeof exportCall.params.edits.sharpen === 'object',
      'export_lr_xmp 请求带当前 path + edits（含 sharpen）');
    check(await js("window.__confirmCalls === 1"), '已有可映射 crs → 弹确认');

    section('4. 污点 remove 模式');
    await js("PhotoEdit._spotToggle(true); document.querySelector('#pe-spot-bar [data-sm=\"remove\"]').click(); PhotoEdit._spots=[{id:1,mode:'remove',x:0.5,y:0.5,r:0.08}]; PhotoEdit._spotDraw(); true");
    check(await js("PhotoEdit._spotKind === 'remove' && PhotoEdit._readEdits().spots[0].mode === 'remove'"),
      '选中 remove 并保存 mode=remove');
    await js("PhotoEdit._spotToggle(false); true");

    section('5. 导出 modal（预设/重命名/输出锐化/notes）');
    await js(`BatchExport.paths=['C:\\\\tmp\\\\a.jpg']; BatchExport._bind(); BatchExport._applyModalDefaults();
      document.getElementById('pex-dest').value='C:\\\\tmp\\\\out';
      document.getElementById('pep-export-modal').classList.remove('hidden'); BatchExport._refreshPresets(); true`);
    await until("document.getElementById('pex-preset').options.length >= 2", 3000);
    check(await js("document.getElementById('pex-preset').options.length >= 2"), '预设列表加载（自定义 + 内置）');
    // 应用预设
    await js("const s=document.getElementById('pex-preset'); s.value='builtin-web-jpeg'; s.dispatchEvent(new Event('change')); true");
    check(await js("document.getElementById('pex-format').value === 'JPEG' && document.getElementById('pex-size').value === '2048' && document.getElementById('pex-out-sharpen').value === 'screen' && document.getElementById('pex-out-sharpen-amount').value === '50'"),
      '应用内置预设回填格式/尺寸/输出锐化');
    check(await js("!document.getElementById('pex-preset-del').classList.contains('hidden') === false"), '内置预设隐藏删除按钮');
    // 修改字段 → 自定义
    await js(`(() => {
      const f = document.getElementById('pex-format'); f.value = 'PSD'; f.dispatchEvent(new Event('change', {bubbles:true}));
      document.getElementById('pex-rename-template').value = '{date}_{original}_{seq:4}';
      document.getElementById('pex-rename-seq').value = '5';
      document.getElementById('pex-out-sharpen').value = 'matte';
      document.getElementById('pex-out-sharpen-amount').value = '100';
      document.getElementById('pex-out-sharpen-amount').dispatchEvent(new Event('input'));
    })()`);
    check(await js("document.getElementById('pex-preset').value === '' && !document.getElementById('pex-preset-del').classList.contains('hidden') === false"),
      '改动后回退自定义并隐藏删除');
    const ui = await js("BatchExport._settingsFromUI()");
    check(ui.format === 'PSD' && ui.rename_template === '{date}_{original}_{seq:4}' && ui.start_seq === 5
      && ui.output_sharpen && ui.output_sharpen.media === 'matte' && ui.output_sharpen.amount === 1,
      '_settingsFromUI 收集新参数');
    // 保存预设
    await js("Modal.showInput = async () => '测试导出预设'; true");
    exportCalls = [];
    await js("document.getElementById('pex-preset-save').click()");
    await until("document.getElementById('pex-preset').options.length >= 3", 3000);
    const saveCall = calls.find(c => c.command === 'save_export_preset');
    check(!!saveCall && saveCall.params.name === '测试导出预设' && saveCall.params.settings.format === 'PSD'
      && saveCall.params.settings.rename_template === '{date}_{original}_{seq:4}',
      '保存预设请求参数正确');
    // 开始导出
    await js("document.getElementById('pex-start').click()");
    await until("BatchExport._exporting === false", 4000);
    await sleep(150);
    const be = exportCalls[exportCalls.length - 1];
    check(!!be && be.format === 'PSD' && be.rename_template === '{date}_{original}_{seq:4}'
      && be.start_seq === 5 && be.output_sharpen && be.output_sharpen.media === 'matte'
      && be.output_sharpen.amount === 1,
      'batch_export_edited 请求含重命名/序号/输出锐化');
    check(await js("document.getElementById('pep-export-modal').classList.contains('hidden')"), '导出完成后关闭 modal');

    section('6. 目录元数据与层级关键词');
    check(await js("Catalog._normKw('地点/江苏/苏州') === '地点|江苏|苏州' && Catalog._normKw('a| b / c ') === 'a|b|c'"),
      '关键词归一化 / → |');
    await js("Catalog.init(); true");
    await js(`(() => {
      window.__cd = ${JSON.stringify(catalogDummy)};
      Catalog.items = [Object.assign({}, window.__cd)];
      Catalog.selected = new Set([7]);
      Catalog._renderSelection();
    })()`);
    check(await js("document.getElementById('cat-meta-title').value === '原标题' && document.getElementById('cat-meta-location').value === '原地点'"),
      '检查器回填元数据输入');
    catalogMetaCalls = [];
    await js(`(() => {
      document.getElementById('cat-meta-title').value = '新标题';
      document.getElementById('cat-meta-title').dispatchEvent(new Event('change'));
    })()`);
    await sleep(300);
    check(catalogMetaCalls.some(c => c.photo_ids && c.photo_ids[0] === 7 && c.title === '新标题'), '元数据修改提交 catalog_set_meta');
    // 关键词树渲染 + 父级过滤
    await js(`Catalog.keywords = [
      { name: '地点|江苏|苏州', count: 2 }, { name: '地点|浙江|杭州', count: 1 }, { name: '风景', count: 1 }
    ]; Catalog.keywordFilter = ''; Catalog._renderKeywords();
      Catalog.loadPhotos = async () => {}; Catalog._saveState = () => {}; true`);
    const kwRows = await js("document.querySelectorAll('#cat-keyword-list .cat-kw-row').length");
    check(kwRows === 6, `层级关键词树 6 行（实际 ${kwRows}）`);
    await js("document.querySelector('#cat-keyword-list .cat-kw-row[data-name=\"地点|江苏\"]').click()");
    check(await js("Catalog.keywordFilter === '地点|江苏' && document.querySelector('#cat-keyword-list .cat-kw-row[data-name=\"地点|江苏\"]').classList.contains('active')"),
      '点击父级设置过滤并高亮');
    check(await js("Catalog._renderKeywordChips && (() => { Catalog._renderKeywordChips({ keywords: ['地点|江苏|苏州'] }); const el = document.getElementById('cat-insp-keywords'); return el.textContent.includes('苏州') && !el.textContent.includes('地点|'); })()"),
      '关键词 chips 显示叶子 + 全路径 title');

    section('7. 控制台错误');
    check(CONSOLE.length === 0, `无 console 未捕获错误 (${CONSOLE.length})`);
    if (CONSOLE.length) console.log('  console:', CONSOLE.slice(0, 5));
    const errs = await js("window.__errs || []");
    if (errs.length) console.log('  page errors:', errs.slice(0, 5));
  } catch (e) {
    FAILED.push('exception: ' + (e && e.stack || e));
    console.log('  [FAIL] exception:', e && e.stack || e);
  }
  console.log('\n════════════════════════════════════════════════════════');
  console.log(`  PASS: ${PASSED.length}  FAIL: ${FAILED.length}`);
  console.log(FAILED.length ? '  存在失败项' : '  全部通过 [OK]');
  console.log('════════════════════════════════════════════════════════');
  app.exit(FAILED.length ? 1 : 0);
});

setTimeout(() => { console.log('TIMEOUT'); app.exit(2); }, 60000);
