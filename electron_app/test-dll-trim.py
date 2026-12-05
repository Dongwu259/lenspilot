#!/usr/bin/env python
"""
test-dll-trim.py — Validate the CUDA DLL trim list by NUMERIC parity.

Moves DLLs out of torch/lib, runs a ResNet-18 inference check in a
subprocess (so DLLs are not locked), restores them, and compares the GPU
results against the CPU results of the same weights and inputs.

Why parity and not "does it run": the original trim list included
cudnn_engines_precompiled64_9.dll. Without it every forward pass still
succeeded and returned plausible scores — they were simply wrong (rank order
scrambled vs CPU). A run/no-run test cannot see that; comparing against CPU
can. Re-run this whenever trim-cuda-dlls.py's REMOVE_PATTERNS changes:

    python test-dll-trim.py            # every DLL individually + the full list
    python test-dll-trim.py --quick    # only the full list (what ships)

Exit code 0 = every shipped removal keeps GPU output equal to CPU output.

Run this script DIRECTLY (not imported). Requires a working CUDA GPU.
"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TORCH_LIB = os.path.expandvars(
    r"%USERPROFILE%\AppData\Local\Programs\Python\Python313\Lib\site-packages\torch\lib"
)
BACKUP_DIR = os.path.join(HERE, "_dll_backup_tmp")


def shipped_trim_list():
    """REMOVE_PATTERNS from trim-cuda-dlls.py (hyphenated name → load by path).
    The list under test is always the one the build actually applies."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("trim_cuda_dlls", os.path.join(HERE, "trim-cuda-dlls.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return list(mod.REMOVE_PATTERNS)

# Exercises every inference shape the app uses: batch scoring (contiguous
# NCHW), single-image passes, the channels-last layout torchvision's ToTensor
# produces (feature extraction / heatmaps), and a Grad-CAM style backward.
# Prints one JSON line with the max |GPU - CPU| difference per shape.
PARITY_TEST = r"""
import json, sys
import torch, torch.nn as nn
import torchvision.models as models
torch.manual_seed(0)
model = models.resnet18(weights=None)
model.fc = nn.Sequential(nn.Dropout(0.3), nn.Linear(512, 256), nn.ReLU(inplace=True),
                         nn.Dropout(0.15), nn.Linear(256, 1))
model.eval()
for p in model.parameters():
    p.requires_grad_(False)
x = torch.rand(16, 3, 224, 224)
with torch.no_grad():
    ref = model(x)                      # CPU reference
xin = x[:1].clone().requires_grad_(True)
model(xin).sum().backward()
ref_grad = xin.grad.clone()
dev = torch.device('cuda')
m = model.to(dev)
out = {}

def shape(key, fn):
    # One shape at a time: a missing engine may raise, a wrong engine may
    # return silently bad numbers — both must be reported, neither may hide
    # the results of the other shapes.
    try:
        y = fn()
        out[key] = float((y - ref[:y.shape[0]]).abs().max()) if key != 'input_grad' \
            else float((y - ref_grad).abs().max())
    except Exception as e:
        out[key] = None
        out[key + '_error'] = f"{type(e).__name__}: {e}"[:160]

with torch.no_grad():
    shape('batch', lambda: m(x.to(dev)).cpu())
    shape('single', lambda: torch.cat([m(x[i:i + 1].to(dev)).cpu() for i in range(4)]))
    shape('channels_last', lambda: m(x[:4].to(dev).permute(0, 2, 3, 1).contiguous()
                                     .permute(0, 3, 1, 2)).cpu())
def _grad():
    xg = x[:1].to(dev).requires_grad_(True)
    m(xg).sum().backward()
    return xg.grad.cpu()
shape('input_grad', _grad)
print("PARITY " + json.dumps(out))
"""


def run_parity():
    """Run the parity check in a subprocess. Returns the parsed dict, or {'error': ...}."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", PARITY_TEST],
            capture_output=True, text=True, timeout=300,
            encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"error": "timeout after 300s"}
    for line in result.stdout.splitlines():
        if line.startswith("PARITY "):
            return json.loads(line[len("PARITY "):])
    return {"error": "no result; stderr tail: " + result.stderr.strip()[-400:]}


def size_mb(names):
    total = 0
    for name in names:
        for p in (os.path.join(TORCH_LIB, name), os.path.join(BACKUP_DIR, name)):
            if os.path.exists(p):
                total += os.path.getsize(p)
    return total / (1024 * 1024)


def move_out(names):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    moved = []
    for name in names:
        src, dst = os.path.join(TORCH_LIB, name), os.path.join(BACKUP_DIR, name)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.move(src, dst)
            moved.append(name)
    return moved


def move_back(names):
    for name in names:
        src, dst = os.path.join(BACKUP_DIR, name), os.path.join(TORCH_LIB, name)
        if os.path.exists(src):
            shutil.move(src, dst)


def restore_leftovers():
    """A crashed earlier run must never leave the dev torch install crippled."""
    if os.path.isdir(BACKUP_DIR):
        for f in os.listdir(BACKUP_DIR):
            dst = os.path.join(TORCH_LIB, f)
            if not os.path.exists(dst):
                shutil.move(os.path.join(BACKUP_DIR, f), dst)
        shutil.rmtree(BACKUP_DIR)


def main():
    quick = "--quick" in sys.argv
    if not os.path.isdir(TORCH_LIB):
        print(f"ERROR: torch/lib not found at {TORCH_LIB}")
        return 2
    restore_leftovers()

    shipped = shipped_trim_list()
    # The known-bad control: must FAIL parity, proving the harness can catch it.
    control = "cudnn_engines_precompiled64_9.dll"

    print("=" * 72)
    print("CUDA DLL trim — GPU vs CPU numeric parity")
    print(f"torch/lib: {TORCH_LIB}")
    print("=" * 72)

    print("\n[baseline] all DLLs present")
    base = run_parity()
    if "error" in base:
        print(f"    FAIL — cannot establish baseline on this machine: {base['error']}")
        return 2
    base_max = max(v for v in base.values() if isinstance(v, float))
    # Correct kernels agree with CPU to float32 noise; the wrong-engine build
    # differed by ~0.04–0.09 in the score logit (≈0.4–0.8 on the 1–10 scale).
    tol = max(2e-3, 10 * base_max)
    print(f"    GPU-vs-CPU noise: {base_max:.2e}  (tolerance for trimmed sets: {tol:.2e})")

    failures = 0

    def check(label, names, expect_ok=True):
        nonlocal failures
        moved = move_out(names)
        if not moved:
            print(f"\n[{label}] nothing to remove (already absent) — skipped")
            return
        time.sleep(0.3)
        try:
            r = run_parity()
        finally:
            move_back(names)
        if "error" in r:
            ok = False
            detail = r["error"]
        else:
            diffs = {k: v for k, v in r.items() if not k.endswith("_error")}
            errors = {k: v for k, v in r.items() if k.endswith("_error")}
            worst_key = max(diffs, key=lambda k: (diffs[k] is not None, diffs[k] or 0))
            ok = not errors and diffs[worst_key] <= tol
            parts = []
            if errors:
                parts.append("; ".join(f"{k[:-6]} FAILED ({v})" for k, v in errors.items()))
            for k, v in diffs.items():
                parts.append(f"{k} diff {v:.2e}" if v is not None else f"{k} n/a")
            detail = " | ".join(parts)
        verdict = "OK" if ok else "DIFFERS"
        good = (ok == expect_ok)
        if not good:
            failures += 1
        print(f"\n[{label}] -{size_mb(names):.0f} MB  {verdict}: {detail}"
              + ("" if good else "   <-- unexpected"))

    if not quick:
        for name in shipped:
            check(f"only {name}", [name])
    check("control: cudnn_engines_precompiled64_9.dll (must be kept)", [control], expect_ok=False)
    check("SHIPPED trim list (all of REMOVE_PATTERNS)", shipped)

    restore_leftovers()
    print("\n" + "=" * 72)
    print("PASS — shipped trim list keeps GPU output equal to CPU output" if not failures
          else f"FAIL — {failures} unexpected result(s); do NOT ship this trim list")
    print("All DLLs restored to torch/lib.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
