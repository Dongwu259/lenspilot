"""
eye_detector.py — geometric eye-open detection via facial landmarks (EAR).

Uses a MediaPipe FaceMesh landmark model (converted to ONNX, ~5MB, Apache-2.0)
run through the already-bundled onnxruntime. Pure geometry (Eye Aspect Ratio) —
no learned eye classifier, so it inherits no dataset bias (unlike the old
CEW/MRL-trained eye head). Returns eye_open ∈ [0,1], or None when no reliable
face is found (profiles / no face → don't guess).

Pipeline: Haar face detect → crop → 256×256 → landmark ONNX → 478 landmarks →
Eye Aspect Ratio of both eyes → map to eye_open.
"""
import os
import sys
import threading
import numpy as np

from service import send_log
from utils import get_user_data_dir

# ── model location (bundled ~5MB; searched in a few known spots) ──
_MODEL_NAME = "face_landmarks.onnx"
# YuNet 人脸检测（232KB，MIT，OpenCV Zoo）：Haar 对侧脸/小脸漏检太多，
# 有 YuNet 就用它定位人脸，landmark 仍然负责眼部几何。
_YUNET_NAME = "face_detection_yunet_2023mar.onnx"
_here = os.path.dirname(os.path.abspath(__file__))
_SEARCH = [
    os.path.join(get_user_data_dir(), "model", _MODEL_NAME),
    os.path.join(_here, "..", "model", _MODEL_NAME),
    os.path.join(_here, "model", _MODEL_NAME),
    os.path.join(_here, "..", "..", "_eye_model_scratch", _MODEL_NAME),  # dev
]
# Frozen (PyInstaller) locations: --add-data lands the model under _MEIPASS/model
# (onedir) or next to the service exe. Search these first when packaged.
if getattr(sys, "frozen", False):
    _meipass = getattr(sys, "_MEIPASS", "")
    _exedir = os.path.dirname(sys.executable)
    for _base in (_meipass, _exedir):
        if _base:
            _SEARCH.insert(0, os.path.join(_base, "model", _MODEL_NAME))
            _SEARCH.insert(1, os.path.join(_base, _MODEL_NAME))

# Standard MediaPipe FaceMesh EAR landmark indices (6 per eye).
_R = [33, 160, 158, 133, 153, 144]   # subject's right eye
_L = [362, 385, 387, 263, 373, 380]  # subject's left eye

# EAR → eye_open mapping (validated on real photos: closed≈0.01, half≈0.20, open≈0.31)
_EAR_CLOSED = 0.10
_EAR_OPEN = 0.28

# 状态阈值按「整张脸」校准：闭眼 0.30 / 半睁 0.60。
# 脸级取双眼较小值（任一眼闭 = 这张片子不能当睁眼用），比平均值稳。
_STATE_CLOSED = 0.30
_STATE_HALF = 0.60

_sess = None
_inp_name = None
_lock = threading.Lock()
_face_cc = None
_yunet = None
_yunet_failed = False
_load_failed = False


def _model_path():
    for p in _SEARCH:
        if os.path.exists(p):
            return p
    return None


def _yunet_path():
    for p in _SEARCH:
        q = os.path.join(os.path.dirname(p), _YUNET_NAME)
        if os.path.exists(q):
            return q
    return None


def _ensure_yunet():
    """YuNet 人脸检测器（优先）；不可用返回 None。"""
    global _yunet, _yunet_failed
    if _yunet is not None:
        return _yunet
    if _yunet_failed:
        return None
    with _lock:
        if _yunet is not None:
            return _yunet
        try:
            import cv2
            p = _yunet_path()
            if not p:
                _yunet_failed = True
                return None
            _yunet = cv2.FaceDetectorYN.create(p, "", (320, 320), 0.6, 0.3, 5000)
            return _yunet
        except Exception as e:
            send_log(f"eye_detector: YuNet unavailable ({e}); Haar fallback", "info")
            _yunet_failed = True
            return None


def _face_rects(bgr):
    """人脸框列表 [(x,y,w,h)]：YuNet 优先，失败才用 Haar。"""
    det = _ensure_yunet()
    if det is not None:
        try:
            import cv2
            h, w = bgr.shape[:2]
            # YuNet 在全尺寸 24MP 上又慢又漏；按长边 1024 检测再换算回原图
            scale = min(1.0, 1024.0 / max(h, w, 1))
            img = (cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale))))
                   if scale < 1.0 else bgr)
            det.setInputSize((img.shape[1], img.shape[0]))
            _, faces = det.detect(img)
            if faces is None:
                return []
            inv = 1.0 / scale
            out = [(int(f[0] * inv), int(f[1] * inv),
                    int(f[2] * inv), int(f[3] * inv))
                   for f in faces if float(f[14]) >= 0.60]
            return [r for r in out if r[2] >= 50 and r[3] >= 50]
        except Exception as e:
            send_log(f"eye_detector: YuNet detect failed ({e}); Haar fallback", "warn")
    import cv2
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return [tuple(int(v) for v in f)
            for f in _face_cc.detectMultiScale(gray, 1.1, 5, minSize=(80, 80))]


def _ensure_loaded():
    """Lazy-load the landmark ONNX + Haar cascade. Returns True if ready."""
    global _sess, _inp_name, _face_cc, _load_failed
    if _sess is not None:
        return True
    if _load_failed:
        return False
    with _lock:
        if _sess is not None:
            return True
        try:
            import onnxruntime as ort
            import cv2
            mp = _model_path()
            if not mp:
                _load_failed = True
                return False
            _sess = ort.InferenceSession(mp, providers=["CPUExecutionProvider"])
            _inp_name = _sess.get_inputs()[0].name
            _face_cc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
            send_log("eye_detector: landmark model loaded", "info")
            return True
        except Exception as e:
            send_log(f"eye_detector load failed: {e}", "warn")
            _load_failed = True
            return False


def _ear(pts, idx):
    p = [pts[i] for i in idx]
    d = lambda a, b: float(np.linalg.norm(np.array(a[:2]) - np.array(b[:2])))
    horiz = 2.0 * d(p[0], p[3]) + 1e-6
    return (d(p[1], p[5]) + d(p[2], p[4])) / horiz


def _openness(ear):
    """EAR → [0,1]（0=闭眼，1=睁眼）。"""
    v = (ear - _EAR_CLOSED) / (_EAR_OPEN - _EAR_CLOSED)
    return float(max(0.0, min(1.0, v)))


def _state(openness):
    return "open" if openness >= _STATE_HALF else (
        "half_open" if openness >= _STATE_CLOSED else "closed")


def _imread_unicode(path):
    """cv2.imread for any path. OpenCV opens files with a narrow fopen, so on
    Windows it silently returns None for every path outside the ANSI code page
    — a Chinese folder or user name made eye detection "find no face"."""
    import numpy as np
    import cv2
    try:
        buf = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


# 眼部 landmark 索引（FaceMesh 478）：4 个点估计眼部外接框
_EYE_RECT_IDX = {"right": [33, 133, 159, 145], "left": [362, 263, 386, 374]}


def _face_landmarks(bgr, rect):
    """单张人脸 → (478 个 landmark, 裁剪原点, 裁剪尺寸)。失败返回 None。"""
    import cv2
    x, y, w, h = rect
    m = int(0.15 * w)
    x0, y0 = max(0, x - m), max(0, y - m)
    x1, y1 = min(bgr.shape[1], x + w + m), min(bgr.shape[0], y + h + m)
    if x1 - x0 < 40 or y1 - y0 < 40:
        return None
    crop = cv2.cvtColor(bgr[y0:y1, x0:x1], cv2.COLOR_BGR2RGB)
    inp = cv2.resize(crop, (256, 256)).astype(np.float32) / 255.0
    out = _sess.run(None, {_inp_name: inp[None]})
    lm = np.array(out[0]).reshape(-1, 3)  # (478, 3) in 256-px space
    if lm.shape[0] < 468:
        return None
    return lm, (x0, y0), (x1 - x0, y1 - y0)


def _eye_rect(lm, key, origin, size):
    pts = lm[_EYE_RECT_IDX[key]][:, :2]
    sx, sy = size[0] / 256.0, size[1] / 256.0
    xs = pts[:, 0] * sx + origin[0]
    ys = pts[:, 1] * sy + origin[1]
    return [int(xs.min()), int(ys.min()),
            max(1, int(xs.max() - xs.min())), max(1, int(ys.max() - ys.min()))]


def detect_faces(bgr_or_path, max_faces=3):
    """检测人脸 → 每张脸的睁眼度与眼部框（landmark EAR 几何）。

    返回 [{face_rect, eyes: [{state, openness, rect}], openness, state}]；
    landmark 模型不可用返回 None；可用但没检测到脸返回 []。
    只取面积最大的 max_faces 张（与旧 Haar 路径一致）。
    """
    if not _ensure_loaded():
        return None
    try:
        import cv2
        if isinstance(bgr_or_path, str):
            bgr = _imread_unicode(bgr_or_path)
        else:
            bgr = bgr_or_path
        if bgr is None:
            return []
        faces = _face_rects(bgr)
        if not faces:
            return []
        faces = sorted(faces, key=lambda f: -f[2] * f[3])[:max(1, int(max_faces))]
        out = []
        for (x, y, w, h) in faces:
            got = _face_landmarks(bgr, (x, y, w, h))
            if not got:
                continue
            lm, origin, size = got
            eyes, vals = [], []
            for key in ("right", "left"):
                o = _openness(_ear(lm, _R if key == "right" else _L))
                vals.append(o)
                eyes.append({"state": _state(o), "openness": round(o, 3),
                             "rect": _eye_rect(lm, key, origin, size)})
            avg = min(vals) if vals else 0.0
            out.append({"face_rect": [int(x), int(y), int(w), int(h)],
                        "eyes": eyes, "openness": round(avg, 3),
                        "state": _state(avg)})
        return out
    except Exception as e:
        send_log(f"detect_faces failed: {e}", "warn")
        return None


def eye_open_score(bgr_or_path):
    """Return eye_open ∈ [0,1] (1=wide open, 0=closed), or None if no reliable
    face. Accepts a BGR numpy array (cv2) or a file path. Never raises."""
    faces = detect_faces(bgr_or_path, max_faces=1)
    if not faces:
        return None
    return float(faces[0]["openness"])


def available():
    return _model_path() is not None
