# -*- coding: utf-8 -*-
"""生成任务管理：后台线程执行 + SSE 进度推送 + 断点续跑

任务落盘在 data/jobs/<task_id>/：
- manifest.json  参数快照 + 状态（体积很小，随时可写）
- media/         已合成的音频与已复制的配图（存在即视为完成，续跑不重复合成）
"""
import asyncio
import logging
import shutil
import sys
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

from . import builder

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
JOBS_DIR = BASE_DIR / "data" / "jobs"

# task_id -> task 状态字典
TASKS = {}
# task_id -> {"halt": None|"paused"|"stopped"} 运行中任务的暂停/停止请求
CONTROLS = {}
# task_id -> 订阅者 queue 集合
SUBSCRIBERS = defaultdict(set)
# 主事件循环（server 启动时注入，用于跨线程安全推送）
MAIN_LOOP = None

# 可继续的状态（暂停 / 停止 / 上次运行被中断 / 出错）
RESUMABLE = ("paused", "stopped", "interrupted", "error")

# SetThreadExecutionState 标志位（Windows）
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def _keep_awake(enable):
    """任务运行期间阻止系统自动睡眠（不影响关屏），避免长批任务被挂起

    该状态是线程级的，必须在执行任务的后台线程里调用；线程结束时自动失效。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        flag = (_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED) if enable else _ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flag)
    except Exception as e:
        logger.warning("设置防睡眠失败（不影响生成）：%s", e)


def set_main_loop(loop):
    global MAIN_LOOP
    MAIN_LOOP = loop


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _emit(task_id, event):
    """线程安全地向所有 SSE 订阅者推送事件"""
    task = TASKS.get(task_id)
    if task:
        task.update({k: v for k, v in event.items() if k in task})
    for queue in list(SUBSCRIBERS.get(task_id, ())):
        if MAIN_LOOP is not None:
            MAIN_LOOP.call_soon_threadsafe(_safe_put, queue, event)
        else:
            _safe_put(queue, event)


def _safe_put(queue, event):
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        pass


def make_progress_callback(task_id):
    def cb(current, total, word, extra=None):
        event = {
            "type": "progress",
            "current": current,
            "total": total,
            "word": word,
            "percent": int(100 * current / total) if total else 100,
        }
        if extra:
            event.update(extra)
        _emit(task_id, event)
    return cb


# 任务已产生的步骤日志最多保留条数（供 SSE 回放，防止长任务内存膨胀）
MAX_TASK_LOGS = 300


def make_log_callback(task_id):
    """构造步骤日志回调：带时间戳缓存到任务（供回放）+ 实时推送前端日志面板"""
    def cb(message):
        line = f"[{time.strftime('%H:%M:%S')}] {message}"
        task = TASKS.get(task_id)
        if task is not None:
            logs = task.setdefault("logs", [])
            logs.append(line)
            if len(logs) > MAX_TASK_LOGS:
                del logs[:len(logs) - MAX_TASK_LOGS]
        _emit(task_id, {"type": "log", "message": line})
    return cb


def busy():
    """是否有生成任务进行中（全引擎互斥，避免 CosyVoice 与其它任务抓 GPU/内存）"""
    return any(t["status"] == "running" for t in TASKS.values())


def _view(manifest, job_dir, status=None):
    """manifest → 前端/API 用的任务状态字典"""
    params = manifest.get("params") or {}
    files = manifest.get("files") or []
    return {
        "id": manifest.get("id"),
        "status": status or manifest.get("status") or "interrupted",
        "apkg_name": params.get("apkg_name", ""),
        "json_path": params.get("json_path", ""),
        "export_dir": params.get("export_dir", ""),
        "tts_engine": params.get("tts_engine", ""),
        "current": 0,
        "total": manifest.get("total", 0),
        "word": "",
        "percent": 0,
        "apkg_path": None,
        "apkg_paths": [],
        "files": files,
        "file_index": 0,
        "file_count": len(files),
        "file_name": "",
        "file_current": 0,
        "file_total": 0,
        "error": manifest.get("error"),
        "halt_requested": None,
        "logs": [],
        "created_at": manifest.get("created_at", ""),
        "updated_at": manifest.get("updated_at", ""),
        "job_dir": str(job_dir),
    }


def create_job(json_paths, apkg_names, export_dir, tts_engine, tts_config):
    """新建批量任务目录（每个 JSON 一个 apkg）并启动后台线程"""
    if not json_paths:
        raise RuntimeError("未提供任何 JSON 文件")
    if busy():
        raise RuntimeError("已有生成任务进行中，请等待完成或先暂停/停止它")
    task_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / task_id
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "id": task_id,
        "created_at": _now(),
        "updated_at": _now(),
        "status": "running",
        "total": 0,
        "error": None,
        "files": [],
        "params": {
            "json_paths": list(json_paths),
            "apkg_names": list(apkg_names),
            # 兼容旧逻辑：单文件口径也保留一份
            "json_path": json_paths[0],
            "apkg_name": apkg_names[0] if apkg_names else "",
            "export_dir": export_dir,
            "tts_engine": tts_engine,
            "tts_config": tts_config,
        },
    }
    builder.ensure_files_meta(manifest, list(json_paths), list(apkg_names))
    builder.save_manifest(job_dir, manifest)
    TASKS[task_id] = _view(manifest, job_dir)
    _spawn(task_id)
    return task_id


def _spawn(task_id):
    CONTROLS[task_id] = {"halt": None}
    threading.Thread(target=_worker, args=(task_id,), daemon=True).start()


def _worker(task_id):
    task = TASKS.get(task_id)
    if not task:
        return
    job_dir = Path(task["job_dir"])
    _keep_awake(True)
    try:
        manifest = builder.load_manifest(job_dir)
        manifest["status"] = "running"
        manifest["error"] = None
        builder.save_manifest(job_dir, manifest)
        _emit(task_id, {"type": "state", "status": "running", "error": None,
                        "halt_requested": None, "apkg_path": None})
        result = builder.run_job(
            job_dir, manifest, make_progress_callback(task_id),
            lambda: (CONTROLS.get(task_id) or {}).get("halt"),
            log_callback=make_log_callback(task_id),
        )
        # 续跑时 worker 用的是重新读盘的 manifest，这里把文件状态回填给前端
        try:
            disk = builder.load_manifest(job_dir)
            if disk.get("files"):
                task["files"] = disk["files"]
                task["file_count"] = len(disk["files"])
            if disk.get("total"):
                task["total"] = disk["total"]
            task["error"] = disk.get("error")
        except Exception:
            pass
        status = result["status"]
        if status == "done":
            # 卡组已导出，任务目录不再需要
            shutil.rmtree(job_dir, ignore_errors=True)
            _emit(task_id, {"type": "done", "status": "done",
                            "apkg_path": result.get("apkg_path"),
                            "apkg_paths": result.get("apkg_paths") or [],
                            "files": task.get("files"),
                            "percent": 100})
        else:
            _emit(task_id, {"type": status, "status": status, "halt_requested": None,
                            "current": task["current"], "total": task["total"],
                            "percent": task["percent"], "word": task["word"],
                            "error": result.get("error"),
                            "files": task.get("files"),
                            "apkg_paths": result.get("apkg_paths") or [],
                            "apkg_path": result.get("apkg_path")})
    except Exception as e:
        _emit(task_id, {"type": "error", "status": "error", "error": str(e),
                        "halt_requested": None})
    finally:
        _keep_awake(False)
        CONTROLS.pop(task_id, None)


def request_halt(task_id, kind):
    """请求暂停/停止：当前这条音频合成完就收尾"""
    task = TASKS.get(task_id)
    if not task:
        raise KeyError("任务不存在")
    if task["status"] != "running" or task_id not in CONTROLS:
        raise RuntimeError("任务当前不在运行中")
    CONTROLS[task_id]["halt"] = kind
    _emit(task_id, {"type": "state", "status": "running", "halt_requested": kind})
    return task


def resume_task(task_id):
    """从任务目录继续（暂停 / 停止 / 中断 / 出错后均可）"""
    task = TASKS.get(task_id)
    if not task:
        raise KeyError("任务不存在")
    if task["status"] not in RESUMABLE:
        raise RuntimeError(f"当前状态不可继续：{task['status']}")
    if busy():
        raise RuntimeError("已有生成任务进行中，请先暂停或停止它")
    if not (Path(task["job_dir"]) / "manifest.json").is_file():
        raise RuntimeError("任务目录已丢失，无法继续")
    task.update({"status": "running", "error": None, "halt_requested": None,
                 "apkg_path": None})
    _spawn(task_id)
    return task


def discard_task(task_id):
    """丢弃任务并删除任务目录"""
    task = TASKS.get(task_id)
    if not task:
        raise KeyError("任务不存在")
    if task["status"] == "running":
        raise RuntimeError("任务运行中，请先暂停或停止")
    shutil.rmtree(task["job_dir"], ignore_errors=True)
    TASKS.pop(task_id, None)
    CONTROLS.pop(task_id, None)


def list_jobs():
    """未完成的任务（新的在前）"""
    jobs = [t for t in TASKS.values() if t["status"] != "done"]
    return sorted(jobs, key=lambda t: t.get("created_at") or "", reverse=True)


def restore_jobs():
    """启动时扫描任务目录，把上次没跑完的任务恢复成可继续状态"""
    if not JOBS_DIR.is_dir():
        return []
    restored = []
    for job_dir in sorted(JOBS_DIR.iterdir()):
        if not (job_dir / "manifest.json").is_file():
            continue
        try:
            manifest = builder.load_manifest(job_dir)
        except Exception:
            continue
        status = manifest.get("status") or "interrupted"
        if status == "done":
            shutil.rmtree(job_dir, ignore_errors=True)
            continue
        if status == "running":
            # 进程上次是被强杀/关机的，标记为中断
            status = "interrupted"
            manifest["status"] = status
            builder.save_manifest(job_dir, manifest)
        task_id = manifest.get("id") or job_dir.name
        manifest["id"] = task_id
        TASKS[task_id] = _view(manifest, job_dir, status)
        restored.append(task_id)
    return restored


def subscribe(task_id):
    queue = asyncio.Queue(maxsize=100)
    SUBSCRIBERS[task_id].add(queue)
    return queue


def unsubscribe(task_id, queue):
    SUBSCRIBERS.get(task_id, set()).discard(queue)
    if not SUBSCRIBERS.get(task_id):
        SUBSCRIBERS.pop(task_id, None)
