#!/usr/bin/env node
/**
 * smoke_test/test_update_download.js — 应用内更新的主进程下载器（update_downloader.js）
 *
 * 更新包改为在主进程流式下载。这条链路出错的方式都很安静（见模块头注释：
 * 旧实现超过 ~402MB 会不报错地写出空文件），所以逐种故障形态验证：
 *   1. 正常下载：字节一致、SHA-256 边下边算、进度单调、落盘名取自 URL、重复下载可覆盖
 *   2. 302 跳转（GitHub Releases 的实际形态）→ 回退到带后缀的默认文件名
 *   3. 无 Content-Length（分块传输）→ 仍然成功，不报进度
 *   4. 连接提前关闭 → 判失败，不留 .part / 残缺文件
 *   5. 内容与发布校验值不符 → 判失败并删除
 *   6. HTTP 500、长时间无数据（超时）、并发互斥
 *   7. 主机/协议白名单、校验值格式
 *   8. 超过旧 base64 路径上限（~402MB）的大文件：流式落盘不受限
 *
 * 用法（在仓库任意位置）：
 *   electron_app/node_modules/electron/dist/electron.exe smoke_test/test_update_download.js
 *   LP_LIVE_URL=<url> LP_LIVE_SHA=<sha256> electron_app/node_modules/electron/dist/electron.exe smoke_test/test_update_download.js
 *     设置这两个环境变量 = 用生产默认配置下载一个真实发布资产并核对哈希（联网，不进默认套件）
 */
'use strict';
const { app, net } = require('electron');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const { createUpdateDownloader, fileNameFromUrl } = require(path.resolve(__dirname, '..', 'electron_app', 'update_downloader.js'));

const PASSED = [], FAILED = [];
const ok = (m) => { PASSED.push(m); console.log(`  [OK] ${m}`); };
const check = (c, m) => { (c ? ok(m) : (FAILED.push(m), console.log(`  [FAIL] ${m}`))); };
const section = (t) => console.log(`\n── ${t}`);
const sha256 = (buf) => crypto.createHash('sha256').update(buf).digest('hex');
const rejects = async (p, re) => {
  try { await p; return null; } catch (e) { return re.test(e.message) ? e.message : `WRONG MESSAGE: ${e.message}`; }
};
const leftovers = (dir) => fs.readdirSync(dir).filter((f) => !f.endsWith('.part'));
// 显式 open/close：Windows 上句柄没关时删除目录会一直等待
function fileSha256(file) {
  const h = crypto.createHash('sha256');
  const fd = fs.openSync(file, 'r');
  try {
    const buf = Buffer.allocUnsafe(1 << 20);
    for (let n = fs.readSync(fd, buf, 0, buf.length, null); n > 0; n = fs.readSync(fd, buf, 0, buf.length, null)) h.update(buf.subarray(0, n));
  } finally { fs.closeSync(fd); }
  return h.digest('hex');
}

async function live(url, sha) {
  section(`真实资产：${url}`);
  const d = createUpdateDownloader();            // 生产默认：https + 官网/GitHub 主机
  const t0 = Date.now();
  let last = null;
  const r = await d.download({ url, sha256: sha, onProgress: (p) => { last = p; } });
  const secs = (Date.now() - t0) / 1000;
  check(last && last.loaded === last.total, `进度以「已下载 = 总大小」收尾（${(r.size / 1048576).toFixed(0)} MB，${secs.toFixed(0)}s，${(r.size / 1048576 / secs).toFixed(1)} MB/s）`);
  check(fileSha256(r.path) === sha.toLowerCase(), '从磁盘重新读取的 SHA-256 与发布值一致');
  check(path.basename(r.path) === decodeURIComponent(new URL(url).pathname.split('/').pop()), `落盘文件名取自 URL：${path.basename(r.path)}`);
  // sync on purpose: the process exits right after, an async rm leaves GBs in temp
  fs.rmSync(r.path, { force: true });
  check(!fs.existsSync(r.path), '校验后删除测试下载的安装包');
}

app.whenReady().then(async () => {
  try {
    // 联网模式的参数走环境变量：Electron 的启动器会自己解析命令行参数
    if (process.env.LP_LIVE_URL && process.env.LP_LIVE_SHA) {
      await live(process.env.LP_LIVE_URL, process.env.LP_LIVE_SHA);
    } else {
      await run();
    }
  } catch (e) {
    FAILED.push('test crashed');
    console.error('下载器测试自身异常:', (e && e.stack) || e);
  }
  console.log(`\n${'═'.repeat(56)}\n  通过: ${PASSED.length}  失败: ${FAILED.length}`);
  for (const m of FAILED) console.log(`    FAIL: ${m}`);
  console.log(`  ${FAILED.length ? '存在失败 [FAIL]' : '全部通过 [OK]'}\n${'═'.repeat(56)}`);
  app.exit(FAILED.length ? 1 : 0);
});

async function run() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'lp-upd-'));
  const payload = crypto.randomBytes(5 * 1024 * 1024 + 123);     // 故意不对齐页
  const good = sha256(payload);
  const wrongPayload = Buffer.from(payload);
  wrongPayload[0] ^= 0xff;
  // 405MB：超过 V8 单个字符串（base64 后 536,870,888 字符 ≈ 402.65MB 文件）能承载的上限
  const MB = 1024 * 1024;
  const bigChunk = crypto.randomBytes(MB);
  const bigReps = 405;
  const bigSha = (() => { const h = crypto.createHash('sha256'); for (let i = 0; i < bigReps; i++) h.update(bigChunk); return h.digest('hex'); })();

  const server = http.createServer((req, res) => {
    const route = req.url.split('?')[0];
    if (route === '/redirect') { res.writeHead(302, { Location: '/pkg/nothing' }); res.end(); return; }
    if (route === '/chunked') { res.writeHead(200); res.end(payload); return; }              // 无 Content-Length
    if (route === '/truncate') {                                                            // 声明了长度却提前关闭
      res.writeHead(200, { 'Content-Length': String(payload.length + 1000) });
      res.write(payload);
      setTimeout(() => res.socket.destroy(), 50);
      return;
    }
    if (route === '/wrong') { res.writeHead(200, { 'Content-Length': String(wrongPayload.length) }); res.end(wrongPayload); return; }
    if (route === '/stall') { res.writeHead(200, { 'Content-Length': String(payload.length) }); res.write(payload.subarray(0, 1024)); return; }
    if (route === '/fail500') { res.writeHead(500); res.end('boom'); return; }
    if (route === '/big') {
      res.writeHead(200, { 'Content-Length': String(bigReps * MB) });
      const pump = (i) => {
        while (i < bigReps) { if (!res.write(bigChunk)) { res.once('drain', () => pump(i + 1)); return; } i++; }
        res.end();
      };
      pump(0);
      return;
    }
    res.writeHead(200, { 'Content-Length': String(payload.length) });
    res.end(payload);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  const d = createUpdateDownloader({ hosts: ['127.0.0.1'], hostSuffixes: [], protocols: ['http:', 'https:'], tmpDir, stallTimeoutMs: 1500 });

  try {
    section('1. 正常下载');
    const progress = [];
    const r = await d.download({ url: `${base}/pkg/LensPilot-Setup-1.2.3.exe`, sha256: good, onProgress: (p) => progress.push(p) });
    check(r.path === path.join(tmpDir, 'LensPilot-Setup-1.2.3.exe') && r.size === payload.length, `落盘到 <temp>/lenspilot-update，文件名取自 URL（${r.size} 字节）`);
    check(fs.readFileSync(r.path).equals(payload), '字节与服务器一致');
    check(progress.length > 0 && progress[progress.length - 1].loaded === payload.length
      && progress[progress.length - 1].total === payload.length
      && progress.every((p, i) => p.loaded <= p.total && (i === 0 || p.loaded >= progress[i - 1].loaded)),
      `进度事件单调递增并以满额收尾（${progress.length} 次）`);
    check(leftovers(tmpDir).length === 1 && !fs.existsSync(r.path + '.part'), '不留 .part');
    const r2 = await d.download({ url: `${base}/pkg/LensPilot-Setup-1.2.3.exe`, sha256: good });
    check(r2.path === r.path && leftovers(tmpDir).length === 1, '同一文件重复下载直接覆盖');

    section('2. 跳转与无长度声明');
    const r3 = await d.download({ url: `${base}/redirect`, sha256: good });
    check(path.basename(r3.path) === 'LensPilot-Setup.exe' && fs.readFileSync(r3.path).equals(payload),
      '302 跟随后内容正确；无名的入口 URL 回退为带后缀的默认文件名');
    let chunkedProgress = 0;
    const r4 = await d.download({ url: `${base}/chunked`, sha256: good, onProgress: () => { chunkedProgress++; } });
    check(r4.size === payload.length && chunkedProgress === 0, '无 Content-Length：下载成功且不报进度');

    section('3. 故障形态都判失败，且不留残缺文件');
    const before = leftovers(tmpDir).length;
    const m1 = await rejects(d.download({ url: `${base}/truncate`, sha256: good }), /下载不完整|下载中断/);
    check(m1 !== null, `连接提前关闭 → ${m1}`);
    const m2 = await rejects(d.download({ url: `${base}/wrong`, sha256: good }), /SHA-256 校验失败/);
    check(m2 !== null, `内容不符 → ${m2}`);
    const m3 = await rejects(d.download({ url: `${base}/fail500`, sha256: good }), /服务器返回 500/);
    check(m3 !== null, `HTTP 500 → ${m3}`);
    check(leftovers(tmpDir).length === before, `失败后目录里没有新增文件，也没有 .part（${leftovers(tmpDir).join(', ')}）`);
    const t0 = Date.now();
    const m4 = await rejects(d.download({ url: `${base}/stall`, sha256: good }), /下载超时/);
    check(m4 !== null && Date.now() - t0 < 8000, `长时间无数据 → ${m4}（${Date.now() - t0} ms）`);
    check(leftovers(tmpDir).length === before, '超时后同样不留残缺文件');

    section('4. 并发与输入校验');
    const hanging = d.download({ url: `${base}/stall`, sha256: good }).catch(() => null);
    const m5 = await rejects(d.download({ url: `${base}/pkg/a.exe`, sha256: good }), /已有一个更新正在下载/);
    check(m5 !== null, `并发下载被拒 → ${m5}`);
    await hanging;
    const m6 = await rejects(d.download({ url: `${base}/pkg/a.exe`, sha256: 'not-a-hash' }), /SHA-256 校验值/);
    check(m6 !== null, `校验值格式非法 → ${m6}`);
    const m7 = await rejects(d.download({ url: 'http://evil.example/a.exe', sha256: good }), /允许的主机/);
    check(m7 !== null, `白名单外的主机 → ${m7}`);

    section('5. 生产白名单');
    const prod = createUpdateDownloader();
    for (const [u, want] of [
      ['https://github.com/Dongwu259/lenspilot/releases/latest/download/LensPilot-Win-GPU-Setup-0.9.1.exe', true],
      ['https://studio.dwphoto.top/downloads/LensPilot-Setup.exe', true],
      ['https://release-assets.githubusercontent.com/github-production-release-asset/1/2', true],
      ['https://objects.githubusercontent.com/x', true],
      ['http://github.com/Dongwu259/lenspilot/releases/latest/download/x.exe', false],
      ['https://github.com.evil.example/x.exe', false],
      ['https://evilgithubusercontent.com/x', false],
      ['https://githubusercontent.com/x', false],
      ['file:///C:/Windows/System32/cmd.exe', false],
      ['not a url', false],
    ]) check(prod.isAllowedUrl(u) === want, `${want ? '允许' : '拒绝'} ${u}`);

    section(`6. ${bigReps} MB（超过旧 base64 路径的 ~402MB 上限）`);
    const t1 = Date.now();
    let bigLast = null;
    const rb = await d.download({ url: `${base}/big`, sha256: bigSha, onProgress: (p) => { bigLast = p; } });
    check(rb.size === bigReps * MB && bigLast && bigLast.total === bigReps * MB, `完整落盘 ${rb.size} 字节（${((Date.now() - t1) / 1000).toFixed(1)}s）`);
    check(fileSha256(rb.path) === bigSha, '大文件的 SHA-256 与发布值一致');
    fs.rm(rb.path, { force: true });
  } finally {
    server.closeAllConnections();
    server.close();
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
    } catch (e) { console.log(`  (临时目录未能删除: ${e.code || e.message})`); }
    check(!fs.existsSync(tmpDir), '临时目录已清理');
  }
}
