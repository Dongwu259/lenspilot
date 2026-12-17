const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('api', {
  // ── Platform info (for OS-specific UI, e.g. titlebar) ──
  platform: process.platform,   // 'darwin' | 'win32' | 'linux'

  // ── Python Commands ──
  sendCommand: (command, params) => {
    return ipcRenderer.invoke('python-command', command, params);
  },

  // ── Events from Python ──
  onPythonEvent: (callback) => {
    const handler = (_, eventName, data) => callback(eventName, data);
    ipcRenderer.on('python-event', handler);
    return () => ipcRenderer.removeListener('python-event', handler);
  },

  onPythonStatus: (callback) => {
    const handler = (_, status) => callback(status);
    ipcRenderer.on('python-status', handler);
    return () => ipcRenderer.removeListener('python-status', handler);
  },

  // Manual backend restart (status bar) after a startup failure / crash loop
  restartBackend: () => ipcRenderer.invoke('restart-backend'),

  // ── Native Dialogs ──
  selectFolder: () => ipcRenderer.invoke('select-folder'),

  selectFolders: () => ipcRenderer.invoke('select-folders'),

  // Electron 32+ removed File.path in renderer; webUtils is the supported way
  getPathForFile: (file) => {
    try { return webUtils.getPathForFile(file) || ''; } catch (_) { return ''; }
  },

  inspectPaths: (paths) => ipcRenderer.invoke('inspect-paths', paths),

  selectFiles: (opts) => ipcRenderer.invoke('select-files', opts),

  selectSave: (options) => ipcRenderer.invoke('select-save', options),

  openFolder: (folderPath) => ipcRenderer.invoke('open-folder', folderPath),

  openUrl: (url) => ipcRenderer.invoke('open-url', url),

  showMessage: (message, type) => ipcRenderer.invoke('show-message', message, type),

  showInput: (title, message) => ipcRenderer.invoke('show-input', title, message),

  // ── Window Controls ──
  minimizeWindow: () => ipcRenderer.invoke('window-minimize'),
  maximizeWindow: () => ipcRenderer.invoke('window-maximize'),
  closeWindow: () => ipcRenderer.invoke('window-close'),
  isMaximized: () => ipcRenderer.invoke('window-is-maximized'),
  relaunchApp: () => ipcRenderer.invoke('relaunch-app'),

  getVersion: () => ipcRenderer.invoke('get-version'),
  // 运行环境信息（是否 MSIX/商店版）— 商店版禁用 exe 自更新
  getRuntimeEnv: () => ipcRenderer.invoke('get-runtime-env'),
  showItemInFolder: (path) => ipcRenderer.invoke('show-item-in-folder', path),

  // Auto-update: the installer is downloaded in the main process (streamed to
  // temp, SHA-256 verified) — { url, sha256 } → { path, size }
  downloadUpdate: (params) => ipcRenderer.invoke('download-update', params),
  onUpdateDownloadProgress: (callback) => {
    const handler = (_, progress) => callback(progress);
    ipcRenderer.on('update-download-progress', handler);
    return () => ipcRenderer.removeListener('update-download-progress', handler);
  },
  installAndQuit: (filePath) => ipcRenderer.invoke('install-and-quit', filePath),

  // ── Agent conversation history export/import ──
  exportHistory: (content, defaultName) => ipcRenderer.invoke('agent-export-history', { content, defaultName }),
  importHistory: () => ipcRenderer.invoke('agent-import-history'),

  // ── Secure Storage (encrypted localStorage for API keys/tokens) ──
  secureStoreSet: (key, value) => ipcRenderer.invoke('secure-store-set', key, value),
  secureStoreGet: (key) => ipcRenderer.invoke('secure-store-get', key),
  secureStoreDelete: (key) => ipcRenderer.invoke('secure-store-delete', key),
});
