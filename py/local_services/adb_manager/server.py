# -*- coding: utf-8 -*-
"""ADB 设备管理 Web 服务 - FastAPI 后端

由桌面脚本 adb设备管理.pyw / adb设备管理scrcpy版.pyw 合并而来：
连接/断开、历史设备、投屏（QtScrcpy/原生 scrcpy 可切换）、APK 安装（上传或本机路径）、
清空设备、logcat 实时流。长任务通过 SSE 推送进度与结果。
"""
import asyncio
import json
import shutil
import subprocess
import sys
import threading
import uuid
from collections import defaultdict
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from core import config_manager as cm
from core.adb_engine import AdbEngine

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
ALLOWED_APK_SUFFIX = ".apk"

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
EDGE_INSPECT_URL = "edge://inspect/#devices"
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# ── 全局状态 ──
config = cm.load_config()
config = cm.migrate_legacy_paths(config)
engine = AdbEngine(config)

# SSE 订阅者队列：channel -> set(Queue)
_subscribers = defaultdict(set)
_logcat_stop: dict[str, threading.Event] = {}
_log = cm.logger


def _emit(channel: str, event: dict):
    """线程安全地向某频道所有订阅者推送事件"""
    for q in list(_subscribers.get(channel, set())):
        try:
            q.put_nowait(event)
        except Exception:
            pass


def _subscribe(channel: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue()
    _subscribers[channel].add(q)
    return q


def _unsubscribe(channel: str, q: asyncio.Queue):
    _subscribers.get(channel, set()).discard(q)


async def _sse_generator(channel: str, q: asyncio.Queue):
    try:
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=25)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
    finally:
        _unsubscribe(channel, q)


# ── FastAPI 应用 ──
app = FastAPI(title="ADB 设备管理")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/ping")
async def ping():
    return {"ok": True, "adb_ready": engine.adb_ready()}


# ── 配置 ──
@app.get("/api/config")
async def get_config():
    return {"config": config, "history": cm.load_history()}


@app.post("/api/config")
async def update_config(payload: dict):
    global config, engine
    payload = payload or {}
    clear = payload.get("clear_device")
    if isinstance(clear, dict):
        merged_clear = config.get("clear_device", {}).copy()
        merged_clear.update(clear)
        payload["clear_device"] = merged_clear
    config.update(payload)
    cm.save_config(config)
    engine = AdbEngine(config)
    return {"ok": True, "config": config}


# ── 历史设备 ──
@app.get("/api/history")
async def get_history():
    return {"history": cm.load_history()}


@app.delete("/api/history")
async def delete_history(ip: str):
    return {"history": cm.remove_from_history(ip)}


# ── 连接 / 断开 / 设备列表 ──
@app.post("/api/connect")
async def connect(payload: dict):
    ip = (payload or {}).get("ip", "").strip()
    if not ip:
        raise HTTPException(400, "请输入设备 IP")
    ok, msg = engine.connect(ip)
    if ok:
        cm.add_to_history(ip)
        _log.info(f"连接成功: {ip}")
    else:
        _log.error(f"连接失败: {ip} - {msg}")
    return {"ok": ok, "msg": msg, "history": cm.load_history()}


@app.post("/api/disconnect")
async def disconnect(payload: dict):
    device_id = (payload or {}).get("device_id", "").strip()
    if not device_id:
        raise HTTPException(400, "缺少 device_id")
    ok, msg = engine.disconnect(device_id)
    return {"ok": ok, "msg": msg}


@app.post("/api/disconnect_all")
async def disconnect_all():
    ok, msg = engine.disconnect_all()
    return {"ok": ok, "msg": msg}


@app.get("/api/devices")
async def devices(only_ready: bool = False):
    return {"devices": engine.list_devices(only_ready=only_ready), "adb_ready": engine.adb_ready()}


# ── 启动 Edge 调试页 ──
@app.post("/api/edge_inspect")
async def edge_inspect():
    exe = next((p for p in EDGE_CANDIDATES if Path(p).exists()), None)
    try:
        if exe:
            subprocess.Popen([exe, "--new-window", EDGE_INSPECT_URL], creationflags=_NO_WINDOW)
        else:
            # 未找到固定路径，交给系统默认处理 edge:// 协议
            subprocess.Popen(f'start "" "{EDGE_INSPECT_URL}"', shell=True)
        _log.info("已启动 Edge 调试页 edge://inspect")
        return {"ok": True, "msg": "已启动 Edge 调试页", "edge": exe or "(系统默认)"}
    except Exception as e:
        _log.error(f"启动 Edge 失败: {e}")
        return {"ok": False, "msg": f"启动 Edge 失败: {e}"}


# ── 投屏 ──
@app.post("/api/scrcpy")
async def scrcpy(payload: dict):
    engine_type = (payload or {}).get("engine")
    ok, msg = engine.launch_projection(engine_type)
    return {"ok": ok, "msg": msg}


# ── APK 安装 ──
def _save_upload(tmp_path: Path, upload: UploadFile, max_mb: int):
    size = 0
    limit = max_mb * 1024 * 1024
    with open(tmp_path, "wb") as out:
        while True:
            chunk = upload.file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                out.close()
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(413, f"APK 超过大小限制 {max_mb}MB")
            out.write(chunk)


@app.post("/api/install")
async def install(serial: str = Form(...), file: UploadFile = File(None), apk_path: str = Form("")):
    serial = (serial or "").strip()
    if not serial:
        raise HTTPException(400, "请选择目标设备")
    if not engine.adb_ready():
        raise HTTPException(400, "ADB 路径未设置或 adb.exe 不存在")

    apk_name = ""
    if file is not None:
        filename = file.filename or "upload.apk"
        if not filename.lower().endswith(ALLOWED_APK_SUFFIX):
            raise HTTPException(400, "仅支持上传 .apk 文件")
        cm.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = cm.UPLOAD_DIR / f"{uuid.uuid4().hex}{ALLOWED_APK_SUFFIX}"
        _save_upload(tmp_path, file, int(config.get("max_upload_mb", 500)))
        real_path = str(tmp_path)
        apk_name = filename
    else:
        real_path = (apk_path or "").strip()
        if not real_path:
            raise HTTPException(400, "请上传 APK 或填写服务端本地路径")
        if not Path(real_path).exists():
            raise HTTPException(400, f"APK 文件不存在: {real_path}")
        apk_name = Path(real_path).name

    channel = f"install:{uuid.uuid4().hex}"

    def _on_done(code, out, err):
        output = (out + err).strip()
        success = code == 0 and "success" in output.lower()
        if success:
            _log.info(f"安装成功: {apk_name} → {serial}")
        else:
            _log.error(f"APK 安装失败: {output}")
        _emit(channel, {"type": "complete", "ok": success, "output": output})
        # 清理临时上传文件
        if file is not None:
            try:
                Path(real_path).unlink(missing_ok=True)
            except Exception:
                pass

    engine.install_async(real_path, serial, _on_done)
    _log.info(f"开始安装 APK: {real_path} → {serial}")
    return {"channel": channel, "apk_name": apk_name, "serial": serial}


@app.get("/api/install/progress")
async def install_progress(channel: str):
    q = _subscribe(f"install:{channel}")
    return StreamingResponse(
        _sse_generator(f"install:{channel}", q),
        media_type="text/event-stream",
    )


# ── 清空设备（高危）──
@app.post("/api/clear_device")
async def clear_device(payload: dict):
    serial = (payload or {}).get("device_id", "").strip()
    if not serial:
        raise HTTPException(400, "缺少 device_id")
    if not engine.adb_ready():
        raise HTTPException(400, "ADB 路径未设置")

    channel = f"clear:{uuid.uuid4().hex}"

    def _worker():
        engine.clear_device(serial, on_event=lambda m: _emit(channel, {"type": "log", "msg": m}))
        _emit(channel, {"type": "complete"})

    threading.Thread(target=_worker, daemon=True).start()
    return {"channel": channel}


@app.get("/api/clear_device/progress")
async def clear_progress(channel: str):
    q = _subscribe(f"clear:{channel}")
    return StreamingResponse(_sse_generator(f"clear:{channel}", q), media_type="text/event-stream")


# ── logcat 流 ──
@app.get("/api/logcat")
async def logcat(serial: str):
    serial = (serial or "").strip()
    if not serial:
        raise HTTPException(400, "缺少 device_id")
    if not engine.adb_ready():
        raise HTTPException(400, "ADB 路径未设置")

    channel = f"logcat:{uuid.uuid4().hex}"
    stop_event = threading.Event()
    _logcat_stop[channel] = stop_event
    q = _subscribe(channel)

    def _worker():
        try:
            for line in engine.logcat_stream(serial, stop_event):
                if stop_event.is_set():
                    break
                _emit(channel, {"type": "line", "msg": line})
        except Exception as e:
            _emit(channel, {"type": "line", "msg": f"[logcat error] {e}"})
        finally:
            _emit(channel, {"type": "closed"})
            _logcat_stop.pop(channel, None)

    threading.Thread(target=_worker, daemon=True).start()
    return StreamingResponse(_sse_generator(channel, q), media_type="text/event-stream")


@app.post("/api/logcat/stop")
async def logcat_stop(channel: str):
    ev = _logcat_stop.get(channel)
    if ev:
        ev.set()
    return {"ok": True}


if __name__ == "__main__":
    port = int(config.get("port", 8807))
    print("=" * 50)
    print("  ADB 设备管理 Web 服务已启动")
    print(f"  本机访问: http://127.0.0.1:{port}")
    print("  按 Ctrl+C 停止服务")
    print("=" * 50)
    uvicorn.run(app, host="0.0.0.0", port=port)
