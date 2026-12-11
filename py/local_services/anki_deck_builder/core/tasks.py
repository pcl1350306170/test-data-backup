# -*- coding: utf-8 -*-
"""生成任务管理：后台线程执行 + SSE 进度推送"""
import asyncio
import threading
import uuid
from collections import defaultdict

from .builder import generate_apkg

# task_id -> task 状态字典
TASKS = {}
# task_id -> 订阅者 queue 集合
SUBSCRIBERS = defaultdict(set)
# 主事件循环（server 启动时注入，用于跨线程安全推送）
MAIN_LOOP = None


def set_main_loop(loop):
    global MAIN_LOOP
    MAIN_LOOP = loop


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
    def cb(current, total, word):
        _emit(task_id, {
            "type": "progress",
            "current": current,
            "total": total,
            "word": word,
            "percent": int(100 * current / total) if total else 100,
        })
    return cb


def busy():
    """是否有生成任务进行中（全引擎互斥，避免 CosyVoice 与其它任务抓 GPU/内存）"""
    return any(t["status"] == "running" for t in TASKS.values())


def run_task(json_path, apkg_name, export_dir, tts_engine, tts_config):
    if busy():
        raise RuntimeError("已有生成任务进行中，请等待完成后再试")
    task_id = uuid.uuid4().hex[:12]
    TASKS[task_id] = {
        "id": task_id,
        "status": "running",
        "apkg_name": apkg_name,
        "current": 0,
        "total": 0,
        "word": "",
        "percent": 0,
        "apkg_path": None,
        "error": None,
    }
    threading.Thread(
        target=_worker,
        args=(task_id, json_path, apkg_name, export_dir, tts_engine, tts_config),
        daemon=True,
    ).start()
    return task_id


def _worker(task_id, json_path, apkg_name, export_dir, tts_engine, tts_config):
    try:
        result = generate_apkg(
            json_path, apkg_name, export_dir, tts_engine, tts_config,
            make_progress_callback(task_id),
        )
        _emit(task_id, {"type": "done", "status": "done", "apkg_path": result, "percent": 100})
    except Exception as e:
        _emit(task_id, {"type": "error", "status": "error", "error": str(e)})


def subscribe(task_id):
    queue = asyncio.Queue(maxsize=100)
    SUBSCRIBERS[task_id].add(queue)
    return queue


def unsubscribe(task_id, queue):
    SUBSCRIBERS.get(task_id, set()).discard(queue)
    if not SUBSCRIBERS.get(task_id):
        SUBSCRIBERS.pop(task_id, None)
