/**
 * profile-settings.js — 0.15.0 相机 DCP / 镜头档案设置管理区
 *
 * 设置页的档案列表/导入/删除（用户自行导入，不内置第三方档案库）。
 */
const ProfileSettings = {
  _bound: false,

  _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  },

  init() {
    if (this._bound) return;
    this._bound = true;
    const $ = id => document.getElementById(id);
    $('btn-import-dcp')?.addEventListener('click', () => this.importDcp());
    $('btn-import-lens')?.addEventListener('click', () => this.importLens());
    document.addEventListener('click', (e) => {
      if (e.target && e.target.closest && e.target.closest('[data-page="settings"]')) {
        setTimeout(() => this.refresh(), 250);
        return;
      }
      const b = e.target && e.target.closest ? e.target.closest('[data-profile-del]') : null;
      if (!b) return;
      if (b.dataset.profileDel === 'camera') this.deleteCamera(b.dataset.id);
      else if (b.dataset.profileDel === 'lens') this.deleteLens(b.dataset.id);
    });
    this.refresh();
  },

  async refresh() {
    try {
      const [c, l] = await Promise.all([
        window.api.sendCommand('list_camera_profiles', {}).catch(() => ({})),
        window.api.sendCommand('list_lens_profiles', {}).catch(() => ({})),
      ]);
      this._renderCamera((c && c.profiles) || []);
      this._renderLens((l && l.profiles) || []);
    } catch (_) { /* ignore */ }
  },

  _renderCamera(list) {
    const box = document.getElementById('setting-camera-profiles');
    if (!box) return;
    const rows = list.map(p => {
      const name = p.builtin ? (typeof t === 'function' ? t('peDevProfileDefault') : 'Neutral') : (p.name || p.id);
      const meta = p.builtin ? '' : (p.camera_model || '') + (p.size ? ` · ${Math.round(p.size / 1024)}KB` : '');
      const del = p.builtin ? '' :
        `<button class="btn btn-ghost btn-sm" data-profile-del="camera" data-id="${this._esc(p.id)}" title="删除"><i class="ph ph-trash"></i></button>`;
      return `<div class="profile-item"><span>${this._esc(name)}${meta ? ` <small style="color:var(--text3)">${this._esc(meta)}</small>` : ''}</span>${del}</div>`;
    });
    box.innerHTML = rows.join('') || '<div class="setting-desc">—</div>';
  },

  _renderLens(list) {
    const box = document.getElementById('setting-lens-profiles');
    if (!box) return;
    if (!list.length) {
      box.innerHTML = `<div class="setting-desc">${typeof t === 'function' ? t('profileEmpty') : '—'}</div>`;
      return;
    }
    box.innerHTML = list.map(p => {
      const meta = [p.source, p.lens || p.name, p.focal_min ? `${Math.round(p.focal_min)}mm` : '']
        .filter(Boolean).join(' · ');
      return `<div class="profile-item"><span>${this._esc(p.name)} <small style="color:var(--text3)">${this._esc(meta)}</small></span>` +
        `<button class="btn btn-ghost btn-sm" data-profile-del="lens" data-id="${this._esc(p.id)}" title="删除"><i class="ph ph-trash"></i></button></div>`;
    }).join('');
  },

  async importDcp() {
    try {
      const files = await window.api.selectFiles([{ name: 'DCP', extensions: ['dcp'] }]);
      if (!files || !files.length) return;
      const r = await window.api.sendCommand('import_camera_profile', { path: files[0] });
      if (!r || r.error) { App.toast(t('peDevProfileFail') + ((r && r.error) || ''), 'error'); return; }
      App.toast(t('peDevProfileOk', { name: (r.meta && r.meta.name) || r.id }), 'success');
      await this.refresh();
    } catch (e) { App.toast(t('peDevProfileFail') + (e.message || ''), 'error'); }
  },

  async importLens() {
    try {
      const files = await window.api.selectFiles([{ name: 'Lens Profile', extensions: ['json', 'lcp', 'xml'] }]);
      if (!files || !files.length) return;
      const r = await window.api.sendCommand('import_lens_profile', { path: files[0] });
      if (!r || r.error) { App.toast(t('peLensImportFail') + ((r && r.error) || ''), 'error'); return; }
      App.toast(t('peLensImportOk', { n: r.imported || 0, skip: r.skipped || 0 }), 'success');
      await this.refresh();
    } catch (e) { App.toast(t('peLensImportFail') + (e.message || ''), 'error'); }
  },

  async deleteCamera(id) {
    try {
      const r = await window.api.sendCommand('delete_camera_profile', { id });
      if (r && r.error) App.toast(r.error, 'error');
      await this.refresh();
    } catch (_) { /* ignore */ }
  },

  async deleteLens(id) {
    try {
      const r = await window.api.sendCommand('delete_lens_profile', { id });
      if (r && r.error) App.toast(r.error, 'error');
      await this.refresh();
    } catch (_) { /* ignore */ }
  },
};

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => ProfileSettings.init());
} else {
  ProfileSettings.init();
}
