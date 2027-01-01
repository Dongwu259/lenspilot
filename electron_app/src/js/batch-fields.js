/**
 * batch-fields.js — 批量编辑字段分组与字段选择弹层（0.12.0）
 *
 * 背景：批量应用/粘贴编辑过去把源照片的整份 edits 复制给目标照片，
 * 会把 crop / spots / redeye / masks / auto_tone 等「单张专属」数据
 * 也泄漏到目标上（不同尺寸/构图的照片被裁错、污点乱飞）。
 *
 * 这里把编辑参数分成 5 组，默认只勾「调色」，其余需用户显式勾选；
 * 后端 photo_editor.handle_batch_apply_edits 也接收 fields 并用同一套
 * 分组过滤（双保险，默认无 fields 时也只允许 tone）。
 */
const BatchFields = {
  // 键名与 backend _BATCH_FIELD_GROUPS 保持一致；新增 edit key 时两边都要登记。
  GROUPS: [
    {
      id: 'tone', icon: 'ph-sliders', i18n: 'bfGroupTone', descI18n: 'bfGroupToneDesc',
      keys: [
        'exposure', 'contrast', 'saturation', 'warmth', 'shadows', 'highlights',
        'whites', 'blacks', 'sharpen', 'noise_reduction',
        'sharpness', 'wb_temp', 'wb_tint', 'lut_file', 'log_curve', 'denoise',
        'auto_levels', 'auto_exposure', 'grayscale', 'sepia', 'srgb', 'vibrance',
        'clarity', 'texture', 'dehaze', 'levels', 'curves', 'hsl', 'color_grading',
        'color_wheels', 'point_color', 'vignette', 'grain', 'develop',
      ],
    },
    {
      id: 'geometry', icon: 'ph-crop', i18n: 'bfGroupGeometry', descI18n: 'bfGroupGeometryDesc',
      risky: true,
      keys: ['rotation', 'flip_h', 'flip_v', 'crop', 'rotate_deg', 'auto_straighten', 'perspective'],
    },
    {
      id: 'lens', icon: 'ph-aperture', i18n: 'bfGroupLens', descI18n: 'bfGroupLensDesc',
      keys: ['optics', 'optics_profile', 'defringe', 'calibration'],
    },
    {
      id: 'masks', icon: 'ph-mask-sad', i18n: 'bfGroupMasks', descI18n: 'bfGroupMasksDesc',
      risky: true,
      keys: ['masks'],
    },
    {
      id: 'spots', icon: 'ph-eraser', i18n: 'bfGroupSpots', descI18n: 'bfGroupSpotsDesc',
      risky: true,
      keys: ['spots', 'redeye'],
    },
  ],
  STORAGE_KEY: 'lp_batch_fields_v1',

  group(id) {
    return this.GROUPS.find(g => g.id === id) || null;
  },

  /** 读取上次选择（默认只勾调色）。 */
  _loadSelected() {
    try {
      const raw = localStorage.getItem(this.STORAGE_KEY);
      if (raw) {
        const arr = JSON.parse(raw);
        if (Array.isArray(arr) && arr.length) {
          const valid = arr.filter(id => this.group(id));
          if (valid.length) return valid;
        }
      }
    } catch (_) { /* corrupt pref falls back to tone */ }
    return ['tone'];
  },

  _saveSelected(ids) {
    try { localStorage.setItem(this.STORAGE_KEY, JSON.stringify(ids)); } catch (_) {}
  },

  /** 只保留所选分组的字段；没有分组的字段（auto_tone/wb_reference 等）永不复制。 */
  filterEdits(edits, groups) {
    const out = {};
    if (!edits || typeof edits !== 'object') return out;
    const want = new Set(groups || []);
    this.GROUPS.forEach(g => {
      if (!want.has(g.id)) return;
      g.keys.forEach(k => {
        if (Object.prototype.hasOwnProperty.call(edits, k)) out[k] = edits[k];
      });
    });
    return out;
  },

  /** 用所选分组过滤后的过滤结果是否为空。 */
  hasAny(edits, groups) {
    return Object.keys(this.filterEdits(edits, groups)).length > 0;
  },

  label(groups) {
    return (groups || []).map(id => {
      const g = this.group(id);
      return g ? t(g.i18n) : id;
    }).join(' / ');
  },

  /**
   * 弹出字段选择弹层。
   * opts: { title, description, confirmText, defaults?, remember? }
   * 返回 Promise<string[]|null>：选中分组 id 数组；取消返回 null。
   */
  pick(opts = {}) {
    return new Promise((resolve) => {
      const overlay = document.getElementById('batch-fields-modal');
      if (!overlay) { resolve(opts.defaults || this._loadSelected()); return; }
      const titleEl = document.getElementById('bf-title');
      const descEl = document.getElementById('bf-desc');
      const listEl = document.getElementById('bf-groups');
      const warnEl = document.getElementById('bf-warn');
      const okBtn = document.getElementById('bf-ok');
      const cancelBtn = document.getElementById('bf-cancel');
      const closeBtn = document.getElementById('bf-close');
      const defaults = Array.isArray(opts.defaults) && opts.defaults.length
        ? opts.defaults.filter(id => this.group(id))
        : this._loadSelected();

      titleEl.textContent = opts.title || t('bfTitle');
      descEl.textContent = opts.description || '';
      descEl.classList.toggle('hidden', !opts.description);
      okBtn.textContent = opts.confirmText || t('bfApply');
      cancelBtn.textContent = t('cancel');

      const selected = new Set(defaults);
      listEl.innerHTML = this.GROUPS.map(g => `
        <label class="bf-group" data-group="${g.id}">
          <input type="checkbox" data-bf-group="${g.id}" ${selected.has(g.id) ? 'checked' : ''}>
          <span class="bf-group-icon"><i class="ph ${g.icon}"></i></span>
          <span class="bf-group-text">
            <span class="bf-group-name">${this._esc(t(g.i18n))}</span>
            <span class="bf-group-desc">${this._esc(t(g.descI18n))}</span>
          </span>
        </label>`).join('');

      const sync = () => {
        const ids = [...listEl.querySelectorAll('input[data-bf-group]:checked')]
          .map(el => el.dataset.bfGroup);
        okBtn.disabled = ids.length === 0;
        const risky = ids.some(id => this.group(id) && this.group(id).risky);
        warnEl.classList.toggle('hidden', !risky);
        if (risky) warnEl.textContent = t('bfRiskWarn');
        return ids;
      };
      const onListChange = () => sync();
      listEl.addEventListener('change', onListChange);

      const cleanup = () => {
        listEl.removeEventListener('change', onListChange);
        okBtn.removeEventListener('click', onOk);
        cancelBtn.removeEventListener('click', onCancel);
        closeBtn.removeEventListener('click', onCancel);
        document.removeEventListener('keydown', onKey);
        if (typeof Modal !== 'undefined' && Modal.animatedHide) Modal.animatedHide(overlay);
        else overlay.classList.add('hidden');
      };
      const onOk = () => {
        const ids = sync();
        if (!ids.length) return;
        if (opts.remember !== false) this._saveSelected(ids);
        cleanup();
        resolve(ids);
      };
      const onCancel = () => { cleanup(); resolve(null); };
      const onKey = (e) => {
        if (e.key === 'Escape') { e.preventDefault(); onCancel(); }
        if (e.key === 'Enter' && e.target && e.target.closest && e.target.closest('#batch-fields-modal')) onOk();
      };

      okBtn.addEventListener('click', onOk);
      cancelBtn.addEventListener('click', onCancel);
      closeBtn.addEventListener('click', onCancel);
      document.addEventListener('keydown', onKey);
      sync();

      if (typeof Modal !== 'undefined' && Modal.animatedShow) Modal.animatedShow(overlay);
      else overlay.classList.remove('hidden');
    });
  },

  _esc(s) {
    const d = document.createElement('div');
    d.textContent = String(s == null ? '' : s);
    return d.innerHTML;
  },
};
