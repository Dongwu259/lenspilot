#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_backend_resilience.py — 后端跨设备健壮性回归（脱离 Electron，直接 import 模块）

每一条都对应开源版 0.9.0 实测过的缺陷；任何一个失败都意味着某类用户环境下功能会静默失效：

  1. USERNAME 缺失兜底      —— 受限环境变量下 torchvision 导入链调 getpass.getuser()，
                                Windows 上无用户名则 PyTorch 模型永远加载不了
  2. 错误响应格式            —— 空消息异常曾以 {"result": {}} 形式被当成成功
  3. 加载失败分类            —— 运行库/DLL 故障不应触发 130MB 强制重下载
  4. GPU 自检与 CPU 回退     —— 显卡能列出但前向失败（旧架构/驱动/cuDNN 引擎）时，
                                不能每张图都判失败，要落到 CPU 并说明原因
  5. OpenCV 中文路径         —— cv2.imread/imwrite 在中文目录下静默失败
  6. 下载截断检测            —— 连接提前关闭时不得把残缺文件当成下载完成
  7. 旧版评分缓存失效        —— 0.9.0 GPU 版算错的分缓存在旧键下，升级后不能继续命中

用法：python smoke_test/test_backend_resilience.py
需要 GPU 的用例在无 CUDA/MPS 的机器上自动跳过。
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(os.path.dirname(HERE), "electron_app", "python_backend")
sys.path.insert(0, BACKEND)

PASSED = []
FAILED = []


def ok(msg):
    PASSED.append(msg)
    print(f"  [OK] {msg}")


def check(cond, msg):
    if cond:
        ok(msg)
    else:
        FAILED.append(msg)
        print(f"  [FAIL] {msg}")


def skip(msg):
    print(f"  [SKIP] {msg}")


def section(t):
    print(f"\n── {t}")


# ── 1. USERNAME 兜底 ──
section("1. USERNAME 缺失时的导入兜底")
_env = {k: v for k, v in os.environ.items() if k.upper() not in ("USERNAME", "USER", "LOGNAME")}
_env["PYTHONIOENCODING"] = "utf-8"
_probe = f"import sys; sys.path.insert(0, {BACKEND!r}); import torchvision"


def _sub(code):
    return subprocess.run([sys.executable, "-c", code], env=_env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300)


try:
    bare = _sub(_probe)
    guarded = _sub(f"import sys; sys.path.insert(0, {BACKEND!r}); import service; {_probe}")
    if bare.returncode == 0:
        skip("本机 torch/torchvision 不依赖 USERNAME（旧版本或其他平台），无需兜底")
    else:
        check("No username set" in (bare.stderr + bare.stdout),
              "对照组：无 USERNAME 直接 import torchvision 失败（复现原缺陷）")
    check(guarded.returncode == 0, f"import service 后再 import torchvision 成功: {(guarded.stderr or '')[-160:]}")
except subprocess.TimeoutExpired:
    skip("子进程导入超时（torch 首次导入过慢）")

import service  # noqa: E402

# ── 2. 错误响应格式 ──
section("2. 错误响应格式")
check(service._format_error(RuntimeError()) == "RuntimeError", "空消息异常仍产出非空 error")
check(service._format_error(ValueError("x")) == "ValueError: x", "普通异常带类型名")
check(service._format_error("") == "", "空字符串不误判为错误")

import contextlib

_out = io.StringIO()
with contextlib.redirect_stdout(_out), contextlib.redirect_stderr(io.StringIO()):
    service._run_handler("id-a", lambda p: (_ for _ in ()).throw(SystemExit(3)), {})
resp = json.loads(_out.getvalue().strip())
check(resp.get("id") == "id-a" and "SystemExit" in resp.get("error", "") and "result" not in resp,
      "handler 抛 SystemExit 仍回错误响应（而不是让前端等超时）")

# ── 3. 加载失败分类 ──
section("3. 加载失败分类")
import model_loader as ml  # noqa: E402

check(ml.is_repairable_load_error(RuntimeError("unexpected EOF, expected 131072 more bytes")) is True,
      "截断的权重文件 → 可通过重新下载修复")
check(ml.is_repairable_load_error(EOFError()) is True, "EOFError → 可修复")
check(ml.is_repairable_load_error(ImportError("No module named 'x'")) is False, "ImportError → 环境问题，不重下")
check(ml.is_repairable_load_error(OSError("DLL load failed while importing torch_cuda")) is False,
      "DLL 加载失败 → 环境问题，不重下")
check(ml.is_repairable_load_error(RuntimeError("CUDA error: no kernel image is available")) is False,
      "CUDA 错误 → 不重下")
check("运行库加载失败" in ml.describe_load_error(OSError("DLL load failed while importing torch_cuda")),
      "DLL 故障给出面向用户的中文说明")

# ── 4. GPU 自检与 CPU 回退 ──
section("4. GPU 自检与 CPU 回退")
_work = tempfile.mkdtemp(prefix="lp-resilience-")
os.environ["APS_USER_DATA"] = _work
os.makedirs(os.path.join(_work, "model"))
import numpy as np  # noqa: E402
import torch  # noqa: E402
import photo_scorer as ps  # noqa: E402

# 合成一个随机初始化的 checkpoint（键布局与服务端一致），测试不依赖网络或真实权重
_scorer = ml.ResNet18Scorer()
_sd = {}
for k, v in _scorer.backbone.state_dict().items():
    _sd[("aesthetic_head." + k[3:]) if k.startswith("fc.") else ("backbone." + k)] = v
torch.save({"model_state_dict": _sd}, os.path.join(_work, "model", "best_model.pth"))
with open(os.path.join(_work, "model", "resnet18.yaml"), "w", encoding="utf-8") as f:
    f.write("data:\n  img_size: 224\nlabel:\n  normalize: true\n  score_range: [1.0, 10.0]\n")

_events = []
_service_write = service._write
service._write = lambda obj, noblock=False: _events.append(obj)
_BROKEN = RuntimeError("CUDA error: no kernel image is available for execution on the device")


def _arm_broken_forward(backbone=None):
    """让 backbone 在输入位于显卡上时抛错 —— 模拟旧架构/驱动/cuDNN 引擎不可用。"""
    backbone = backbone if backbone is not None else ml._model.backbone
    orig = backbone.forward

    def forward(x, *a, **kw):
        if getattr(x, "is_cuda", False):
            raise _BROKEN
        return orig(x, *a, **kw)

    backbone.forward = forward


def _disarm():
    if ml._model is not None:
        try:
            del ml._model.backbone.forward
        except AttributeError:
            pass


def _random_images(n=3):
    from PIL import Image
    return [Image.fromarray(np.random.randint(0, 255, (64, 48, 3), dtype=np.uint8)) for _ in range(n)]


_pils = _random_images()   # 固定一批输入：GPU 结果与回退到 CPU 后的结果必须对得上

try:
    ml.load_model(backend="pytorch")
    on_gpu = ml._device.type in ("cuda", "mps")
    if on_gpu:
        _x = [ml.preprocess_image(p) for p in _pils]
        check(ml.gpu_fallback_reason() is None and ml._device.type != "cpu", "健康显卡：自检通过，保持 GPU 推理")
        ref_gpu = ml.infer_batch(_x)

        # 运行期失败 → 回退
        _events.clear()
        _arm_broken_forward()
        scores = ml.infer_batch(_x)
        check(ml._device.type == "cpu" and len(scores) == 3 and all(np.isfinite(scores)),
              "推理期显卡报错 → 自动回退 CPU，仍返回有效分数")
        check(any(e.get("event") == "model_fallback" and "no kernel image" in e["data"]["reason"] for e in _events),
              "发出 model_fallback 事件并带上原因")
        check("fallback_reason" in ps._model_result(ml._model, ml._device, "pytorch", ml._config),
              "load_model 返回值带 fallback_reason 供前端提示")
        check(np.allclose(ref_gpu, scores, atol=1e-2),
              "回退 CPU 后同一批输入的分数与显卡结果一致（不是另一套数）")
        _disarm()

        # 加载期失败（自检）→ 回退
        ps._model_loader_reset()
        _events.clear()
        _orig_load = ml.ResNet18Scorer.load_and_return_state

        def _load_then_break(self, path, device):
            out = _orig_load(self, path, device)
            _arm_broken_forward(self.backbone)
            return out

        ml.ResNet18Scorer.load_and_return_state = _load_then_break
        try:
            result = ml.load_model(backend="pytorch")
        finally:
            ml.ResNet18Scorer.load_and_return_state = _orig_load
        _disarm()
        scores = ml.infer_batch(_x)
        check(ml._device.type == "cpu" and "no kernel image" in (ml.gpu_fallback_reason() or "")
              and len(scores) == 3, "加载自检失败 → 直接以 CPU 加载完成（首张图就不会是 ×）")
        check("fallback_reason" in ps._model_result(ml._model, ml._device, "pytorch", ml._config),
              "自检失败时 load_model 返回值同样带 fallback_reason")
        check(np.allclose(ref_gpu, scores, atol=1e-2), "自检回退后的分数与显卡结果一致")
    else:
        skip("本机无可用 CUDA/MPS，跳过 GPU 回退用例")
finally:
    _disarm()
    service._write = _service_write
    ps._model_loader_reset()

# ── 5. OpenCV 中文路径 ──
section("5. OpenCV 中文路径")
try:
    import cv2
    import eye_detector
    import photo_merge
    _zh_dir = os.path.join(_work, "中文 目录")
    os.makedirs(_zh_dir, exist_ok=True)
    _zh_path = os.path.join(_zh_dir, "照片 #1 % é.jpg")
    _img = (np.random.rand(64, 96, 3) * 255).astype("uint8")
    _ok_enc, _buf = cv2.imencode(".jpg", _img)
    with open(_zh_path, "wb") as f:
        f.write(_buf.tobytes())
    if cv2.imread(_zh_path) is None:
        ok("（对照组）cv2.imread 读不了中文路径 —— 正是线上静默失败的原因")
    else:
        skip("（对照组）本机 OpenCV 能直接读中文路径（系统启用了 UTF-8 或构建不同）")
    _back = eye_detector._imread_unicode(_zh_path)
    check(_back is not None and _back.shape[:2] == (64, 96), "eye_detector 可读中文/特殊字符路径")

    # cv2.Stitcher 是 C 扩展类型，不能直接打桩 → 用一个假 cv2 模块替换 sys.modules
    import types

    class _FakeStitcher:
        @staticmethod
        def create(_mode=None):
            return _FakeStitcher()

        def stitch(self, images):
            return 0, _img   # 0 == cv2.Stitcher_OK

    _fake_cv2 = types.SimpleNamespace(
        Stitcher=_FakeStitcher, Stitcher_PANORAMA=cv2.Stitcher_PANORAMA, Stitcher_OK=cv2.Stitcher_OK,
        cvtColor=cv2.cvtColor, COLOR_RGB2BGR=cv2.COLOR_RGB2BGR,
        imencode=cv2.imencode, IMWRITE_JPEG_QUALITY=cv2.IMWRITE_JPEG_QUALITY)
    _src = os.path.join(_work, "a.jpg")
    with open(_src, "wb") as f:
        f.write(_buf.tobytes())
    _real_cv2 = sys.modules["cv2"]
    sys.modules["cv2"] = _fake_cv2
    try:
        with contextlib.redirect_stdout(io.StringIO()):    # send_log 走 stdout
            r = photo_merge.handle_merge_panorama({"paths": [_src, _src], "dest_dir": _zh_dir})
    finally:
        sys.modules["cv2"] = _real_cv2
    check(r.get("ok") and os.path.exists(r.get("path", "")), "全景拼接输出到中文目录：报成功且文件真实存在")
except ImportError:
    skip("未安装 opencv")

# ── 6. 下载截断检测 ──
section("6. 下载截断检测")
_PAYLOAD = os.urandom(300_000)


class _H(BaseHTTPRequestHandler):
    truncate = False

    def log_message(self, *a):
        pass

    def _length(self):
        return len(_PAYLOAD) if self.truncate else len(_PAYLOAD)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(_PAYLOAD)))
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(_PAYLOAD)))
        self.end_headers()
        if self.truncate:
            self.wfile.write(_PAYLOAD[: len(_PAYLOAD) // 2])   # 提前关连接，无异常
            self.close_connection = True
        else:
            self.wfile.write(_PAYLOAD)


_srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
_base = f"http://127.0.0.1:{_srv.server_address[1]}/model.bin"
try:
    _dst = os.path.join(_work, "ok.bin")
    with contextlib.redirect_stdout(io.StringIO()):        # 进度事件走 stdout
        _done = ml._download_one_file(_base, _dst, "model.bin", "d")
    check(_done is True and os.path.getsize(_dst) == len(_PAYLOAD), "完整下载：成功落盘且大小一致")
    _H.truncate = True
    _dst = os.path.join(_work, "truncated.bin")
    _out = io.StringIO()
    _stdout, sys.stdout = sys.stdout, _out
    try:
        raised = None
        try:
            ml._download_one_file(_base, _dst, "model.bin", "d")
        except Exception as e:  # noqa: BLE001
            raised = e
    finally:
        sys.stdout = _stdout
        _H.truncate = False
    check(raised is not None and not os.path.exists(_dst) and not os.path.exists(_dst + ".tmp"),
          "截断下载：判为失败并重试，不留下残缺文件")
finally:
    _srv.shutdown()
    shutil.rmtree(_work, ignore_errors=True)

# ── 7. 旧版评分缓存失效 ──
section("7. 旧版 GPU 评分缓存失效")
import contextlib
import sqlite3

import score_cache
import photo_scorer

# 0.9.0 GPU 版用裁坏的 cuDNN 算出的分，缓存在 `pytorch_<file>_<size>` 键下；
# 照片没变 → mtime/size 校验通过 → 升级后仍会原样命中。新键带修订号，旧键在加载后被退役。
_work = tempfile.mkdtemp(prefix="aps_retire_")
_tmp_db = os.path.join(_work, "scores.db")


def _tmp_connect():
    c = sqlite3.connect(_tmp_db, timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    return c


def _tmp_release(c):
    try:
        c.close()
    except Exception:
        pass


_real_connect, _real_release = score_cache._connect, score_cache._release
score_cache._connect, score_cache._release = _tmp_connect, _tmp_release
try:
    score_cache._init()
    _pth = os.path.join(_work, "best_model.pth")
    with open(_pth, "wb") as f:
        f.write(b"x" * 1000)
    _a, _b = os.path.join(_work, "a.jpg"), os.path.join(_work, "b.jpg")
    for _p in (_a, _b):
        with open(_p, "wb") as f:
            f.write(b"jpeg")
    _mtime, _size = int(os.stat(_a).st_mtime), os.stat(_a).st_size
    _legacy = "pytorch_best_model.pth_1000"          # 0.9.0 的键
    _onnx = "onnx_best_model.onnx_12345"
    # 模拟升级前的缓存：GPU 算错的分（a 带手动「保留」）+ ONNX 的正常分
    score_cache.put(_a, _legacy, _mtime, _size, 9.9, 1, 1, False, "")
    score_cache.set_manual(_a, _legacy, 1)
    score_cache.put(_b, _legacy, _mtime, _size, 0.2, 1, 1, False, "")
    score_cache.put(_a, _onnx, _mtime, _size, 4.5, 1, 1, False, "")
    check(score_cache.get(_a, _legacy, _mtime, _size)["score"] == 9.9,
          "（对照组）旧键下的错分，照片没变就会被原样命中")

    _saved = (ml._backend, ml._model_file_path, ml._model_file_size)
    try:
        ml._backend, ml._model_file_path, ml._model_file_size = "pytorch", _pth, 1000
        _new = ml.model_version()
        check(_new != _legacy and ml.legacy_model_versions() == [_legacy],
              "PyTorch 缓存键带修订号，并能给出对应的旧键")
        # 真实接线：模型加载完成的汇报里做退役，并把数量带回给界面
        with contextlib.redirect_stdout(io.StringIO()):
            photo_scorer._report_model_loaded(None, "cpu", "pytorch", None)
            _res = photo_scorer._model_result(None, "cpu", "pytorch", None)
        check(_res.get("retired_scores") == 2, "加载完成即退役旧键下的评分，并告知界面数量")
        check(score_cache.get(_a, _legacy, _mtime, _size) is None, "旧键的错分不再可读")
        check(score_cache.get(_a, _new, _mtime, _size) is None
              and score_cache.get_folder(_work, _new) == [],
              "迁移出的手动标记只是存根行，不会被当成已评分")
        check(score_cache.get_score(_a, _new)["manual_keep"] == 1, "用户的「保留」标记随照片保留")
        check(score_cache.get_score(_b, _new) is None, "没有手动标记的照片不留存根")
        check(score_cache.get(_a, _onnx, _mtime, _size)["score"] == 4.5, "ONNX 缓存不受影响")
        score_cache.put(_a, _new, _mtime, _size, 4.7, 1, 1, False, "")
        _row = score_cache.get_score(_a, _new)
        check(_row["score"] == 4.7 and _row["manual_keep"] == 1, "重新评分写入新分，手动标记仍在")
        check(score_cache.retire_key(_legacy, _new) == (0, 0), "重复执行无副作用（幂等）")

        ml._backend = "onnx"
        check(ml.legacy_model_versions() == [] and ml.model_version() == "onnx_best_model.pth_1000",
              "ONNX 后端键不变、无需退役")
    finally:
        ml._backend, ml._model_file_path, ml._model_file_size = _saved
finally:
    score_cache._connect, score_cache._release = _real_connect, _real_release
    photo_scorer._last_retired_scores = 0
    shutil.rmtree(_work, ignore_errors=True)

print("\n" + "═" * 56)
print(f"  通过: {len(PASSED)}  失败: {len(FAILED)}")
for m in FAILED:
    print(f"    FAIL: {m}")
print("  " + ("全部通过 [OK]" if not FAILED else "存在失败 [FAIL]"))
print("═" * 56)
sys.exit(1 if FAILED else 0)
