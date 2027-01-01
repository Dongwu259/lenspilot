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
  // ── 全景拼接（0.13.0）──
  panoCandidates: [],     // [{path, name, thumb}]
  panoGroups: [],         // [{id, paths, count, overlap_min, focal_mm, ...}]
  panoProjection: 'auto',
  _panoDest: '',
  _panoBusy: false,
  _panoPreviewBusy: false,
  _panoActiveTask: '',
  _panoThumbsLoading: false,
  // ── HDR 全景（0.16.0）──
  hpCandidates: [],       // [{path, name, thumb}]
  hpProjection: 'auto',
  _hpDest: '',
  _hpBusy: false,
  _hpActiveTask: '',
  _hpThumbsLoading: false,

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
    this._renderPanoCandidates();
    this._renderPanoGroups();
    this._syncPanoParamsUI();
    this._updatePanoUI();
    this._renderHpCandidates();
    this._syncHpParamsUI();
    this._updateHpUI();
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
        ['hdr', 'stack', 'pano', 'hdrpano'].forEach(t => {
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
    // ── 全景拼接绑定 ──
    $s('compose-pano-add-batch')?.addEventListener('click', () => this.panoAddBatch());
    $s('compose-pano-add-files')?.addEventListener('click', () => this.panoPickFiles());
    $s('compose-pano-add-folder')?.addEventListener('click', () => this.panoPickFolder());
    $s('compose-pano-clear')?.addEventListener('click', () => this.panoClear());
    $s('compose-pano-sort-time')?.addEventListener('click', () => this.panoSortByTime());
    $s('compose-pano-detect')?.addEventListener('click', () => this.panoDetectGroups());
    $s('compose-pano-preview-btn')?.addEventListener('click', () => this.panoPreview());
    $s('compose-pano-start')?.addEventListener('click', () => this.panoStart());
    $s('compose-pano-cancel')?.addEventListener('click', () => this.panoCancel());
    $s('compose-pano-dest-pick')?.addEventListener('click', async () => {
      try {
        const f = await window.api.selectFolder();
        if (f) { this._panoDest = f; this._syncPanoParamsUI(); }
      } catch (_) { /* cancelled */ }
    });
    $s('compose-pano-dest-clear')?.addEventListener('click', () => {
      this._panoDest = '';
      this._syncPanoParamsUI();
    });
    $s('compose-pano-autocrop')?.addEventListener('change', () => this._invalidatePanoPreview());
    $s('compose-pano-expmatch')?.addEventListener('change', () => this._invalidatePanoPreview());
    const pproj = $s('compose-pano-projections');
    if (pproj) {
      pproj.addEventListener('click', (e) => {
        const btn = e.target.closest('.compose-mode');
        if (!btn) return;
        this._setPanoProjection(btn.dataset.pmode || 'auto');
      });
    }
    const pcands = $s('compose-pano-candidates');
    if (pcands) {
      pcands.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-pact]');
        if (!btn) return;
        const card = btn.closest('.pano-cand');
        if (!card) return;
        const idx = parseInt(card.dataset.pi, 10);
        if (!Number.isFinite(idx)) return;
        if (btn.dataset.pact === 'up') this.panoMove(idx, -1);
        else if (btn.dataset.pact === 'down') this.panoMove(idx, 1);
        else if (btn.dataset.pact === 'remove') this.panoRemove(idx);
      });
    }
    const pgroups = $s('compose-pano-groups');
    if (pgroups) {
      pgroups.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-pgact="use"]');
        if (!btn) return;
        const card = btn.closest('.compose-group');
        if (!card) return;
        const gi = parseInt(card.dataset.pgi, 10);
        if (Number.isFinite(gi)) this.panoUseGroup(gi);
      });
    }
    // ── HDR 全景（0.16.0）──
    const hps = id => document.getElementById(id);
    hps('compose-hp-add-batch')?.addEventListener('click', () => this.hpAddBatch());
    hps('compose-hp-add-files')?.addEventListener('click', () => this.hpPickFiles());
    hps('compose-hp-add-folder')?.addEventListener('click', () => this.hpPickFolder());
    hps('compose-hp-sort-name')?.addEventListener('click', () => this.hpSortName());
    hps('compose-hp-clear')?.addEventListener('click', () => this.hpClear());
    hps('compose-hp-start')?.addEventListener('click', () => this.hpStart());
    hps('compose-hp-cancel')?.addEventListener('click', () => this.hpCancel());
    hps('compose-hp-dest-pick')?.addEventListener('click', async () => {
      try {
        const f = await window.api.selectFolder();
        if (f) { this._hpDest = f; this._syncHpParamsUI(); }
      } catch (_) { /* cancelled */ }
    });
    hps('compose-hp-dest-clear')?.addEventListener('click', () => {
      this._hpDest = '';
      this._syncHpParamsUI();
    });
    const hpBs = hps('compose-hp-bracket-size');
    if (hpBs) hpBs.addEventListener('change', () => this._updateHpUI());
    const hpDg = hps('compose-hp-deghost');
    if (hpDg) {
      hpDg.addEventListener('input', () => {
        const lab = hps('compose-hp-deghost-val');
        if (lab) lab.textContent = (parseInt(hpDg.value, 10) || 0) + '%';
      });
    }
    const hpproj = hps('compose-hp-projections');
    if (hpproj) {
      hpproj.addEventListener('click', (e) => {
        const btn = e.target.closest('.compose-mode');
        if (!btn) return;
        this._setHpProjection(btn.dataset.hpmode || 'auto');
      });
    }
    const hpcands = hps('compose-hp-candidates');
    if (hpcands) {
      hpcands.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-hact]');
        if (!btn) return;
        const card = btn.closest('.hp-cand');
        if (!card) return;
        const idx = parseInt(card.dataset.hi, 10);
        if (!Number.isFinite(idx)) return;
        if (btn.dataset.hact === 'up') this.hpMove(idx, -1);
        else if (btn.dataset.hact === 'down') this.hpMove(idx, 1);
        else if (btn.dataset.hact === 'remove') this.hpRemove(idx);
      });
    }
    if (window.api && window.api.onPythonEvent) {
      window.api.onPythonEvent((name, data) => {
        if (name === 'hdr_merge_progress') this._onProgress(data || {});
        if (name === 'stack_progress') this._onStackProgress(data || {});
        if (name === 'panorama_progress') this._onPanoProgress(data || {});
        if (name === 'hdr_panorama_progress') this._onHpProgress(data || {});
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

  // ════════════════════════════════════════════════════════════════════
  // 全景拼接（0.13.0）
  // ════════════════════════════════════════════════════════════════════

  openPanorama(paths) {
    this._bind();
    this.panoCandidates = [];
    this.panoGroups = [];
    this.panoProjection = 'auto';
    this._panoDest = '';
    this._panoBusy = false;
    this._panoPreviewBusy = false;
    this._panoActiveTask = '';
    const $ = id => document.getElementById(id);
    this._tab = 'pano';
    document.querySelectorAll('#compose-tabs .compose-tab').forEach(b => {
      b.classList.toggle('active', b.dataset.tab === 'pano');
    });
    ['hdr', 'stack', 'pano', 'hdrpano'].forEach(tbn => {
      const panel = $(`compose-${tbn}-panel`);
      if (panel) panel.classList.toggle('hidden', tbn !== 'pano');
    });
    const cropChk = $('compose-pano-autocrop');
    if (cropChk) cropChk.checked = true;
    const expChk = $('compose-pano-expmatch');
    if (expChk) expChk.checked = true;
    this._syncPanoParamsUI();
    this._renderPanoCandidates();
    this._renderPanoGroups();
    this._updatePanoUI();
    this._invalidatePanoPreview();
    this._clearPanoResults();
    this.panoAddPaths(paths || []);
  },

  _panoPaths() { return this.panoCandidates.map(c => c.path); },

  async panoAddBatch() {
    if (typeof Workbench === 'undefined') return;
    const photos = Workbench.getPhotos() || [];
    if (!photos.length) { App.toast(t('composeNoBatch'), 'info'); return; }
    this.panoAddPaths(photos.map(f => f.path));
  },

  async panoPickFiles() {
    try {
      const filter = (typeof PhotoEditPage !== 'undefined' && PhotoEditPage._IMAGE_FILTER)
        || [{ name: 'Photos', extensions: [
          'jpg', 'jpeg', 'png', 'tif', 'tiff', 'webp', 'heic', 'heif',
          'arw', 'cr2', 'cr3', 'nef', 'nrw', 'raf', 'rw2', 'orf', 'pef',
          'dng', 'srw', 'x3f', 'rwl', 'raw'] }];
      const files = await window.api.selectFiles(filter);
      if (files && files.length) this.panoAddPaths(files);
    } catch (_) { /* cancelled */ }
  },

  async panoPickFolder() {
    try {
      const folder = await window.api.selectFolder();
      if (!folder) return;
      const r = await window.api.sendCommand('list_images_in_folder', { folder });
      const paths = (r.images || []).map(p => (typeof p === 'string' ? p : p.path)).filter(Boolean);
      if (!paths.length) { App.toast(t('pepFolderEmpty'), 'warning'); return; }
      this.panoAddPaths(paths);
    } catch (e) {
      App.toast(t('fbLoadFail'), 'error');
    }
  },

  panoAddPaths(paths) {
    if (this._panoBusy) { App.toast(t('composeBusyTip'), 'warning'); return; }
    const existing = new Set(this.panoCandidates.map(c => this._norm(c.path)));
    let added = 0;
    let overflow = false;
    (paths || []).forEach(p => {
      if (!p || typeof p !== 'string') return;
      const norm = this._norm(p);
      if (existing.has(norm)) return;
      if (this.panoCandidates.length >= 30) { overflow = true; return; }
      existing.add(norm);
      this.panoCandidates.push({ path: p, name: this._name(p), thumb: '' });
      added += 1;
    });
    if (overflow) App.toast(t('composePanoMax30'), 'warning');
    if (!added) {
      if ((paths || []).length && !overflow) App.toast(t('composeNoNew'), 'info');
      return;
    }
    this.panoGroups = [];
    this._renderPanoCandidates();
    this._renderPanoGroups();
    this._updatePanoUI();
    this._loadPanoThumbs();
    this._invalidatePanoPreview();
  },

  panoClear() {
    if (this._panoBusy) { App.toast(t('composeBusyTip'), 'warning'); return; }
    this.panoCandidates = [];
    this.panoGroups = [];
    this._renderPanoCandidates();
    this._renderPanoGroups();
    this._updatePanoUI();
    this._invalidatePanoPreview();
    this._clearPanoResults();
  },

  panoMove(idx, dir) {
    if (this._panoBusy) return;
    const j = idx + dir;
    if (idx < 0 || idx >= this.panoCandidates.length || j < 0 || j >= this.panoCandidates.length) return;
    const arr = this.panoCandidates;
    const tmp = arr[idx]; arr[idx] = arr[j]; arr[j] = tmp;
    this.panoGroups = [];
    this._renderPanoCandidates();
    this._renderPanoGroups();
    this._updatePanoUI();
    this._invalidatePanoPreview();
  },

  panoRemove(idx) {
    if (this._panoBusy) return;
    if (idx < 0 || idx >= this.panoCandidates.length) return;
    this.panoCandidates.splice(idx, 1);
    this.panoGroups = [];
    this._renderPanoCandidates();
    this._renderPanoGroups();
    this._updatePanoUI();
    this._invalidatePanoPreview();
  },

  async panoSortByTime() {
    if (this._panoBusy) return;
    if (this.panoCandidates.length < 2) return;
    try {
      const r = await window.api.sendCommand('detect_panorama_groups', {
        paths: this._panoPaths(),
      });
      if (!r || r.error) throw new Error(this._panoErrText(r) || 'failed');
      const order = (r.photos || []).map(x => x.path);
      if (!order.length) return;
      const byNorm = new Map(this.panoCandidates.map(c => [this._norm(c.path), c]));
      const sorted = [];
      order.forEach(p => {
        const c = byNorm.get(this._norm(p));
        if (c) { sorted.push(c); byNorm.delete(this._norm(p)); }
      });
      byNorm.forEach(c => sorted.push(c));
      this.panoCandidates = sorted;
      this.panoGroups = [];
      this._renderPanoCandidates();
      this._renderPanoGroups();
      this._updatePanoUI();
      this._invalidatePanoPreview();
      App.toast(t('composePanoSorted'), 'success');
    } catch (e) {
      App.toast(t('composePanoSortFail') + (e.message || ''), 'error');
    }
  },

  _renderPanoCandidates() {
    const wrap = this._$('compose-pano-candidates');
    if (!wrap) return;
    const n = this.panoCandidates.length;
    const cnt = this._$('compose-pano-cand-count');
    if (cnt) cnt.textContent = String(n);
    if (!n) {
      wrap.innerHTML = `<div class="compose-cand-empty"><i class="ph ph-panorama"></i> <span>${this._esc(t('composePanoCandEmpty'))}</span></div>`;
      return;
    }
    wrap.innerHTML = this.panoCandidates.map((c, i) => {
      const src = this._thumbSrc(c);
      return `<div class="compose-cand pano-cand" data-pi="${i}" title="${this._esc(c.path)}">
        <span class="pano-cand-order">${i + 1}</span>
        <span class="compose-cand-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : ''}<i class="ph ph-image"${src ? ' style="display:none"' : ''}></i></span>
        <span class="compose-cand-name">${this._esc(c.name)}</span>
        <span class="pano-cand-actions">
          <button type="button" class="pano-cand-btn" data-pact="up" ${i === 0 ? 'disabled' : ''} title="${this._esc(t('composePanoMoveUp'))}"><i class="ph ph-arrow-up"></i></button>
          <button type="button" class="pano-cand-btn" data-pact="down" ${i === n - 1 ? 'disabled' : ''} title="${this._esc(t('composePanoMoveDown'))}"><i class="ph ph-arrow-down"></i></button>
          <button type="button" class="pano-cand-btn" data-pact="remove" title="${this._esc(t('composePanoRemove'))}"><i class="ph ph-x"></i></button>
        </span>
      </div>`;
    }).join('');
  },

  async _loadPanoThumbs() {
    if (this._panoThumbsLoading) return;
    const need = this.panoCandidates.filter(c => !c.thumb);
    if (!need.length) return;
    this._panoThumbsLoading = true;
    try {
      for (let i = 0; i < need.length; i += 40) {
        const batch = need.slice(i, i + 40);
        try {
          const r = await window.api.sendCommand('get_thumbnails', {
            paths: batch.map(c => c.path),
          });
          if (r && r.thumbs) {
            Object.entries(r.thumbs).forEach(([p, th]) => {
              const c = this.panoCandidates.find(x => x.path === p);
              if (c) c.thumb = th;
            });
          }
        } catch (_) { /* keep placeholder */ }
      }
    } finally {
      this._panoThumbsLoading = false;
    }
    this._renderPanoCandidates();
    if (this.panoGroups.length) this._renderPanoGroups();
  },

  async panoDetectGroups() {
    if (this._panoBusy) return;
    const paths = this._panoPaths();
    if (paths.length < 2) { App.toast(t('composePanoNeed2'), 'warning'); return; }
    const btn = this._$('compose-pano-detect');
    if (btn) btn.disabled = true;
    try {
      const r = await window.api.sendCommand('detect_panorama_groups', { paths });
      if (!r || r.error) throw new Error(this._panoErrText(r) || 'failed');
      this.panoGroups = (r.groups || []).map(g => ({ ...g }));
      this._renderPanoGroups();
      if (!this.panoGroups.length) {
        App.toast(t('composePanoNoGroups'), 'warning');
      } else {
        App.toast(t('composePanoDetectOk', {
          groups: this.panoGroups.length,
          photos: this.panoGroups.reduce((s, g) => s + (g.paths || []).length, 0),
        }), 'success');
      }
    } catch (e) {
      App.toast(t('composeDetectFail') + (e.message || ''), 'error');
    } finally {
      if (btn) btn.disabled = false;
      this._updatePanoUI();
    }
  },

  _renderPanoGroups() {
    const wrap = this._$('compose-pano-groups');
    if (!wrap) return;
    const n = this.panoGroups.length;
    const cnt = this._$('compose-pano-group-count');
    if (cnt) cnt.textContent = String(n);
    if (!n) { wrap.innerHTML = ''; return; }
    wrap.innerHTML = this.panoGroups.map((g, gi) => {
      const thumbs = (g.paths || []).map(p => {
        const c = this.panoCandidates.find(x => this._norm(x.path) === this._norm(p));
        const src = c ? this._thumbSrc(c) : '';
        return `<span class="compose-gthumb" title="${this._esc(this._name(p))}">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">` : ''}<i class="ph ph-image"${src ? ' style="display:none"' : ''}></i></span>`;
      }).join('');
      const meta = [t('composeGroupCount', { n: g.count || (g.paths || []).length })];
      if (g.overlap_min != null) meta.push(t('composePanoGroupOverlap', { v: Math.round(Number(g.overlap_min) * 100) }));
      if (g.focal_mm != null) meta.push(t('composePanoGroupFocal', { v: Math.round(Number(g.focal_mm)) }));
      if (g.time_span != null) meta.push(t('composeGroupSpan', { v: Number(g.time_span).toFixed(1) }));
      return `<div class="compose-group" data-pgi="${gi}">
        <div class="compose-group-head">
          <span class="compose-group-title">${this._esc(t('composePanoGroupTitle', { i: gi + 1 }))}</span>
          <span class="compose-group-meta">${this._esc(meta.join(' · '))}</span>
          <span style="flex:1"></span>
          <button class="btn btn-primary btn-sm" data-pgact="use"><i class="ph ph-check"></i> ${this._esc(t('composePanoUseGroup'))}</button>
        </div>
        <div class="compose-group-thumbs">${thumbs}</div>
        <div class="compose-group-names">${this._esc((g.paths || []).map(p => this._name(p)).join('  ·  '))}</div>
      </div>`;
    }).join('');
    this._loadPanoThumbs();
  },

  panoUseGroup(gi) {
    if (this._panoBusy) return;
    const g = this.panoGroups[gi];
    if (!g || !Array.isArray(g.paths)) return;
    const byNorm = new Map(this.panoCandidates.map(c => [this._norm(c.path), c]));
    const picked = [];
    g.paths.forEach(p => {
      const c = byNorm.get(this._norm(p)) || { path: p, name: this._name(p), thumb: '' };
      picked.push(c);
    });
    this.panoCandidates = picked.slice(0, 30);
    this.panoGroups = [];
    this._renderPanoCandidates();
    this._renderPanoGroups();
    this._loadPanoThumbs();
    this._updatePanoUI();
    this._invalidatePanoPreview();
    App.toast(t('composePanoGroupUsed', { n: this.panoCandidates.length }), 'success');
  },

  _setPanoProjection(mode) {
    const valid = ['auto', 'cylindrical', 'spherical', 'perspective'];
    this.panoProjection = valid.includes(mode) ? mode : 'auto';
    this._syncPanoParamsUI();
    this._invalidatePanoPreview();
  },

  _syncPanoParamsUI() {
    document.querySelectorAll('#compose-pano-projections .compose-mode').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.pmode === this.panoProjection);
    });
    const dest = this._$('compose-pano-dest');
    if (dest) dest.value = this._panoDest || '';
  },

  _panoParams() {
    const cropEl = this._$('compose-pano-autocrop');
    const expEl = this._$('compose-pano-expmatch');
    return {
      projection: this.panoProjection || 'auto',
      auto_crop: cropEl ? !!cropEl.checked : true,
      exposure_match: expEl ? !!expEl.checked : true,
    };
  },

  _updatePanoUI() {
    const n = this.panoCandidates.length;
    const startBtn = this._$('compose-pano-start');
    if (startBtn) startBtn.disabled = this._panoBusy || n < 2 || n > 30;
    const prevBtn = this._$('compose-pano-preview-btn');
    if (prevBtn) prevBtn.disabled = this._panoPreviewBusy || this._panoBusy || n < 2 || n > 30;
    const cancelBtn = this._$('compose-pano-cancel');
    if (cancelBtn) cancelBtn.classList.toggle('hidden', !this._panoBusy);
    const detectBtn = this._$('compose-pano-detect');
    if (detectBtn) detectBtn.disabled = this._panoBusy || n < 2;
  },

  _invalidatePanoPreview() {
    const img = this._$('compose-pano-preview-img');
    const empty = this._$('compose-pano-preview-empty');
    const info = this._$('compose-pano-preview-info');
    if (img) { img.classList.add('hidden'); img.removeAttribute('src'); }
    if (empty) {
      empty.classList.remove('hidden');
      empty.innerHTML = `<i class="ph ph-image"></i><span>${this._esc(t('composePanoPreviewEmpty'))}</span>`;
    }
    if (info) info.textContent = '';
  },

  _panoProjName(proj) {
    const key = {
      auto: 'composePanoProjAuto', cylindrical: 'composePanoProjCylindrical',
      spherical: 'composePanoProjSpherical', perspective: 'composePanoProjPerspective',
    }[proj] || 'composePanoProjAuto';
    return t(key);
  },

  _panoFocalSrcName(src) {
    const key = {
      exif: 'composePanoFocalExif', estimated: 'composePanoFocalEstimated',
    }[src] || 'composePanoFocalDefault';
    return t(key);
  },

  _panoErrText(r) {
    if (!r) return '';
    const code = r.code || '';
    const map = {
      need_two: 'panoErrNeedTwo', too_many: 'panoErrTooMany', no_opencv: 'panoErrNoOpencv',
      decode_failed: 'panoErrDecodeFailed', disconnected: 'panoErrDisconnected',
      low_overlap: 'panoErrLowOverlap', too_large: 'panoErrTooLarge',
      cancelled: 'panoErrCancelled', write_failed: 'panoErrWriteFailed',
      bad_params: 'panoErrBadParams', stitch_failed: 'panoErrStitchFailed',
    };
    if (typeof I18N !== 'undefined' && I18N.current === 'zh' && r.error) return r.error;
    if (code && map[code]) return t(map[code]);
    return r.error || '';
  },

  _panoTaskLabel() { return t('composeTitle') + ' · ' + t('composeTabPano'); },

  async panoPreview() {
    if (this._panoPreviewBusy || this._panoBusy) return;
    const paths = this._panoPaths();
    if (paths.length < 2) { App.toast(t('composePanoNeed2'), 'warning'); return; }
    this._panoPreviewBusy = true;
    this._updatePanoUI();
    const empty = this._$('compose-pano-preview-empty');
    const img = this._$('compose-pano-preview-img');
    const info = this._$('compose-pano-preview-info');
    if (empty) {
      empty.classList.remove('hidden');
      empty.innerHTML = `<i class="ph ph-spinner"></i> <span>${this._esc(t('composePreviewing'))}</span>`;
    }
    try {
      const p = this._panoParams();
      const taskId = 'panoprev-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
      const r = await window.api.sendCommand('merge_panorama_preview', {
        paths, projection: p.projection, auto_crop: p.auto_crop,
        exposure_match: p.exposure_match, task_id: taskId,
      });
      if (!r || r.error || !r.preview) throw new Error(this._panoErrText(r) || 'preview failed');
      if (img) { img.src = r.preview; img.classList.remove('hidden'); }
      if (empty) empty.classList.add('hidden');
      try { img && img.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) {}
      if (info) {
        const bits = [];
        if (r.est) bits.push(t('composePanoInfoEst', { w: r.est.width, h: r.est.height }));
        if (r.projection_used) bits.push(t('composePanoInfoProj', { proj: this._panoProjName(r.projection_used) }));
        if (r.focal_mm != null) bits.push(t('composePanoInfoFocal', {
          mm: Math.round(r.focal_mm), src: this._panoFocalSrcName(r.focal_src),
        }));
        if (r.overlap_min != null) bits.push(t('composePanoInfoOverlap', { pct: Math.round(r.overlap_min * 100) }));
        info.textContent = bits.join(' · ');
        if (r.warnings && r.warnings.length) info.textContent += '  ⚠ ' + r.warnings.join('；');
      }
    } catch (e) {
      if (empty) {
        empty.classList.remove('hidden');
        empty.innerHTML = `<i class="ph ph-warning"></i> <span>${this._esc(t('composePreviewFail'))}</span>`;
      }
      App.toast(t('composePreviewFail') + (e.message || ''), 'error');
    } finally {
      this._panoPreviewBusy = false;
      this._updatePanoUI();
    }
  },

  async panoStart() {
    if (this._panoBusy) return;
    const paths = this._panoPaths();
    if (paths.length < 2) { App.toast(t('composePanoNeed2'), 'warning'); return; }
    const p = this._panoParams();
    const projName = this._panoProjName(p.projection);
    const ok = await Modal.showConfirm(
      t('composeStart'),
      t('composePanoConfirm', {
        n: paths.length, proj: projName,
        dest: this._panoDest || t('composeDestDefault'),
      })
    );
    if (!ok) return;
    this._panoBusy = true;
    this._clearPanoResults();
    const taskId = 'pano-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
    this._panoActiveTask = taskId;
    const prog = this._$('compose-pano-progress');
    const fill = this._$('compose-pano-progress-fill');
    const ptext = this._$('compose-pano-progress-text');
    if (prog) prog.classList.remove('hidden');
    if (fill) fill.style.width = '0%';
    if (ptext) ptext.textContent = t('composePanoProgressPrepare');
    const act = (typeof Activity !== 'undefined')
      ? Activity.start({
        title: this._panoTaskLabel(),
        detail: t('composePanoBatchDetail', { n: paths.length, proj: projName }),
        total: paths.length, cancelable: true,
        onCancel: () => {
          window.api.sendCommand('cancel_batch_task', { task_id: taskId }).catch(() => {});
        },
      })
      : '';
    this._updatePanoUI();
    try {
      const r = await window.api.sendCommand('merge_panorama', {
        paths, dest_dir: this._panoDest || '', projection: p.projection,
        auto_crop: p.auto_crop, exposure_match: p.exposure_match, task_id: taskId,
      });
      if (!r || r.error) {
        if (r && (r.cancelled || r.code === 'cancelled')) {
          App.toast(t('composeDoneCancelled', { ok: 0, fail: 0 }), 'warning');
          if (act && typeof Activity !== 'undefined' && Activity.markCancelled) Activity.markCancelled(act);
          return;
        }
        throw new Error(this._panoErrText(r) || 'failed');
      }
      const msg = t('composePanoDone', { n: r.count || paths.length, w: r.width, h: r.height });
      App.toast(msg, 'success');
      if (act && typeof Activity !== 'undefined') {
        Activity.finish(act, { detail: t('composePanoDoneShort', { w: r.width, h: r.height }) });
      }
      this._renderPanoResults([r]);
    } catch (e) {
      const msg = String((e && e.message) || e);
      App.toast(t('composeFail') + msg, 'error');
      if (act && typeof Activity !== 'undefined') Activity.fail(act, msg);
    } finally {
      this._panoBusy = false;
      this._panoActiveTask = '';
      if (prog) prog.classList.add('hidden');
      this._updatePanoUI();
    }
  },

  async panoCancel() {
    if (!this._panoBusy || !this._panoActiveTask) return;
    try {
      await window.api.sendCommand('cancel_batch_task', { task_id: this._panoActiveTask });
      const ptext = this._$('compose-pano-progress-text');
      if (ptext) ptext.textContent = t('composeCancelling');
    } catch (_) { /* ignore */ }
  },

  _onPanoProgress(data) {
    if (!this._panoBusy) return;
    if (data.task_id && this._panoActiveTask && data.task_id !== this._panoActiveTask) return;
    const fill = this._$('compose-pano-progress-fill');
    const ptext = this._$('compose-pano-progress-text');
    const phase = data.phase || '';
    const done = data.done || 0;
    const total = data.total || 1;
    let ratio = total > 0 ? Math.min(1, done / total) : 0;
    if (phase === 'encode') ratio = 1;
    if (fill) fill.style.width = Math.round(ratio * 100) + '%';
    if (ptext) {
      const key = {
        decode: 'composePanoPhaseDecode', match: 'composePanoPhaseMatch',
        estimate: 'composePanoPhaseEstimate', warp: 'composePanoPhaseWarp',
        blend: 'composePanoPhaseBlend', encode: 'composePanoPhaseEncode',
        group: 'composePanoPhaseGroup',
      }[phase];
      if (key) ptext.textContent = t(key, { done, total });
      else if (phase === 'done') ptext.textContent = t('composePanoPhaseDone');
    }
  },

  _clearPanoResults() {
    const el = this._$('compose-pano-results');
    if (el) el.innerHTML = '';
  },

  _renderPanoResults(results) {
    const el = this._$('compose-pano-results');
    if (!el) return;
    el.innerHTML = (results || []).map((r) => {
      const preview = r.path || '';
      const tiff = r.tiff_path || preview;
      const src = preview ? `local-image://x/?p=${encodeURIComponent(preview)}` : '';
      const warn = (r.warnings && r.warnings.length)
        ? `<div class="compose-result-warn">⚠ ${this._esc(r.warnings.join('；'))}</div>` : '';
      const projName = this._panoProjName(r.projection_used || '');
      return `<div class="compose-result-item" data-preview="${this._esc(preview)}" data-reveal="${this._esc(tiff || preview)}">
        <div class="compose-result-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : '<i class="ph ph-panorama"></i>'}</div>
        <div class="compose-result-body">
          <div class="compose-result-title"><i class="ph ph-check-circle"></i> ${this._esc(t('composePanoResultTitle', { proj: projName }))}
            <span class="badge">16-bit</span> <span class="badge">${r.width || '?'}×${r.height || '?'}</span>
            <span class="badge">${this._esc(t('composeStackCountBadge', { n: r.count || 0 }))}</span></div>
          <div class="compose-result-path" title="${this._esc(tiff)}">${this._esc(tiff)}</div>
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
        const revealPath = item.dataset.reveal || path;
        const act = e.target.closest('[data-ract]');
        if (!act) return;
        if (act.dataset.ract === 'reveal') {
          window.api.showItemInFolder(revealPath);
        } else if (act.dataset.ract === 'edit') {
          if (typeof Workbench !== 'undefined') {
            Workbench.addPhotos([{ path, name: this._name(path), ext: (path.split('.').pop() || '').toLowerCase(), thumb: '' }],
              { source: 'pano', active: path, selectAdded: true });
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
  // HDR 全景（0.16.0）：多机位 × 包围曝光 → 逐机位 HDR → 16-bit 全景
  // ════════════════════════════════════════════════════════════════════

  _hpPaths() { return this.hpCandidates.map(c => c.path); },

  hpAddBatch() {
    if (typeof Workbench === 'undefined') return;
    const photos = Workbench.getPhotos() || [];
    if (!photos.length) { App.toast(t('composeNoBatch'), 'info'); return; }
    this.hpAddPaths(photos.map(f => f.path));
  },

  async hpPickFiles() {
    try {
      const filter = (typeof PhotoEditPage !== 'undefined' && PhotoEditPage._IMAGE_FILTER)
        || [{ name: 'Photos', extensions: [
          'jpg', 'jpeg', 'png', 'tif', 'tiff', 'webp', 'heic', 'heif',
          'arw', 'cr2', 'cr3', 'nef', 'nrw', 'raf', 'rw2', 'orf', 'pef',
          'dng', 'srw', 'x3f', 'rwl', 'raw'] }];
      const files = await window.api.selectFiles(filter);
      if (files && files.length) this.hpAddPaths(files);
    } catch (_) { /* cancelled */ }
  },

  async hpPickFolder() {
    try {
      const folder = await window.api.selectFolder();
      if (!folder) return;
      const r = await window.api.sendCommand('list_images_in_folder', { folder });
      const paths = (r.images || []).map(p => (typeof p === 'string' ? p : p.path)).filter(Boolean);
      if (!paths.length) { App.toast(t('pepFolderEmpty'), 'warning'); return; }
      this.hpAddPaths(paths);
    } catch (e) {
      App.toast(t('fbLoadFail'), 'error');
    }
  },

  hpAddPaths(paths) {
    if (this._hpBusy) { App.toast(t('composeBusyTip'), 'warning'); return; }
    const existing = new Set(this.hpCandidates.map(c => this._norm(c.path)));
    let added = 0, overflow = false;
    (paths || []).forEach(p => {
      if (!p || typeof p !== 'string') return;
      const norm = this._norm(p);
      if (existing.has(norm)) return;
      if (this.hpCandidates.length >= 105) { overflow = true; return; }
      existing.add(norm);
      this.hpCandidates.push({ path: p, name: this._name(p), thumb: '' });
      added += 1;
    });
    if (overflow) App.toast(t('composeHpMax105'), 'warning');
    if (!added) {
      if ((paths || []).length && !overflow) App.toast(t('composeNoNew'), 'info');
      return;
    }
    this._renderHpCandidates();
    this._updateHpUI();
    this._loadHpThumbs();
  },

  hpClear() {
    if (this._hpBusy) { App.toast(t('composeBusyTip'), 'warning'); return; }
    this.hpCandidates = [];
    this._renderHpCandidates();
    this._updateHpUI();
    const el = this._$('compose-hp-results');
    if (el) el.innerHTML = '';
  },

  hpSortName() {
    if (this._hpBusy || this.hpCandidates.length < 2) return;
    this.hpCandidates.sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }));
    this._renderHpCandidates();
    this._updateHpUI();
  },

  hpMove(idx, dir) {
    if (this._hpBusy) return;
    const j = idx + dir;
    if (idx < 0 || idx >= this.hpCandidates.length || j < 0 || j >= this.hpCandidates.length) return;
    const arr = this.hpCandidates;
    const tmp = arr[idx]; arr[idx] = arr[j]; arr[j] = tmp;
    this._renderHpCandidates();
    this._updateHpUI();
  },

  hpRemove(idx) {
    if (this._hpBusy) return;
    if (idx < 0 || idx >= this.hpCandidates.length) return;
    this.hpCandidates.splice(idx, 1);
    this._renderHpCandidates();
    this._updateHpUI();
  },

  _renderHpCandidates() {
    const wrap = this._$('compose-hp-candidates');
    if (!wrap) return;
    const n = this.hpCandidates.length;
    const cnt = this._$('compose-hp-cand-count');
    if (cnt) cnt.textContent = String(n);
    if (!n) {
      wrap.innerHTML = `<div class="compose-cand-empty"><i class="ph ph-camera-plus"></i> <span>${this._esc(t('composeHpCandEmpty'))}</span></div>`;
      return;
    }
    wrap.innerHTML = this.hpCandidates.map((c, i) => {
      const src = this._thumbSrc(c);
      return `<div class="compose-cand hp-cand" data-hi="${i}" title="${this._esc(c.path)}">
        <span class="pano-cand-order">${i + 1}</span>
        <span class="compose-cand-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : ''}<i class="ph ph-image"${src ? ' style="display:none"' : ''}></i></span>
        <span class="compose-cand-name">${this._esc(c.name)}</span>
        <span class="pano-cand-actions">
          <button type="button" class="pano-cand-btn" data-hact="up" ${i === 0 ? 'disabled' : ''} title="${this._esc(t('composePanoMoveUp'))}"><i class="ph ph-arrow-up"></i></button>
          <button type="button" class="pano-cand-btn" data-hact="down" ${i === n - 1 ? 'disabled' : ''} title="${this._esc(t('composePanoMoveDown'))}"><i class="ph ph-arrow-down"></i></button>
          <button type="button" class="pano-cand-btn" data-hact="remove" title="${this._esc(t('composePanoRemove'))}"><i class="ph ph-x"></i></button>
        </span>
      </div>`;
    }).join('');
  },

  async _loadHpThumbs() {
    if (this._hpThumbsLoading) return;
    const need = this.hpCandidates.filter(c => !c.thumb);
    if (!need.length) return;
    this._hpThumbsLoading = true;
    try {
      for (let i = 0; i < need.length; i += 40) {
        const batch = need.slice(i, i + 40);
        try {
          const r = await window.api.sendCommand('get_thumbnails', {
            paths: batch.map(c => c.path),
          });
          if (r && r.thumbs) {
            Object.entries(r.thumbs).forEach(([p, th]) => {
              const c = this.hpCandidates.find(x => x.path === p);
              if (c) c.thumb = th;
            });
          }
        } catch (_) { /* keep placeholder */ }
      }
    } finally {
      this._hpThumbsLoading = false;
    }
    this._renderHpCandidates();
  },

  _setHpProjection(mode) {
    const valid = ['auto', 'cylindrical', 'spherical', 'perspective'];
    this.hpProjection = valid.includes(mode) ? mode : 'auto';
    this._syncHpParamsUI();
  },

  _syncHpParamsUI() {
    document.querySelectorAll('#compose-hp-projections .compose-mode').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.hpmode === this.hpProjection);
    });
    const dest = this._$('compose-hp-dest');
    if (dest) dest.value = this._hpDest || '';
    const dg = this._$('compose-hp-deghost');
    const dgl = this._$('compose-hp-deghost-val');
    if (dgl && dg) dgl.textContent = (parseInt(dg.value, 10) || 0) + '%';
  },

  _hpBracketSize() {
    const el = this._$('compose-hp-bracket-size');
    return el ? (parseInt(el.value, 10) || 3) : 3;
  },

  _hpTileInfo() {
    const n = this.hpCandidates.length;
    const bs = this._hpBracketSize();
    const tiles = bs ? Math.floor(n / bs) : 0;
    const valid = n >= 4 && n % bs === 0 && tiles >= 2 && tiles <= 15;
    return { n, bs, tiles, valid };
  },

  _hpParams() {
    const g = id => this._$(id);
    const dgRaw = parseInt((g('compose-hp-deghost') || {}).value, 10);
    const deghostOn = g('compose-hp-deghost-chk') ? !!g('compose-hp-deghost-chk').checked : true;
    return {
      bracket_size: this._hpBracketSize(),
      align: g('compose-hp-align') ? !!g('compose-hp-align').checked : true,
      deghost: deghostOn ? (Number.isFinite(dgRaw) ? dgRaw : 50) : 0,
      projection: this.hpProjection || 'auto',
      auto_crop: g('compose-hp-autocrop') ? !!g('compose-hp-autocrop').checked : true,
      exposure_match: g('compose-hp-expmatch') ? !!g('compose-hp-expmatch').checked : true,
    };
  },

  _updateHpUI() {
    const info = this._hpTileInfo();
    const startBtn = this._$('compose-hp-start');
    if (startBtn) startBtn.disabled = this._hpBusy || !info.valid;
    const cancelBtn = this._$('compose-hp-cancel');
    if (cancelBtn) cancelBtn.classList.toggle('hidden', !this._hpBusy);
  },

  async hpStart() {
    if (this._hpBusy) return;
    const p = this._hpParams();
    const info = this._hpTileInfo();
    if (!info.valid) {
      App.toast(t('composeHpInvalid', { n: info.n, bs: p.bracket_size }), 'warning');
      return;
    }
    const ok = await Modal.showConfirm(
      t('composeStart'),
      t('composeHpConfirm', {
        tiles: info.tiles, each: p.bracket_size,
        dest: this._hpDest || t('composeDestDefault'),
      })
    );
    if (!ok) return;
    this._hpBusy = true;
    const resEl = this._$('compose-hp-results');
    if (resEl) resEl.innerHTML = '';
    const taskId = 'hdrpano-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
    this._hpActiveTask = taskId;
    const prog = this._$('compose-hp-progress');
    const fill = this._$('compose-hp-progress-fill');
    const ptext = this._$('compose-hp-progress-text');
    if (prog) prog.classList.remove('hidden');
    if (fill) fill.style.width = '0%';
    if (ptext) ptext.textContent = t('composeHpProgressTile', { i: 0, n: info.tiles });
    const act = (typeof Activity !== 'undefined')
      ? Activity.start({
        title: t('composeTitle') + ' · ' + t('composeTabHdrPano'),
        detail: t('composeHpConfirm', {
          tiles: info.tiles, each: p.bracket_size,
          dest: this._hpDest || t('composeDestDefault'),
        }),
        total: info.n, cancelable: true,
        onCancel: () => {
          window.api.sendCommand('cancel_batch_task', { task_id: taskId }).catch(() => {});
        },
      })
      : '';
    this._updateHpUI();
    try {
      const r = await window.api.sendCommand('merge_hdr_panorama', {
        paths: this._hpPaths(), bracket_size: p.bracket_size, align: p.align,
        deghost: p.deghost, projection: p.projection, auto_crop: p.auto_crop,
        exposure_match: p.exposure_match, dest_dir: this._hpDest || '',
        task_id: taskId,
      });
      if (!r || r.error) {
        const cancelled = r && (r.cancelled || String(r.error).toLowerCase().includes('cancel'));
        if (cancelled) {
          App.toast(t('composeDoneCancelled', { ok: 0, fail: 0 }), 'warning');
          if (act && typeof Activity !== 'undefined' && Activity.markCancelled) Activity.markCancelled(act);
          return;
        }
        throw new Error((r && r.error) || 'failed');
      }
      App.toast(t('composeHpDone', {
        tiles: r.tiles_count || info.tiles, w: r.width, h: r.height,
      }), 'success');
      if (act && typeof Activity !== 'undefined') {
        Activity.finish(act, { detail: `${r.width}×${r.height}` });
      }
      this._renderHpResults([r]);
    } catch (e) {
      const msg = String((e && e.message) || e);
      App.toast(t('composeHpFail') + msg, 'error');
      if (act && typeof Activity !== 'undefined') Activity.fail(act, msg);
    } finally {
      this._hpBusy = false;
      this._hpActiveTask = '';
      if (prog) prog.classList.add('hidden');
      this._updateHpUI();
    }
  },

  async hpCancel() {
    if (!this._hpBusy || !this._hpActiveTask) return;
    try {
      await window.api.sendCommand('cancel_batch_task', { task_id: this._hpActiveTask });
      const ptext = this._$('compose-hp-progress-text');
      if (ptext) ptext.textContent = t('composeCancelling');
    } catch (_) { /* ignore */ }
  },

  _onHpProgress(data) {
    if (!this._hpBusy) return;
    if (data.task_id && this._hpActiveTask && data.task_id !== this._hpActiveTask) return;
    const fill = this._$('compose-hp-progress-fill');
    const ptext = this._$('compose-hp-progress-text');
    const phase = String(data.phase || '');
    const done = Number(data.done) || 0;
    const total = Number(data.total) || 1;
    const info = this._hpTileInfo();
    let ratio = total > 0 ? Math.min(1, done / total) : 0;
    if (phase === 'encode' || phase === 'stitch_encode') ratio = 1;
    if (fill) fill.style.width = Math.round(ratio * 100) + '%';
    if (ptext) {
      if (phase === 'hdr') {
        ptext.textContent = t('composeHpProgressTile', { i: done, n: Math.max(total, info.tiles) }) +
          (data.message ? ' · ' + data.message : '');
      } else if (phase.startsWith('stitch_')) {
        const sub = phase.slice(7);
        ptext.textContent = t('composeHpProgressStitch', { phase: sub, done, total });
      } else if (phase === 'done') {
        ptext.textContent = t('composePanoPhaseDone');
      }
    }
  },

  _renderHpResults(results) {
    const el = this._$('compose-hp-results');
    if (!el) return;
    el.innerHTML = (results || []).map((r) => {
      const preview = r.path || '';
      const tiff = r.tiff_path || preview;
      const src = preview ? `local-image://x/?p=${encodeURIComponent(preview)}` : '';
      const warn = (r.warnings && r.warnings.length)
        ? `<div class="compose-result-warn">⚠ ${this._esc(r.warnings.join('；'))}</div>` : '';
      return `<div class="compose-result-item" data-preview="${this._esc(preview)}" data-reveal="${this._esc(tiff)}">
        <div class="compose-result-thumb">${src
          ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">`
          : '<i class="ph ph-camera-plus"></i>'}</div>
        <div class="compose-result-body">
          <div class="compose-result-title"><i class="ph ph-check-circle"></i> ${this._esc(t('composeHpResultTitle'))}
            <span class="badge">16-bit</span> <span class="badge">${r.width || '?'}×${r.height || '?'}</span>
            <span class="badge">${this._esc(t('composeHpTilesBadge', { n: r.tiles_count || 0 }))}</span></div>
          <div class="compose-result-path" title="${this._esc(tiff)}">${this._esc(tiff)}</div>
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
        const revealPath = item.dataset.reveal || path;
        const act = e.target.closest('[data-ract]');
        if (!act) return;
        if (act.dataset.ract === 'reveal') {
          window.api.showItemInFolder(revealPath);
        } else if (act.dataset.ract === 'edit') {
          if (typeof Workbench !== 'undefined') {
            Workbench.addPhotos([{ path, name: this._name(path), ext: (path.split('.').pop() || '').toLowerCase(), thumb: '' }],
              { source: 'hdrpano', active: path, selectAdded: true });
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
