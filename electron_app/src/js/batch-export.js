/**
 * batch-export.js — 独立批量导出（不经过云端交付）
 *
 * 来源：批量导出页（工作台/选文件/选文件夹）、文件页勾选、照片编辑页勾选。
 * 流程：逐张应用已保存的 sidecar 编辑 → 格式/尺寸/色彩空间 → 文字或图片水印
 *      → 写入指定文件夹。支持活动中心进度与取消。
 */

const BatchExport = {
  paths: [],
  _bound: false,
  _pageBound: false,
  _exporting: false,
  _task: '',
  _defaultsApplied: false,
  _presets: [],
  _presetId: '',

  _IMG_FILTER: [{
    name: 'Photos',
    extensions: [
      'jpg', 'jpeg', 'png', 'bmp', 'tif', 'tiff', 'webp', 'heic', 'heif',
      'arw', 'srf', 'sr2', 'arq', 'cr2', 'cr3', 'crw', 'nef', 'nrw',
      'raf', 'rw2', 'orf', 'ori', 'pef', 'ptx', 'raw', 'rwl', 'rwz',
      'dng', 'srw', 'x3f', 'gpr', 'iiq', 'cap', 'eip', '3fr', 'fff',
      'mef', 'mos', 'mrw', 'mdc', 'erf', 'dcr', 'kdc', 'k25', 'dcs',
      'dc2', 'bay', 'cs1', 'sti',
    ],
  }],
  _LOGO_FILTER: [{
    name: 'Watermark',
    extensions: ['png', 'webp', 'jpg', 'jpeg'],
  }],
  _RAW_EXTS: new Set([
    'arw', 'srf', 'sr2', 'arq', 'cr2', 'cr3', 'crw', 'nef', 'nrw', 'raf',
    'rw2', 'orf', 'ori', 'pef', 'ptx', 'raw', 'rwl', 'rwz', 'dng', 'srw',
    'x3f', 'gpr', 'iiq', 'cap', 'eip', '3fr', 'fff', 'mef', 'mos', 'mrw',
    'mdc', 'erf', 'dcr', 'kdc', 'k25', 'dcs', 'dc2', 'bay', 'cs1', 'sti',
  ]),

  init() {
    this._bind();
    this._bindPage();
  },

  // ── 模态框 ──

  _bind() {
    if (this._bound) return;
    this._bound = true;
    const $ = id => document.getElementById(id);
    if (!$('pep-export-modal')) return;

    $('pex-close').addEventListener('click', () => this.close());
    $('pex-cancel').addEventListener('click', () => this.close());
    $('pex-start').addEventListener('click', () => this.start());
    $('pex-format').addEventListener('change', () => this._syncFormatUI());
    $('pex-bit-depth')?.addEventListener('change', () => this._syncFormatUI());
    $('pex-quality').addEventListener('input', () => {
      $('pex-quality-val').textContent = $('pex-quality').value;
    });
    $('pex-size').addEventListener('change', () => this._syncFormatUI());
    $('pex-wm').addEventListener('change', () => this._syncWmUI());
    $('pex-wm-opacity').addEventListener('input', () => {
      $('pex-wm-opacity-val').textContent = $('pex-wm-opacity').value + '%';
    });
    $('pex-wm-img-opacity').addEventListener('input', () => {
      $('pex-wm-img-opacity-val').textContent = $('pex-wm-img-opacity').value + '%';
    });
    $('pex-wm-img-scale').addEventListener('input', () => {
      $('pex-wm-img-scale-val').textContent = $('pex-wm-img-scale').value + '%';
    });
    // 0.14.0 导出预设 / 重命名 / 输出锐化
    $('pex-preset')?.addEventListener('change', () => this._applyPresetSelection());
    $('pex-preset-save')?.addEventListener('click', () => this._savePreset());
    $('pex-preset-del')?.addEventListener('click', () => this._deletePreset());
    $('pex-out-sharpen-amount')?.addEventListener('input', () => {
      $('pex-out-sharpen-amount-val').textContent = $('pex-out-sharpen-amount').value + '%';
    });
    // 用户改动任意设置 → 回到「自定义」预设
    $('pep-export-modal')?.addEventListener('input', (e) => {
      if (e.target && e.target.id === 'pex-out-sharpen-amount') {
        $('pex-out-sharpen-amount-val').textContent = e.target.value + '%';
      }
      this._markCustom();
    });
    $('pep-export-modal')?.addEventListener('change', (e) => {
      if (e.target && e.target.id === 'pex-preset') return;
      this._markCustom();
    });
    $('pex-dest-browse').addEventListener('click', async () => {
      try {
        const f = await window.api.selectFolder();
        if (f) $('pex-dest').value = f;
      } catch (_) { /* canceled */ }
    });
    $('pex-wm-image-browse').addEventListener('click', async () => {
      try {
        const paths = await window.api.selectFiles(this._LOGO_FILTER);
        if (paths && paths.length) $('pex-wm-image-path').value = paths[0];
      } catch (_) { /* canceled */ }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if ($('pep-export-modal').classList.contains('hidden')) return;
      if (this._exporting) return;
      this.close();
    });
  },

  _applyModalDefaults() {
    if (this._defaultsApplied) return;
    this._defaultsApplied = true;
    const $ = id => document.getElementById(id);
    let p = {};
    try { p = (typeof App !== 'undefined' && App.loadPrefs()) || {}; } catch (_) { p = {}; }
    const mapPos = (v) => ({
      'bottom-right': 'BOTTOM_RIGHT', 'bottom-left': 'BOTTOM_LEFT',
      'top-right': 'TOP_RIGHT', 'top-left': 'TOP_LEFT', 'center': 'CENTER',
    }[String(v || '').toLowerCase()] || 'BOTTOM_RIGHT');
    if (!$('pex-wm-text').value) $('pex-wm-text').value = p.wmText || '';
    if (!$('pex-wm-image-path').value) $('pex-wm-image-path').value = p.wmImage || '';
    if (p.wmPos) {
      $('pex-wm-pos').value = mapPos(p.wmPos);
      $('pex-wm-img-pos').value = mapPos(p.wmPos);
    }
    const op = Math.max(20, Math.min(100, parseInt(p.wmOpacity, 10) || 60));
    $('pex-wm-opacity').value = String(op);
    $('pex-wm-opacity-val').textContent = op + '%';
    $('pex-wm-img-opacity').value = String(op);
    $('pex-wm-img-opacity-val').textContent = op + '%';
    if (!$('pex-wm').value && p.wmEnabled) {
      $('pex-wm').value = p.wmImage ? 'image' : 'text';
    }
    if (p.bexDest && !$('pex-dest').value) $('pex-dest').value = p.bexDest;
    if (p.bexRename && $('pex-rename-template') && !$('pex-rename-template').value) {
      $('pex-rename-template').value = p.bexRename;
    }
    if (p.bexOutSharpen && $('pex-out-sharpen') && !$('pex-out-sharpen').value) {
      $('pex-out-sharpen').value = p.bexOutSharpen;
    }
    if (p.bexOutSharpenAmt != null && $('pex-out-sharpen-amount')) {
      const pct = Math.max(0, Math.min(200, Math.round(Number(p.bexOutSharpenAmt) * 100)));
      $('pex-out-sharpen-amount').value = String(pct);
      $('pex-out-sharpen-amount-val').textContent = pct + '%';
    }
    if (p.bexBitDepth === 16 && $('pex-bit-depth')) $('pex-bit-depth').value = '16';
    if (p.bexColorSpace && $('pex-color') && [...$('pex-color').options].some(o => o.value === p.bexColorSpace)) {
      $('pex-color').value = p.bexColorSpace;
    }
  },

  _syncFormatUI() {
    const $ = id => document.getElementById(id);
    const fmt = $('pex-format').value;
    const lossy = ['JPEG', 'WEBP', 'HEIC', 'AVIF'].includes(fmt);
    $('pex-quality-row').style.display = lossy ? '' : 'none';
    $('pex-size-custom').classList.toggle('hidden', $('pex-size').value !== 'custom');
    const bdRow = $('pex-bit-depth-row');
    if (bdRow) {
      const show = (fmt === 'TIFF' || fmt === 'PSD');
      bdRow.style.display = show ? '' : 'none';
      if (fmt === 'TIFF16' && $('pex-bit-depth')) $('pex-bit-depth').value = '16';
    }
  },

  async _refreshPresets() {
    const sel = document.getElementById('pex-preset');
    if (!sel) return;
    try {
      const r = await window.api.sendCommand('list_export_presets', {});
      this._presets = (r && r.presets) || [];
    } catch (_) { this._presets = []; }
    const cur = this._presetId || '';
    sel.innerHTML = `<option value="">${t('pexPresetCustom')}</option>` +
      this._presets.map(p => `<option value="${this._esc(p.id)}">${this._esc(p.name)}</option>`).join('');
    if (cur && this._presets.some(p => p.id === cur)) sel.value = cur;
    else { this._presetId = ''; sel.value = ''; }
    const del = document.getElementById('pex-preset-del');
    const p = this._presets.find(x => x.id === this._presetId);
    if (del) del.classList.toggle('hidden', !(p && !p.builtin));
  },

  _markCustom() {
    if (!this._presetId) return;
    this._presetId = '';
    const sel = document.getElementById('pex-preset');
    if (sel) sel.value = '';
    const del = document.getElementById('pex-preset-del');
    if (del) del.classList.add('hidden');
  },

  _settingsFromUI() {
    const $ = id => document.getElementById(id);
    let maxEdge = 0;
    const sizeVal = $('pex-size').value;
    if (sizeVal === 'custom') maxEdge = Math.max(100, Math.min(10000, parseInt($('pex-size-custom').value, 10) || 0));
    else maxEdge = parseInt(sizeVal, 10) || 0;
    let watermark = null;
    const wmMode = $('pex-wm').value;
    if (wmMode === 'text') {
      const text = $('pex-wm-text').value.trim();
      if (text) watermark = { type: 'text', text, position: $('pex-wm-pos').value, opacity: parseInt($('pex-wm-opacity').value, 10) || 60 };
    } else if (wmMode === 'image') {
      const logo = $('pex-wm-image-path').value.trim();
      if (logo) watermark = {
        type: 'image', path: logo, position: $('pex-wm-img-pos').value,
        opacity: parseInt($('pex-wm-img-opacity').value, 10) || 60,
        scale: parseInt($('pex-wm-img-scale').value, 10) || 15,
      };
    }
    const sharpMode = $('pex-out-sharpen').value || '';
    const sharpAmt = (parseInt($('pex-out-sharpen-amount').value, 10) || 0) / 100;
    const fmt = $('pex-format').value;
    let bitDepth = 8;
    if (fmt === 'TIFF16') bitDepth = 16;
    else if ((fmt === 'TIFF' || fmt === 'PSD') && $('pex-bit-depth') && $('pex-bit-depth').value === '16') bitDepth = 16;
    return {
      format: fmt,
      bit_depth: bitDepth,
      quality: parseInt($('pex-quality').value, 10) || 90,
      max_long_edge: maxEdge,
      color_space: $('pex-color').value,
      watermark,
      rename_template: ($('pex-rename-template').value || '').trim(),
      start_seq: Math.max(1, Math.min(999999, parseInt($('pex-rename-seq').value, 10) || 1)),
      output_sharpen: (sharpMode && sharpAmt > 1e-3) ? { amount: sharpAmt, media: sharpMode } : null,
    };
  },

  _applySettingsToUI(s) {
    if (!s || typeof s !== 'object') return;
    const $ = id => document.getElementById(id);
    if (s.format && [...$('pex-format').options].some(o => o.value === s.format)) $('pex-format').value = s.format;
    const bd = (s.bit_depth === 16 || s.format === 'TIFF16') ? '16' : '8';
    if ($('pex-bit-depth')) $('pex-bit-depth').value = bd;
    if (s.quality) { $('pex-quality').value = String(s.quality); $('pex-quality-val').textContent = String(s.quality); }
    const edge = Number(s.max_long_edge) || 0;
    if ([0, 1024, 2048, 2560, 3840].includes(edge)) {
      $('pex-size').value = String(edge);
    } else if (edge > 0) {
      $('pex-size').value = 'custom';
      $('pex-size-custom').value = String(edge);
    } else { $('pex-size').value = '0'; }
    if (s.color_space && [...$('pex-color').options].some(o => o.value === s.color_space)) $('pex-color').value = s.color_space;
    const wm = s.watermark;
    if (wm && wm.type === 'image' && wm.path) {
      $('pex-wm').value = 'image';
      $('pex-wm-image-path').value = wm.path;
      if (wm.position) $('pex-wm-img-pos').value = wm.position;
      if (wm.opacity) { $('pex-wm-img-opacity').value = String(wm.opacity); $('pex-wm-img-opacity-val').textContent = wm.opacity + '%'; }
      if (wm.scale) { $('pex-wm-img-scale').value = String(wm.scale); $('pex-wm-img-scale-val').textContent = wm.scale + '%'; }
    } else if (wm && wm.type === 'text' && wm.text) {
      $('pex-wm').value = 'text';
      $('pex-wm-text').value = wm.text;
      if (wm.position) $('pex-wm-pos').value = wm.position;
      if (wm.opacity) { $('pex-wm-opacity').value = String(wm.opacity); $('pex-wm-opacity-val').textContent = wm.opacity + '%'; }
    } else {
      $('pex-wm').value = '';
    }
    $('pex-rename-template').value = s.rename_template || '';
    $('pex-rename-seq').value = String(s.start_seq || 1);
    const osh = s.output_sharpen;
    $('pex-out-sharpen').value = (osh && osh.media) ? osh.media : '';
    const amtPct = osh && osh.amount != null ? Math.round(Number(osh.amount) * 100) : 75;
    $('pex-out-sharpen-amount').value = String(Math.max(0, Math.min(200, amtPct)));
    $('pex-out-sharpen-amount-val').textContent = Math.max(0, Math.min(200, amtPct)) + '%';
    this._syncFormatUI();
    this._syncWmUI();
  },

  _applyPresetSelection() {
    const sel = document.getElementById('pex-preset');
    const id = sel ? sel.value : '';
    const p = this._presets.find(x => x.id === id);
    this._presetId = p ? p.id : '';
    const del = document.getElementById('pex-preset-del');
    if (del) del.classList.toggle('hidden', !(p && !p.builtin));
    if (p) this._applySettingsToUI(p.settings);
  },

  async _savePreset() {
    const cur = this._presets.find(p => p.id === this._presetId);
    const defName = cur && !cur.builtin ? cur.name : '';
    const name = await Modal.showInput(t('pexPresetSaveTitle'), t('pexPresetNamePl'), defName);
    if (!name) return;
    const params = { name, settings: this._settingsFromUI() };
    if (cur && !cur.builtin) params.id = cur.id;
    try {
      const r = await window.api.sendCommand('save_export_preset', params);
      if (r && r.error) { App.toast(t('pexFail') + r.error, 'error'); return; }
      this._presetId = r && r.preset ? r.preset.id : '';
      await this._refreshPresets();
      const sel = document.getElementById('pex-preset');
      if (sel && this._presetId) sel.value = this._presetId;
      App.toast(t('pexPresetSaved'), 'success');
    } catch (e) {
      App.toast(t('pexFail') + (e.message || ''), 'error');
    }
  },

  async _deletePreset() {
    const cur = this._presets.find(p => p.id === this._presetId);
    if (!cur || cur.builtin) return;
    const ok = await Modal.showConfirm(t('pexPreset'), t('pexPresetDeleteConfirm', { name: cur.name }));
    if (!ok) return;
    try {
      const r = await window.api.sendCommand('delete_export_preset', { id: cur.id });
      if (r && r.error) { App.toast(t('pexFail') + r.error, 'error'); return; }
      this._presetId = '';
      await this._refreshPresets();
      const sel = document.getElementById('pex-preset');
      if (sel) sel.value = '';
    } catch (e) {
      App.toast(t('pexFail') + (e.message || ''), 'error');
    }
  },

  _syncWmUI() {
    const $ = id => document.getElementById(id);
    const mode = $('pex-wm').value;
    $('pex-wm-text-opts').classList.toggle('hidden', mode !== 'text');
    $('pex-wm-image-opts').classList.toggle('hidden', mode !== 'image');
  },

  /** Open the export dialog for an explicit path list (or the page's list). */
  open(paths) {
    this._bind();
    this._bindPage();
    if (Array.isArray(paths)) {
      this.paths = [];
      this._addPaths(paths, { silent: true });
      this.renderPage();
    }
    if (!this.paths.length) {
      App.toast(t('bexNoPhotos'), 'warning');
      return;
    }
    const $ = id => document.getElementById(id);
    this._applyModalDefaults();
    $('pex-count').textContent = t('pepSelCount', { count: this.paths.length });
    $('pex-progress').classList.add('hidden');
    $('pep-export-modal').classList.remove('hidden');
    this._syncFormatUI();
    this._syncWmUI();
    this._refreshPresets().then(() => {
      // 恢复上次使用的预设（仅当没有手动选预设时）
      let pref = {};
      try { pref = (typeof App !== 'undefined' && App.loadPrefs()) || {}; } catch (_) { pref = {}; }
      if (!this._presetId && pref.bexPresetId && this._presets.some(p => p.id === pref.bexPresetId)) {
        const sel = $('pex-preset');
        if (sel) { sel.value = pref.bexPresetId; this._applyPresetSelection(); }
      }
    }).catch(() => {});
  },

  close() {
    if (this._exporting) return;
    document.getElementById('pep-export-modal').classList.add('hidden');
  },

  async start() {
    if (this._exporting) return;
    const $ = id => document.getElementById(id);
    if (!this.paths.length) { App.toast(t('bexNoPhotos'), 'warning'); return; }
    const dest = $('pex-dest').value.trim();
    if (!dest) { App.toast(t('pexNoDest'), 'warning'); return; }

    let maxEdge = 0;
    const sizeVal = $('pex-size').value;
    if (sizeVal === 'custom') {
      maxEdge = Math.max(100, Math.min(10000, parseInt($('pex-size-custom').value, 10) || 0));
    } else {
      maxEdge = parseInt(sizeVal, 10) || 0;
    }

    let watermark = null;
    const wmMode = $('pex-wm').value;
    if (wmMode === 'text') {
      const text = $('pex-wm-text').value.trim();
      if (!text) { App.toast(t('pexWmNoText'), 'warning'); return; }
      watermark = {
        type: 'text',
        text,
        position: $('pex-wm-pos').value,
        opacity: parseInt($('pex-wm-opacity').value, 10) || 60,
      };
    } else if (wmMode === 'image') {
      const logo = $('pex-wm-image-path').value.trim();
      if (!logo) { App.toast(t('pexWmImageNoPath'), 'warning'); return; }
      watermark = {
        type: 'image',
        path: logo,
        position: $('pex-wm-img-pos').value,
        opacity: parseInt($('pex-wm-img-opacity').value, 10) || 60,
        scale: parseInt($('pex-wm-img-scale').value, 10) || 15,
      };
    }

    // 保持旧的局部变量校验，同时复用 _settingsFromUI 汇总新参数
    const ui = this._settingsFromUI();
    if (ui.watermark) ui.watermark = Object.assign(ui.watermark, watermark || {});
    const params = {
      paths: this.paths.slice(),
      dest_dir: dest,
      format: ui.format,
      bit_depth: ui.bit_depth,
      quality: ui.quality,
      max_long_edge: ui.max_long_edge,
      color_space: ui.color_space,
      watermark: ui.watermark,
      rename_template: ui.rename_template,
      start_seq: ui.start_seq,
      output_sharpen: ui.output_sharpen,
    };
    try {
      if (typeof App !== 'undefined') App.savePrefs({
        bexDest: dest,
        bexRename: ui.rename_template,
        bexOutSharpen: ui.output_sharpen ? ui.output_sharpen.media : '',
        bexOutSharpenAmt: ui.output_sharpen ? ui.output_sharpen.amount : 0.75,
        bexBitDepth: ui.bit_depth,
        bexColorSpace: ui.color_space,
        bexPresetId: this._presetId,
      });
    } catch (_) { /* ignore */ }

    this._exporting = true;
    $('pex-start').disabled = true;
    $('pex-progress').classList.remove('hidden');
    this._setProgress(0, params.paths.length);
    const taskId = 'batchexport-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
    params.task_id = taskId;
    if (typeof Activity !== 'undefined') {
      this._task = Activity.start({
        title: t('actBatchExport'),
        detail: t('actPhotosN', { count: params.paths.length }),
        total: params.paths.length,
        cancelable: true,
        onCancel: () => { window.api.sendCommand('cancel_batch_task', { task_id: taskId }).catch(() => {}); },
      });
    }
    try {
      const r = await window.api.sendCommand('batch_export_edited', params);
      if (r && r.error) {
        App.toast(t('pexFail') + r.error, 'error');
        if (this._task) Activity.fail(this._task, r.error);
        return;
      }
      if (r.cancelled) {
        App.toast(t('pexCancelled', { ok: r.exported || 0 }), 'warning');
        if (this._task) Activity.finish(this._task, { detail: t('pexCancelled', { ok: r.exported || 0 }) });
        this._exporting = false;
        this.close();
        return;
      }
      const notes = Array.isArray(r.notes) ? r.notes : [];
      let msg = t('pexDone', { ok: r.exported || 0, fail: r.failed || 0 });
      if (notes.length) msg += ' · ' + t('pexDoneNotes', { n: notes.length });
      App.toast(msg, (r.failed || notes.length) ? 'warning' : 'success');
      if (this._task) Activity.finish(this._task, { detail: notes.length ? (msg + ' · ' + notes[0]) : msg });
      this._exporting = false;
      this.close();
    } catch (e) {
      App.toast(t('pexFail') + (e.message || ''), 'error');
      if (this._task) Activity.fail(this._task, e.message || '');
    } finally {
      this._exporting = false;
      this._task = '';
      $('pex-start').disabled = false;
    }
  },

  _setProgress(current, total) {
    document.getElementById('pex-bar-fill').style.width =
      total ? `${(current / total) * 100}%` : '0%';
    document.getElementById('pex-progress-text').textContent =
      t('pexExporting', { current, total });
    if (this._task && typeof Activity !== 'undefined') {
      Activity.update(this._task, { current, total });
    }
  },

  handleEvent(eventName, data) {
    if (eventName === 'batch_export_progress' && this._exporting) {
      this._setProgress(data.current || 0, data.total || 0);
    }
  },

  // ── 批量导出页面 ──

  _bindPage() {
    if (this._pageBound) return;
    const $ = id => document.getElementById(id);
    if (!$('page-batch-export')) return;
    this._pageBound = true;
    $('bex-add-workbench').addEventListener('click', () => this.addWorkbench());
    const addMarked = $('bex-add-marked');
    if (addMarked) addMarked.addEventListener('click', () => this.addMarked());
    $('bex-pick-files').addEventListener('click', () => this.pickFiles());
    $('bex-pick-folder').addEventListener('click', () => this.pickFolder());
    $('bex-clear').addEventListener('click', () => this.clear());
    $('bex-open').addEventListener('click', () => this.open());
    $('bex-list').addEventListener('click', (e) => {
      const markBtn = e.target.closest('.bex-mark');
      if (markBtn) {
        const i = parseInt(markBtn.dataset.i, 10);
        const p = this.paths[i];
        if (p && typeof Workbench !== 'undefined') {
          Workbench.toggleExportMark(p);
          this.renderPage();
        }
        return;
      }
      const btn = e.target.closest('.bex-remove');
      if (!btn) return;
      const i = parseInt(btn.dataset.i, 10);
      if (i >= 0 && i < this.paths.length) {
        this.paths.splice(i, 1);
        this.renderPage();
      }
    });
  },

  onPageEnter() {
    this._bind();
    this._bindPage();
    this.renderPage();
  },

  _filters() {
    const only = !!(document.getElementById('bex-only-marked') || {}).checked;
    const minStar = parseInt((document.getElementById('bex-min-star') || {}).value, 10) || 0;
    return { onlyMarked: only, minStar };
  },

  _norm(p) { return String(p).replace(/\\/g, '/').toLowerCase(); },

  _addPaths(paths, opts = {}) {
    const seen = new Set(this.paths.map(p => this._norm(p)));
    let added = 0;
    for (const raw of paths || []) {
      const p = String(raw || '');
      if (!p) continue;
      const k = this._norm(p);
      if (seen.has(k)) continue;
      seen.add(k);
      this.paths.push(p);
      added++;
    }
    if (!opts.silent) this.renderPage();
    return added;
  },

  addWorkbench() {
    if (typeof Workbench === 'undefined') return;
    const selected = Workbench.getSelected ? Workbench.getSelected() : [];
    const list = selected.length ? selected : (Workbench.getPhotos ? Workbench.getPhotos() : []);
    let paths = (list || []).map(f => f.path || f).filter(Boolean);
    if (!paths.length) { App.toast(t('bexWorkbenchEmpty'), 'warning'); return; }
    const f = this._filters();
    if (f.onlyMarked || f.minStar) {
      const before = paths.length;
      paths = paths.filter(p => {
        if (f.onlyMarked && !Workbench.isExportMarked(p)) return false;
        if (f.minStar && (Workbench.getRating(p) || 0) < f.minStar) return false;
        return true;
      });
      if (!paths.length) {
        App.toast(t('bexFilterEmpty', { n: before }), 'info');
        return;
      }
    }
    const added = this._addPaths(paths);
    App.toast(added ? t('bexAdded', { count: added }) : t('bexNoNew'), added ? 'success' : 'info');
  },

  addMarked() {
    if (typeof Workbench === 'undefined' || !Workbench.getExportMarked) {
      App.toast(t('bexNoMarked'), 'info');
      return;
    }
    let paths = Workbench.getExportMarked();
    const f = this._filters();
    if (f.minStar) {
      paths = paths.filter(p => (Workbench.getRating(p) || 0) >= f.minStar);
    }
    if (!paths.length) {
      App.toast(t('bexNoMarked'), 'info');
      return;
    }
    const added = this._addPaths(paths);
    App.toast(added ? t('bexAdded', { count: added }) : t('bexNoNew'), added ? 'success' : 'info');
  },

  async pickFiles() {
    try {
      const files = await window.api.selectFiles(this._IMG_FILTER);
      if (!files || !files.length) return;
      const added = this._addPaths(files);
      if (added) App.toast(t('bexAdded', { count: added }), 'success');
    } catch (_) { /* canceled */ }
  },

  async pickFolder() {
    try {
      const folder = await window.api.selectFolder();
      if (!folder) return;
      const r = await window.api.sendCommand('list_images_in_folder', { folder });
      const paths = (r.images || []).map(p => (typeof p === 'string' ? p : p.path)).filter(Boolean);
      if (!paths.length) { App.toast(t('pepFolderEmpty'), 'warning'); return; }
      const added = this._addPaths(paths);
      if (added) App.toast(t('bexAdded', { count: added }), 'success');
    } catch (_) { App.toast(t('fbLoadFail'), 'error'); }
  },

  clear() {
    if (!this.paths.length) return;
    this.paths = [];
    this.renderPage();
  },

  _esc(s) {
    return String(s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  },

  renderPage() {
    const $ = id => document.getElementById(id);
    const list = $('bex-list');
    if (!list) return;
    const count = $('bex-count');
    const open = $('bex-open');
    if (count) count.textContent = String(this.paths.length);
    if (open) open.disabled = this.paths.length === 0;
    const markedCount = $('bex-marked-count');
    if (markedCount && typeof Workbench !== 'undefined' && Workbench.getExportMarked) {
      const n = Workbench.getExportMarked().length;
      markedCount.textContent = t('bexMarkedCount', { n });
      markedCount.classList.toggle('hidden', n === 0);
    }
    $('bex-empty')?.classList.toggle('hidden', this.paths.length > 0);
    list.classList.toggle('hidden', this.paths.length === 0);
    list.innerHTML = this.paths.map((p, i) => {
      const name = String(p).split(/[\\/]/).pop() || p;
      const ext = (name.split('.').pop() || '').toLowerCase();
      const icon = this._RAW_EXTS.has(ext) ? 'ph-film-strip' : 'ph-image';
      const wb = typeof Workbench !== 'undefined';
      const rating = wb ? Workbench.getRating(p) : 0;
      const marked = wb && Workbench.isExportMarked && Workbench.isExportMarked(p);
      const starTxt = rating ? `<span class="bex-star" title="${this._esc(t('bexMinStar'))}">★${rating}</span>` : '';
      return `<div class="bex-item" title="${this._esc(p)}">
        <span class="bex-icon"><i class="ph ${icon}"></i></span>
        <span class="bex-main">
          <span class="bex-name">${this._esc(name)} ${starTxt}</span>
          <span class="bex-path">${this._esc(p)}</span>
        </span>
        <button type="button" class="bex-mark${marked ? ' on' : ''}" data-i="${i}" title="${this._esc(t('peExportMarkTip'))}"><i class="ph ph-flag"></i></button>
        <button type="button" class="bex-remove" data-i="${i}" title="${this._esc(t('bexRemove'))}"><i class="ph ph-x"></i></button>
      </div>`;
    }).join('');
  },
};
