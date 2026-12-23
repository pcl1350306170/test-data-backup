# -*- coding: utf-8 -*-
"""任务引擎：管理 TTS 生成任务，支持 SSE 实时进度推送、多任务持久化、断点续跑。

设计要点：
- 同一时刻只运行一个活动任务；其他任务保留在 tasks.json 中待恢复
- worker 输出到 `output/_temp/{task_id}/{idx}.wav`（原始）
- 后处理（语速/淡出/格式）后 copy 到 `output/{任务名_id}/{base}-{idx:03d}.{ext}`（成品，按任务分子目录）
- output_files 存相对 output_dir 的路径（如 `母子吟_66ae8bef/xxx-001.wav`）
- 每完成一段就 upsert 到 tasks.json，重启后可跳过已完成段
- 通过 loop.call_soon_threadsafe(q.put_nowait, event) 投递事件到 SSE
"""
import asyncio
import os
import re
import shutil
import threading
import time
import traceback
import uuid
from typing import Optional

from . import task_store, tts_engine
from .config import load as load_config

AUDIO_EXTS = (".wav", ".mp3", ".flac", ".ogg", ".m4a")


# ── 成品子目录（目录名 = 任务名）──────────────────────

def _safe_dir_name(name: str) -> str:
    """任务名 → 合法目录名。"""
    s = tts_engine.safe_name((name or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")   # Windows 目录名不能以空格/点结尾
    return s[:60]


def task_output_subdir(task: dict) -> str:
    """任务成品子目录名：`任务名_id前6位`（重名任务也不会互相覆盖）。
    已记录在任务里的 out_subdir 优先，保证改名/重启后目录稳定不变。
    """
    exist = (task.get("out_subdir") or "").strip()
    if exist:
        return exist.replace("\\", "/").strip("/")
    tid = (task.get("id") or "")[:6]
    base = _safe_dir_name(task.get("name") or "") or "未命名任务"
    return "%s_%s" % (base, tid) if tid else base


def task_output_dir(task: dict, cfg: dict = None) -> str:
    """任务成品目录绝对路径 = output_dir/任务子目录。"""
    cfg = cfg or load_config()
    return os.path.join(cfg.get("output_dir", ""), task_output_subdir(task))


def resolve_output_path(root: str, name: str) -> str:
    """把 output_files / 前端传来的名字解析成绝对路径。
    兼容三种形式：相对路径（新）、纯文件名（旧数据）、绝对路径。
    并做越权校验，避免 ../ 逃出 output_dir。
    """
    root = os.path.abspath(root or "")
    s = (name or "").strip().replace("\\", "/")
    if not s:
        return ""
    if os.path.isabs(s):
        cand = os.path.abspath(s)
    else:
        cand = os.path.normpath(os.path.join(root, s))
    if cand != root and not cand.startswith(root + os.sep):
        return ""
    return cand


def to_rel_name(root: str, path: str) -> str:
    """绝对路径 → 相对 output_dir 的路径（统一用 / 分隔）。"""
    root = os.path.abspath(root or "")
    p = os.path.abspath(path)
    if p.startswith(root + os.sep):
        return p[len(root) + 1:].replace("\\", "/")
    return os.path.basename(p)


class TaskEngine:
    """任务队列引擎：支持追加任务，按顺序依次执行。"""

    def __init__(self):
        self.status = "idle"  # idle|running|paused|stopping|done|error|cancelled|interrupted
        self.task_id: Optional[str] = None
        self.task_name: str = ""
        self.total = 0
        self.completed = 0
        self.logs: list = []
        self.files: list = []
        self.output_times: dict = {}   # 成品相对路径 → 合成完成时间
        self.error = ""
        self.text = ""
        self.segments: list = []
        self.base_prefix = ""
        self.out_subdir = ""       # 本任务成品子目录名（相对 output_dir）
        self.completed_segments: set = set()  # 已完成的段号集合
        self.cfg: dict = {}
        self.created_at = ""

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: set = set()
        self._queue: list = []  # 待执行的任务队列

    # ── SSE 订阅管理 ──────────────────────────────────

    def set_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def subscribe(self):
        q = asyncio.Queue()
        self._subscribers.add(q)
        return q, self._loop

    def unsubscribe(self, q: asyncio.Queue):
        self._subscribers.discard(q)

    def _emit(self, event: dict):
        if not self._loop:
            return
        event.setdefault("task_id", self.task_id)
        for q in list(self._subscribers):
            try:
                self._loop.call_soon_threadsafe(q.put_nowait, event)
            except Exception:
                pass

    # ── 任务控制 ──────────────────────────────────────

    def _busy(self) -> bool:
        return self.status in ("running", "paused", "stopping")

    def start(self, text: str, params: dict, task_name: str = "") -> tuple:
        """启动新任务或加入队列。返回 (ok, task_id, error_msg, queued)。"""
        text = (text or "").strip()
        if not text:
            return False, None, "文本不能为空", False

        cfg = load_config()
        for key in ("spk", "style", "speed", "format", "seg_len",
                    "fade", "fade_ms", "tail_ms", "prompt_audio", "prompt_text", "prefix"):
            if key in params and params[key] is not None:
                cfg[key] = params[key]

        ok, err = self._validate_env(cfg)
        if not ok:
            return False, None, err, False

        segments = tts_engine.split_text(text, cfg.get("seg_len", 500))
        if not segments:
            return False, None, "文本切段后为空", False

        task_id = uuid.uuid4().hex[:12]
        ts = time.strftime("%Y%m%d_%H%M%S")
        base = self._build_base(cfg, ts)
        created_at = time.strftime("%Y-%m-%d %H:%M:%S")

        # 默认任务名：文本前 20 字
        if not task_name:
            task_name = (text[:20] + "…") if len(text) > 20 else text

        task = {
            "id": task_id,
            "name": task_name,
            "text": text,
            "segments": segments,
            "params": {k: cfg.get(k) for k in (
                "spk", "style", "speed", "format", "seg_len", "fade",
                "fade_ms", "tail_ms", "prompt_audio", "prompt_text", "prefix",
                "model_dir", "repo_dir", "conda_python", "worker_script", "output_dir")},
            "base_prefix": base,
            "out_subdir": task_output_subdir({"id": task_id, "name": task_name}),
            "status": "pending" if self._busy() else "running",
            "total": len(segments),
            "completed_segments": [],
            "output_files": [],
            "output_times": {},
            "created_at": created_at,
            "error": "",
        }
        task_store.upsert(task)

        # 如果当前有任务在运行，加入队列
        if self._busy():
            self._queue.append(task)
            self._emit({"type": "queued", "task_id": task_id, "task_name": task_name,
                        "queue_size": len(self._queue)})
            return True, task_id, "", True

        # 否则立即执行
        self._bind_running(task, segments, cfg, base)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True, task_id, "", False

    def resume_task(self, task_id: str) -> tuple:
        """从磁盘任务恢复执行（跳过已完成段）。返回 (ok, error_msg)。"""
        if self._busy():
            return False, "已有任务正在运行，请先暂停/停止当前任务"

        task = task_store.get(task_id)
        if not task:
            return False, "任务不存在"
        if task.get("status") == "done":
            return False, "任务已完成，无需继续"
        if task.get("status") in ("running", "paused", "stopping"):
            return False, "任务当前正在活动，请使用暂停/继续按钮"

        # 手动启动的任务不能再从队列重复启动
        self._queue = [t for t in self._queue if t.get("id") != task_id]

        cfg = load_config()
        # 用保存的 params 覆盖运行环境参数（保证一致性）
        for k, v in (task.get("params") or {}).items():
            if v is not None:
                cfg[k] = v

        ok, err = self._validate_env(cfg)
        if not ok:
            return False, err

        segments = task.get("segments") or []
        if not segments:
            return False, "任务段列表为空，无法恢复"

        base = task.get("base_prefix") or self._build_base(cfg, time.strftime("%Y%m%d_%H%M%S"))
        done = set(task.get("completed_segments") or [])
        task["status"] = "running"
        task["base_prefix"] = base
        task["out_subdir"] = task_output_subdir(task)
        task_store.upsert(task)

        self._bind_running(task, segments, cfg, base, initial_completed=done)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True, ""

    def stop(self) -> bool:
        if self.status not in ("running", "paused"):
            return False
        self._stop_event.set()
        self._pause_event.clear()
        self.status = "stopping"
        return True

    def pause(self) -> bool:
        if self.status != "running":
            return False
        # 立即中断当前生成
        self._stop_event.set()
        self._pause_event.set()
        self.status = "paused"
        self._persist_status("paused")
        self._emit({"type": "paused"})
        return True

    def resume(self) -> bool:
        if self.status != "paused":
            return False
        # 清除停止和暂停标志，允许继续执行
        self._stop_event.clear()
        self._pause_event.clear()
        self.status = "running"
        self._persist_status("running")
        self._emit({"type": "resumed"})
        # 等待旧线程完全退出（最多2秒）
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
        # 重启线程继续执行
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def get_status(self) -> dict:
        return {
            "status": self.status,
            "task_id": self.task_id,
            "task_name": self.task_name,
            "total": self.total,
            "completed": self.completed,
            "progress": round(self.completed / self.total * 100, 1) if self.total > 0 else 0,
            "logs": self.logs[-100:],
            "files": self.files,
            "error": self.error,
            "created_at": self.created_at,
            "queue_size": len(self._queue),
        }

    def get_queue(self) -> list:
        """返回队列中的待执行任务列表。"""
        return [{"id": t["id"], "name": t.get("name", ""),
                 "total": t.get("total", 0), "text": t.get("text", "")[:50]}
                for t in self._queue]

    def queue_empty(self) -> bool:
        """队列是否已空（SSE 据此判断是否保持连接）。"""
        return not self._queue

    def restore_queue(self) -> int:
        """服务启动时调用：把磁盘上 status=pending 的任务按创建顺序恢复进内存队列。

        只恢复队列不自动开跑（避免重启后意外占用 CPU 开始生成）。
        """
        tasks = task_store.load_all()  # 最新在前
        pending = [t for t in tasks if t.get("status") == "pending"]
        pending.reverse()             # 转为最早在前，保持追加顺序
        known = {t.get("id") for t in self._queue}
        n = 0
        for t in pending:
            if t.get("id") not in known and (t.get("segments") or []):
                self._queue.append(t)
                n += 1
        return n

    # ── 内部辅助 ──────────────────────────────────────

    def _validate_env(self, cfg: dict) -> tuple:
        if not os.path.isdir(cfg.get("model_dir", "")):
            return False, f"模型目录不存在: {cfg.get('model_dir')}"
        if not os.path.isfile(cfg.get("conda_python", "")):
            return False, f"conda python 不存在: {cfg.get('conda_python')}"
        if not os.path.isfile(cfg.get("worker_script", "")):
            return False, f"Worker 脚本不存在: {cfg.get('worker_script')}"
        return True, ""

    def _build_base(self, cfg: dict, ts: str) -> str:
        prompt_audio = (cfg.get("prompt_audio") or "").strip()
        if prompt_audio:
            spk_name = tts_engine.safe_name(
                os.path.splitext(os.path.basename(prompt_audio))[0])
        else:
            spk_name = tts_engine.safe_name(cfg.get("spk") or "中文女")
        style_name = tts_engine.safe_name(cfg.get("style") or "")
        prefix = tts_engine.safe_name(cfg.get("prefix") or "")
        base_parts = [p for p in (prefix or spk_name, style_name, ts) if p]
        return "_".join(base_parts)

    def _bind_running(self, task, segments, cfg, base, initial_completed=None):
        self.task_id = task["id"]
        self.task_name = task.get("name", "")
        self.text = task.get("text", "")
        self.segments = segments
        self.cfg = cfg
        self.base_prefix = base
        self.out_subdir = task_output_subdir(task)
        self.status = "running"
        self.total = len(segments)
        self.completed_segments = set(initial_completed or task.get("completed_segments") or [])
        self.completed = len(self.completed_segments)
        self.files = list(task.get("output_files") or [])
        self.output_times = dict(task.get("output_times") or {})
        self.logs = []
        self.error = ""
        self.created_at = task.get("created_at", "")
        self._stop_event.clear()
        self._pause_event.clear()

    def _persist_snapshot(self, status: str = None, error: str = ""):
        if not self.task_id:
            return
        task = task_store.get(self.task_id) or {}
        task.update({
            "id": self.task_id,
            "name": self.task_name,
            "text": self.text,
            "segments": self.segments,
            "params": {k: self.cfg.get(k) for k in (
                "spk", "style", "speed", "format", "seg_len", "fade",
                "fade_ms", "tail_ms", "prompt_audio", "prompt_text", "prefix",
                "model_dir", "repo_dir", "conda_python", "worker_script", "output_dir")},
            "base_prefix": self.base_prefix,
            "out_subdir": self.out_subdir or task_output_subdir(task),
            "status": status or self.status,
            "total": self.total,
            "completed_segments": sorted(self.completed_segments),
            "output_files": self.files,
            "output_times": self.output_times,
            "error": error or self.error,
        })
        task.setdefault("created_at", self.created_at or time.strftime("%Y-%m-%d %H:%M:%S"))
        task_store.upsert(task)

    def _persist_status(self, status: str):
        task = task_store.get(self.task_id) if self.task_id else None
        if task:
            task["status"] = status
            task_store.upsert(task)

    def _final_dir(self) -> str:
        """本任务成品目录（output_dir/任务子目录），并确保存在。"""
        d = os.path.join(self.cfg.get("output_dir", ""), self.out_subdir or "")
        os.makedirs(d, exist_ok=True)
        return d

    def _remove_empty_final_dir(self):
        """成品已全部删除后，清理空的任务子目录。"""
        if not self.out_subdir:
            return
        d = os.path.join(self.cfg.get("output_dir", ""), self.out_subdir)
        try:
            if os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
        except Exception:
            pass

    def _segment_final_name(self, idx: int, ext: str) -> str:
        if self.total == 1:
            return f"{self.base_prefix}.{ext}"
        return f"{self.base_prefix}-{idx:03d}.{ext}"

    def _segment_temp_path(self, idx: int) -> str:
        tmp_dir = os.path.join(self.cfg.get("output_dir", ""), "_temp", self.task_id)
        os.makedirs(tmp_dir, exist_ok=True)
        return os.path.join(tmp_dir, f"{idx:03d}.wav")

    def _cleanup_temp_dir(self) -> bool:
        """删除本任务的中间产物目录 output/_temp/{task_id}/。"""
        tmp_dir = os.path.join(self.cfg.get("output_dir", ""), "_temp", self.task_id)
        if os.path.isdir(tmp_dir):
            try:
                shutil.rmtree(tmp_dir)
                return True
            except Exception:
                return False
        return False

    def _remove_output_files(self) -> int:
        """删除本任务已生成的成品文件，返回删除数量。"""
        output_dir = self.cfg.get("output_dir", "")
        n = 0
        for name in self.files:
            fp = resolve_output_path(output_dir, name)
            if fp and os.path.isfile(fp):
                try:
                    os.remove(fp)
                    n += 1
                except Exception:
                    pass
        return n

    # ── 工作线程 ──────────────────────────────────────

    def _log(self, msg: str):
        self.logs.append(msg)
        if len(self.logs) > 500:
            self.logs = self.logs[-300:]
        self._emit({"type": "log", "message": msg})

    def _run(self):
        try:
            cfg = self.cfg
            segments = self.segments
            speed = float(cfg.get("speed") or 1.0)
            fmt = (cfg.get("format") or "wav").lower()
            output_dir = cfg.get("output_dir", "")
            os.makedirs(output_dir, exist_ok=True)
            final_dir = self._final_dir()   # 成品写入任务子目录，不再混在根目录

            self._emit({"type": "started", "total": self.total,
                        "resumed": len(self.completed_segments), "out_dir": final_dir})
            self._log(f"成品目录：{final_dir}")
            if self.completed_segments:
                self._log(f"继续任务：共 {self.total} 段，已完成 {len(self.completed_segments)} 段")
            else:
                self._log(f"开始生成：共 {self.total} 段，格式={fmt.upper()}")

            for idx, seg_text in enumerate(segments, start=1):
                # 检查停止或暂停（立即中断）
                if self._stop_event.is_set():
                    if self._pause_event.is_set() and self.status == "paused":
                        # 暂停：保存状态但不删除文件
                        self._log(f"已在第 {idx - 1}/{self.total} 段后暂停")
                        self._persist_snapshot(status="paused")
                        self._emit({"type": "paused"})
                        return
                    else:
                        # 停止：删除文件
                        self._finalize_cancelled(idx - 1)
                        return

                # 已完成则跳过（断点续跑）
                if idx in self.completed_segments:
                    self._emit({"type": "progress", "current": idx, "total": self.total,
                                "percent": round(idx / self.total * 100, 1),
                                "skipped": True})
                    continue

                final_name = self._segment_final_name(idx, fmt if fmt == "mp3" else "wav")
                final_path = os.path.join(final_dir, final_name)
                raw_wav = self._segment_temp_path(idx)

                self._log(f"[{idx}/{self.total}] 生成中...")
                self._emit({"type": "progress", "current": idx, "total": self.total,
                            "percent": round((idx - 1) / self.total * 100, 1)})

                # 1) worker 输出（若原始 wav 已存在则复用，节省时间）
                if not os.path.isfile(raw_wav):
                    try:
                        tts_engine.call_worker(seg_text, raw_wav, cfg, stop_event=self._stop_event)
                    except Exception as e:
                        # 检查是否是因为暂停或停止导致的失败
                        if self._pause_event.is_set() and self.status == "paused":
                            # 暂停：保存状态
                            self._log(f"[{idx}/{self.total}] 已暂停")
                            self._persist_snapshot(status="paused")
                            return
                        elif self._stop_event.is_set():
                            # 停止：删除文件
                            self._finalize_cancelled(idx - 1)
                            return
                        self._log(f"[{idx}/{self.total}] 失败: {e}")
                        self._emit({"type": "segment_error", "index": idx, "error": str(e)})
                        continue
                else:
                    self._log(f"[{idx}/{self.total}] 复用原始 wav")

                # 2) 后处理（在临时目录上做，避免污染成品）
                if abs(speed - 1.0) >= 0.01:
                    tts_engine.apply_speed(raw_wav, speed)
                if cfg.get("fade", True) and tts_engine.HAS_PYDUB:
                    fade_ms = int(cfg.get("fade_ms", 0) or 0)
                    tail_ms = int(cfg.get("tail_ms", 900) or 900)
                    tts_engine.apply_fade_out(raw_wav, fade_ms, tail_ms)

                # 3) 落到成品目录（wav 用 move，mp3 转换后 wav 留在 _temp）
                produced_path = final_path
                try:
                    if fmt == "mp3":
                        mp3_final = os.path.join(final_dir, self._segment_final_name(idx, "mp3"))
                        if tts_engine.wav_to_mp3(raw_wav, mp3_final):
                            produced_path = mp3_final
                        else:
                            wav_final = os.path.join(final_dir, self._segment_final_name(idx, "wav"))
                            shutil.copyfile(raw_wav, wav_final)
                            produced_path = wav_final
                            self._log(f"[{idx}/{self.total}] MP3 失败，保留 WAV")
                    else:
                        shutil.copyfile(raw_wav, final_path)
                        produced_path = final_path
                except Exception as e:
                    self._log(f"[{idx}/{self.total}] 输出失败: {e}")
                    self._emit({"type": "segment_error", "index": idx, "error": str(e)})
                    continue

                # output_files 存相对 output_dir 的路径（含任务子目录）
                produced_name = to_rel_name(output_dir, produced_path)
                self.completed_segments.add(idx)
                self.completed = idx
                if produced_name not in self.files:
                    self.files.append(produced_name)
                done_at = time.strftime("%Y-%m-%d %H:%M:%S")
                self.output_times[produced_name] = done_at
                self._log(f"[{idx}/{self.total}] 完成: {produced_name} ({done_at})")
                self._persist_snapshot()
                self._emit({"type": "progress", "current": idx, "total": self.total,
                            "percent": round(idx / self.total * 100, 1),
                            "file": produced_name})

            # 全部完成
            self.status = "done"
            self._persist_snapshot(status="done")
            # 自动清理中间文件，只保留成品音频（取消/失败时保留以便断点复用）
            if self._cleanup_temp_dir():
                self._log(f"已清理中间文件目录 _temp/{self.task_id}")
            self._log(f"全部完成，共生成 {len(self.files)} 个文件")
            self._emit({"type": "complete", "files": self.files, "total": self.total,
                        "queue_size": len(self._queue)})
            # 启动队列中的下一个任务
            self._start_next()

        except Exception as e:
            # 任务已被用户暂停/停止时，不再覆盖状态、不再触发下一个任务
            if self.status in ("paused", "cancelled", "stopping"):
                traceback.print_exc()
                return
            self.status = "error"
            self.error = str(e)
            self._log(f"异常: {e}")
            self._persist_snapshot(status="error", error=str(e))
            self._emit({"type": "error", "message": str(e), "queue_size": len(self._queue)})
            traceback.print_exc()
            # 出错也启动下一个
            self._start_next()

    def _finalize_cancelled(self, done_idx: int):
        self.status = "cancelled"
        self._log(f"已在第 {done_idx}/{self.total} 段后停止")
        # 已取消的任务不再续跑：直接删除成品 + 清理中间文件
        removed = self._remove_output_files()
        if removed:
            self._log(f"已删除 {removed} 个成品文件")
        if self._cleanup_temp_dir():
            self._log(f"已清理中间文件目录 _temp/{self.task_id}")
        self._remove_empty_final_dir()
        self.files = []
        self.output_times = {}
        self.completed_segments = set()
        self._persist_snapshot(status="cancelled")
        self._emit({"type": "cancelled", "queue_size": len(self._queue)})
        # 取消后也启动下一个
        self._start_next()

    def _start_next(self):
        """从队列中取出下一个任务执行。"""
        if not self._queue:
            self.status = "idle"
            self._emit({"type": "queue_done", "queue_size": 0})
            return
        # 等待旧线程退出（绝不能 join 当前线程自身，否则 RuntimeError 导致队列停摆）
        cur = threading.current_thread()
        if self._thread and self._thread is not cur and self._thread.is_alive():
            self._thread.join(timeout=2)
        next_task = self._queue.pop(0)
        try:
            cfg = load_config()
            for k, v in (next_task.get("params") or {}).items():
                if v is not None:
                    cfg[k] = v
            segments = next_task.get("segments") or []
            base = next_task.get("base_prefix") or self._build_base(cfg, time.strftime("%Y%m%d_%H%M%S"))
            next_task["status"] = "running"
            task_store.upsert(next_task)
            self._bind_running(next_task, segments, cfg, base)
            self._log(f"自动启动队列任务: {self.task_name} ({self.task_id})")
            self._emit({"type": "auto_start", "task_id": self.task_id, "task_name": self.task_name,
                        "total": self.total})
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        except Exception as e:
            # 兜底：启动下一个失败时标记该任务出错并继续处理队列，避免队列卡死
            self._log(f"启动队列任务失败: {e}")
            next_task["status"] = "error"
            next_task["error"] = str(e)
            task_store.upsert(next_task)
            self._emit({"type": "error", "task_id": next_task.get("id"),
                        "message": "队列任务启动失败: %s" % e,
                        "queue_size": len(self._queue)})
            self._start_next()

    # ── 测试生成（同步，不入任务列表） ────────────────

    def test_generate(self, params: dict) -> dict:
        import random
        TEST_SENTENCES = [
            "清晨的阳光洒在窗台上，鸟儿在枝头欢快地歌唱，新的一天开始了。",
            "春天的田野里，油菜花金灿灿的一片，微风吹过，带来阵阵清香。",
            "夜幕降临，繁星点点，月亮悄悄爬上了树梢，一切都安静了下来。",
            "小溪潺潺流过石桥，鱼儿在水中自由自在地游来游去。",
            "秋天的果园里，红彤彤的苹果挂满枝头，空气中弥漫着丰收的喜悦。",
        ]
        if self._busy():
            return {"ok": False, "error": "有任务正在运行，测试已跳过"}

        cfg = load_config()
        for key in ("spk", "style", "speed", "format", "prompt_audio", "prompt_text"):
            if key in params and params[key] is not None:
                cfg[key] = params[key]

        ok, err = self._validate_env(cfg)
        if not ok:
            return {"ok": False, "error": err}

        test_text = random.choice(TEST_SENTENCES)
        output_dir = cfg.get("output_dir", "")
        os.makedirs(output_dir, exist_ok=True)
        fmt = (cfg.get("format") or "wav").lower()
        ts = time.strftime("%Y%m%d_%H%M%S")
        spk_name = self._build_base(cfg, ts)

        out_name = f"测试_{spk_name}.wav"
        out_path = os.path.join(output_dir, out_name)

        try:
            tts_engine.call_worker(test_text, out_path, cfg)
            speed = float(cfg.get("speed") or 1.0)
            if abs(speed - 1.0) >= 0.01:
                tts_engine.apply_speed(out_path, speed)
            if fmt == "mp3":
                mp3_name = f"测试_{spk_name}.mp3"
                mp3_path = os.path.join(output_dir, mp3_name)
                if tts_engine.wav_to_mp3(out_path, mp3_path):
                    os.remove(out_path)
                    out_name = mp3_name
            return {"ok": True, "filename": out_name, "text": test_text}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ── 任务清理 ──────────────────────────────────────

    @staticmethod
    def cleanup_task_files(task: dict, clean_temp: bool, clean_output: bool) -> dict:
        """按选项清理任务的中间/成品文件。"""
        removed = {"temp": 0, "output": 0}
        output_dir = (task.get("params") or {}).get("output_dir") or load_config().get("output_dir", "")
        if clean_temp and task.get("id"):
            tmp_dir = os.path.join(output_dir, "_temp", task["id"])
            if os.path.isdir(tmp_dir):
                try:
                    shutil.rmtree(tmp_dir)
                    removed["temp"] += 1
                except Exception:
                    pass
        if clean_output:
            for name in task.get("output_files") or []:
                fp = resolve_output_path(output_dir, name)
                if fp and os.path.isfile(fp):
                    try:
                        os.remove(fp)
                        removed["output"] += 1
                    except Exception:
                        pass
            # 成品删完后清理空的任务子目录
            sub = task_output_subdir(task)
            sub_dir = os.path.join(output_dir, sub)
            try:
                if os.path.isdir(sub_dir) and not os.listdir(sub_dir):
                    os.rmdir(sub_dir)
            except Exception:
                pass
        return removed


# ── 历史成品迁移：把根目录混在一起的旧文件归位到任务子目录 ──────────

def migrate_outputs_to_subdirs() -> dict:
    """服务启动时调用：把旧版本散落在 output_dir 根目录的成品，
    按各自任务移入 `output_dir/任务名_id/` 子目录，并把 output_files 更新为相对路径。

    幂等：已经是相对路径（含 /）或已在子目录中的记录不会重复处理。
    返回 {"tasks": 改动任务数, "moved": 移动文件数, "missing": 找不到的文件数}。
    """
    result = {"tasks": 0, "moved": 0, "missing": 0}
    try:
        cfg = load_config()
    except Exception:
        return result
    output_dir = cfg.get("output_dir", "")
    if not output_dir or not os.path.isdir(output_dir):
        return result
    try:
        tasks = task_store.load_all()
    except Exception:
        return result

    for task in tasks or []:
        files = task.get("output_files") or []
        if not files:
            continue
        sub = task_output_subdir(task)
        sub_dir = os.path.join(output_dir, sub)
        new_files = []
        changed = False
        for name in files:
            # 已是相对路径（含子目录）则原样保留
            if "/" in name.replace("\\", "/"):
                new_files.append(name)
                continue
            src = os.path.join(output_dir, os.path.basename(name))
            if not os.path.isfile(src):
                # 根目录找不到：可能已在子目录里
                alt = os.path.join(sub_dir, os.path.basename(name))
                if os.path.isfile(alt):
                    new_files.append(to_rel_name(output_dir, alt))
                    changed = True
                else:
                    new_files.append(name)
                    result["missing"] += 1
                continue
            try:
                os.makedirs(sub_dir, exist_ok=True)
                dst = os.path.join(sub_dir, os.path.basename(name))
                if os.path.abspath(src) != os.path.abspath(dst):
                    shutil.move(src, dst)
                    result["moved"] += 1
                new_files.append(to_rel_name(output_dir, dst))
                changed = True
            except Exception:
                new_files.append(name)
        if task.get("out_subdir") != sub:
            task["out_subdir"] = sub
            changed = True
        if changed:
            task["output_files"] = new_files
            try:
                task_store.upsert(task)
                result["tasks"] += 1
            except Exception:
                pass
    return result
