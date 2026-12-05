/**
 * update_downloader.js — streams an update installer to disk (main process).
 *
 * Why not the renderer: it used to fetch the installer and hand it to the main
 * process as one base64 string. V8 caps a string at 2^29-24 chars (~402 MB of
 * file), and FileReader.readAsDataURL does not throw past that — it resolves
 * with '' — so every installer above ~400 MB (the GPU edition) was written as a
 * 0-byte "installer" with no error anywhere. Streaming here has no size limit,
 * keeps the bytes out of the page, verifies SHA-256 before the renderer sees a
 * path, and is not subject to the page's CSP or CORS (the GitHub release URL is
 * blocked by connect-src in the renderer).
 *
 * createUpdateDownloader({ hosts, hostSuffixes, protocols, tmpDir, net,
 *                          stallTimeoutMs }) → { download, isAllowedUrl }
 *   download({ url, sha256, onProgress }) → Promise<{ path, size }>
 *   onProgress({ loaded, total }) is called at most ~4×/s, only when the
 *   server declared a size.
 */
'use strict';

const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');

// version.json is served by the site and points at GitHub Releases; the asset
// download then redirects to *.githubusercontent.com.
const DEFAULT_HOSTS = ['studio.dwphoto.top', 'github.com'];
const DEFAULT_HOST_SUFFIXES = ['.githubusercontent.com'];
const DEFAULT_PROTOCOLS = ['https:'];
const DEFAULT_STALL_TIMEOUT_MS = 120000;

// Name on disk. Only used when the URL's last path segment is a plain file
// name (GitHub's .../latest/download/<name>); anything else — a nameless
// redirect endpoint — gets the platform default, so the file keeps an
// extension install-and-quit can actually open.
function fileNameFromUrl(raw) {
  try {
    const last = decodeURIComponent(new URL(raw).pathname.split('/').pop() || '');
    if (last.includes('.') && /^[\w.\- ]{1,120}$/.test(last)) return last;
  } catch (_) { /* fall through to the default name */ }
  return process.platform === 'darwin' ? 'LensPilot-Setup.dmg' : 'LensPilot-Setup.exe';
}

function createUpdateDownloader(options = {}) {
  const hosts = options.hosts || DEFAULT_HOSTS;
  const hostSuffixes = options.hostSuffixes === undefined ? DEFAULT_HOST_SUFFIXES : options.hostSuffixes;
  const protocols = options.protocols || DEFAULT_PROTOCOLS;
  const tmpDir = options.tmpDir || path.join(os.tmpdir(), 'lenspilot-update');
  const stallTimeoutMs = options.stallTimeoutMs === undefined ? DEFAULT_STALL_TIMEOUT_MS : options.stallTimeoutMs;
  const net = options.net || require('electron').net;
  let busy = false;

  function isAllowedUrl(raw) {
    if (typeof raw !== 'string') return false;
    try {
      const u = new URL(raw);
      const h = u.hostname.toLowerCase();
      return protocols.includes(u.protocol)
        && (hosts.includes(h) || hostSuffixes.some((s) => h.endsWith(s)));
    } catch (_) {
      return false;
    }
  }

  function stream(url, expectedSha, onProgress) {
    return new Promise((resolve, reject) => {
      fs.mkdirSync(tmpDir, { recursive: true });
      // Leftovers of an interrupted run (the app may have been killed mid-download).
      for (const f of fs.readdirSync(tmpDir)) {
        if (f.endsWith('.part')) {
          try { fs.unlinkSync(path.join(tmpDir, f)); } catch (_) { /* best-effort */ }
        }
      }
      const dest = path.join(tmpDir, fileNameFromUrl(url));
      const part = dest + '.part';
      const hash = crypto.createHash('sha256');
      const request = net.request({ method: 'GET', url, redirect: 'follow' });
      let out = null;
      let loaded = 0;
      let declared = 0;
      let done = false;
      let lastEmit = 0;
      let stallTimer = null;

      const stopStallTimer = () => { if (stallTimer) { clearTimeout(stallTimer); stallTimer = null; } };
      const touch = () => {
        stopStallTimer();
        if (!done && stallTimeoutMs > 0) {
          stallTimer = setTimeout(() => fail(new Error('下载超时（服务器长时间没有响应）')), stallTimeoutMs);
        }
      };
      const fail = (err) => {
        if (done) return;
        done = true;
        stopStallTimer();
        if (out) out.destroy();
        request.abort();
        fs.rm(part, { force: true }, () => {});
        // Chromium network errors surface as bare codes ("net::ERR_CONNECTION_RESET")
        const msg = err instanceof Error ? err.message : String(err);
        reject(/net::ERR/.test(msg) ? new Error(`下载中断（${msg}）`)
          : (err instanceof Error ? err : new Error(msg)));
      };

      request.on('response', (response) => {
        if (response.statusCode < 200 || response.statusCode >= 300) {
          fail(new Error(`服务器返回 ${response.statusCode}`));
          return;
        }
        declared = parseInt(response.headers['content-length'] || '0', 10) || 0;
        out = fs.createWriteStream(part);
        out.on('error', fail);
        response.on('data', (chunk) => {
          touch();
          loaded += chunk.length;
          hash.update(chunk);
          if (!out.write(chunk)) {
            // disk slower than the network: pause the socket instead of buffering in RAM
            response.pause();
            out.once('drain', () => response.resume());
          }
          const now = Date.now();
          if (onProgress && declared && now - lastEmit >= 250) {
            lastEmit = now;
            try { onProgress({ loaded, total: declared }); } catch (_) { /* progress is best-effort */ }
          }
        });
        response.on('aborted', () => fail(new Error('下载中断（连接被关闭）')));
        response.on('error', fail);
        response.on('end', () => {
          if (done) return;
          stopStallTimer();
          if (declared && loaded !== declared) {
            fail(new Error(`下载不完整（收到 ${loaded} / ${declared} 字节）`));
            return;
          }
          // a fast transfer may not hit the throttle again: report 100% explicitly
          if (onProgress && declared) {
            try { onProgress({ loaded, total: declared }); } catch (_) { /* progress is best-effort */ }
          }
          out.end(() => {
            if (done) return;
            if (hash.digest('hex') !== expectedSha) {
              fail(new Error('SHA-256 校验失败：下载的文件与发布值不一致，已丢弃'));
              return;
            }
            fs.rename(part, dest, (err) => {
              if (err) { fail(err); return; }
              done = true;
              // end()'s callback fires on "finish", before the descriptor is
              // closed. Resolving only after "close" means nobody launches the
              // installer (or deletes it) while this handle is still open.
              const finish = () => resolve({ path: dest, size: loaded });
              if (out.closed) finish(); else out.once('close', finish);
            });
          });
        });
      });
      request.on('error', fail);
      touch();
      request.end();
    });
  }

  async function download({ url, sha256, onProgress }) {
    if (!isAllowedUrl(url)) throw new Error('更新地址不在允许的主机范围内，已拒绝下载');
    const expectedSha = String(sha256 || '').trim().toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(expectedSha)) throw new Error('缺少有效的 SHA-256 校验值，已拒绝下载');
    if (busy) throw new Error('已有一个更新正在下载');
    busy = true;
    try {
      return await stream(url, expectedSha, onProgress);
    } finally {
      busy = false;
    }
  }

  return { download, isAllowedUrl, tmpDir };
}

module.exports = { createUpdateDownloader, fileNameFromUrl };
