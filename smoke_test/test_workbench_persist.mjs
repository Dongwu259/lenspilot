// test_workbench_persist.mjs — Workbench 当前批次持久化 / 导出标记（0.12.0）
// 运行: node smoke_test/test_workbench_persist.mjs
import fs from 'node:fs';
import vm from 'node:vm';

const src = fs.readFileSync(new URL('../electron_app/src/js/workbench.js', import.meta.url), 'utf8');
const store = new Map();
function makeCtx() {
  const localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(String(k), String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
  const ctx = {
    localStorage,
    window: { dispatchEvent() {} },
    CustomEvent: class { constructor(n, o) { this.name = n; this.detail = o && o.detail; } },
    console,
  };
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  return ctx;
}
let pass = 0;
function ok(c, m) { if (!c) { console.error('FAIL:', m); process.exit(1); } pass++; console.log('  [OK]', m); }

let ctx = makeCtx();
let wb = vm.runInContext('Workbench', ctx);
wb.loadMeta();
const photos = [
  { path: 'C:\\p\\a.jpg', name: 'a.jpg', ext: 'jpg', thumb: 't1' },
  { path: 'C:\\p\\b.cr2', name: 'b.cr2', ext: 'cr2', thumb: 't2' },
  { path: 'C:\\p\\c.jpg', name: 'c.jpg', ext: 'jpg', thumb: '' },
];
wb.setPhotos(photos, { source: 'catalog', active: 'C:\\p\\b.cr2', selection: ['C:\\p\\a.jpg', 'C:\\p\\b.cr2'] });
wb.setRating('C:\\p\\a.jpg', 4);
wb.toggleExportMark('C:\\p\\a.jpg');
wb.toggleExportMark('C:\\p\\c.jpg');
ok(wb.getSelected().length === 2, 'selection set');
ok(wb.isExportMarked('C:\\p\\a.jpg') && wb.isExportMarked('C:\\p\\c.jpg'), 'export marks set');
ok(store.has('lp_workbench_batch_v1'), 'batch persisted');

// 模拟重启：新上下文共享 localStorage 后端
ctx = makeCtx();
wb = vm.runInContext('Workbench', ctx);
wb.loadMeta();
ok(wb.getPhotos().length === 3, 'photos restored after reload');
ok(wb.getActive() === 'C:\\p\\b.cr2', 'active restored');
ok(wb.getSelected().sort().join(',') === ['C:\\p\\a.jpg', 'C:\\p\\b.cr2'].sort().join(','), 'selection restored');
ok(wb.getRating('C:\\p\\a.jpg') === 4, 'rating restored');
ok(wb.isExportMarked('C:\\p\\a.jpg') && wb.isExportMarked('C:\\p\\c.jpg'), 'export marks restored');
ok(wb.getExportMarked().length === 2, 'getExportMarked works');

// clear() 持久化空批次，但评分/标记保留
wb.clear();
ctx = makeCtx();
wb = vm.runInContext('Workbench', ctx);
wb.loadMeta();
ok(wb.getPhotos().length === 0, 'clear persists empty batch');
ok(wb.getRating('C:\\p\\a.jpg') === 4 && wb.isExportMarked('C:\\p\\a.jpg'), 'meta survives clear/restart');

// 损坏数据不崩
store.set('lp_workbench_batch_v1', '{bad json');
store.set('lp_workbench_meta_v1', '{bad json');
ctx = makeCtx();
wb = vm.runInContext('Workbench', ctx);
wb.loadMeta();
ok(wb.getPhotos().length === 0, 'corrupt storage does not crash');

console.log(`\n全部通过 (${pass} 项)`);
