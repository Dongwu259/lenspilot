/**
 * catalog.js — DAM 目录资产管理（0.10.0）
 *
 * 独立“目录”页：导入文件夹 → catalog.db 索引 → 文件夹树 / 收藏夹 /
 * 智能收藏 / 关键词 / 个人星级 / 色标 / 旗标 / 搜索。
 * 元数据改动走 catalog_set_meta 合并写回 XMP（保留 crs:）。
 * 不删除、不移动任何照片文件。
 */

const Catalog = {
  roots: [],
  folders: [],
  keywords: [],
  collections: [],
  smart: [],
  rootId: null,
  folder: '',
  collectionId: null,
  smartId: null,
  keywordFilter: '',
  query: '',
  ratingMin: '',
  labelFilter: '',
  flagFilter: '',
  aiFilter: '',
  sort: 'date',
  desc: true,
  includeOffline: false,
  items: [],
  total: 0,
  offset: 0,
  limit: 200,
  selected: new Set(),
  lastIndex: -1,
  _inited: false,
  _loading: false,
  _reqSeq: 0,
  _importing: false,
  _thumbBusy: false,
  _thumbCache: new Map(),   // path -> 缩略图缓存文件；离开页面再回来不丢
  _dirty: false,            // 后台导入/删改后，下次进入目录页需要重拉列表
  _entered: false,

  // ── 基础 ──────────────────────────────────────────────────────────────

  _$(id) { return document.getElementById(id); },

  _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  },

  _fmtDate(ts) {
    if (!ts) return '—';
    try {
      return new Date(Number(ts) * 1000).toLocaleDateString();
    } catch (_) { return '—'; }
  },

  _labelI18n(label) {
    const map = { Red: 'catLabelRed', Yellow: 'catLabelYellow', Green: 'catLabelGreen',
      Blue: 'catLabelBlue', Purple: 'catLabelPurple' };
    return t(map[label] || '');
  },

  init() {
    if (this._inited) return;
    this._inited = true;
    const $ = id => this._$(id);

    $('cat-add-root').addEventListener('click', () => this.addRoot());
    $('cat-rescan').addEventListener('click', () => this.rescanRoot(this.rootId));
    $('cat-cancel-import').addEventListener('click', () => this.cancelImport());
    $('cat-export').addEventListener('click', () => this.exportSelected());
    $('cat-workbench').addEventListener('click', () => this.sendToWorkbench());
    $('cat-cull').addEventListener('click', () => this.sendToCull());
    $('cat-bulk-delete').addEventListener('click', () => this.deleteSelected());
    this._buildContextMenu();
    $('cat-new-collection').addEventListener('click', () => this.createCollection());
    $('cat-new-smart').addEventListener('click', () => this.saveSmart());
    $('cat-empty-add').addEventListener('click', () => this.addRoot());
    $('cat-load-more-btn').addEventListener('click', () => this.loadPhotos(false));
    $('cat-open-editor').addEventListener('click', () => {
      const item = this._singleItem();
      if (item) this._openEditorFor(item);
    });
    $('cat-sync-xmp').addEventListener('click', () => this._syncFromXmp());
    $('cat-bulk-collection').addEventListener('click', () => this.addBulkToCollection());

    let timer = null;
    $('cat-search').addEventListener('input', (e) => {
      this.query = e.target.value.trim();
      clearTimeout(timer);
      timer = setTimeout(() => this.loadPhotos(true), 280);
    });
    $('cat-filter-rating').addEventListener('change', (e) => {
      this.ratingMin = e.target.value; this.loadPhotos(true);
    });
    $('cat-filter-label').addEventListener('change', (e) => {
      this.labelFilter = e.target.value; this.loadPhotos(true);
    });
    $('cat-filter-flag').addEventListener('change', (e) => {
      this.flagFilter = e.target.value; this.loadPhotos(true);
    });
    $('cat-filter-ai').addEventListener('change', (e) => {
      this.aiFilter = e.target.value; this.loadPhotos(true);
    });
    $('cat-sort').addEventListener('change', (e) => {
      this.sort = e.target.value;
      this.desc = ['date', 'imported', 'rating', 'ai'].includes(this.sort);
      this.loadPhotos(true);
    });
    $('cat-show-offline').addEventListener('change', (e) => {
      this.includeOffline = e.target.checked; this.loadPhotos(true);
    });
    $('cat-stack').addEventListener('change', (e) => {
      this.stacked = e.target.checked; this.loadPhotos(true);
    });
    $('cat-batch-tone').addEventListener('click', () => this.batchAiTone());

    // 侧栏 delegation（root 操作 / 收藏夹 / 智能收藏 / 关键词 / 文件夹）
    $('cat-root-list').addEventListener('click', (e) => this._onSideClick(e, 'root'));
    $('cat-collection-list').addEventListener('click', (e) => this._onSideClick(e, 'collection'));
    $('cat-smart-list').addEventListener('click', (e) => this._onSideClick(e, 'smart'));
    $('cat-keyword-list').addEventListener('click', (e) => this._onSideClick(e, 'keyword'));

    // 网格
    const grid = $('cat-grid');
    grid.addEventListener('click', (e) => this._onGridClick(e));
    grid.addEventListener('dblclick', (e) => {
      const card = e.target.closest('.cat-card');
      if (!card) return;
      const item = this.items[Number(card.dataset.index)];
      if (item) this._openEditorFor(item);
    });
    grid.addEventListener('contextmenu', (e) => this._showContextMenu(e));
    const wrap = $('cat-grid-wrap');
    wrap.addEventListener('scroll', () => {
      this._hideContextMenu();
      if (wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 120) {
        if (!this._loading && this.items.length < this.total) this.loadPhotos(false);
      }
    });

    // 检查器
    $('cat-kw-input').addEventListener('keydown', (e) => this._onKeywordInput(e, false));
    $('cat-bulk-kw-input').addEventListener('keydown', (e) => this._onKeywordInput(e, true));
    // 0.14.0 元数据（标题/说明/作者/版权/地点）
    ['title', 'caption', 'creator', 'copyright', 'location'].forEach(k => {
      const el = $(`cat-meta-${k}`);
      if (el) el.addEventListener('change', () => this._onMetaChange());
    });
    $('cat-bulk-meta-apply')?.addEventListener('click', () => this._bulkMetaApply());

    // 键盘：目录页内打星/旗标/色标/打开
    document.addEventListener('keydown', (e) => this._onKey(e));

    // 导入进度事件
    window.api.onPythonEvent((name, data) => this.handleEvent(name, data));
  },

  _loadState() {
    let s = {};
    try { s = (App.loadPrefs().catalog) || {}; } catch (_) {}
    this.rootId = s.rootId != null ? s.rootId : null;
    this.folder = s.folder || '';
    this.collectionId = s.collectionId || null;
    this.smartId = s.smartId || null;
    this.keywordFilter = s.keyword || '';
    this.sort = s.sort || 'date';
    this.desc = s.desc !== undefined ? !!s.desc : true;
    this.includeOffline = !!s.includeOffline;
    this.query = '';
    this.ratingMin = s.ratingMin || '';
    this.labelFilter = s.label || '';
    this.flagFilter = s.flag || '';
    this.aiFilter = s.ai || '';
    this.stacked = s.stacked !== undefined ? !!s.stacked : true;
  },

  _saveState() {
    try {
      App.savePrefs({ catalog: {
        rootId: this.rootId, folder: this.folder, collectionId: this.collectionId,
        smartId: this.smartId, keyword: this.keywordFilter, sort: this.sort,
        desc: this.desc, includeOffline: this.includeOffline,
        ratingMin: this.ratingMin, label: this.labelFilter, flag: this.flagFilter,
        ai: this.aiFilter, stacked: this.stacked,
      }});
    } catch (_) {}
  },

  onPageEnter() {
    if (!this._inited) this.init();
    if (!this._stateLoaded) { this._loadState(); this._stateLoaded = true; }
    this._syncControls();
    if (this._importing) return;   // 导入中切回页面：保留进度条，完成后由事件刷新
    if (!this._entered) {
      this._entered = true;
      this.refreshAll();
      return;
    }
    // 再进页面：保留网格/选择/缩略图/滚动位置，只刷新侧栏；数据变过才重拉
    this.loadRoots();
    this.loadCollections();
    this.loadSmart();
    this.loadKeywords();
    if (this._dirty) {
      this._dirty = false;
      this.loadPhotos(true);
    } else {
      const wrap = this._$('cat-grid-wrap');
      const st = wrap ? wrap.scrollTop : 0;
      this._renderGrid();
      this._renderSelection();
      if (wrap) wrap.scrollTop = st;
    }
  },

  _syncControls() {
    const $ = id => this._$(id);
    if ($('cat-search')) $('cat-search').value = this.query || '';
    if ($('cat-filter-rating')) $('cat-filter-rating').value = this.ratingMin || '';
    if ($('cat-filter-label')) $('cat-filter-label').value = this.labelFilter || '';
    if ($('cat-filter-flag')) $('cat-filter-flag').value = this.flagFilter || '';
    if ($('cat-filter-ai')) $('cat-filter-ai').value = this.aiFilter || '';
    if ($('cat-sort')) $('cat-sort').value = this.sort || 'date';
    if ($('cat-show-offline')) $('cat-show-offline').checked = !!this.includeOffline;
    if ($('cat-stack')) $('cat-stack').checked = !!this.stacked;
  },

  async refreshAll() {
    await this.loadRoots();
    await Promise.all([this.loadCollections(), this.loadSmart()]);
    this.loadFolders();
    this.loadKeywords();
    this.loadPhotos(true);
  },

  // ── 数据加载 ──────────────────────────────────────────────────────────

  async loadRoots() {
    try {
      const r = await window.api.sendCommand('catalog_roots', {});
      this.roots = r.roots || [];
      if (this.rootId && !this.roots.some(x => x.id === this.rootId)) this.rootId = null;
      this._renderRoots();
      this._$('cat-rescan').disabled = !this.rootId;
    } catch (e) { App.toast(t('catLoadFailed') + ': ' + e.message, 'error'); }
  },

  async loadFolders() {
    if (!this.rootId || this.smartId) { this.folders = []; this._renderFolders(); return; }
    try {
      const r = await window.api.sendCommand('catalog_folders', { root_id: this.rootId });
      this.folders = r.folders || [];
      this._renderFolders();
    } catch (_) { this.folders = []; this._renderFolders(); }
  },

  async loadKeywords() {
    try {
      const r = await window.api.sendCommand('catalog_keywords',
        this.rootId && !this.smartId ? { root_id: this.rootId } : {});
      this.keywords = r.keywords || [];
      this._renderKeywords();
    } catch (_) {}
  },

  async loadCollections() {
    try {
      const r = await window.api.sendCommand('catalog_collections', {});
      this.collections = r.collections || [];
      this._renderCollections();
    } catch (_) {}
  },

  async loadSmart() {
    try {
      const r = await window.api.sendCommand('catalog_smart_collections', {});
      this.smart = r.smart_collections || [];
      this._renderSmart();
    } catch (_) {}
  },

  async loadPhotos(reset) {
    if (!reset && this._loading) return;
    const seq = ++this._reqSeq;
    this._loading = true;
    if (reset) {
      this.offset = 0;
      this.items = [];
      this.selected.clear();
      this.lastIndex = -1;
    }
    const offset = this.offset;
    try {
      const params = { limit: this.limit, offset,
        sort: this.sort, desc: this.desc, include_offline: !!this.includeOffline,
        stacked: !!this.stacked };
      if (this.smartId) {
        params.smart_collection_id = this.smartId;
      } else {
        if (this.rootId) params.root_id = this.rootId;
        if (this.folder) params.folder = this.folder;
        if (this.collectionId) params.collection_id = this.collectionId;
        if (this.keywordFilter) params.keyword = this.keywordFilter;
      }
      if (this.query) params.query = this.query;
      if (this.ratingMin) params.rating_min = Number(this.ratingMin);
      if (this.labelFilter) params.label = this.labelFilter;
      if (this.flagFilter) params.flag = this.flagFilter;
      if (this.aiFilter === 'scored' || this.aiFilter === 'unscored') {
        params.ai_state = this.aiFilter;
      } else if (this.aiFilter === 'pick' || this.aiFilter === 'reject') {
        params.ai_keep = this.aiFilter;
      }
      const r = await window.api.sendCommand('catalog_photos', params);
      if (seq !== this._reqSeq) return;
      this.total = r.total || 0;
      const items = r.items || [];
      this.items = reset ? items : this.items.concat(items);
      this.offset = offset + items.length;
      this._dirty = false;
      this._renderGrid();
      this._renderSelection();
      this._saveState();
    } catch (e) {
      if (seq === this._reqSeq) App.toast(t('catLoadFailed') + ': ' + e.message, 'error');
    } finally {
      if (seq === this._reqSeq) this._loading = false;
    }
  },

  // ── 侧栏渲染 ──────────────────────────────────────────────────────────

  _renderRoots() {
    const el = this._$('cat-root-list');
    if (!el) return;
    const rescan = this._$('cat-rescan');
    if (rescan) rescan.disabled = !this.rootId || this._importing;
    if (!this.roots.length) {
      el.innerHTML = `<div class="cat-side-empty">${t('catNoRoots')}</div>`;
      return;
    }
    const totalAll = this.roots.reduce((n, r) => n + (r.online_count || 0), 0);
    let html = `<div class="cat-side-row ${!this.rootId && !this.smartId && !this.collectionId ? 'active' : ''}" data-act="all">
      <i class="ph ph-folders"></i><span class="cat-side-name">${t('catAllPhotos')}</span>
      <span class="cat-side-count">${totalAll}</span></div>`;
    for (const r of this.roots) {
      const active = this.rootId === r.id && !this.smartId && !this.collectionId;
      html += `<div class="cat-root-block">
        <div class="cat-side-row cat-root-row ${active ? 'active' : ''}" data-act="root" data-id="${r.id}" title="${this._esc(r.path)}">
          <i class="ph ${r.online ? 'ph-folder-simple' : 'ph-warning-circle'} ${r.online ? '' : 'cat-offline-icon'}"></i>
          <span class="cat-side-name">${this._esc(r.name)}</span>
          <span class="cat-side-count">${r.online_count || 0}</span>
          <span class="cat-root-actions">
            <button class="cat-mini-btn" data-act="rescan" data-id="${r.id}" title="${t('catRescan')}"><i class="ph ph-arrows-clockwise"></i></button>
            <button class="cat-mini-btn" data-act="relink" data-id="${r.id}" title="${t('catRelink')}"><i class="ph ph-link"></i></button>
            <button class="cat-mini-btn cat-danger" data-act="remove" data-id="${r.id}" title="${t('catRemoveRoot')}"><i class="ph ph-trash"></i></button>
          </span>
        </div>`;
      if (active) html += `<div class="cat-folder-list">${this._folderHtml()}</div>`;
      html += `</div>`;
    }
    el.innerHTML = html;
    this._syncToolbar();
  },

  _folderHtml() {
    if (!this.folders.length) return '';
    const nodes = new Map();
    for (const f of this.folders) {
      if (!f.rel_dir) continue;
      const parts = f.rel_dir.split('/');
      let acc = '';
      parts.forEach((p, i) => {
        acc = i ? `${acc}/${p}` : p;
        if (!nodes.has(acc)) nodes.set(acc, { path: acc, depth: i, count: 0 });
        nodes.get(acc).count += f.count || 0;
      });
    }
    const list = [...nodes.values()].sort((a, b) => a.path.localeCompare(b.path));
    return list.map(n => `<div class="cat-side-row cat-folder-row ${this.folder === n.path ? 'active' : ''}"
      data-act="folder" data-path="${this._esc(n.path)}" style="padding-left:${10 + n.depth * 14}px" title="${this._esc(n.path)}">
      <i class="ph ph-caret-right"></i><span class="cat-side-name">${this._esc(n.path.split('/').pop())}</span>
      <span class="cat-side-count">${n.count}</span></div>`).join('');
  },

  _renderFolders() { this._renderRoots(); },

  _renderCollections() {
    const el = this._$('cat-collection-list');
    if (!el) return;
    if (!this.collections.length) {
      el.innerHTML = `<div class="cat-side-empty">${t('catNoCollections')}</div>`;
      return;
    }
    el.innerHTML = this.collections.map(c => `
      <div class="cat-side-row ${this.collectionId === c.id ? 'active' : ''}" data-act="collection" data-id="${c.id}" title="${this._esc(c.name)}">
        <i class="ph ph-folder-simple"></i><span class="cat-side-name">${this._esc(c.name)}</span>
        <span class="cat-side-count">${c.count || 0}</span>
        <button class="cat-mini-btn cat-danger" data-act="del-collection" data-id="${c.id}" title="${t('catDelete')}"><i class="ph ph-x"></i></button>
      </div>`).join('');
  },

  _renderSmart() {
    const el = this._$('cat-smart-list');
    if (!el) return;
    if (!this.smart.length) {
      el.innerHTML = `<div class="cat-side-empty">${t('catNoSmart')}</div>`;
      return;
    }
    el.innerHTML = this.smart.map(s => `
      <div class="cat-side-row ${this.smartId === s.id ? 'active' : ''}" data-act="smart" data-id="${s.id}" title="${this._esc(s.name)}">
        <i class="ph ph-funnel"></i><span class="cat-side-name">${this._esc(s.name)}</span>
        <button class="cat-mini-btn cat-danger" data-act="del-smart" data-id="${s.id}" title="${t('catDelete')}"><i class="ph ph-x"></i></button>
      </div>`).join('');
  },

  _renderKeywords() {
    const el = this._$('cat-keyword-list');
    if (!el) return;
    if (!this.keywords.length) {
      el.innerHTML = `<div class="cat-side-empty">${t('catNoKeywords')}</div>`;
      return;
    }
    // 层级关键词树：DB 存全路径（父|子），前端按 | 拆分缩进；父级计数含后代
    const root = { children: {} };
    this.keywords.slice(0, 200).forEach(k => {
      const parts = String(k.name || '').split('|');
      let cur = root;
      parts.forEach((part, idx) => {
        if (!part) return;
        if (!cur.children[part]) {
          cur.children[part] = {
            path: parts.slice(0, idx + 1).join('|'),
            label: part, count: 0, children: {},
          };
        }
        cur = cur.children[part];
        if (idx === parts.length - 1) cur.count += Number(k.count) || 0;
      });
    });
    const sumCount = (n) => n.count + Object.values(n.children)
      .reduce((s, c) => s + sumCount(c), 0);
    const rows = [];
    const walk = (node, depth) => {
      Object.values(node.children)
        .sort((a, b) => a.label.localeCompare(b.label))
        .forEach(n => {
          const active = this.keywordFilter.toLowerCase() === n.path.toLowerCase();
          const hasKids = Object.keys(n.children).length > 0;
          rows.push(`<div class="cat-side-row cat-kw-row ${active ? 'active' : ''}"
            data-act="keyword" data-name="${this._esc(n.path)}" title="${this._esc(n.path)}"
            style="padding-left:${10 + depth * 14}px">
            <i class="ph ${hasKids ? 'ph-folders' : 'ph-tag'}"></i>
            <span class="cat-side-name">${this._esc(n.label)}</span>
            <span class="cat-kw-count">${sumCount(n)}</span></div>`);
          walk(n, depth + 1);
        });
    };
    walk(root, 0);
    el.innerHTML = rows.join('') || `<div class="cat-side-empty">${t('catNoKeywords')}</div>`;
  },

  _onSideClick(e, kind) {
    const el = e.target.closest('[data-act]');
    if (!el) return;
    const act = el.dataset.act;
    if (act === 'rescan') { e.stopPropagation(); this.rescanRoot(Number(el.dataset.id)); return; }
    if (act === 'relink') { e.stopPropagation(); this.relinkRoot(Number(el.dataset.id)); return; }
    if (act === 'remove') { e.stopPropagation(); this.removeRoot(Number(el.dataset.id)); return; }
    if (act === 'del-collection') { e.stopPropagation(); this.deleteCollection(Number(el.dataset.id)); return; }
    if (act === 'del-smart') { e.stopPropagation(); this.deleteSmart(Number(el.dataset.id)); return; }
    if (kind === 'root') {
      if (act === 'all') {
        this.rootId = null; this.folder = ''; this.collectionId = null;
        this.smartId = null; this.keywordFilter = '';
        this._renderRoots(); this._renderCollections(); this._renderSmart();
        this.loadFolders(); this.loadKeywords(); this.loadPhotos(true);
      } else if (act === 'root') {
        this.rootId = Number(el.dataset.id); this.folder = '';
        this.collectionId = null; this.smartId = null; this.keywordFilter = '';
        this._renderRoots(); this._renderCollections(); this._renderSmart();
        this.loadFolders(); this.loadKeywords(); this.loadPhotos(true);
      } else if (act === 'folder') {
        this.folder = el.dataset.path || '';
        this.collectionId = null; this.smartId = null;
        this._renderRoots();
        this.loadPhotos(true);
      }
    } else if (kind === 'collection') {
      this.collectionId = Number(el.dataset.id);
      this.smartId = null;
      this.rootId = null;
      this.folder = '';
      this._renderRoots();
      this.loadKeywords();
      this.loadPhotos(true);
    } else if (kind === 'smart') {
      this.smartId = Number(el.dataset.id);
      this.collectionId = null;
      this.rootId = null;
      this.folder = '';
      this.keywordFilter = '';
      this._renderRoots();
      this.loadKeywords();
      this.loadPhotos(true);
    } else if (kind === 'keyword' && act === 'keyword') {
      const name = el.dataset.name || '';
      this.keywordFilter = this.keywordFilter.toLowerCase() === name.toLowerCase() ? '' : name;
      this._renderKeywords();
      this.loadPhotos(true);
    }
    this._saveState();
  },

  // ── 网格 ──────────────────────────────────────────────────────────────

  _renderGrid() {
    const grid = this._$('cat-grid');
    const empty = this._$('cat-empty');
    const more = this._$('cat-load-more');
    const count = this._$('cat-count');
    if (count) count.textContent = this.total;
    if (more) more.classList.toggle('hidden', this.items.length >= this.total || !this.items.length);
    if (!this.items.length) {
      grid.innerHTML = '';
      empty.classList.remove('hidden');
      const txt = this._$('cat-empty-text');
      if (txt) txt.textContent = this.roots.length ? t('catNoMatch') : t('catEmpty');
      return;
    }
    empty.classList.add('hidden');
    for (const it of this.items) {
      if (!it.thumb && this._thumbCache.has(it.path)) it.thumb = this._thumbCache.get(it.path);
    }
    grid.innerHTML = this.items.map((it, i) => this._cardHtml(it, i)).join('');
    this._loadThumbs();
  },

  _thumbUrl(item, thumb) {
    const v = item && item._tv ? `&v=${item._tv}` : '';
    return `local-image://x/?p=${encodeURIComponent(thumb || (item && item.thumb) || '')}${v}`;
  },

  _cardHtml(it, i) {
    const stars = Number(it.rating) || 0;
    const selected = this.selected.has(it.id);
    const thumb = it.thumb
      ? `<img src="${this._thumbUrl(it)}" loading="lazy" alt="">`
      : `<i class="ph ${it.is_raw ? 'ph-film-strip' : 'ph-image'} cat-card-icon"></i>`;
    const flagIcon = it.flag === 1 ? '<span class="cat-flag cat-flag-pick"><i class="ph ph-check"></i></span>'
      : it.flag === -1 ? '<span class="cat-flag cat-flag-reject"><i class="ph ph-x"></i></span>' : '';
    const labelDot = it.label
      ? `<span class="cat-label-dot" data-label="${this._esc(it.label)}" title="${this._esc(this._labelI18n(it.label))}"></span>` : '';
    const stack = Number(it.stack_count) > 1
      ? `<span class="cat-card-stack" title="${this._esc(t('catStackHint', { n: it.stack_count }))}">
          <i class="ph ph-stack"></i>${it.stack_count}</span>` : '';
    const aiScore = it.ai_score != null ? Number(it.ai_score) : null;
    const aiBadge = aiScore != null
      ? `<span class="cat-card-ai ${this._aiClass(aiScore)} ${it.ai_keep === 1 ? 'ai-pick' : it.ai_keep === -1 ? 'ai-reject' : ''}"
          title="${t('catAiScore')}: ${aiScore.toFixed(1)}${it.ai_keep === 1 ? ' · ' + t('catAiPick') : it.ai_keep === -1 ? ' · ' + t('catAiReject') : ''}">
          ${aiScore.toFixed(1)}${it.ai_keep === 1 ? ' ✓' : it.ai_keep === -1 ? ' ✕' : ''}</span>` : '';
    return `<div class="cat-card ${selected ? 'selected' : ''} ${it.online ? '' : 'offline'}" data-index="${i}" data-id="${it.id}">
      <div class="cat-card-thumb">
        ${thumb}
        ${stack}
        ${stars ? `<span class="cat-card-stars">${'★'.repeat(stars)}</span>` : ''}
        ${labelDot}
        ${flagIcon}
        ${aiBadge}
        ${it.online ? '' : `<span class="cat-offline-badge">${t('catOffline')}</span>`}
      </div>
      <div class="cat-card-name" title="${this._esc(it.name)}">${this._esc(it.name)}</div>
    </div>`;
  },

  _onGridClick(e) {
    const card = e.target.closest('.cat-card');
    if (!card) return;
    const idx = Number(card.dataset.index);
    const item = this.items[idx];
    if (!item) return;
    if (e.shiftKey && this.lastIndex >= 0) {
      const [a, b] = [this.lastIndex, idx].sort((x, y) => x - y);
      for (let i = a; i <= b; i++) this.selected.add(this.items[i].id);
    } else if (e.ctrlKey || e.metaKey) {
      if (this.selected.has(item.id)) this.selected.delete(item.id);
      else this.selected.add(item.id);
    } else {
      this.selected.clear();
      this.selected.add(item.id);
    }
    this.lastIndex = idx;
    this._syncSelection();
  },

  _syncSelection() {
    document.querySelectorAll('#cat-grid .cat-card').forEach(card => {
      card.classList.toggle('selected', this.selected.has(Number(card.dataset.id)));
    });
    this._renderSelection();
    this._syncToolbar();
  },

  async _loadThumbs() {
    if (this._thumbBusy) return;
    this._thumbBusy = true;
    try {
      while (true) {
        const batch = this.items.filter(it => it.online && !it.thumb && !it._thumbTried).slice(0, 24);
        if (!batch.length) break;
        batch.forEach(it => { it._thumbTried = true; });
        try {
          const r = await window.api.sendCommand('get_thumbnails',
            { paths: batch.map(it => it.path) });
          const thumbs = (r && r.thumbs) || {};
          for (const it of batch) {
            if (thumbs[it.path]) {
              it.thumb = thumbs[it.path];
              this._thumbCache.set(it.path, it.thumb);
              this._paintThumb(it.id, it.thumb, it);
            }
          }
        } catch (_) { break; }
      }
    } finally {
      this._thumbBusy = false;
    }
  },

  _aiClass(score) {
    if (score >= 8) return 'ai-high';
    if (score >= 6.5) return 'ai-mid';
    return 'ai-low';
  },

  _paintThumb(id, thumb, item) {
    const card = document.querySelector(`#cat-grid .cat-card[data-id="${id}"] .cat-card-thumb`);
    if (!card) return;
    const old = card.querySelector('img, .cat-card-icon');
    const img = document.createElement('img');
    img.src = this._thumbUrl(item, thumb);
    img.loading = 'lazy';
    img.alt = '';
    if (old) old.replaceWith(img); else card.prepend(img);
  },

  // ── 选择与检查器 ──────────────────────────────────────────────────────

  _selectedItems() {
    return this.items.filter(it => this.selected.has(it.id));
  },

  _singleItem() {
    const sel = this._selectedItems();
    return sel.length === 1 ? sel[0] : null;
  },

  _renderSelection() {
    this._syncToolbar();
    const empty = this._$('cat-insp-empty');
    const content = this._$('cat-insp-content');
    const bulk = this._$('cat-bulk');
    const sel = this._selectedItems();
    if (!sel.length) {
      empty.classList.remove('hidden');
      content.classList.add('hidden');
      bulk.classList.add('hidden');
      return;
    }
    empty.classList.add('hidden');
    if (sel.length > 1) {
      content.classList.add('hidden');
      bulk.classList.remove('hidden');
      this._$('cat-bulk-title').textContent = t('catSelectedN', { n: sel.length });
      this._renderStars(this._$('cat-bulk-stars'), 0, (n) => this._applyMeta({ rating: n, flag: 0 }));
      this._renderLabels(this._$('cat-bulk-labels'), '', (v) => this._applyMeta({ label: v }));
      this._renderFlags(this._$('cat-bulk-flags'), 0, (v) => this._applyMeta({ flag: v }));
      ['title', 'caption', 'creator', 'copyright', 'location'].forEach(k => {
        const el = this._$(`cat-meta-${k}`);
        if (el && document.activeElement !== el) el.value = '';
      });
      return;
    }
    bulk.classList.add('hidden');
    content.classList.remove('hidden');
    const it = sel[0];
    this._$('cat-insp-name').textContent = it.name;
    this._$('cat-insp-path').textContent = it.path;
    ['title', 'caption', 'creator', 'copyright', 'location'].forEach(k => {
      const el = this._$(`cat-meta-${k}`);
      if (el && document.activeElement !== el) el.value = it[k] || '';
    });
    const img = this._$('cat-insp-thumb');
    if (it.thumb) img.src = this._thumbUrl(it);
    else {
      img.removeAttribute('src');
      window.api.sendCommand('get_thumbnail', { path: it.path }).then(r => {
        if (r && r.thumb_path) {
          it.thumb = r.thumb_path;
          img.src = this._thumbUrl(it);
        }
      }).catch(() => {});
    }
    const badge = this._$('cat-insp-badge');
    badge.textContent = t('catOffline');
    badge.classList.toggle('hidden', !!it.online);
    this._renderStars(this._$('cat-insp-stars'), it.rating || 0,
      (n) => this._applyMeta({ rating: n, flag: 0 }));
    this._renderLabels(this._$('cat-insp-labels'), it.label || '',
      (v) => this._applyMeta({ label: v }));
    this._renderFlags(this._$('cat-insp-flags'), it.flag || 0,
      (v) => this._applyMeta({ flag: v }));
    this._renderKeywordChips(it);
    this._renderExif(it);
    this._renderInspectorCollections(it);
    this._renderStackBlock(it);
  },

  // 堆叠成员：同 stem 的 RAW+JPEG 只在网格里显示主图，这里给出全部成员
  _renderStackBlock(it) {
    const el = this._$('cat-insp-stack');
    if (!el) return;
    if (!(Number(it.stack_count) > 1)) {
      el.classList.add('hidden');
      el.innerHTML = '';
      return;
    }
    el.classList.remove('hidden');
    const members = it._stack || [];
    if (!members.length) {
      el.innerHTML = `<div class="cat-insp-label">${t('catStackMembers', { n: it.stack_count })}</div>
        <div class="cat-stack-chips"><span class="cat-stack-loading">…</span></div>`;
      window.api.sendCommand('catalog_photo', { photo_id: it.id }).then(r => {
        if (r && r.photo && r.photo.stack) {
          it._stack = r.photo.stack;
          if (this._singleItem() === it) this._renderStackBlock(it);
        }
      }).catch(() => {});
      return;
    }
    el.innerHTML = `<div class="cat-insp-label">${t('catStackMembers', { n: members.length })}
        <span class="cat-stack-hint">${t('catStackOpenHint')}</span></div>
      <div class="cat-stack-chips">${members.map(m => `
        <button class="cat-stack-chip ${m.id === it.id ? 'active' : ''}" data-id="${m.id}"
          title="${this._esc(m.path)}">
          <i class="ph ${m.is_raw ? 'ph-film-strip' : 'ph-image'}"></i>
          ${this._esc(String(m.ext || '').replace('.', '').toUpperCase())}
        </button>`).join('')}</div>`;
    el.querySelectorAll('.cat-stack-chip').forEach(btn => {
      btn.addEventListener('click', () => {
        const mid = Number(btn.dataset.id);
        if (mid === Number(it.id)) return;
        const m = members.find(x => Number(x.id) === mid);
        if (m) this._openEditorFor(it, m.path, [m.path]);
      });
    });
  },

  // ── 流程衔接 / 文件操作 ─────────────────────────────────────────────

  _currentFolderPath() {
    if (!this.rootId || this.smartId || this.collectionId) return '';
    const root = this.roots.find(r => r.id === this.rootId);
    if (!root || !root.path) return '';
    if (!this.folder) return root.path;
    const sep = root.path.includes('\\') ? '\\' : '/';
    const base = root.path.replace(/[\\/]+$/, '');
    return base + sep + this.folder.replace(/\//g, sep);
  },

  _syncToolbar() {
    const has = this.selected.size > 0;
    const exp = this._$('cat-export');
    const wb = this._$('cat-workbench');
    const tone = this._$('cat-batch-tone');
    if (exp) exp.disabled = !has;
    if (wb) wb.disabled = !has;
    if (tone) tone.disabled = !has || !!this._toneAct;
    const cull = this._$('cat-cull');
    if (cull) cull.disabled = !this._currentFolderPath();
  },

  exportSelected() {
    const paths = this._selectedItems().map(it => it.path);
    if (!paths.length) return;
    if (typeof BatchExport !== 'undefined' && BatchExport.open) BatchExport.open(paths);
    else App.toast(t('catExportUnavailable'), 'warning');
  },

  sendToWorkbench() {
    const items = this._selectedItems();
    if (!items.length) return;
    if (typeof Workbench === 'undefined') return;
    Workbench.setPhotos(items.map(it => ({
      path: it.path, name: it.name, thumb: it.thumb || '',
      ext: (it.ext || '').replace('.', ''), source: 'catalog',
    })), { source: 'catalog', selection: items.map(it => it.path) });
    App.setPage('photo-edit');
  },

  /**
   * 0.12.0：从目录打开编辑器时，把目录当前列表与选中集一并带入工作台，
   * 避免 filmstrip 是旧批次、批量作用域停留在上一批选择。
   */
  _openEditorFor(item, targetPath, selectionPaths) {
    if (!item && !targetPath) return;
    const target = targetPath || item.path;
    if (!target || typeof PhotoEdit === 'undefined') return;
    const picked = selectionPaths || this._selectedItems().map(it => it.path);
    const sel = (picked && picked.length) ? picked.slice() : [target];
    if (!sel.includes(target)) sel.push(target);
    let list = (this.items || []).map(it => ({
      path: it.path,
      name: it.name || (it.path || '').split(/[\\/]/).pop(),
      ext: (it.ext || '').replace('.', ''),
      thumb: it.thumb || '',
      source: 'catalog',
    }));
    if (!list.some(x => x.path === target)) {
      const name = target.split(/[\\/]/).pop() || target;
      list = [{ path: target, name, ext: (name.split('.').pop() || '').toLowerCase(), thumb: '', source: 'catalog' }, ...list];
    }
    if (typeof Workbench !== 'undefined') {
      Workbench.setPhotos(list, { source: 'catalog', active: target, selection: sel });
    }
    const index = Math.max(0, list.findIndex(x => x.path === target));
    PhotoEdit.open(target, { fileList: list, index });
  },

  sendToCull() {
    const folder = this._currentFolderPath();
    if (!folder) { App.toast(t('catNeedFolder'), 'warning'); return; }
    App.setPage('photo-select');
    if (typeof PhotoSelect !== 'undefined' && PhotoSelect.openFolder) {
      PhotoSelect.openFolder(folder);
    }
  },

  _selectedPaths() { return this._selectedItems().map(it => it.path); },

  // ── 整批 AI 定调：目录里选中 → 逐张预测参数 → 写 edits + 刷新缩略图 ──
  async batchAiTone() {
    const items = this._selectedItems();
    if (!items.length) return;
    const paths = items.map(it => it.path);
    const ok = await Modal.showConfirm(t('catBatchTone'), t('catBatchToneConfirm', { n: paths.length }));
    if (!ok) return;
    const previous = {};
    const taskId = 'cattone-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    const act = (typeof Activity !== 'undefined')
      ? Activity.start({
        title: t('catBatchTone'),
        detail: t('catBatchToneProgress', { done: 0, total: paths.length }),
        total: paths.length, cancelable: true,
        onCancel: () => {
          window.api.sendCommand('cancel_batch_task', { task_id: taskId }).catch(() => {});
        },
      }) : '';
    this._toneAct = act;
    try {
      await Promise.all(paths.map(async p => {
        try {
          const r = await window.api.sendCommand('get_edits', { path: p });
          previous[p] = (r && r.edits) ? r.edits : {};
        } catch (_) { previous[p] = {}; }
      }));
      const r = await window.api.sendCommand('batch_auto_tone', {
        paths, engine: 'distill', strength: 1.0, task_id: taskId,
      });
      if (r && r.error) throw new Error(r.error);
      if (r.cancelled) {
        const msg = t('catBatchToneCancelled', { ok: r.processed || 0 });
        App.toast(msg, 'warning');
        if (act && typeof Activity !== 'undefined') Activity.markCancelled(act);
      } else {
        const msg = t('catBatchToneDone', { ok: r.processed || 0, fail: r.failed || 0 });
        App.toast(msg, r.failed ? 'warning' : 'success');
        if (act && typeof Activity !== 'undefined') Activity.finish(act, { detail: msg });
      }
      // 缩略图已由后端重画：换版本号让 <img> 重新取图
      const ts = Date.now();
      for (const it of items) {
        it._tv = ts;
        it.thumb = '';
        it._thumbTried = false;
      }
      this._renderGrid();
      this._renderSelection();
      this._loadThumbs();
      if (r.processed && typeof App !== 'undefined' && App.pushUndo) {
        App.pushUndo(t('catBatchToneUndo', { count: r.processed }), async () => {
          for (const [p, edits] of Object.entries(previous)) {
            try { await window.api.sendCommand('save_edits', { path: p, edits }); }
            catch (_) { /* best effort */ }
          }
        });
      }
    } catch (e) {
      if (act && typeof Activity !== 'undefined') Activity.fail(act, String(e.message || e));
      App.toast(t('catBatchToneFail') + ': ' + (e.message || e), 'error');
    } finally {
      this._toneAct = null;
      this._syncToolbar();
    }
  },

  previewSelected() {
    const items = this._selectedItems();
    if (!items.length) return;
    if (typeof PhotoLightbox === 'undefined') return;
    const index = Math.max(0, this.items.findIndex(it => this.selected.has(it.id)));
    PhotoLightbox.open({
      files: this.items.map(it => ({ path: it.path, name: it.name, thumb: it.thumb || '' })),
      index,
      mode: 'local',
      onEdit: (f) => {
        PhotoLightbox.close();
        const it = this.items.find(x => x.path === f.path);
        this._openEditorFor(it || { path: f.path, name: f.name || '' }, f.path);
      },
    });
  },

  async renameSelected() {
    const item = this._singleItem();
    if (!item) return;
    const name = await Modal.showInput(t('catRename'),
      t('catRenamePrompt', { name: item.name }), item.name);
    if (!name || name === item.name) return;
    const oldName = item.name;
    try {
      const r = await window.api.sendCommand('catalog_rename_photo',
        { photo_id: item.id, new_name: name });
      this._thumbCache.delete(item.path);
      if (Number(item.stack_count) > 1) {
        await this.loadPhotos(true);       // 整组改名：重拉（两组行都会变）
      } else {
        const idx = this.items.findIndex(it => it.id === item.id);
        if (idx >= 0 && r.photo) {
          this.items[idx] = Object.assign(this.items[idx], r.photo, { thumb: '', _thumbTried: false });
        }
        this._renderGrid();
        this._renderSelection();
      }
      this.loadKeywords();
      App.toast(t('catRenamed', { name }), 'success');
      if (r.errors && r.errors.length) {
        App.toast(t('catSaveFailed') + ': ' + r.errors[0].error, 'warning');
      }
      if (typeof App !== 'undefined' && App.pushUndo) {
        const pid = (r.photo && r.photo.id) || item.id;
        App.pushUndo(t('catRenameUndo', { name: oldName }), async () => {
          try {
            await window.api.sendCommand('catalog_rename_photo',
              { photo_id: pid, new_name: oldName });
          } catch (_) { /* best effort */ }
          await this.loadPhotos(true);
          this.loadKeywords();
        });
      }
    } catch (e) {
      App.toast(t('catRenameFailed') + ': ' + e.message, 'error');
    }
  },

  async deleteSelected() {
    const items = this._selectedItems();
    if (!items.length) return;
    // 堆叠卡片按组选，实际删除的是组内所有文件（同 stem 的 RAW+JPEG）
    const totalFiles = items.reduce((n, it) => n + Math.max(1, Number(it.stack_count) || 1), 0);
    const ok = await Modal.showConfirm(t('catDeleteFiles'),
      t('catDeleteFilesHint', { n: totalFiles }), t('catDelete'), t('cancel'));
    if (!ok) return;
    // Windows：网格/检查器里的 local-image 流可能还占着文件句柄，
    // 先撤掉这些 <img> 并让出一帧，再让后端删盘（后端另有重试兜底）。
    for (const it of items) {
      const card = document.querySelector(`#cat-grid .cat-card[data-id="${it.id}"]`);
      if (card) card.querySelectorAll('img').forEach(im => im.removeAttribute('src'));
    }
    const insp = this._$('cat-insp-thumb');
    if (insp) insp.removeAttribute('src');
    await new Promise(r => setTimeout(r, 180));
    const ids = items.map(it => it.id);
    const paths = items.map(it => it.path);
    try {
      const r = await window.api.sendCommand('catalog_delete_photos',
        { photo_ids: ids, include_stack: true });
      this.selected.clear();
      paths.forEach(p => this._thumbCache.delete(p));
      this.offset = 0;
      await this.loadPhotos(true);
      this.loadRoots();
      this.loadCollections();
      this.loadKeywords();
      if (r.errors && r.errors.length) {
        App.toast(t('catSaveFailed') + ': ' + r.errors[0].error, 'warning');
      } else {
        App.toast(t('catDeleted', { n: r.deleted }), 'success');
      }
    } catch (e) {
      App.toast(t('catDeleteFailed') + ': ' + e.message, 'error');
    }
  },

  _buildContextMenu() {
    if (this._$('cat-context-menu')) return;
    const menu = document.createElement('div');
    menu.id = 'cat-context-menu';
    menu.className = 'context-menu hidden';
    menu.innerHTML = `
      <div class="context-item" data-act="preview"><i class="ph ph-eye"></i> ${t('catPreview')}</div>
      <div class="context-item" data-act="edit"><i class="ph ph-sliders-horizontal"></i> ${t('catOpenEditor')}</div>
      <div class="context-item" data-act="rename"><i class="ph ph-pencil-simple"></i> ${t('catRename')}</div>
      <div class="context-item" data-act="reveal"><i class="ph ph-folder-open"></i> ${t('catReveal')}</div>
      <div class="context-sep"></div>
      <div class="context-item context-item-danger" data-act="delete"><i class="ph ph-trash"></i> ${t('catDeleteFiles')}</div>`;
    document.body.appendChild(menu);
    menu.addEventListener('click', (e) => {
      const el = e.target.closest('[data-act]');
      if (!el) return;
      const act = el.dataset.act;
      this._hideContextMenu();
      const item = this.items[this._ctxIndex];
      if (!item) return;
      if (act === 'preview') this.previewSelected();
      else if (act === 'edit') this._openEditorFor(item);
      else if (act === 'rename') this.renameSelected();
      else if (act === 'reveal') window.api.showItemInFolder(item.path);
      else if (act === 'delete') this.deleteSelected();
    });
    document.addEventListener('click', (e) => {
      if (!e.target.closest('#cat-context-menu')) this._hideContextMenu();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') this._hideContextMenu();
    });
  },

  _showContextMenu(e) {
    const card = e.target.closest('.cat-card');
    if (!card || !this._$('cat-context-menu')) return;
    e.preventDefault();
    const idx = Number(card.dataset.index);
    const item = this.items[idx];
    if (!item) return;
    this._ctxIndex = idx;
    if (!this.selected.has(item.id)) {
      this.selected.clear();
      this.selected.add(item.id);
      this.lastIndex = idx;
      this._syncSelection();
    }
    const menu = this._$('cat-context-menu');
    menu.classList.remove('hidden');
    const x = Math.min(e.clientX, window.innerWidth - menu.offsetWidth - 8);
    const y = Math.min(e.clientY, window.innerHeight - menu.offsetHeight - 8);
    menu.style.left = Math.max(4, x) + 'px';
    menu.style.top = Math.max(4, y) + 'px';
  },

  _hideContextMenu() {
    const menu = this._$('cat-context-menu');
    if (menu) menu.classList.add('hidden');
  },

  _renderStars(el, value, onChange) {
    if (!el) return;
    el.innerHTML = [1, 2, 3, 4, 5].map(n =>
      `<button class="cat-star ${n <= value ? 'filled' : ''}" data-star="${n}" title="${n}">★</button>`).join('')
      + `<button class="cat-star-clear" data-star="0" title="${t('catClearRating')}">0</button>`;
    el.querySelectorAll('button').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const n = Number(btn.dataset.star);
        onChange(n === value ? 0 : n);
      });
    });
  },

  _renderLabels(el, value, onChange) {
    if (!el) return;
    const opts = [['', t('catLabelNone')], ['Red', t('catLabelRed')], ['Yellow', t('catLabelYellow')],
      ['Green', t('catLabelGreen')], ['Blue', t('catLabelBlue')], ['Purple', t('catLabelPurple')]];
    el.innerHTML = opts.map(([v, label]) =>
      `<button class="cat-label-swatch ${v ? 'label-' + v.toLowerCase() : 'label-none'} ${value === v ? 'active' : ''}"
        data-label="${v}" title="${label}">${v ? '' : '×'}</button>`).join('');
    el.querySelectorAll('button').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        onChange(btn.dataset.label || '');
      });
    });
  },

  _renderFlags(el, value, onChange) {
    if (!el) return;
    el.innerHTML = `<button class="btn btn-sm ${value === 1 ? 'btn-primary' : 'btn-outline'}" data-flag="1"><i class="ph ph-check"></i> ${t('catFlagPick')}</button>
      <button class="btn btn-sm ${value === -1 ? 'btn-danger' : 'btn-outline'}" data-flag="-1"><i class="ph ph-x"></i> ${t('catFlagReject')}</button>
      <button class="btn btn-sm ${value === 0 ? 'btn-primary' : 'btn-ghost'}" data-flag="0">${t('catFlagNone')}</button>`;
    el.querySelectorAll('button').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        onChange(Number(btn.dataset.flag));
      });
    });
  },

  _renderKeywordChips(it) {
    const el = this._$('cat-insp-keywords');
    if (!el) return;
    const kws = it.keywords || [];
    el.innerHTML = kws.length ? kws.map(k => {
      const leaf = String(k).includes('|') ? String(k).split('|').pop() : k;
      return `<span class="cat-kw-chip" title="${this._esc(k)}">${this._esc(leaf)} <button class="cat-kw-x" data-kw="${this._esc(k)}" title="${t('catRemove')}">×</button></span>`;
    }).join('') : `<span class="cat-side-empty">${t('catNoKeywords')}</span>`;
    el.querySelectorAll('.cat-kw-x').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        this._applyMeta({ keywords_remove: [btn.dataset.kw] });
      });
    });
  },

  _renderExif(it) {
    const el = this._$('cat-insp-exif');
    if (!el) return;
    const rows = [
      [t('catCamera'), it.camera], [t('catLens'), it.lens],
      [t('catIso'), it.iso ? `ISO ${it.iso}` : ''],
      [t('catShutter'), it.shutter],
      [t('catAperture'), it.aperture ? `f/${Number(it.aperture).toFixed(1)}` : ''],
      [t('catFocal'), it.focal_length ? `${Math.round(it.focal_length)}mm` : ''],
      [t('catDateTaken'), this._fmtDate(it.date_taken)],
      [t('catResolution'), it.width && it.height ? `${it.width}×${it.height}` : ''],
      [t('catFileSize'), it.size ? Fmt.size(it.size) : ''],
      [t('catAiScore'), it.ai_score != null ? Number(it.ai_score).toFixed(1) : ''],
      [t('catAiKeep'), it.ai_keep === 1 ? t('catAiPick')
        : it.ai_keep === -1 ? t('catAiReject') : ''],
    ];
    el.innerHTML = rows.filter(([, v]) => v).map(([k, v]) =>
      `<div class="cat-exif-row"><span>${k}</span><span title="${this._esc(v)}">${this._esc(v)}</span></div>`).join('');
  },

  _renderInspectorCollections(it) {
    const el = this._$('cat-insp-collections');
    if (!el) return;
    if (!this.collections.length) {
      el.innerHTML = `<span class="cat-side-empty">${t('catNoCollections')}</span>`;
      return;
    }
    const inIds = new Set((it.collections || []).map(c => c.id));
    el.innerHTML = this.collections.map(c =>
      `<button class="cat-col-chip ${inIds.has(c.id) ? 'active' : ''}" data-col="${c.id}">
        <i class="ph ${inIds.has(c.id) ? 'ph-check' : 'ph-plus'}"></i> ${this._esc(c.name)}</button>`).join('');
    el.querySelectorAll('.cat-col-chip').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        this._toggleCollection(Number(btn.dataset.col), it);
      });
    });
  },

  // ── 元数据修改 ────────────────────────────────────────────────────────

  /** 0.12.0：修图页/工作台打星后同步回目录（含 XMP；不在目录中的路径忽略）。 */
  async syncRatingByPath(path, rating) {
    if (!path) return;
    try {
      const r = await window.api.sendCommand('catalog_set_meta', {
        paths: [path], rating: Math.max(0, Math.min(5, Number(rating) || 0)),
      });
      const updated = r && r.items ? r.items : [];
      if (updated.length) {
        const byId = new Map(updated.map(it => [it.id, it]));
        this.items = this.items.map(it => {
          const u = byId.get(it.id);
          return u ? Object.assign(it, u) : it;
        });
        if (this._inited && App.currentPage === 'catalog') {
          const wrap = this._$('cat-grid-wrap');
          const st = wrap ? wrap.scrollTop : 0;
          this._renderGrid();
          if (wrap) wrap.scrollTop = st;
          this._renderSelection();
        }
      }
    } catch (_) { /* best effort */ }
  },

  async _applyMeta(patch) {
    const ids = [...this.selected];
    if (!ids.length) return false;
    const before = this._selectedItems().map(it => ({
      id: it.id,
      rating: it.rating || 0,
      label: it.label || '',
      flag: it.flag || 0,
      keywords: Array.isArray(it.keywords) ? it.keywords.slice() : [],
      title: it.title || '', caption: it.caption || '',
      creator: it.creator || '', copyright: it.copyright || '',
      location: it.location || '',
    }));
    try {
      const r = await window.api.sendCommand('catalog_set_meta',
        Object.assign({ photo_ids: ids }, patch));
      const updated = r.items || [];
      const byId = new Map(updated.map(it => [it.id, it]));
      this.items = this.items.map(it => {
        const u = byId.get(it.id);
        return u ? Object.assign(it, u) : it;
      });
      if (Object.prototype.hasOwnProperty.call(patch, 'rating')) {
        this._syncWorkbenchRatings(updated);
      }
      const wrap = this._$('cat-grid-wrap');
      const st = wrap ? wrap.scrollTop : 0;
      this._renderGrid();
      if (wrap) wrap.scrollTop = st;
      this._renderSelection();
      if (r.errors && r.errors.length) {
        App.toast(t('catSaveFailed') + ': ' + r.errors[0].error, 'warning');
      }
      // 0.12.0：目录元数据修改可撤销（恢复每张的旧 rating/label/flag/keywords）
      if ((r.updated || 0) > 0 && before.length && typeof App !== 'undefined' && App.pushUndo) {
        App.pushUndo(t('catMetaUndo', { count: before.length }), async () => {
          for (const b of before) {
            try {
              await window.api.sendCommand('catalog_set_meta', {
                photo_id: b.id, rating: b.rating, label: b.label,
                flag: b.flag, keywords: b.keywords,
                title: b.title, caption: b.caption, creator: b.creator,
                copyright: b.copyright, location: b.location,
              });
            } catch (_) { /* best effort */ }
          }
          const selIds = [...this.selected];
          await this.loadPhotos(true);
          selIds.forEach(id => this.selected.add(id));
          this._syncSelection();
          this._syncWorkbenchRatings(this._selectedItems());
        });
      }
      return true;
    } catch (e) {
      App.toast(t('catSaveFailed') + ': ' + e.message, 'error');
      return false;
    }
  },

  // ── 0.14.0 IPTC 元数据（标题/说明/作者/版权/地点）──────────────────────

  _onMetaChange() {
    const it = this._singleItem();
    if (!it) return;
    const patch = {};
    ['title', 'caption', 'creator', 'copyright', 'location'].forEach(k => {
      const el = this._$(`cat-meta-${k}`);
      if (!el) return;
      const v = String(el.value || '').trim();
      if (v !== String(it[k] || '')) patch[k] = v;
    });
    if (!Object.keys(patch).length) return;
    this._applyMeta(patch).then(ok => {
      if (ok) App.toast(t('catMetaSaved'), 'success');
    });
  },

  _bulkMetaApply() {
    const ids = [...this.selected];
    if (!ids.length) return;
    const patch = {};
    ['title', 'caption', 'creator', 'copyright', 'location'].forEach(k => {
      const el = this._$(`cat-bulk-meta-${k}`);
      if (!el) return;
      const v = String(el.value || '').trim();
      if (v) patch[k] = v;
    });
    if (!Object.keys(patch).length) { App.toast(t('catBulkMetaHint'), 'info'); return; }
    this._applyMeta(patch).then(ok => {
      if (!ok) return;
      ['title', 'caption', 'creator', 'copyright', 'location'].forEach(k => {
        const el = this._$(`cat-bulk-meta-${k}`);
        if (el) el.value = '';
      });
      App.toast(t('catMetaApplied', { n: ids.length }), 'success');
    });
  },

  _normKw(s) {
    return String(s || '').trim().replace(/\//g, '|').split('|')
      .map(x => x.trim()).filter(Boolean).slice(0, 6).join('|');
  },

  async _syncFromXmp() {
    const ids = [...this.selected];
    if (!ids.length) return;
    try {
      const r = await window.api.sendCommand('catalog_sync_xmp', { photo_ids: ids });
      for (const id of ids) {
        try {
          const one = await window.api.sendCommand('catalog_photo', { photo_id: id });
          if (one && one.photo) {
            const idx = this.items.findIndex(it => it.id === id);
            if (idx >= 0) this.items[idx] = Object.assign(this.items[idx], one.photo);
          }
        } catch (_) {}
      }
      this._syncWorkbenchRatings(this._selectedItems());
      this._renderGrid();
      this._renderSelection();
      App.toast(t('catSyncDone', { n: r.updated }), r.errors && r.errors.length ? 'warning' : 'success');
    } catch (e) {
      App.toast(t('catSaveFailed') + ': ' + e.message, 'error');
    }
  },

  _syncWorkbenchRatings(items) {
    try {
      if (typeof Workbench === 'undefined') return;
      if (typeof Workbench.setRatings === 'function') {
        const map = {};
        items.forEach(it => { map[it.path] = it.rating || 0; });
        Workbench.setRatings(map);
      }
    } catch (_) {}
  },

  _onKeywordInput(e, bulk) {
    if (e.key !== 'Enter') return;
    const val = this._normKw(e.target.value);
    if (!val) return;
    e.preventDefault();
    e.target.value = '';
    this._applyMeta({ keywords_add: [val] });
  },

  async _toggleCollection(colId, item) {
    const sel = this._selectedItems();
    const ids = sel.length ? sel.map(x => x.id) : [item.id];
    const inCol = sel.length === 1 && (item.collections || []).some(c => c.id === colId);
    try {
      if (inCol) {
        await window.api.sendCommand('catalog_collection_remove',
          { collection_id: colId, photo_ids: ids });
        item.collections = (item.collections || []).filter(c => c.id !== colId);
      } else {
        await window.api.sendCommand('catalog_collection_add',
          { collection_id: colId, photo_ids: ids });
        const col = this.collections.find(c => c.id === colId);
        if (sel.length === 1 && col) {
          item.collections = (item.collections || []).concat([{ id: col.id, name: col.name }]);
        }
      }
      this._renderInspectorCollections(item);
      this.loadCollections();
      if (typeof App !== 'undefined' && App.pushUndo) {
        App.pushUndo(t('catCollectionUndo', { count: ids.length }), async () => {
          try {
            if (inCol) {
              await window.api.sendCommand('catalog_collection_add',
                { collection_id: colId, photo_ids: ids });
            } else {
              await window.api.sendCommand('catalog_collection_remove',
                { collection_id: colId, photo_ids: ids });
            }
          } catch (_) { /* best effort */ }
          const selIds = [...this.selected];
          await this.loadPhotos(true);
          selIds.forEach(id => this.selected.add(id));
          this._syncSelection();
          this.loadCollections();
        });
      }
    } catch (e) {
      App.toast(t('catSaveFailed') + ': ' + e.message, 'error');
    }
  },

  async addBulkToCollection() {
    const sel = this._selectedItems();
    if (!sel.length) return;
    const name = await Modal.showInput(t('catAddToCollection'), t('catCollectionPrompt'));
    if (!name) return;
    let col = this.collections.find(c => c.name.toLowerCase() === name.toLowerCase());
    try {
      if (!col) {
        const r = await window.api.sendCommand('catalog_create_collection', { name });
        col = r.collection;
        await this.loadCollections();
      }
      const ids = sel.map(it => it.id);
      await window.api.sendCommand('catalog_collection_add',
        { collection_id: col.id, photo_ids: ids });
      App.toast(t('catAddedToCollection', { name: col.name }), 'success');
      if (typeof App !== 'undefined' && App.pushUndo) {
        App.pushUndo(t('catCollectionUndo', { count: ids.length }), async () => {
          try {
            await window.api.sendCommand('catalog_collection_remove',
              { collection_id: col.id, photo_ids: ids });
          } catch (_) { /* best effort */ }
          const selIds = [...this.selected];
          await this.loadPhotos(true);
          selIds.forEach(id => this.selected.add(id));
          this._syncSelection();
          this.loadCollections();
        });
      }
    } catch (e) {
      App.toast(t('catSaveFailed') + ': ' + e.message, 'error');
    }
  },

  // ── 导入 / 重扫 / 重连 / 移除 ──────────────────────────────────────────

  _seedRatings(dir) {
    try {
      if (typeof Workbench === 'undefined') return {};
      Workbench.loadMeta();
      const prefix = dir.replace(/\//g, '\\').toLowerCase().replace(/\\+$/, '') + '\\';
      const out = {};
      Object.entries(Workbench.ratings || {}).forEach(([p, v]) => {
        const low = p.replace(/\//g, '\\').toLowerCase();
        if (low.startsWith(prefix) && v >= 1 && v <= 5) out[p] = v;
      });
      return out;
    } catch (_) { return {}; }
  },

  async addRoot() {
    let dirs = [];
    try {
      dirs = (window.api.selectFolders ? await window.api.selectFolders()
        : [await window.api.selectFolder()].filter(Boolean)) || [];
    } catch (_) { dirs = []; }
    dirs = dirs.filter(Boolean);
    if (!dirs.length) return;
    if (typeof App !== 'undefined' && App.addRecentFolders) App.addRecentFolders(dirs);
    this.quickImportFolders(dirs);
  },

  /**
   * 0.12.0 快捷导入：多文件夹队列 + fast 两阶段。
   * 第一文件夹立即选中并显示网格（最小行），EXIF/XMP 后台补全完成后刷新；
   * 后台锁定期间队列串行，不并发触发导入锁。
   */
  quickImportFolders(folders) {
    const list = (Array.isArray(folders) ? folders : [folders])
      .filter(x => typeof x === 'string' && x.trim());
    if (!list.length) return;
    this._importQueue = list.map(p => ({ path: p, seed_ratings: this._seedRatings(p) }));
    this._importBusy = false;
    this._importFirstRootSet = false;
    this._startImportUI();
    this._runNextImport();
  },

  async _runNextImport() {
    if (this._importBusy) return;
    if (!this._importQueue || !this._importQueue.length) {
      if (this._importing) this._endImportUI();
      return;
    }
    const job = this._importQueue.shift();
    this._importBusy = true;
    this._importCmdPending = true;
    this._importDoneSeen = false;
    try {
      const r = await window.api.sendCommand('catalog_add_root', {
        path: job.path, seed_ratings: job.seed_ratings, fast: true,
      });
      this._importCmdPending = false;
      if (r && r.error) throw new Error(r.error);
      if (!this._importFirstRootSet) {
        this._importFirstRootSet = true;
        this.rootId = r.root_id;
        this.folder = r.folder || '';
        this.collectionId = null;
        this.smartId = null;
        this.keywordFilter = '';
        this._saveState();
        await this.refreshAll();
        if (r.nested) {
          App.toast(t('catNestedLocated', { path: r.path }), 'info');
        } else {
          App.toast(t('catImportQueued', { added: r.added || 0, pending: r.pending || 0 }), 'success');
        }
      }
      if (!r.enriching) {
        // 已同步收尾（无待补全文件）：继续下一项
        this._importBusy = false;
        this._onImportBatchDone();
      } else if (this._importDoneSeen) {
        // 后台补全在响应返回前已结束（极快目录）：事件先记了 doneSeen
        this._importDoneSeen = false;
        this._importBusy = false;
        this._onImportBatchDone();
      }
      // enriching=true 时等 catalog_import_done 事件清 busy 并继续队列
    } catch (e) {
      this._importCmdPending = false;
      this._importBusy = false;
      App.toast(t('catAddFailed') + ': ' + e.message, 'error');
      this._runNextImport();
    }
  },

  _onImportBatchDone() {
    this._dirty = true;
    this.loadRoots();
    this.loadKeywords();
    if (App.currentPage === 'catalog' && this._entered) this.loadPhotos(true);
    this._runNextImport();
  },

  async rescanRoot(rootId) {
    if (!rootId) return;
    this._startImportUI();
    try {
      const r = await window.api.sendCommand('catalog_rescan_root', { root_id: rootId });
      this._endImportUI();
      await this.refreshAll();
      App.toast(r.canceled ? t('catImportCanceled')
        : t('catImportDone', { added: r.added, updated: r.updated }),
        r.canceled ? 'warning' : 'success');
    } catch (e) {
      this._endImportUI();
      App.toast(t('catRescanFailed') + ': ' + e.message, 'error');
    }
  },

  async relinkRoot(rootId) {
    const dir = await window.api.selectFolder();
    if (!dir) return;
    this._startImportUI();
    try {
      const r = await window.api.sendCommand('catalog_relink_root',
        { root_id: rootId, new_path: dir });
      this._endImportUI();
      await this.refreshAll();
      App.toast(t('catRelinkDone', { n: r.relinked }), 'success');
    } catch (e) {
      this._endImportUI();
      App.toast(t('catRelinkFailed') + ': ' + e.message, 'error');
    }
  },

  async removeRoot(rootId) {
    const root = this.roots.find(r => r.id === rootId);
    if (!root) return;
    const ok = await Modal.showConfirm(t('catRemoveRoot'), t('catRemoveRootHint', { name: root.name }),
      t('catRemove'), t('cancel'));
    if (!ok) return;
    try {
      await window.api.sendCommand('catalog_remove_root', { root_id: rootId });
      if (this.rootId === rootId) this.rootId = null;
      await this.refreshAll();
    } catch (e) {
      App.toast(t('catRemoveFailed') + ': ' + e.message, 'error');
    }
  },

  /** 选片页改了 AI 保留/排除：标记目录需要重拉。 */
  markAiDirty() {
    this._dirty = true;
  },

  /** 拷卡完成后台收录：目标在已有 root 内则增量重扫，否则新建 root。 */
  async autoImport(folder, attempt = 0) {
    if (!folder) return;
    const norm = s => String(s || '').replace(/\//g, '\\').toLowerCase().replace(/\\+$/, '');
    const target = norm(folder);
    try {
      const r = await window.api.sendCommand('catalog_roots', {});
      const roots = r.roots || [];
      const inside = roots.find(root => {
        const p = norm(root.path);
        return target === p || target.startsWith(p + '\\');
      });
      if (inside) {
        await window.api.sendCommand('catalog_rescan_root', { root_id: inside.id });
      } else {
        await window.api.sendCommand('catalog_add_root', { path: folder });
      }
      this._dirty = true;
      if (App.currentPage === 'catalog') {
        this.loadRoots();
        this.loadKeywords();
      }
      App.toast(t('catAutoImported'), 'success');
    } catch (e) {
      if (attempt < 3) setTimeout(() => this.autoImport(folder, attempt + 1), 8000);
    }
  },

  async cancelImport() {
    this._importQueue = [];
    try { await window.api.sendCommand('catalog_cancel_import', {}); } catch (_) {}
    const txt = this._$('cat-import-text');
    if (txt) txt.textContent = t('catImportCanceled');
  },

  _startImportUI() {
    this._importing = true;
    this._$('cat-cancel-import').classList.remove('hidden');
    this._$('cat-import-bar').classList.remove('hidden');
    this._$('cat-add-root').disabled = true;
    this._$('cat-empty-add').disabled = true;
    this._$('cat-rescan').disabled = true;
    const txt = this._$('cat-import-text');
    if (txt) txt.textContent = t('catImportStarted');
    this._setImportProgress(0, '');
  },

  _setImportProgress(pct, label) {
    const fill = this._$('cat-progress-fill');
    if (fill) fill.style.width = Math.max(0, Math.min(100, pct)) + '%';
    const pctEl = this._$('cat-import-pct');
    if (pctEl) pctEl.textContent = label || '';
  },

  _endImportUI() {
    this._importing = false;
    this._$('cat-cancel-import').classList.add('hidden');
    this._$('cat-import-bar').classList.add('hidden');
    this._$('cat-add-root').disabled = false;
    this._$('cat-empty-add').disabled = false;
    this._$('cat-rescan').disabled = !this.rootId;
    this._setImportProgress(0, '');
  },

  handleEvent(name, data) {
    if (name === 'catalog_import_progress') {
      const txt = this._$('cat-import-text');
      if (!data) return;
      if (data.phase === 'list') {
        const total = data.total || 0;
        if (txt) txt.textContent = t('catImportListing', { total });
        this._setImportProgress(total ? 5 : 0, total ? String(total) : '');
      } else if (data.phase === 'enrich') {
        const done = data.done || 0, total = data.total || 0;
        if (txt) txt.textContent = t('catImportEnriching', { done, total });
        const pct = total ? 10 + (done / total) * 90 : 100;
        this._setImportProgress(pct, total ? `${done}/${total}` : '');
      } else if (data.phase === 'scan') {
        const done = data.done || 0, total = data.total || 0;
        if (txt) txt.textContent = t('catImportProgress', { done, total });
        const pct = total ? (done / total) * 100 : 0;
        this._setImportProgress(pct, total ? `${done}/${total}` : '');
      }
      return;
    }
    if (name === 'batch_tone_progress') {
      if (this._toneAct && typeof Activity !== 'undefined') {
        const done = data.done || 0, total = data.total || this._toneAct.total || 0;
        Activity.update(this._toneAct, {
          done, detail: t('catBatchToneProgress', { done, total }),
        });
      }
      return;
    }
    if (name === 'score_done') {
      this._dirty = true;   // 选片完成：下次进目录重拉 AI 分数/保留状态
      return;
    }
    if (name === 'catalog_import_done') {
      if (!this._importing) { this._dirty = true; return; }
      if (this._importCmdPending) { this._importDoneSeen = true; return; }
      this._importBusy = false;
      this._onImportBatchDone();
    }
  },

  // ── 收藏夹 / 智能收藏 ────────────────────────────────────────────────

  async createCollection() {
    const name = await Modal.showInput(t('catNewCollection'), t('catCollectionPrompt'));
    if (!name) return;
    try {
      const r = await window.api.sendCommand('catalog_create_collection', { name });
      await this.loadCollections();
      this.collectionId = r.collection.id;
      this.smartId = null;
      this.loadPhotos(true);
    } catch (e) {
      App.toast(t('catSaveFailed') + ': ' + e.message, 'error');
    }
  },

  async deleteCollection(id) {
    const col = this.collections.find(c => c.id === id);
    if (!col) return;
    const ok = await Modal.showConfirm(t('catDelete'), t('catDeleteCollectionHint', { name: col.name }),
      t('catDelete'), t('cancel'));
    if (!ok) return;
    try {
      await window.api.sendCommand('catalog_delete_collection', { collection_id: id });
      if (this.collectionId === id) this.collectionId = null;
      await this.loadCollections();
      this.loadPhotos(true);
    } catch (e) { App.toast(t('catSaveFailed') + ': ' + e.message, 'error'); }
  },

  _currentQuery() {
    const q = { sort: this.sort, desc: this.desc, include_offline: !!this.includeOffline };
    if (this.rootId) q.root_id = this.rootId;
    if (this.folder) q.folder = this.folder;
    if (this.collectionId) q.collection_id = this.collectionId;
    if (this.keywordFilter) q.keyword = this.keywordFilter;
    if (this.query) q.query = this.query;
    if (this.ratingMin) q.rating_min = Number(this.ratingMin);
    if (this.labelFilter) q.label = this.labelFilter;
    if (this.flagFilter) q.flag = this.flagFilter;
    if (this.aiFilter === 'scored' || this.aiFilter === 'unscored') q.ai_state = this.aiFilter;
    else if (this.aiFilter === 'pick' || this.aiFilter === 'reject') q.ai_keep = this.aiFilter;
    return q;
  },

  async saveSmart() {
    const name = await Modal.showInput(t('catSaveSmart'), t('catSmartPrompt'));
    if (!name) return;
    try {
      await window.api.sendCommand('catalog_save_smart_collection',
        { name, query: this._currentQuery() });
      await this.loadSmart();
      App.toast(t('catSmartSaved', { name }), 'success');
    } catch (e) { App.toast(t('catSaveFailed') + ': ' + e.message, 'error'); }
  },

  async deleteSmart(id) {
    const s = this.smart.find(x => x.id === id);
    if (!s) return;
    const ok = await Modal.showConfirm(t('catDelete'), t('catDeleteSmartHint', { name: s.name }),
      t('catDelete'), t('cancel'));
    if (!ok) return;
    try {
      await window.api.sendCommand('catalog_delete_smart_collection', { smart_collection_id: id });
      if (this.smartId === id) this.smartId = null;
      await this.loadSmart();
      this.loadPhotos(true);
    } catch (e) { App.toast(t('catSaveFailed') + ': ' + e.message, 'error'); }
  },

  // ── 键盘 ──────────────────────────────────────────────────────────────

  _onKey(e) {
    if (typeof App === 'undefined' || App.currentPage !== 'catalog') return;
    const tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    if (!this.selected.size) return;
    if (e.key === 'Escape') {
      this.selected.clear(); this._syncSelection(); return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
      e.preventDefault();
      this.items.forEach(it => this.selected.add(it.id));
      this._syncSelection(); return;
    }
    if (e.key === 'Enter') {
      const item = this._singleItem();
      if (item) { e.preventDefault(); PhotoEdit.open(item.path); }
      return;
    }
    if (e.key === ' ') { e.preventDefault(); this.previewSelected(); return; }
    if (e.key === 'F2') { e.preventDefault(); this.renameSelected(); return; }
    if (e.key === 'Delete') { e.preventDefault(); this.deleteSelected(); return; }
    if (/^[0-5]$/.test(e.key)) {
      e.preventDefault();
      this._applyMeta({ rating: Number(e.key), flag: 0 });
      return;
    }
    const key = e.key.toLowerCase();
    if (key === 'p') { e.preventDefault(); this._applyMeta({ flag: 1 }); return; }
    if (key === 'x') { e.preventDefault(); this._applyMeta({ flag: -1 }); return; }
    if (key === 'u') { e.preventDefault(); this._applyMeta({ flag: 0 }); return; }
    const labels = { '6': 'Red', '7': 'Yellow', '8': 'Green', '9': 'Blue' };
    if (labels[e.key]) { e.preventDefault(); this._applyMeta({ label: labels[e.key] }); }
  },
};

if (typeof window !== 'undefined') window.Catalog = Catalog;
