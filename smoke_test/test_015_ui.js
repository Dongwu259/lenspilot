#!/usr/bin/env node
/**
 * smoke_test/test_015_ui.js — 0.15.0 渲染层回归
 *
 * 覆盖：导出 modal 位深/宽色域/预设；编辑器相机 DCP 选择/导入；镜头档案
 * 自动匹配/清除/导入；Defringe 滑杆读写；设置页档案列表/删除；无 console 错误。
 */
'use strict';
const { app, BrowserWindow, ipcMain, protocol } = require('electron');
const fs = require('fs');
const os = require('os');
const path = require('path');

const APP = path.resolve(__dirname, '..', 'electron_app');
const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-015-'));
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
let camProfiles = [
  { id: 'builtin:neutral', name: 'Neutral（默认）', builtin: true, camera_model: '', size: 0 },
  { id: 'abc123', name: 'TestCam DCP', builtin: false, camera_model: 'TestCam X1', size: 2048 },
];
let lensProfiles = [
  { id: 'lp1', name: 'FE 24-70mm', source: 'json', lens: 'FE 24-70mm F2.8 GM II', focal_min: 24, focal_max: 70 },
];
const MATCH_PROFILE = {
  id: 'lp1', name: 'FE 24-70mm', source: 'json', make: 'Sony', model: 'ILCE-7M4',
  lens: 'FE 24-70mm F2.8 GM II', focal: 35, aperture: 8,
  distortion: { k1: 0.05, k2: -0.01, k3: 0 }, tca: { r: [0.002, 0], b: [-0.002, 0] },
  vignette: { k1: 0.25, k2: 0.05, k3: 0 },
};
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
ipcMain.handle('get-version', () => '0.15.0-test');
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
  if (command === 'list_camera_profiles') return { ok: true, profiles: structuredClone(camProfiles) };
  if (command === 'import_camera_profile') {
    camProfiles.push({ id: 'newdcp', name: 'Imported DCP', builtin: false, camera_model: 'X', size: 100 });
    return { ok: true, id: 'newdcp', meta: { name: 'Imported DCP' }, unsupported: [] };
  }
  if (command === 'delete_camera_profile') {
    camProfiles = camProfiles.filter(p => p.id !== params.id);
    return { ok: true, deleted: true };
  }
  if (command === 'list_lens_profiles') return { ok: true, profiles: structuredClone(lensProfiles), count: lensProfiles.length };
  if (command === 'import_lens_profile') {
    lensProfiles.push({ id: 'lp2', name: 'Imported Lens', source: 'lcp', lens: 'RF 24-70' });
    return { ok: true, imported: 1, skipped: 0, profiles: [{ id: 'lp2', name: 'Imported Lens' }], errors: [] };
  }
  if (command === 'delete_lens_profile') {
    lensProfiles = lensProfiles.filter(p => p.id !== params.id);
    return { ok: true, deleted: true };
  }
  if (command === 'match_lens_profile') return { ok: true, found: true, profile: structuredClone(MATCH_PROFILE), score: 110, alternatives: [] };
  if (command === 'list_export_presets') return { ok: true, presets: [
    { id: 'builtin-print-tiff', name: '归档 TIFF', builtin: true,
      settings: { format: 'TIFF', bit_depth: 16, quality: 90, max_long_edge: 0,
        color_space: 'srgb', watermark: null, rename_template: '', start_seq: 1,
        output_sharpen: null } },
  ] };
  if (command === 'save_export_preset') return { ok: true, preset: { id: 'u1', name: params.name, builtin: false, settings: params.settings } };
  if (command === 'delete_export_preset') return { ok: true, deleted: true };
  if (command === 'batch_export_edited') {
    return { ok: true, cancelled: false, exported: 1, failed: 0, errors: [],
      dest_dir: params.dest_dir, files: [params.dest_dir + '\\out.tif'], notes: [] };
  }
  if (command === 'get_edits') return { edits: {}, has_edits: false };
  if (command === 'save_edits') return { ok: true };
  if (command === 'get_image_info') return { raw: false, width: 400, height: 300 };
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
    for (const id of ['pe-dev-profile', 'pe-dev-profile-import', 'pe-lens-match', 'pe-lens-import',
      'pe-lens-clear', 'pe-lens-profile-name', 'pe-defringe-purple', 'pe-defringe-green',
      'pex-bit-depth-row', 'pex-bit-depth', 'setting-camera-profiles', 'setting-lens-profiles',
      'btn-import-dcp', 'btn-import-lens']) {
      check(await js(`!!document.getElementById('${id}')`), `存在 #${id}`);
    }
    check(await js("['display_p3','adobe_rgb','prophoto','original'].every(v => [...document.getElementById('pex-color').options].some(o => o.value === v))"),
      '导出色彩空间含 P3/AdobeRGB/ProPhoto/原 ICC');
    check(await js("document.getElementById('pex-format').querySelector('option[value=TIFF16]').textContent === '16-bit TIFF'"),
      'TIFF16 文案不再写 (RAW)');

    section('2. 导出 modal 位深与色彩空间');
    await js(`BatchExport.paths=['C:\\\\tmp\\\\a.jpg']; BatchExport._bind(); BatchExport._applyModalDefaults();
      document.getElementById('pex-dest').value='C:\\\\tmp\\\\out';
      document.getElementById('pep-export-modal').classList.remove('hidden'); BatchExport._refreshPresets(); true`);
    await until("document.getElementById('pex-preset').options.length >= 2", 3000);
    await js("(() => { const f=document.getElementById('pex-format'); f.value='JPEG'; f.dispatchEvent(new Event('change',{bubbles:true})); return true; })()");
    check(await js("document.getElementById('pex-bit-depth-row').style.display === 'none'"), 'JPEG 隐藏位深行');
    await js("(() => { const f=document.getElementById('pex-format'); f.value='TIFF'; f.dispatchEvent(new Event('change',{bubbles:true})); document.getElementById('pex-bit-depth').value='16'; document.getElementById('pex-color').value='display_p3'; return true; })()");
    check(await js("document.getElementById('pex-bit-depth-row').style.display !== 'none'"), 'TIFF 显示位深行');
    let s = await js("BatchExport._settingsFromUI()");
    check(s.format === 'TIFF' && s.bit_depth === 16 && s.color_space === 'display_p3',
      '_settingsFromUI 产出 bit_depth/color_space', JSON.stringify(s));
    await js("(() => { const f=document.getElementById('pex-format'); f.value='TIFF16'; f.dispatchEvent(new Event('change',{bubbles:true})); return true; })()");
    s = await js("BatchExport._settingsFromUI()");
    check(s.bit_depth === 16 && await js("document.getElementById('pex-bit-depth-row').style.display === 'none'"),
      'TIFF16 固定 16-bit 并隐藏位深行');
    await js("(() => { const f=document.getElementById('pex-format'); f.value='PSD'; f.dispatchEvent(new Event('change',{bubbles:true})); document.getElementById('pex-bit-depth').value='16'; return true; })()");
    s = await js("BatchExport._settingsFromUI()");
    check(s.format === 'PSD' && s.bit_depth === 16, 'PSD 支持 16-bit');
    // 预设应用归档 TIFF（bit_depth 16）
    await js("(() => { const p=document.getElementById('pex-preset'); p.value='builtin-print-tiff'; p.dispatchEvent(new Event('change',{bubbles:true})); return true; })()");
    check(await js("document.getElementById('pex-format').value === 'TIFF' && document.getElementById('pex-bit-depth').value === '16'"),
      '预设应用回填 bit_depth=16');
    // 开始导出带 bit_depth/color_space
    calls.length = 0;
    await js("document.getElementById('pex-color').value='display_p3'; BatchExport.start(); true");
    await sleep(600);
    const exCall = calls.find(c => c.command === 'batch_export_edited');
    check(!!exCall && exCall.params.bit_depth === 16 && exCall.params.color_space === 'display_p3',
      'start 请求带 bit_depth/color_space', JSON.stringify(exCall && { b: exCall.params.bit_depth, c: exCall.params.color_space }));

    section('3. 编辑器读写：Defringe / 镜头档案 / 相机配置');
    await js("PhotoEdit._bind(); PhotoEdit._path='C:\\\\tmp\\\\a.dng'; PhotoEdit._isRaw=true; PhotoEdit._edits={}; PhotoEdit._setSliders(PhotoEdit._defaultEdits()); true");
    check(await js("PhotoEdit._defaultEdits().optics_profile === null && PhotoEdit._defaultEdits().defringe === null"),
      '_defaultEdits 含 optics_profile/defringe');
    await js(`(() => {
      const set=(id,v)=>{const el=document.getElementById(id);el.value=String(v);el.dispatchEvent(new Event('input'));};
      set('pe-defringe-purple', 55); set('pe-defringe-green', 35);
    })()`);
    let ed = await js("PhotoEdit._readEdits()");
    check(ed.defringe && ed.defringe.purple === 55 && ed.defringe.green === 35, '_readEdits defringe');
    check(await js("document.getElementById('pe-defringe-purple-val').textContent === '55'"), 'Defringe 数值显示');
    // 镜头档案自动匹配
    calls.length = 0;
    await js("document.getElementById('pe-lens-match').click(); true");
    await until("PhotoEdit._opticsProfile && PhotoEdit._opticsProfile.id === 'lp1'", 3000);
    check(await js("PhotoEdit._opticsProfile && PhotoEdit._opticsProfile.id === 'lp1' && document.getElementById('pe-lens-profile-name').textContent.includes('FE 24-70') && !document.getElementById('pe-lens-clear').classList.contains('hidden')"),
      '自动匹配写入 optics_profile 并显示名称/清除按钮');
    ed = await js("PhotoEdit._readEdits()");
    check(ed.optics_profile && ed.optics_profile.id === 'lp1', '_readEdits 含 optics_profile');
    // 回填
    await js("PhotoEdit._setSliders(Object.assign(PhotoEdit._defaultEdits(), { optics_profile: {id:'x', name:'Restored Lens'}, defringe: {purple: 20, green: 10} }))");
    check(await js("document.getElementById('pe-lens-profile-name').textContent === 'Restored Lens' && document.getElementById('pe-defringe-purple').value === '20' && document.getElementById('pe-defringe-green').value === '10'"),
      '_setSliders 回填 optics_profile/defringe');
    // 清除
    await js("document.getElementById('pe-lens-clear').click(); true");
    check(await js("PhotoEdit._opticsProfile === null && document.getElementById('pe-lens-profile-name').textContent === '' && document.getElementById('pe-lens-clear').classList.contains('hidden')"),
      '清除镜头档案');
    // 相机配置文件列表与选择
    await js("PhotoEdit._loadCameraProfiles(); true");
    await until("document.getElementById('pe-dev-profile').options.length >= 2", 3000);
    await js("document.getElementById('pe-dev-profile').value = 'abc123'; true");
    ed = await js("PhotoEdit._readEdits()");
    check(ed.develop && ed.develop.camera_profile === 'abc123', '_readEdits develop.camera_profile');
    await js("PhotoEdit._setSliders(Object.assign(PhotoEdit._defaultEdits(), { develop: {wb_mode:'camera', highlight_mode:'clip', exposure:0, camera_profile:'abc123'} }))");
    check(await js("document.getElementById('pe-dev-profile').value === 'abc123'"), '_setSliders 回填 camera_profile');

    section('4. 设置页档案管理');
    await js("ProfileSettings.init(); true");
    await sleep(400);
    check(await js("document.querySelectorAll('#setting-camera-profiles .profile-item').length >= 2"), '设置页 DCP 列表渲染');
    check(await js("document.querySelectorAll('#setting-lens-profiles .profile-item').length >= 1"), '设置页镜头档案列表渲染');
    calls.length = 0;
    await js("document.querySelector('#setting-camera-profiles [data-profile-del=\"camera\"]')?.click(); true");
    await sleep(300);
    check(calls.some(c => c.command === 'delete_camera_profile' && c.params.id === 'abc123'), '设置页删除 DCP 调用命令');
    calls.length = 0;
    await js("document.querySelector('#setting-lens-profiles [data-profile-del=\"lens\"]')?.click(); true");
    await sleep(300);
    check(calls.some(c => c.command === 'delete_lens_profile' && c.params.id === 'lp1'), '设置页删除镜头档案调用命令');

    section('5. 控制台错误');
    const errs = await js("window.__errs || []");
    check(CONSOLE.length === 0, `无 console error（${CONSOLE.length}）`, CONSOLE.slice(0, 2).join(' | '));
    check(errs.length === 0, `无未捕获异常（${errs.length}）`, errs.slice(0, 2).join(' | '));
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
