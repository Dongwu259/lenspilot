// test_batch_fields_js.mjs — 前端批量字段分组过滤（0.12.0）
// 运行: node smoke_test/test_batch_fields_js.mjs
import fs from 'node:fs';
import vm from 'node:vm';

const src = fs.readFileSync(new URL('../electron_app/src/js/batch-fields.js', import.meta.url), 'utf8');
const ctx = {
  localStorage: { getItem: () => null, setItem: () => {} },
  document: { createElement: () => ({ textContent: '', innerHTML: '' }) },
  t: (k) => k,
  console,
};
vm.createContext(ctx);
vm.runInContext(src, ctx);
const BF = vm.runInContext('BatchFields', ctx);
let pass = 0;
function ok(c, m) { if (!c) { console.error('FAIL:', m); process.exit(1); } pass++; console.log('  [OK]', m); }

const edits = {
  exposure: 0.5, contrast: 1.1, saturation: 1.2, color_grading: { shadows: [200, 0.2] },
  crop: [1, 2, 3, 4], rotate_deg: 2, flip_h: true,
  optics: { distortion: 10 }, calibration: { r_hue: 5 },
  masks: [{ id: 'm1' }], spots: [{ id: 's1' }], redeye: [{ id: 'r1' }],
  auto_tone: { engine: 'distill' }, wb_reference: '/tmp/x.jpg',
};

const tone = BF.filterEdits(edits, ['tone']);
ok('exposure' in tone && 'color_grading' in tone, 'tone keeps tone keys');
for (const k of ['crop', 'rotate_deg', 'flip_h', 'optics', 'calibration', 'masks', 'spots', 'redeye', 'auto_tone', 'wb_reference']) {
  ok(!(k in tone), `tone excludes ${k}`);
}
const geo = BF.filterEdits(edits, ['geometry']);
ok(geo.crop && geo.rotate_deg === 2 && geo.flip_h === true, 'geometry keeps crop/rotate/flip');
ok(!('exposure' in geo) && !('masks' in geo), 'geometry excludes tone/masks');
const lens = BF.filterEdits(edits, ['lens']);
ok(lens.optics && lens.calibration && !lens.exposure, 'lens keeps optics/calibration');
const local = BF.filterEdits(edits, ['masks', 'spots']);
ok(local.masks && local.spots && local.redeye && !local.exposure, 'masks+spots group');
ok(Object.keys(BF.filterEdits(edits, [])).length === 0, 'empty groups => nothing');
ok(BF.filterEdits(edits, ['tone']).auto_tone === undefined, 'auto_tone never copied');
// group ids match backend expectations
ok(['tone', 'geometry', 'lens', 'masks', 'spots'].every(id => BF.group(id)), 'five groups present');

console.log(`\n全部通过 (${pass} 项)`);
