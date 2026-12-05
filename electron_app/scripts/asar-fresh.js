#!/usr/bin/env node
/**
 * asar-fresh.js — exit 0 only when package/win-unpacked/resources/app.asar is
 * newer than every app source file that gets packed into it.
 *
 * build-win-*.bat reuse win-unpacked when this returns 0 and only sync the
 * Python backend. The old check was "does win-unpacked exist", which reused a
 * stale app.asar (old main.js / preload.js / python_service.js / renderer)
 * next to a freshly built backend — python_service.js lives in the asar, so a
 * backend-only fix could silently not reach the installer.
 *
 * Files considered: electron-builder.yml "files" = main.js, preload.js,
 * python_service.js, src/** (package.json is packed too).
 */
const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '..');
const unpacked = path.join(root, '..', 'package', 'win-unpacked');
const asar = path.join(unpacked, 'resources', 'app.asar');
const exe = path.join(unpacked, 'LensPilot.exe');

if (!fs.existsSync(asar) || !fs.existsSync(exe)) {
  console.log('[asar-fresh] win-unpacked or app.asar missing -> rebuild');
  process.exit(1);
}
const t = fs.statSync(asar).mtimeMs;
const newer = (p) => fs.existsSync(p) && fs.statSync(p).mtimeMs > t;

let stale = false;
for (const f of ['main.js', 'preload.js', 'python_service.js', 'package.json', 'electron-builder.yml']) {
  if (newer(path.join(root, f))) {
    console.log(`[asar-fresh] ${f} is newer than app.asar -> rebuild`);
    stale = true;
  }
}
(function walk(dir) {
  for (const name of fs.readdirSync(dir)) {
    const p = path.join(dir, name);
    const s = fs.statSync(p);
    if (s.isDirectory()) walk(p);
    else if (s.mtimeMs > t && !name.endsWith('.bak')) {
      console.log(`[asar-fresh] ${path.relative(root, p)} is newer than app.asar -> rebuild`);
      stale = true;
    }
  }
})(path.join(root, 'src'));

if (!stale) console.log('[asar-fresh] app.asar is up to date');
process.exit(stale ? 1 : 0);
