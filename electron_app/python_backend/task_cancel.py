"""task_cancel.py — 跨模块后台任务取消标志（0.12.0）

批量渲染 / HDR 合成 / RAW 堆栈 / 批量导出等长任务共用同一套 task_id 取消位。
`cancel_batch_task` 命令写入这里；各任务在文件/分块边界轮询 is_cancelled()。
"""

import threading

_lock = threading.Lock()
_cancelled = set()


def cancel(task_id):
    if not task_id:
        return False
    with _lock:
        _cancelled.add(str(task_id))
    return True


def is_cancelled(task_id):
    if not task_id:
        return False
    with _lock:
        return str(task_id) in _cancelled


def clear(task_id):
    if not task_id:
        return
    with _lock:
        _cancelled.discard(str(task_id))


def clear_all():
    with _lock:
        _cancelled.clear()
