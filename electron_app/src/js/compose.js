/**
 * compose.js — 合成工作区（0.12.0 Phase 1：包围曝光 HDR 10-bit）
 *
 * 流程（已批准交互）：
 *   ① 添加素材（当前批次 / 选择照片 / 选择文件夹）
 *   ② 自动识别包围曝光分组（时间+相机+相似度+曝光差）或手动合并为组
 *   ③ 参数：对齐、去鬼影、输出文件夹
 *   ④ 预览（低分辨率，不写文件）→ 开始合成（队列进度/取消）→ 结果可定位/进入修图
 *
 * 后端命令：detect_bracket_groups / merge_hdr_preview / merge_hdr_batch / cancel_batch_task
 */
const ComposePage = {
  _bound: false,
  _tab: 'hdr',
  candidates: [],          // [{path, name, thumb, checked}]
  groups: [],              // [{paths:[], count, enabled, manual, ev_range, ev_source, ...}]
  _previewGroup: -1,
  _previewBusy: false,
  _busy: false,
  _activeTask: '',
  _dest: '',
  _thumbsLoading: false,
  // ── RAW 堆栈（Phase 2）──
  stackCandidates: [],    // [{path, name, thumb}]
  stackMode: 'average',
  _stackDest: '',
  _stackBusy: false,
  _stackPreviewBusy: false,
  _stackActiveTask: '',
  _stackAlignTouched: false,
  _stackThumbsLoading: false,

  onPageEnter() {
    this._bind();
    this._renderCandidates();
    this._renderGroups();
    this._syncParamsUI();
    this._updateStartUI();
    this._renderStackCandidates();
    this._syncStackModeUI();
    this._syncStackParamsUI();
    this._updateStackUI();
  },

  _$(id) { return document.getElementById(id); },

  _esc(s) {
    const d = document.createElement('div');
    d.textContent = String(s ?? '');
    return d.innerHTML;
  },

  _norm(p) { return String(p).replace(/\//g, '\\').toLowerCase(); },

  _name(p) { return String(p).split(/[\\/]/).pop() || p; },

  _bind() {
    if (this._bound) return;
    this._bound = true;
    const $ = id => document.getElementById(id);
    // tabs
    document.querySelectorAll('#compose-tabs .compose-tab').forEach(btn => {
      btn.addEventListener('click', () => {
        const tab = btn.dataset.tab || 'hdr';
        this._tab = tab;
        document.querySelectorAll('#compose-tabs .compose-tab')
          .forEach(b => b.classList.toggle('active', b === btn));
        ['hdr', 'stack', 'pano'].forEach(t => {
          const panel = $(`compose-${t}-panel`);
          if (panel) panel.classList.toggle('hidden', t !== tab);
        });
      });
    });
    $('compose-add-batch')?.addEventListener('click', () => this.addBatch());
    $('compose-add-files')?.addEventListener('click', () => this.pickFiles());
    $('compose-add-folder')?.addEventListener('click', () => this.pickFolder());
    $('compose-clear')?.addEventListener('click', () => this.clearAll());
    $('compose-select-all-cand')?.addEventListener('click', () => this.selectCandidates(true));
    $('compose-select-none-cand')?.addEventListener('click', () => this.selectCandidates(false));
    $('compose-make-group')?.addEventListener('click', () => this.makeManualGroup());
    $('compose-detect')?.addEventListener('click', () => this.detectGroups());
    $('compose-preview-btn')?.addEventListener('click', () => this.preview());
    $('compose-start')?.addEventListener('click', () => this.start());
    $('compose-cancel')?.addEventListener('click', () => this.cancel());
    $('compose-dest-pick')?.addEventListener('click', async () => {
      try {
        const f = await window.api.selectFolder();
        if (f) { this._dest = f; this._syncParamsUI(); }
      } catch (_) { /* cancelled */ }
    });
    $('compose-dest-clear')?.addEventListener('click', () => {
      this._dest = '';
      this._syncParamsUI();
    });
    $('compose-align')?.addEventListener('change', () => this._invalidatePreview());
    $('compose-deghost-chk')?.addEventListener('change', () => {
      this._syncParamsUI();
      this._invalidatePreview();
    });
    const dg = $('compose-deghost');
    if (dg) {
      dg.addEventListener('input', () => {
        const v = this._deghostValue();
        const lab = $('compose-deghost-val');
        if (lab) lab.textContent = v + '%';
        this._invalidatePreview();
      });
    }
    // 候选列表事件委托
    const candWrap = $('compose-candidates');
    if (candWrap) {
      candWrap.addEventListener('change', (e) => {
        const cb = e.target.closest('input[data-cand-path]');
        if (!cb) return;
        const c = this.candidates.find(x => x.path === cb.dataset.candPath);
        if (c) c.checked = !!cb.checked;
        this._updateCandSelUI();
      });
    }
    // 分组卡片事件委托
    const groupsWrap = $('compose-groups');
    if (groupsWrap) {
      groupsWrap.addEventListener('click', (e) => {
        const card = e.target.closest('.compose-group');
        if (!card) return;
        const gi = parseInt(card.dataset.gi, 10) || 0;
        if (e.target.closest('[data-gact="preview"]')) {
          this._previewGroup = gi;
          this.preview();
        } else if (e.target.closest('[data-gact="remove"]')) {
          this.removeGroup(gi);
        }
      });
      groupsWrap.addEventListener('change', (e) => {
        const cb = e.target.closest('input[data-genable]');
        if (!cb) return;
        const card = cb.closest('.compose-group');
        const gi = parseInt(card && card.dataset.gi, 10) || 0;
        if (this.groups[gi]) this.groups[gi].enabled = !!cb.checked;
        this._updateStartUI();
      });
    }
    // ── RAW 堆栈绑定 ──
    const $s = id => document.getElementById(id);
    $s('compose-stack-add-batch')?.addEventListener('click', () => this.stackAddBatch());
    $s('compose-stack-add-files')?.addEventListener('click', () => this.stackPickFiles());
    $s('compose-stack-add-folder')?.addEventListener('click', () => this.stackPickFolder());
    $s('compose-stack-clear')?.addEventListener('click', () => this.stackClear());
    $s('compose-stack-preview-btn')?.addEventListener('click', () => this.stackPreview());
    $s('compose-stack-start')?.addEventListener('click', () => this.stackStart());
    $s('compose-stack-cancel')?.addEventListener('click', () => this.stackCancel());
    $s('compose-stack-dest-pick')?.addEventListener('click', async () => {
      try {
        const f = await window.api.selectFolder();
        if (f) { this._stackDest = f; this._syncStackParamsUI(); }
      } catch (_) { /* cancelled */ }
    });
    $s('compose-stack-dest-clear')?.addEventListener('click', () => {
      this._stackDest = '';
      this._syncStackParamsUI();
    });
    const smodes = $s('compose-stack-modes');
    if (smodes) {
      smodes.addEventListener('click', (e) => {
        const btn = e.target.closest('.compose-mode');
        if (!btn) return;
        this._setStackMode(btn.dataset.smode || 'average');
      });
    }
    $s('compose-stack-align')?.addEventListener('change', () => {
      this._stackAlignTouched = true;
      this._invalidateStackPreview();
    });
    $s('compose-stack-norm')?.addEventListener('change', () => this._invalidateStackPreview());
    if (window.api && window.api.onPythonEvent) {
      window.api.onPythonEvent((name, data) => {
        if (name === 'hdr_merge_progress') this._onProgress(data || {});
        if (name === 'stack_progress') this._onStackProgress(data || {});
      });
    }
  },

  // ── 素材 ──

  async addBatch() {
    if (typeof Workbench === 'undefined') return;
    const photos = Workbench.getPhotos() || [];
    if (!photos.length) { App.toast(t('composeNoBatch'), 'info'); return; }
    this.addPaths(photos.map(f => f.path));
  },

  async pickFiles() {
    try {
      const filter = (typeof PhotoEditPage !== 'undefined' && PhotoEditPage._IMAGE_FILTER)
        || [{ name: 'Photos', extensions: [
          'jpg', 'jpeg', 'png', 'tif', 'tiff', 'webp', 'heic', 'heif',
          'arw', 'cr2', 'cr3', 'nef', 'nrw', 'raf', 'rw2', 'orf', 'pef',
          'dng', 'srw', 'x3f', 'rwl', 'raw'] }];
      const files = await window.api.selectFiles(filter);
      if (files && files.length) this.addPaths(files);
    } catch (_) { /* cancelled */ }
  },

  async pickFolder() {
    try {
      const folder = await window.api.selectFolder();
      if (!folder) return;
      const r = await window.api.sendCommand('list_images_in_folder', { folder });
      const paths = (r.images || []).map(p => (typeof p === 'string' ? p : p.path)).filter(Boolean);
      if (!paths.length) { App.toast(t('pepFolderEmpty'), 'warning'); return; }
      this.addPaths(paths);
    } catch (e) {
      App.toast(t('fbLoadFail'), 'error');
    }
  },

  addPaths(paths) {
    const existing = new Set(this.candidates.map(c => this._norm(c.path)));
    let added = 0;
    (paths || []).forEach(p => {
      if (!p || typeof p !== 'string') return;
      const norm = this._norm(p);
      if (existing.has(norm)) return;
      existing.add(norm);
      this.candidates.push({
        path: p, name: this._name(p), thumb: '', checked: false,
      });
      added += 1;
    });
    if (!added) {
      if ((paths || []).length) App.toast(t('composeNoNew'), 'info');
      return;
    }
    this._renderCandidates();
    this._updateStartUI();
    this._loadThumbs();
    this._invalidatePreview();
  },

  clearAll() {
    if (this._busy) { App.toast(t('composeBusyTip'), 'warning'); return; }
    this.candidates = [];
    this.groups = [];
    this._previewGroup = -1;
    this._renderCandidates();
    this._renderGroups();
    this._updateStartUI();
    this._invalidatePreview();
    this._clearResults();
  },

  async _loadThumbs() {
    if (this._thumbsLoading) return;
    const need = this.candidates.filter(c => !c.thumb);
    if (!need.length) return;
    this._thumbsLoading = true;
    try {
      for (let i = 0; i < need.length; i += 40) {
        const batch = need.slice(i, i + 40);
        try {
          const r = await window.api.sendCommand('get_thumbnails', {
            paths: batch.map(c => c.path),
          });
          if (r && r.thumbs) {
            Object.entries(r.thumbs).forEach(([p, th]) => {
              const c = this.candidates.find(x => x.path === p);
              if (c) c.thumb = th;
            });
          }
        } catch (_) { /* keep placeholders */ }
      }
    } finally {
      this._thumbsLoading = false;
    }
    this._paintThumbs();
  },

  _thumbSrc(c) {
    if (c.thumb) return `local-image://x/?p=${encodeURIComponent(c.thumb)}`;
    const ext = (c.name.split('.').pop() || '').toLowerCase();
    const rawLike = ['arw', 'cr2', 'cr3', 'nef', 'nrw', 'raf', 'rw2', 'orf', 'dng',
      'pef', 'srw', 'x3f', 'rwl', 'raw', 'heic', 'heif'];
    if (rawLike.includes(ext)) return '';
    return `local-image://x/?p=${encodeURIComponent(c.path)}`;
  },

  _paintThumbs() {
    this.candidates.forEach((c, i) => {
      const card = document.querySelector(`.compose-cand[data-ci="${i}"]`);
      if (!card || !c.thumb) return;
      const box = card.querySelector('.compose-cand-thumb');
      if (!box) return;
      let img = box.querySelector('img');
      if (!img) {
        img = document.createElement('img');
        img.loading = 'lazy';
        img.onerror = () => { img.style.display = 'none'; };
        box.prepend(img);
      }
      const src = `local-image://x/?p=${encodeURIComponent(c.thumb)}`;
      if (img.getAttribute('src') !== src) img.src = src;
      const icon = box.querySelector('i');
      if (icon) icon.style.display = 'none';
    });
  },

  _renderCandidates() {
    const wrap = this._$('compose-candidates');
    if (!wrap) return;
    const n = this.candidates.length;
    this._$('compose-candidate-count').textContent = String(n);
    if (!n) {
      wrap.innerHTML = `<div class="compose-cand-empty"><i class="ph ph-images"></i> <span>${this._esc(t('composeCandEmpty'))}</span></div>`;
      return;
    }
    wrap.innerHTML = this.candidates.map((c, i) => {
      const src = this._thumbSrc(c);
      return `<label class="compose-cand${c.checked ? ' checked' : ''}" data-ci="${i}" title="${this._esc(c.path)}">
        <input type="checkbox" data-cand-path="${this._esc(c.path)}" ${c.checked ? 'checked' : ''}>
        <span class="compose-cand-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : ''}<i class="ph ph-image"${src ? ' style="display:none"' : ''}></i></span>
        <span class="compose-cand-name">${this._esc(c.name)}</span>
      </label>`;
    }).join('');
  },

  selectCandidates(on) {
    this.candidates.forEach(c => { c.checked = !!on; });
    this._renderCandidates();
    this._updateCandSelUI();
  },

  _checkedPaths() {
    return this.candidates.filter(c => c.checked).map(c => c.path);
  },

  _updateCandSelUI() {
    // 更新卡片样式
    this.candidates.forEach((c, i) => {
      const card = document.querySelector(`.compose-cand[data-ci="${i}"]`);
      if (card) card.classList.toggle('checked', !!c.checked);
    });
    const n = this._checkedPaths().length;
    const badge = this._$('compose-cand-sel-count');
    if (badge) {
      badge.classList.toggle('hidden', n === 0);
      badge.textContent = t('composeCandSelCount', { n });
    }
    const btn = this._$('compose-make-group');
    if (btn) {
      btn.disabled = n < 2 || n > 7 || this._busy;
      btn.title = (n < 2 || n > 7) ? t('composeGroupSizeTip') : '';
    }
  },

  // ── 分组 ──

  async detectGroups() {
    if (this._busy) return;
    const paths = this.candidates.map(c => c.path);
    if (paths.length < 2) { App.toast(t('composeNeed2'), 'warning'); return; }
    const btn = this._$('compose-detect');
    if (btn) btn.disabled = true;
    try {
      const r = await window.api.sendCommand('detect_bracket_groups', { paths });
      if (!r || r.error) {
        App.toast(t('composeDetectFail') + ((r && r.error) || ''), 'error');
        return;
      }
      this.groups = (r.groups || []).map(g => ({ ...g, enabled: true, manual: false }));
      this._previewGroup = this.groups.length ? 0 : -1;
      this._renderGroups();
      this._invalidatePreview();
      this._updateStartUI();
      if (!this.groups.length) {
        App.toast(t('composeNoGroups'), 'warning');
      } else {
        App.toast(t('composeDetectOk', {
          groups: this.groups.length,
          photos: this.groups.reduce((s, g) => s + g.paths.length, 0),
        }), 'success');
      }
    } catch (e) {
      App.toast(t('composeDetectFail') + (e.message || ''), 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  },

  _removePathsFromGroups(paths) {
    const set = new Set(paths.map(p => this._norm(p)));
    const kept = [];
    for (const g of this.groups) {
      const remain = g.paths.filter(p => !set.has(this._norm(p)));
      if (remain.length >= 2) {
        kept.push({
          ...g,
          paths: remain,
          count: remain.length,
          evs: g.evs ? g.evs.slice(0, remain.length) : null,
        });
      }
    }
    this.groups = kept;
  },

  makeManualGroup() {
    if (this._busy) return;
    const paths = this._checkedPaths();
    if (paths.length < 2 || paths.length > 7) {
      App.toast(t('composeGroupSizeTip'), 'warning');
      return;
    }
    this._removePathsFromGroups(paths);
    this.groups.push({
      paths: paths.slice(), count: paths.length, enabled: true, manual: true,
      evs: null, ev_range: null, ev_source: 'manual', similarity: null,
      time_span: null, camera: null,
    });
    this.candidates.forEach(c => { c.checked = false; });
    this._previewGroup = this.groups.length - 1;
    this._renderCandidates();
    this._updateCandSelUI();
    this._renderGroups();
    this._invalidatePreview();
    this._updateStartUI();
    App.toast(t('composeManualGroupOk', { n: paths.length }), 'success');
  },

  removeGroup(gi) {
    if (this._busy) return;
    if (gi < 0 || gi >= this.groups.length) return;
    this.groups.splice(gi, 1);
    if (this._previewGroup >= this.groups.length) this._previewGroup = this.groups.length - 1;
    else if (this._previewGroup === gi) this._previewGroup = Math.max(0, gi - 1);
    this._renderGroups();
    this._invalidatePreview();
    this._updateStartUI();
  },

  _groupedSet() {
    const set = new Set();
    this.groups.forEach(g => g.paths.forEach(p => set.add(this._norm(p))));
    return set;
  },

  _renderGroups() {
    const wrap = this._$('compose-groups');
    const singlesWrap = this._$('compose-singles');
    if (!wrap) return;
    const n = this.groups.length;
    this._$('compose-group-count').textContent = String(n);
    if (!n) {
      wrap.innerHTML = '';
    } else {
      wrap.innerHTML = this.groups.map((g, gi) => {
        const thumbs = g.paths.map(p => {
          const c = this.candidates.find(x => x.path === p);
          const src = c ? this._thumbSrc(c) : '';
          return `<span class="compose-gthumb" title="${this._esc(this._name(p))}">${src
            ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">` : ''}<i class="ph ph-image"${src ? ' style="display:none"' : ''}></i></span>`;
        }).join('');
        const meta = [];
        meta.push(t('composeGroupCount', { n: g.paths.length }));
        if (g.manual) {
          meta.push(t('composeGroupManual'));
        } else if (g.ev_range != null) {
          const srcKey = {
            exif: 'composeEvExif', filename: 'composeEvFilename', luma: 'composeEvLuma',
          }[g.ev_source] || 'composeEvLuma';
          meta.push(`${t(srcKey)} ${Number(g.ev_range).toFixed(1)} EV`);
        }
        if (g.similarity != null) meta.push(t('composeGroupSim', { v: Number(g.similarity).toFixed(2) }));
        if (g.time_span != null) meta.push(t('composeGroupSpan', { v: Number(g.time_span).toFixed(1) }));
        return `<div class="compose-group${g.enabled ? '' : ' disabled'}${this._previewGroup === gi ? ' active' : ''}" data-gi="${gi}">
          <div class="compose-group-head">
            <label class="compose-check"><input type="checkbox" data-genable="1" ${g.enabled ? 'checked' : ''}>
              <span class="compose-group-title">${this._esc(t('composeGroupTitle', { i: gi + 1 }))}</span></label>
            <span class="compose-group-meta">${this._esc(meta.join(' · '))}</span>
            <span style="flex:1"></span>
            <button class="btn btn-ghost btn-sm" data-gact="preview" title="${this._esc(t('composePreview'))}"><i class="ph ph-eye"></i></button>
            <button class="btn btn-ghost btn-sm" data-gact="remove" title="${this._esc(t('composeRemoveGroup'))}"><i class="ph ph-trash"></i></button>
          </div>
          <div class="compose-group-thumbs">${thumbs}</div>
          <div class="compose-group-names">${this._esc(g.paths.map(p => this._name(p)).join('  ·  '))}</div>
        </div>`;
      }).join('');
    }
    // 未分组候选
    if (singlesWrap) {
      const grouped = this._groupedSet();
      const rest = this.candidates.filter(c => !grouped.has(this._norm(c.path)));
      if (!this.candidates.length) {
        singlesWrap.innerHTML = '';
      } else if (!rest.length) {
        singlesWrap.innerHTML = `<div class="compose-singles-ok"><i class="ph ph-check-circle"></i> ${this._esc(t('composeAllGrouped'))}</div>`;
      } else {
        singlesWrap.innerHTML = `<div class="compose-singles-head"><i class="ph ph-info"></i> ${this._esc(t('composeSingles', { n: rest.length }))}</div>
          <div class="compose-singles-list">${rest.map(c => `<span class="compose-single-chip" title="${this._esc(c.path)}">${this._esc(c.name)}</span>`).join('')}</div>`;
      }
    }
  },

  // ── 参数 / 预览 / 执行 ──

  _deghostValue() {
    const chk = this._$('compose-deghost-chk');
    if (chk && !chk.checked) return 0;
    const el = this._$('compose-deghost');
    const v = el ? (parseInt(el.value, 10) || 0) : 50;
    return Math.max(0, Math.min(100, v));
  },

  _params() {
    const alignEl = this._$('compose-align');
    return {
      align: alignEl ? !!alignEl.checked : true,
      deghost: this._deghostValue(),
    };
  },

  _syncParamsUI() {
    const dest = this._$('compose-dest');
    if (dest) dest.value = this._dest || '';
    const v = this._deghostValue();
    const lab = this._$('compose-deghost-val');
    if (lab) lab.textContent = v + '%';
    const rng = this._$('compose-deghost');
    if (rng) rng.disabled = !!(this._$('compose-deghost-chk') && !this._$('compose-deghost-chk').checked);
  },

  _enabledGroups() {
    return this.groups.filter(g => g.enabled);
  },

  _updateStartUI() {
    const n = this._enabledGroups().length;
    const startBtn = this._$('compose-start');
    if (startBtn) startBtn.disabled = this._busy || n < 1;
    const prevBtn = this._$('compose-preview-btn');
    if (prevBtn) prevBtn.disabled = this._previewBusy || n < 1;
    const cancelBtn = this._$('compose-cancel');
    if (cancelBtn) cancelBtn.classList.toggle('hidden', !this._busy);
    const detectBtn = this._$('compose-detect');
    if (detectBtn) detectBtn.disabled = this._busy || this.candidates.length < 2;
    this._updateCandSelUI();
  },

  _previewTargetPath() {
    const enabled = this._enabledGroups();
    if (!enabled.length) return null;
    let g = this.groups[this._previewGroup];
    if (!g || !g.enabled) g = enabled[0];
    return g;
  },

  _invalidatePreview() {
    const img = this._$('compose-preview-img');
    const empty = this._$('compose-preview-empty');
    const info = this._$('compose-preview-info');
    if (img) { img.classList.add('hidden'); img.removeAttribute('src'); }
    if (empty) empty.classList.remove('hidden');
    if (info) info.textContent = '';
  },

  async preview() {
    if (this._previewBusy || this._busy) return;
    const g = this._previewTargetPath();
    if (!g) { App.toast(t('composeNoGroups'), 'warning'); return; }
    this._previewBusy = true;
    this._updateStartUI();
    const empty = this._$('compose-preview-empty');
    const img = this._$('compose-preview-img');
    const info = this._$('compose-preview-info');
    if (empty) empty.innerHTML = `<i class="ph ph-spinner"></i> <span>${this._esc(t('composePreviewing'))}</span>`;
    try {
      const p = this._params();
      const taskId = 'hdrprev-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
      const r = await window.api.sendCommand('merge_hdr_preview', {
        paths: g.paths, align: p.align, deghost: p.deghost, task_id: taskId,
      });
      if (!r || r.error || !r.preview) {
        throw new Error((r && r.error) || 'preview failed');
      }
      if (img) {
        img.src = r.preview;
        img.classList.remove('hidden');
      }
      if (empty) empty.classList.add('hidden');
      try { img && img.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) {}
      if (info) {
        const bits = [`${r.width}×${r.height}`];
        if (r.aligned && r.align_methods) {
          const m = r.align_methods.filter(x => x !== 'reference');
          if (m.length) bits.push(t('composePreviewAligned', { method: Array.from(new Set(m)).join('/') }));
        }
        if (r.scales) {
          const evs = r.scales.map(s => (Math.log2(Math.max(s, 1e-6))).toFixed(1));
          bits.push(t('composePreviewScale', { evs: evs.join(' / ') }));
        }
        bits.push(t('composePreviewBit'));
        info.textContent = bits.join(' · ');
        if (r.warnings && r.warnings.length) {
          info.textContent += '  ⚠ ' + r.warnings.join('；');
        }
      }
      // 更新分组卡片选中态
      this._renderGroups();
    } catch (e) {
      if (empty) empty.innerHTML = `<i class="ph ph-warning"></i> <span>${this._esc(t('composePreviewFail'))}</span>`;
      App.toast(t('composePreviewFail') + (e.message || ''), 'error');
    } finally {
      this._previewBusy = false;
      this._updateStartUI();
    }
  },

  async start() {
    if (this._busy) return;
    const groups = this._enabledGroups();
    if (!groups.length) { App.toast(t('composeNoGroups'), 'warning'); return; }
    const totalPhotos = groups.reduce((s, g) => s + g.paths.length, 0);
    const ok = await Modal.showConfirm(
      t('composeStart'),
      t('composeConfirm', {
        groups: groups.length, photos: totalPhotos, bit: 10,
        dest: this._dest || t('composeDestDefault'),
      })
    );
    if (!ok) return;
    this._busy = true;
    this._clearResults();
    const taskId = 'hdrc-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
    this._activeTask = taskId;
    const p = this._params();
    const prog = this._$('compose-progress');
    const fill = this._$('compose-progress-fill');
    const ptext = this._$('compose-progress-text');
    if (prog) prog.classList.remove('hidden');
    if (fill) fill.style.width = '0%';
    if (ptext) ptext.textContent = t('composeProgressGroup', { group: 0, groups: groups.length });
    const act = (typeof Activity !== 'undefined')
      ? Activity.start({
        title: t('composeTitle') + ' · HDR',
        detail: t('composeBatchDetail', { groups: groups.length, photos: totalPhotos }),
        total: groups.length, cancelable: true,
        onCancel: () => {
          window.api.sendCommand('cancel_batch_task', { task_id: taskId }).catch(() => {});
        },
      })
      : '';
    this._updateStartUI();
    try {
      const r = await window.api.sendCommand('merge_hdr_batch', {
        groups: groups.map(g => ({ paths: g.paths })),
        dest_dir: this._dest || '',
        align: p.align, deghost: p.deghost, task_id: taskId,
      });
      if (!r || r.error) throw new Error((r && r.error) || 'failed');
      const results = r.results || [];
      const fails = r.failed_groups || [];
      if (r.cancelled) {
        const msg = t('composeDoneCancelled', { ok: r.processed || 0, fail: r.failed || 0 });
        App.toast(msg, 'warning');
        if (act && typeof Activity !== 'undefined' && Activity.markCancelled) Activity.markCancelled(act);
      } else {
        const msg = t('composeDone', { ok: r.processed || 0, fail: r.failed || 0 });
        App.toast(msg, (r.failed ? 'warning' : 'success'));
        if (act && typeof Activity !== 'undefined') {
          if (r.failed && !r.processed) Activity.fail(act, msg);
          else Activity.finish(act, { detail: msg });
        }
      }
      this._renderResults(results, fails);
    } catch (e) {
      const msg = String((e && e.message) || e);
      App.toast(t('composeFail') + msg, 'error');
      if (act && typeof Activity !== 'undefined') Activity.fail(act, msg);
    } finally {
      this._busy = false;
      this._activeTask = '';
      if (prog) prog.classList.add('hidden');
      this._updateStartUI();
    }
  },

  async cancel() {
    if (!this._busy || !this._activeTask) return;
    try {
      await window.api.sendCommand('cancel_batch_task', { task_id: this._activeTask });
      const ptext = this._$('compose-progress-text');
      if (ptext) ptext.textContent = t('composeCancelling');
    } catch (_) { /* ignore */ }
  },

  _onProgress(data) {
    if (!this._busy) return;
    if (data.task_id && this._activeTask && data.task_id !== this._activeTask) return;
    const fill = this._$('compose-progress-fill');
    const ptext = this._$('compose-progress-text');
    const phase = data.phase || '';
    if (phase === 'done') {
      if (fill) fill.style.width = '100%';
      if (ptext) ptext.textContent = t('composeDone', { ok: data.done || 0, fail: data.failed || 0 });
      return;
    }
    const totalGroups = data.groups || data.total || 1;
    let ratio = 0;
    if (phase === 'group') {
      const done = Math.max(0, data.done || 0);
      ratio = Math.min(1, done / Math.max(1, totalGroups));
      if (ptext) ptext.textContent = t('composeProgressGroup', {
        group: Math.min(totalGroups, done + 1), groups: totalGroups,
      });
    } else if (phase === 'merge' || phase === 'decode' || phase === 'write') {
      const gi = Math.max(1, data.group || 1);
      const inner = data.total ? Math.min(1, (data.done || 0) / data.total) : 0;
      ratio = Math.min(1, ((gi - 1) + inner) / Math.max(1, totalGroups));
      if (ptext) ptext.textContent = t('composeProgressGroup', {
        group: gi, groups: totalGroups,
      });
    }
    if (fill) fill.style.width = Math.round(ratio * 100) + '%';
  },

  _clearResults() {
    const el = this._$('compose-results');
    if (el) el.innerHTML = '';
  },

  _renderResults(results, fails) {
    const el = this._$('compose-results');
    if (!el) return;
    const items = [];
    (results || []).forEach((r, i) => {
      const preview = r.preview_path || r.path || '';
      const tiff = r.tiff_path || '';
      const src = preview ? `local-image://x/?p=${encodeURIComponent(preview)}` : '';
      const warn = (r.warnings && r.warnings.length)
        ? `<div class="compose-result-warn">⚠ ${this._esc(r.warnings.join('；'))}</div>` : '';
      items.push(`<div class="compose-result-item" data-preview="${this._esc(preview)}">
        <div class="compose-result-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : '<i class="ph ph-image"></i>'}</div>
        <div class="compose-result-body">
          <div class="compose-result-title"><i class="ph ph-check-circle"></i> ${this._esc(t('composeResultTitle', { i: i + 1 }))}
            <span class="badge">10-bit</span> <span class="badge">${r.width || '?'}×${r.height || '?'}</span></div>
          <div class="compose-result-path" title="${this._esc(tiff || preview)}">${this._esc(tiff || preview)}</div>
          ${warn}
          <div class="compose-result-actions">
            <button class="btn btn-outline btn-sm" data-ract="reveal"><i class="ph ph-folder-open"></i> ${this._esc(t('catReveal'))}</button>
            <button class="btn btn-primary btn-sm" data-ract="edit"><i class="ph ph-sliders-horizontal"></i> ${this._esc(t('composeOpenInRetouch'))}</button>
          </div>
        </div>
      </div>`);
    });
    (fails || []).forEach((f, i) => {
      const names = (f.paths || []).map(p => this._name(p)).join(', ');
      items.push(`<div class="compose-result-item error">
        <div class="compose-result-thumb"><i class="ph ph-warning"></i></div>
        <div class="compose-result-body">
          <div class="compose-result-title">${this._esc(t('composeFailGroup', { i: i + 1 }))}</div>
          <div class="compose-result-path">${this._esc(names)}</div>
          <div class="compose-result-warn">${this._esc(f.error || '')}</div>
        </div>
      </div>`);
    });
    el.innerHTML = items.join('');
    try { if (items.length) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (_) {}
    if (!el.dataset.bound) {
      el.dataset.bound = '1';
      el.addEventListener('click', (e) => {
        const item = e.target.closest('.compose-result-item');
        if (!item || !item.dataset.preview) return;
        const path = item.dataset.preview;
        const act = e.target.closest('[data-ract]');
        if (!act) return;
        if (act.dataset.ract === 'reveal') {
          window.api.showItemInFolder(path);
        } else if (act.dataset.ract === 'edit') {
          if (typeof Workbench !== 'undefined') {
            Workbench.addPhotos([{ path, name: this._name(path), ext: (path.split('.').pop() || '').toLowerCase(), thumb: '' }],
              { source: 'compose', active: path, selectAdded: true });
          }
          App.setPage('photo-edit');
          if (typeof PhotoEditPage !== 'undefined' && PhotoEditPage._openEditor) {
            PhotoEditPage._openEditor(path);
          }
        }
      });
    }
  },

  // ════════════════════════════════════════════════════════════════════
  // RAW 照片堆栈（Phase 2）
  // ════════════════════════════════════════════════════════════════════

  _stackPaths() { return this.stackCandidates.map(c => c.path); },

  async stackAddBatch() {
    if (typeof Workbench === 'undefined') return;
    const photos = Workbench.getPhotos() || [];
    if (!photos.length) { App.toast(t('composeNoBatch'), 'info'); return; }
    this.addStackPaths(photos.map(f => f.path));
  },

  async stackPickFiles() {
    try {
      const filter = (typeof PhotoEditPage !== 'undefined' && PhotoEditPage._IMAGE_FILTER)
        || [{ name: 'Photos', extensions: [
          'jpg', 'jpeg', 'png', 'tif', 'tiff', 'webp', 'heic', 'heif',
          'arw', 'cr2', 'cr3', 'nef', 'nrw', 'raf', 'rw2', 'orf', 'pef',
          'dng', 'srw', 'x3f', 'rwl', 'raw'] }];
      const files = await window.api.selectFiles(filter);
      if (files && files.length) this.addStackPaths(files);
    } catch (_) { /* cancelled */ }
  },

  async stackPickFolder() {
    try {
      const folder = await window.api.selectFolder();
      if (!folder) return;
      const r = await window.api.sendCommand('list_images_in_folder', { folder });
      const paths = (r.images || []).map(p => (typeof p === 'string' ? p : p.path)).filter(Boolean);
      if (!paths.length) { App.toast(t('pepFolderEmpty'), 'warning'); return; }
      this.addStackPaths(paths);
    } catch (e) {
      App.toast(t('fbLoadFail'), 'error');
    }
  },

  addStackPaths(paths) {
    const existing = new Set(this.stackCandidates.map(c => this._norm(c.path)));
    let added = 0;
    (paths || []).forEach(p => {
      if (!p || typeof p !== 'string') return;
      const norm = this._norm(p);
      if (existing.has(norm)) return;
      existing.add(norm);
      this.stackCandidates.push({ path: p, name: this._name(p), thumb: '' });
      added += 1;
    });
    if (!added) {
      if ((paths || []).length) App.toast(t('composeNoNew'), 'info');
      return;
    }
    this._renderStackCandidates();
    this._updateStackUI();
    this._loadStackThumbs();
    this._invalidateStackPreview();
  },

  stackClear() {
    if (this._stackBusy) { App.toast(t('composeBusyTip'), 'warning'); return; }
    this.stackCandidates = [];
    this._stackAlignTouched = false;
    this._setStackMode('average');
    this._renderStackCandidates();
    this._updateStackUI();
    this._invalidateStackPreview();
    this._clearStackResults();
  },

  _renderStackCandidates() {
    const wrap = this._$('compose-stack-candidates');
    if (!wrap) return;
    const n = this.stackCandidates.length;
    const cnt = this._$('compose-stack-cand-count');
    if (cnt) cnt.textContent = String(n);
    if (!n) {
      wrap.innerHTML = `<div class="compose-cand-empty"><i class="ph ph-images"></i> <span>${this._esc(t('composeStackCandEmpty'))}</span></div>`;
      return;
    }
    wrap.innerHTML = this.stackCandidates.map((c, i) => {
      const src = this._thumbSrc(c);
      return `<div class="compose-cand" data-si="${i}" title="${this._esc(c.path)}">
        <span class="compose-cand-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : ''}<i class="ph ph-image"${src ? ' style="display:none"' : ''}></i></span>
        <span class="compose-cand-name">${this._esc(c.name)}</span>
      </div>`;
    }).join('');
  },

  async _loadStackThumbs() {
    if (this._stackThumbsLoading) return;
    const need = this.stackCandidates.filter(c => !c.thumb);
    if (!need.length) return;
    this._stackThumbsLoading = true;
    try {
      for (let i = 0; i < need.length; i += 40) {
        const batch = need.slice(i, i + 40);
        try {
          const r = await window.api.sendCommand('get_thumbnails', {
            paths: batch.map(c => c.path),
          });
          if (r && r.thumbs) {
            Object.entries(r.thumbs).forEach(([p, th]) => {
              const c = this.stackCandidates.find(x => x.path === p);
              if (c) c.thumb = th;
            });
          }
        } catch (_) { /* keep placeholder */ }
      }
    } finally {
      this._stackThumbsLoading = false;
    }
    this.stackCandidates.forEach((c, i) => {
      if (!c.thumb) return;
      const card = document.querySelector(`.compose-cand[data-si="${i}"]`);
      if (!card) return;
      const box = card.querySelector('.compose-cand-thumb');
      if (!box) return;
      let img = box.querySelector('img');
      if (!img) {
        img = document.createElement('img');
        img.loading = 'lazy';
        img.onerror = () => { img.style.display = 'none'; };
        box.prepend(img);
      }
      const src = `local-image://x/?p=${encodeURIComponent(c.thumb)}`;
      if (img.getAttribute('src') !== src) img.src = src;
      const icon = box.querySelector('i');
      if (icon) icon.style.display = 'none';
    });
  },

  _setStackMode(mode) {
    const valid = ['average', 'median', 'maximum', 'minimum'];
    this.stackMode = valid.includes(mode) ? mode : 'average';
    this._stackAlignTouched = false;
    this._syncStackModeUI();
    this._invalidateStackPreview();
  },

  _syncStackModeUI() {
    document.querySelectorAll('#compose-stack-modes .compose-mode').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.smode === this.stackMode);
    });
    const align = this._$('compose-stack-align');
    if (align && !this._stackAlignTouched) {
      align.checked = this.stackMode !== 'maximum';
    }
  },

  _syncStackParamsUI() {
    const dest = this._$('compose-stack-dest');
    if (dest) dest.value = this._stackDest || '';
  },

  _stackParams() {
    const alignEl = this._$('compose-stack-align');
    const normEl = this._$('compose-stack-norm');
    return {
      mode: this.stackMode,
      align: alignEl ? !!alignEl.checked : (this.stackMode !== 'maximum'),
      normalize_exposure: normEl ? !!normEl.checked : false,
    };
  },

  _updateStackUI() {
    const n = this.stackCandidates.length;
    const startBtn = this._$('compose-stack-start');
    if (startBtn) startBtn.disabled = this._stackBusy || n < 2;
    const prevBtn = this._$('compose-stack-preview-btn');
    if (prevBtn) prevBtn.disabled = this._stackPreviewBusy || this._stackBusy || n < 2;
    const cancelBtn = this._$('compose-stack-cancel');
    if (cancelBtn) cancelBtn.classList.toggle('hidden', !this._stackBusy);
  },

  _invalidateStackPreview() {
    const img = this._$('compose-stack-preview-img');
    const empty = this._$('compose-stack-preview-empty');
    const info = this._$('compose-stack-preview-info');
    if (img) { img.classList.add('hidden'); img.removeAttribute('src'); }
    if (empty) empty.classList.remove('hidden');
    if (info) info.textContent = '';
  },

  _stackModeName(mode) {
    const key = {
      average: 'composeStackModeAverage', median: 'composeStackModeMedian',
      maximum: 'composeStackModeMaximum', minimum: 'composeStackModeMinimum',
    }[mode] || 'composeStackModeAverage';
    return t(key);
  },

  async stackPreview() {
    if (this._stackPreviewBusy || this._stackBusy) return;
    const paths = this._stackPaths();
    if (paths.length < 2) { App.toast(t('composeStackNeed2'), 'warning'); return; }
    this._stackPreviewBusy = true;
    this._updateStackUI();
    const empty = this._$('compose-stack-preview-empty');
    const img = this._$('compose-stack-preview-img');
    const info = this._$('compose-stack-preview-info');
    if (empty) empty.innerHTML = `<i class="ph ph-spinner"></i> <span>${this._esc(t('composePreviewing'))}</span>`;
    try {
      const p = this._stackParams();
      const taskId = 'stkprev-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
      const r = await window.api.sendCommand('stack_preview', {
        paths, mode: p.mode, align: p.align,
        normalize_exposure: p.normalize_exposure, task_id: taskId,
      });
      if (!r || r.error || !r.preview) throw new Error((r && r.error) || 'preview failed');
      if (img) { img.src = r.preview; img.classList.remove('hidden'); }
      if (empty) empty.classList.add('hidden');
      try { img && img.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) {}
      if (info) {
        const bits = [`${r.width}×${r.height}`, this._stackModeName(r.mode), t('composeStackPreviewBit')];
        if (r.aligned && r.align_methods) {
          const m = r.align_methods.filter(x => x !== 'reference' && x !== 'identity');
          if (m.length) bits.push(t('composePreviewAligned', { method: Array.from(new Set(m)).join('/') }));
        } else {
          bits.push(t('composeStackNoAlign'));
        }
        if (r.scales) {
          const evs = r.scales.map(s => (Math.log2(Math.max(s, 1e-6))).toFixed(1));
          bits.push(t('composePreviewScale', { evs: evs.join(' / ') }));
        }
        info.textContent = bits.join(' · ');
        if (r.warnings && r.warnings.length) info.textContent += '  ⚠ ' + r.warnings.join('；');
      }
    } catch (e) {
      if (empty) empty.innerHTML = `<i class="ph ph-warning"></i> <span>${this._esc(t('composePreviewFail'))}</span>`;
      App.toast(t('composePreviewFail') + (e.message || ''), 'error');
    } finally {
      this._stackPreviewBusy = false;
      this._updateStackUI();
    }
  },

  async stackStart() {
    if (this._stackBusy) return;
    const paths = this._stackPaths();
    if (paths.length < 2) { App.toast(t('composeStackNeed2'), 'warning'); return; }
    const p = this._stackParams();
    const modeName = this._stackModeName(p.mode);
    const ok = await Modal.showConfirm(
      t('composeStart'),
      t('composeStackConfirm', {
        n: paths.length, mode: modeName,
        dest: this._stackDest || t('composeDestDefault'),
      })
    );
    if (!ok) return;
    this._stackBusy = true;
    this._clearStackResults();
    const taskId = 'stk-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
    this._stackActiveTask = taskId;
    const prog = this._$('compose-stack-progress');
    const fill = this._$('compose-stack-progress-fill');
    const ptext = this._$('compose-stack-progress-text');
    if (prog) prog.classList.remove('hidden');
    if (fill) fill.style.width = '0%';
    if (ptext) ptext.textContent = t('composeStackProgressPrepare');
    const act = (typeof Activity !== 'undefined')
      ? Activity.start({
        title: t('composeTitle') + ' · ' + modeName,
        detail: t('composeStackBatchDetail', { n: paths.length, mode: modeName }),
        total: paths.length, cancelable: true,
        onCancel: () => {
          window.api.sendCommand('cancel_batch_task', { task_id: taskId }).catch(() => {});
        },
      })
      : '';
    this._updateStackUI();
    try {
      const r = await window.api.sendCommand('stack_photos', {
        paths, dest_dir: this._stackDest || '', mode: p.mode,
        align: p.align, normalize_exposure: p.normalize_exposure, task_id: taskId,
      });
      if (!r || r.error) {
        if (r && r.cancelled) {
          App.toast(t('composeDoneCancelled', { ok: 0, fail: 0 }), 'warning');
          if (act && typeof Activity !== 'undefined' && Activity.markCancelled) Activity.markCancelled(act);
          return;
        }
        throw new Error((r && r.error) || 'failed');
      }
      const msg = t('composeStackDone', { n: r.count || paths.length, mode: this._stackModeName(r.mode) });
      App.toast(msg, 'success');
      if (act && typeof Activity !== 'undefined') Activity.finish(act, { detail: msg });
      this._renderStackResults([r]);
    } catch (e) {
      const msg = String((e && e.message) || e);
      App.toast(t('composeFail') + msg, 'error');
      if (act && typeof Activity !== 'undefined') Activity.fail(act, msg);
    } finally {
      this._stackBusy = false;
      this._stackActiveTask = '';
      if (prog) prog.classList.add('hidden');
      this._updateStackUI();
    }
  },

  async stackCancel() {
    if (!this._stackBusy || !this._stackActiveTask) return;
    try {
      await window.api.sendCommand('cancel_batch_task', { task_id: this._stackActiveTask });
      const ptext = this._$('compose-stack-progress-text');
      if (ptext) ptext.textContent = t('composeCancelling');
    } catch (_) { /* ignore */ }
  },

  _onStackProgress(data) {
    if (!this._stackBusy) return;
    if (data.task_id && this._stackActiveTask && data.task_id !== this._stackActiveTask) return;
    const fill = this._$('compose-stack-progress-fill');
    const ptext = this._$('compose-stack-progress-text');
    const phase = data.phase || '';
    const done = data.done || 0, total = data.total || 1;
    let ratio = total > 0 ? Math.min(1, done / total) : 0;
    if (phase === 'write') ratio = 1;
    if (fill) fill.style.width = Math.round(ratio * 100) + '%';
    if (ptext) {
      if (phase === 'decode') ptext.textContent = t('composeStackProgressDecode', { done, total });
      else if (phase === 'merge') ptext.textContent = t('composeStackProgressMerge', { done, total });
      else if (phase === 'write') ptext.textContent = t('composeStackProgressWrite');
    }
  },

  _clearStackResults() {
    const el = this._$('compose-stack-results');
    if (el) el.innerHTML = '';
  },

  _renderStackResults(results) {
    const el = this._$('compose-stack-results');
    if (!el) return;
    el.innerHTML = (results || []).map((r, i) => {
      const preview = r.preview_path || r.path || '';
      const tiff = r.tiff_path || '';
      const src = preview ? `local-image://x/?p=${encodeURIComponent(preview)}` : '';
      const warn = (r.warnings && r.warnings.length)
        ? `<div class="compose-result-warn">⚠ ${this._esc(r.warnings.join('；'))}</div>` : '';
      return `<div class="compose-result-item" data-preview="${this._esc(preview)}">
        <div class="compose-result-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : '<i class="ph ph-image"></i>'}</div>
        <div class="compose-result-body">
          <div class="compose-result-title"><i class="ph ph-check-circle"></i> ${this._esc(this._stackModeName(r.mode))}
            <span class="badge">16-bit</span> <span class="badge">${r.width || '?'}×${r.height || '?'}</span>
            <span class="badge">${this._esc(t('composeStackCountBadge', { n: r.count || 0 }))}</span></div>
          <div class="compose-result-path" title="${this._esc(tiff || preview)}">${this._esc(tiff || preview)}</div>
          ${warn}
          <div class="compose-result-actions">
            <button class="btn btn-outline btn-sm" data-ract="reveal"><i class="ph ph-folder-open"></i> ${this._esc(t('catReveal'))}</button>
            <button class="btn btn-primary btn-sm" data-ract="edit"><i class="ph ph-sliders-horizontal"></i> ${this._esc(t('composeOpenInRetouch'))}</button>
          </div>
        </div>
      </div>`;
    }).join('');
    try { if (results && results.length) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (_) {}
    if (!el.dataset.bound) {
      el.dataset.bound = '1';
      el.addEventListener('click', (e) => {
        const item = e.target.closest('.compose-result-item');
        if (!item || !item.dataset.preview) return;
        const path = item.dataset.preview;
        const act = e.target.closest('[data-ract]');
        if (!act) return;
        if (act.dataset.ract === 'reveal') {
          window.api.showItemInFolder(path);
        } else if (act.dataset.ract === 'edit') {
          if (typeof Workbench !== 'undefined') {
            Workbench.addPhotos([{ path, name: this._name(path), ext: (path.split('.').pop() || '').toLowerCase(), thumb: '' }],
              { source: 'stack', active: path, selectAdded: true });
          }
          App.setPage('photo-edit');
          if (typeof PhotoEditPage !== 'undefined' && PhotoEditPage._openEditor) {
            PhotoEditPage._openEditor(path);
          }
        }
      });
    }
  },
};
