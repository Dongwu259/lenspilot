#!/usr/bin/env node
/**
 * smoke_test/test_python_service.js — Electron↔Python 进程管理层回归测试
 *
 * 不需要 Electron：用桩替换 `require('electron')`，直接驱动
 * electron_app/python_service.js 在开发模式下拉起 python_backend/service.py。
 *
 * 覆盖（均为 2026-12 开源版排查出的真实缺陷）：
 *   1. 传给后端的环境变量白名单必须含 USERNAME —— torchvision 导入链会调
 *      getpass.getuser()，Windows 上缺用户名则 PyTorch 模型永远加载不了；
 *      同时不得泄漏密钥类变量。
 *   2. stdout 按 StringDecoder 解码：含中文的配置往返后逐字节一致。
 *   3. 命令往返 / 未知命令报错 / 崩溃日志读取 / stop 后 restart。
 *
 * 用法（仓库根目录）：
 *   node smoke_test/test_python_service.js
 * 可用 LENSPILOT_DEV_PYTHON 指定后端解释器（默认 python.org Python313）。
 */
'use strict';
const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const Module = require('module');

const ROOT = path.resolve(__dirname, '..');
const { PythonService, buildSafeEnv } = require(path.join(ROOT, 'electron_app', 'python_service.js'));

let passed = 0;
function ok(msg) { passed++; console.log(`  [OK] ${msg}`); }
function section(t) { console.log(`\n── ${t}`); }

// ── 1. 白名单 ──
section('环境变量白名单');
const env = buildSafeEnv({
  USERNAME: 'zhangsan', Path: 'C:\\bin', HTTPS_PROXY: 'http://127.0.0.1:7890',
  CUDA_VISIBLE_DEVICES: '0', LENSPILOT_SEGMENT_U2NETP_URL: 'x', APS_DIR_CACHE_TTL_SEC: '9',
  AWS_SECRET_ACCESS_KEY: 'secret', OPENAI_API_KEY: 'secret', NODE_OPTIONS: '--require evil',
}, 'C:\\Users\\zhangsan\\AppData\\Roaming\\LensPilot');
assert.strictEqual(env.USERNAME, 'zhangsan', 'USERNAME 必须透传给后端');
assert.strictEqual(env.Path, 'C:\\bin');
assert.strictEqual(env.HTTPS_PROXY, 'http://127.0.0.1:7890');
assert.strictEqual(env.CUDA_VISIBLE_DEVICES, '0');
assert.strictEqual(env.APS_DIR_CACHE_TTL_SEC, '9');
assert.strictEqual(env.APS_USER_DATA, 'C:\\Users\\zhangsan\\AppData\\Roaming\\LensPilot');
for (const k of ['AWS_SECRET_ACCESS_KEY', 'OPENAI_API_KEY', 'NODE_OPTIONS']) {
  assert.ok(!(k in env), `${k} 不得泄漏给后端进程`);
}
ok('USERNAME / 代理 / CUDA_* / APS_* 透传，密钥类变量被过滤');

// ── 2/3. 真实后端往返 ──
const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-pysvc-'));
const py = process.env.LENSPILOT_DEV_PYTHON ||
  path.join(process.env.USERPROFILE || '', 'AppData', 'Local', 'Programs', 'Python', 'Python313', 'python.exe');
if (!fs.existsSync(py)) {
  console.log(`\nSKIP 真实后端往返：找不到 Python (${py})；可设 LENSPILOT_DEV_PYTHON`);
  console.log(`\n通过 ${passed} 项`);
  process.exit(0);
}
process.env.LENSPILOT_DEV_PYTHON = py;
// electron 的 app.getPath('userData') → 临时目录，测试绝不碰真实用户数据
const origLoad = Module._load;
Module._load = function (request, ...rest) {
  if (request === 'electron') return { app: { getPath: () => userData } };
  return origLoad.call(this, request, ...rest);
};

const svc = new PythonService();
const statuses = [];
svc.on('status', (s) => statuses.push(s));
const waitFor = (pred, ms) => new Promise((res, rej) => {
  const t0 = Date.now();
  (function poll() {
    if (pred()) return res();
    if (Date.now() - t0 > ms) return rej(new Error('timeout waiting for status'));
    setTimeout(poll, 100);
  })();
});

(async () => {
  section('真实后端往返（开发模式）');
  await svc.start();
  ok(`后端就绪，stdin 可写: ${svc.isRunning()}`);

  const cfg = await svc.sendCommand('get_config');
  assert.ok(cfg && cfg.config && cfg.config.presets, 'get_config 应返回 config.presets');
  ok('命令往返 get_config');

  const marker = '中文路径 D:\\照片\\张三 婚礼#1 100%\\IMG_0001.JPG — ✓ 无乱码';
  const saved = Object.assign({}, cfg.config, { smoke_test_note: marker });
  await svc.sendCommand('save_config', { config: saved });
  const back = await svc.sendCommand('get_config');
  assert.strictEqual(back.config.smoke_test_note, marker, '中文配置往返后必须逐字节一致');
  ok('中文/特殊字符往返一致（stdout 分块解码正确）');

  await assert.rejects(() => svc.sendCommand('definitely_not_a_command'), /Unknown command/);
  ok('未知命令返回错误');

  const logs = await svc.sendCommand('get_crash_logs');
  assert.ok(Array.isArray(logs.logs));
  ok('get_crash_logs 可用');

  svc.stop();
  await waitFor(() => statuses.some((s) => s.running === false && typeof s.exitCode === 'number'), 20000);
  assert.ok(!svc.isRunning(), 'stop 后进程应退出');
  assert.ok(!statuses.some((s) => s.failed), '正常 stop 不应上报 failed');
  ok('stop() 后进程退出且不触发自动重启');

  const restarted = await svc.restart();
  assert.strictEqual(restarted, true, 'restart() 应重新拉起后端');
  const again = await svc.sendCommand('get_config');
  assert.ok(again.config, '重启后命令应可用');
  ok('restart() 后后端恢复可用');

  svc.stop();
  await waitFor(() => !svc.isRunning(), 20000);
  console.log(`\n通过 ${passed} 项`);
  process.exit(0);
})().catch((e) => {
  try { svc._killChild(); } catch (_) {}
  console.error(`\nFAIL: ${e && e.stack || e}`);
  process.exit(1);
});
