# -*- coding: utf-8 -*-
"""anki_deck_builder - 单词库 JSON 转 Anki 卡组（APKG）本地服务"""
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from core.builder import ENGINE_NAMES, engine_availability  # noqa: F401
from core import cosyvoice
from core import generator
from core import splitter
from core import tasks

# ── 路径与常量 ────────────────────────────────────────

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
UPLOAD_DIR = DATA_DIR / "uploads"
LOG_DIR = DATA_DIR / "logs"
PREVIEW_DIR = DATA_DIR / "preview"

# 试听合成互斥（同一时间只允许一个预览，且与生成任务互斥）
_PREVIEW_LOCK = threading.Lock()

LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "anki_deck_builder.log", encoding="utf-8")],
)
logger = logging.getLogger(__name__)

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

# ── 配置管理 ─────────────────────────────────────────

DEFAULT_CONFIG = {
    "port": 8808,
    "last_json": "",
    "last_json_list": [],
    "last_apkg_name": "My Vocab Deck",
    "export_dir": r"D:\yarward\APKG",
    "tts_engine": "edge",
    "google_cred_path": "",
    "qwen_api_key": "",
    # CosyVoice 本地引擎（环境配置实时共享读取 voice_tts）
    "cosyvoice_spk": "英文女",
    "cosyvoice_style": "",
    "cosyvoice_speed": "1.0",
    "cosyvoice_prompt_audio": "",
    "cosyvoice_prompt_text": "",
    # 长句拆单词（迁移自 Anki长句拆单词.pyw）
    "word_file_path": "",
    "exclude_words": splitter.DEFAULT_EXCLUDE_WORDS,
    # 本地大模型例句（Ollama）：读单词 JSON 逐词造例句，只改 Example/ExampleTranslator
    "ollama_host": generator.DEFAULT_OLLAMA_HOST,
    "ollama_model": "",
    "llm_json_path": "",
    "llm_example_count": "1",
    "llm_sentence_count": "1",
    "llm_level": "中级",
    "llm_categories": "职场, 家庭, 国际关系, 史诗战争",
    "last_example_json": "",
    "last_example_json_list": [],
}


def load_config():
    if not CONFIG_PATH.exists():
        return DEFAULT_CONFIG.copy()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        merged = DEFAULT_CONFIG.copy()
        merged.update(cfg)
        return merged
    except Exception:
        return DEFAULT_CONFIG.copy()


def save_config(cfg):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


# ── FastAPI 应用 ─────────────────────────────────────

app = FastAPI(title="Anki 单词牌组生成器")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.on_event("startup")
async def _startup():
    tasks.set_main_loop(asyncio.get_running_loop())
    # 上次没跑完的任务（暂停/停止/关机）恢复成可继续状态
    restored = tasks.restore_jobs()
    if restored:
        logger.info("发现 %d 个未完成的生成任务，可在前端继续：%s", len(restored), restored)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/ping")
async def ping():
    return {"ok": True, "service": "anki_deck_builder"}


@app.get("/api/config")
async def get_config():
    return load_config()


@app.post("/api/config")
async def update_config(cfg: dict):
    current = load_config()
    current.update(cfg)
    save_config(current)
    return {"ok": True}


@app.get("/api/engines")
async def engines():
    avail = engine_availability()
    cv_ok, cv_reason = cosyvoice.availability()
    return {"names": ENGINE_NAMES, "available": avail,
            "reasons": {"cosyvoice": cv_reason}}


@app.post("/api/upload")
async def upload_json(file: UploadFile = File(...)):
    """上传单词 JSON 文件，返回服务器上的绝对路径供表单使用"""
    if not file.filename or not file.filename.lower().endswith(".json"):
        raise HTTPException(400, "仅支持 .json 文件")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    target = UPLOAD_DIR / Path(file.filename).name
    with open(target, "wb") as f:
        while chunk := await file.read(1 << 20):
            f.write(chunk)
    # 校验是合法 JSON 数组
    try:
        with open(target, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, list):
            raise ValueError("JSON 顶层必须是数组（单词列表）")
    except Exception as e:
        target.unlink(missing_ok=True)
        raise HTTPException(400, f"JSON 解析失败：{e}")
    return {"ok": True, "path": str(target), "count": len(data)}


@app.post("/api/generate")
async def generate(params: dict):
    # 支持两种入参：json_paths（批量，每项一个 JSON）或 json_path（单个）
    raw_paths = params.get("json_paths")
    json_paths = []
    if isinstance(raw_paths, list) and raw_paths:
        json_paths = [str(p).strip().strip('"\'') for p in raw_paths if str(p).strip()]
    else:
        single_path = (params.get("json_path") or "").strip().strip('"\'')
        if single_path:
            json_paths = [single_path]
    # 去重保序（Windows 路径大小写不敏感）
    uniq, seen = [], set()
    for p in json_paths:
        key = os.path.normcase(os.path.abspath(p))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(p)
    json_paths = uniq

    apkg_name = (params.get("apkg_name") or "").strip()
    export_dir = (params.get("export_dir") or "").strip()
    tts_engine = (params.get("tts_engine") or "edge").strip()
    tts_config = {
        "google_cred_path": params.get("google_cred_path") or None,
        "qwen_api_key": params.get("qwen_api_key") or None,
    }
    if tts_engine == "cosyvoice":
        tts_config.update(_collect_cosyvoice_params(params))

    if not json_paths:
        raise HTTPException(400, "请填写至少一个单词 JSON 文件路径（有多个时每行一个）")
    missing = [p for p in json_paths if not Path(p).is_file()]
    if missing:
        shown = "；".join(missing[:5]) + (" …" if len(missing) > 5 else "")
        raise HTTPException(400, f"以下文件不存在：{shown}")

    # 卡组名：单个可用表单里的名称，多个默认取文件名（不含扩展名）
    raw_names = params.get("apkg_names")
    if isinstance(raw_names, list) and len(raw_names) == len(json_paths):
        apkg_names = [(str(n).strip() or Path(p).stem) for n, p in zip(raw_names, json_paths)]
    elif len(json_paths) == 1 and apkg_name:
        apkg_names = [apkg_name]
    else:
        apkg_names = [Path(p).stem for p in json_paths]

    if not export_dir:
        raise HTTPException(400, "请填写导出目录")
    avail = engine_availability()
    if tts_engine not in avail:
        raise HTTPException(400, f"未知 TTS 引擎：{tts_engine}")
    if not avail[tts_engine]:
        if tts_engine == "cosyvoice":
            raise HTTPException(400, f"CosyVoice 不可用：{cosyvoice.availability()[1]}")
        raise HTTPException(400, f"TTS 引擎 {tts_engine} 的依赖库未安装，请换引擎或 pip 安装")
    if tts_engine == "google_cloud":
        cred = tts_config.get("google_cred_path")
        if not cred or not Path(cred).exists():
            raise HTTPException(400, "请提供有效的 Google Cloud 凭据 JSON 文件路径")
    if tts_engine == "qwen3" and not tts_config.get("qwen_api_key"):
        raise HTTPException(400, "请选择有效的 TTS 引擎并提供 DashScope API Key")

    # 记住本次设置
    cfg = load_config()
    cfg.update({
        "last_json": json_paths[0],
        "last_json_list": json_paths,
        "last_apkg_name": apkg_names[0],
        "export_dir": export_dir,
        "tts_engine": tts_engine,
        "google_cred_path": tts_config.get("google_cred_path") or "",
        "qwen_api_key": tts_config.get("qwen_api_key") or "",
    })
    if tts_engine == "cosyvoice":
        cfg.update({
            "cosyvoice_spk": tts_config.get("spk", ""),
            "cosyvoice_style": tts_config.get("style", ""),
            "cosyvoice_speed": str(tts_config.get("speed", "1.0")),
            "cosyvoice_prompt_audio": tts_config.get("prompt_audio", ""),
            "cosyvoice_prompt_text": tts_config.get("prompt_text", ""),
        })
    save_config(cfg)

    try:
        task_id = tasks.create_job(json_paths, apkg_names, export_dir, tts_engine, tts_config)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "task_id": task_id, "file_count": len(json_paths)}


def _collect_cosyvoice_params(params):
    """收集并校验 CosyVoice 音色参数（生成与试听共用）"""
    spk = (params.get("spk") or "英文女").strip()
    if spk not in cosyvoice.SPK_OPTIONS:
        raise HTTPException(400, f"未知音色：{spk}")
    style = (params.get("style") or "").strip()
    if style and style not in cosyvoice.STYLE_OPTIONS:
        raise HTTPException(400, f"未知情感风格：{style}")
    try:
        speed = float(params.get("speed") or 1.0)
    except (TypeError, ValueError):
        raise HTTPException(400, "语速必须是数字")
    if not 0.5 <= speed <= 2.0:
        raise HTTPException(400, "语速范围 0.5 ~ 2.0")
    prompt_audio = (params.get("prompt_audio") or "").strip()
    prompt_text = (params.get("prompt_text") or "").strip()
    if prompt_audio:
        if not cosyvoice.is_safe_prompt_path(prompt_audio):
            raise HTTPException(400, "参考音频不存在或不在共享参考音色目录内")
        if not prompt_text:
            raise HTTPException(400, "音色复刻需填写参考音频对应的文字内容")
    return {"spk": spk, "style": style, "speed": speed,
            "prompt_audio": prompt_audio, "prompt_text": prompt_text}


@app.get("/api/task/{task_id}")
async def task_state(task_id: str):
    task = tasks.TASKS.get(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


@app.get("/api/task/{task_id}/progress")
async def task_progress(task_id: str):
    if task_id not in tasks.TASKS:
        raise HTTPException(404, "任务不存在")

    state_keys = ('status', 'current', 'total', 'percent', 'word',
                  'apkg_path', 'error', 'halt_requested')

    async def event_stream():
        queue = tasks.subscribe(task_id)
        try:
            task = tasks.TASKS[task_id]
            # 订阅时先回放当前状态，避免错过事件
            yield f"data: {json.dumps({'type': 'state', **{k: task.get(k) for k in state_keys}}, ensure_ascii=False)}\n\n"
            # 回放本任务已产生的步骤日志（刷新/重新接管页面后可补看）
            yield f"data: {json.dumps({'type': 'logs', 'lines': task.get('logs') or []}, ensure_ascii=False)}\n\n"
            if task["status"] != "running":
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if event.get("type") in ("done", "error", "paused", "stopped"):
                    break
        finally:
            tasks.unsubscribe(task_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/jobs")
async def jobs_list():
    """未完成的任务（暂停/停止/中断），可在前端继续或丢弃"""
    return {"jobs": tasks.list_jobs()}


@app.post("/api/task/{task_id}/pause")
async def task_pause(task_id: str):
    try:
        return tasks.request_halt(task_id, "paused")
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@app.post("/api/task/{task_id}/stop")
async def task_stop(task_id: str):
    try:
        return tasks.request_halt(task_id, "stopped")
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@app.post("/api/task/{task_id}/resume")
async def task_resume(task_id: str):
    try:
        return tasks.resume_task(task_id)
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@app.delete("/api/task/{task_id}")
async def task_discard(task_id: str):
    try:
        tasks.discard_task(task_id)
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.get("/api/task/{task_id}/download")
async def task_download(task_id: str, index: int = 0):
    task = tasks.TASKS.get(task_id)
    if not task or task["status"] not in ("done", "error"):
        raise HTTPException(404, "卡组尚未生成完成")
    files = task.get("files") or []
    if files:
        if not 0 <= index < len(files):
            raise HTTPException(404, "文件序号超出范围")
        apkg_path = Path(files[index].get("apkg_path") or "")
    else:
        apkg_path = Path(task.get("apkg_path") or "")
    if not apkg_path.name or not apkg_path.exists():
        raise HTTPException(404, f"文件已不存在：{apkg_path}")
    fname = apkg_path.name
    # 中文名需按 RFC 5987 编码，否则 Content-Disposition 触发 latin-1 错误
    disposition = f"attachment; filename=deck.apkg; filename*=UTF-8''{quote(fname)}"
    return FileResponse(
        apkg_path,
        media_type="application/octet-stream",
        headers={"Content-Disposition": disposition},
    )


@app.post("/api/open-dir")
async def open_dir(params: dict):
    """在资源管理器中打开导出目录（仅本机有效）"""
    target = (params.get("path") or "").strip()
    if not target or not Path(target).exists():
        raise HTTPException(400, "目录不存在")
    try:
        subprocess.run(["explorer", target], creationflags=_NO_WINDOW)
        return {"ok": True}
    except Exception as e:
        raise HTTPException(500, f"打开目录失败：{e}")


# ── 长句拆单词（迁移自 Anki长句拆单词.pyw）──────────────

@app.post("/api/split/load-file")
async def split_load_file(params: dict):
    """选定/加载词库文件：把库内单词并入过滤词并持久化（对应原 GUI 选文件与启动自动更新）"""
    word_file_path = (params.get("word_file_path") or "").strip()
    if not word_file_path or not Path(word_file_path).exists():
        raise HTTPException(400, "词库文件不存在，请填写有效的本机路径")
    try:
        word_list = splitter.read_library(word_file_path)
    except Exception as e:
        raise HTTPException(400, f"读取词库失败：{e}")
    cfg = load_config()
    before = set(cfg.get("exclude_words") or [])
    merged = splitter.merge_exclude_words(sorted(before), word_list)
    cfg["word_file_path"] = word_file_path
    cfg["exclude_words"] = merged
    save_config(cfg)
    return {
        "ok": True,
        "library_count": len(word_list),
        "new_exclude": len(set(merged) - before),
        "exclude_words": merged,
    }


@app.post("/api/split/config")
async def split_save_config(params: dict):
    """保存过滤词（对应原 GUI「保存配置」按钮）"""
    cfg = load_config()
    cfg["exclude_words"] = splitter.parse_exclude_text(params.get("exclude_text") or "")
    if params.get("word_file_path") is not None:
        cfg["word_file_path"] = (params.get("word_file_path") or "").strip()
    save_config(cfg)
    return {"ok": True, "exclude_words": cfg["exclude_words"]}


@app.post("/api/split")
async def split_sentence_api(params: dict):
    """拆句写入词库：过滤短词/过滤词/已有词，小写追加并回写"""
    sentence = (params.get("sentence") or "").strip()
    word_file_path = (params.get("word_file_path") or "").strip()
    if not sentence:
        raise HTTPException(400, "请输入要拆分的句子")
    if not word_file_path:
        raise HTTPException(400, "请先选择词库文件")
    if not Path(word_file_path).exists():
        raise HTTPException(400, f"词库文件不存在: {word_file_path}")
    exclude_words = splitter.parse_exclude_text(params.get("exclude_text") or "")
    try:
        result = splitter.split_and_write(word_file_path, sentence, exclude_words)
    except Exception as e:
        logger.exception("拆分写入失败")
        raise HTTPException(500, f"拆分写入失败：{e}")
    cfg = load_config()
    cfg["word_file_path"] = word_file_path
    cfg["exclude_words"] = result["exclude_words"]
    save_config(cfg)
    return {"ok": True, **result}


# ── CosyVoice 本地引擎 ───────────────────────────────

@app.get("/api/cosyvoice/options")
async def cosyvoice_options():
    """音色/风格/语速选项 + 参考音色列表（扫描共享 tts_dir）+ 可用性"""
    ok, reason = cosyvoice.availability()
    env = cosyvoice.load_shared_env()
    return {
        "available": ok,
        "reason": reason,
        "spk_options": cosyvoice.SPK_OPTIONS,
        "style_options": cosyvoice.STYLE_OPTIONS,
        "speed_options": cosyvoice.SPEED_OPTIONS,
        "prompts": cosyvoice.scan_prompt_audios(),
        "default_prompt_text": env.get("default_prompt_text") or cosyvoice.DEFAULT_PROMPT_TEXT,
        "tts_dir": env.get("tts_dir", ""),
    }


@app.get("/api/cosyvoice/prompt-play")
async def cosyvoice_prompt_play(path: str = ""):
    """试听参考音频（仅限共享 tts_dir 内的音频文件）"""
    if not cosyvoice.is_safe_prompt_path(path):
        raise HTTPException(400, "路径非法：仅允许播放参考音色目录内的音频")
    return FileResponse(path)


@app.post("/api/cosyvoice/preview")
async def cosyvoice_preview(params: dict):
    """样例试听：按当前音色参数合成一段 mp3 返回播放（与生成任务互斥）"""
    ok, reason = cosyvoice.availability()
    if not ok:
        raise HTTPException(400, f"CosyVoice 不可用：{reason}")
    voice_cfg = _collect_cosyvoice_params(params)
    text = (params.get("text") or "").strip() or \
        "Hello, this is a voice preview for your Anki deck. 欢迎使用本地语音合成。"
    if tasks.busy():
        raise HTTPException(409, "已有生成任务进行中，请等待完成后再试听")
    if not _PREVIEW_LOCK.acquire(blocking=False):
        raise HTTPException(409, "已有试听合成进行中，请稍候")

    def _synth():
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        mp3_path = PREVIEW_DIR / "preview.mp3"
        session = cosyvoice.BatchSession(voice_cfg)
        try:
            session.start()
            if not cosyvoice.synthesize_to_mp3(session, text, mp3_path, voice_cfg["speed"]):
                raise RuntimeError("试听合成失败，详见 data/logs/cosyvoice_worker.log")
            return mp3_path
        finally:
            session.close()
            _PREVIEW_LOCK.release()

    try:
        mp3_path = await asyncio.to_thread(_synth)
    except RuntimeError as e:
        raise HTTPException(500, str(e))
    return FileResponse(mp3_path, media_type="audio/mpeg",
                        headers={"Cache-Control": "no-store"})


# ── 本地大模型例句（Ollama）──────────────────────────

# 造句任务状态（轻量轮询式；同一时间只允许一个造句任务）
LLM_TASKS = {}
MAX_CONSECUTIVE_LLM_FAILS = 3


def _parse_categories(raw_cats):
    """主题文本/列表 → 去重保序列表（逗号/顿号/分号/换行分隔）"""
    if isinstance(raw_cats, list):
        raw_cats = ",".join(str(c) for c in raw_cats)
    categories, seen = [], set()
    for c in re.split(r"[,，、;；\n]+", raw_cats or ""):
        c = c.strip()
        if c and c not in seen:
            seen.add(c)
            categories.append(c)
    return categories


@app.post("/api/llm/config")
async def llm_save_config(params: dict):
    """保存造句主题（自由输入，下次打开自动回填）"""
    categories = _parse_categories(params.get("categories"))
    cfg = load_config()
    cfg["llm_categories"] = ", ".join(categories)
    save_config(cfg)
    return {"ok": True, "categories": categories}


@app.get("/api/llm/status")
async def llm_status():
    """本地模型可用性 + 已安装模型列表"""
    host = load_config().get("ollama_host") or generator.DEFAULT_OLLAMA_HOST
    ok, reason = await asyncio.to_thread(generator.check_available, host)
    models = []
    if ok:
        try:
            models = await asyncio.to_thread(generator.list_models, host)
        except Exception as e:
            ok, reason = False, f"读取模型列表失败：{e}"
    return {"available": ok, "reason": reason, "host": host, "models": models,
            "preset_categories": generator.PRESET_CATEGORIES,
            "levels": generator.LEVELS}


@app.post("/api/llm/generate")
async def llm_generate(params: dict):
    """启动造句任务：读单词 JSON 逐词造例句，直接写回原文件（只改 Example/ExampleTranslator）"""
    # 支持 json_paths（列表）或 json_path（单路径/多行文本，每行一个）
    raw_paths = params.get("json_paths")
    paths = []
    if isinstance(raw_paths, list) and raw_paths:
        paths = [str(p).strip().strip('"\'') for p in raw_paths if str(p).strip()]
    else:
        single = params.get("json_path") or ""
        paths = [p.strip().strip('"\'') for p in re.split(r"[\r\n]+", single) if p.strip()]
    # 去重保序（Windows 路径大小写不敏感）
    uniq, seen = [], set()
    for p in paths:
        key = os.path.normcase(os.path.abspath(p))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(p)
    paths = uniq
    if not paths:
        raise HTTPException(400, "请填写至少一个单词 JSON 文件路径（多个时每行一个）")
    if len(paths) > 50:
        raise HTTPException(400, "一次最多处理 50 个 JSON 文件")

    targets = []
    word_total = 0
    for p in paths:
        target = Path(p)
        if not target.is_file():
            raise HTTPException(400, f"单词 JSON 文件不存在：{p}")
        try:
            with open(target, "r", encoding="utf-8-sig") as f:
                words = json.load(f)
        except Exception as e:
            raise HTTPException(400, f"JSON 解析失败（{target.name}）：{e}")
        if not isinstance(words, list) or not words:
            raise HTTPException(400, f"JSON 顶层必须是非空数组（{target.name}）")
        count = sum(1 for w in words
                    if isinstance(w, dict) and (w.get("Word") or "").strip())
        if not count:
            raise HTTPException(400, f"JSON 中没有带 Word 字段的词条（{target.name}）")
        word_total += count
        targets.append(target)

    categories = _parse_categories(params.get("categories"))
    if len(categories) > 8:
        raise HTTPException(400, "主题最多 8 个")

    try:
        example_count = int(params.get("example_count") or 1)
    except (TypeError, ValueError):
        raise HTTPException(400, "每词例句数必须是整数")
    lo, hi = generator.EXAMPLE_COUNT_RANGE
    if not lo <= example_count <= hi:
        raise HTTPException(400, f"每词例句数范围 {lo} ~ {hi}")

    try:
        sentence_count = int(params.get("sentence_count") or 1)
    except (TypeError, ValueError):
        raise HTTPException(400, "每例句句子数必须是整数")
    lo, hi = generator.SENTENCE_COUNT_RANGE
    if not lo <= sentence_count <= hi:
        raise HTTPException(400, f"每例句句子数范围 {lo} ~ {hi}")

    level = (params.get("level") or "中级").strip()
    if level not in generator.LEVELS:
        raise HTTPException(400, f"未知难度：{level}")

    cfg = load_config()
    host = (cfg.get("ollama_host") or generator.DEFAULT_OLLAMA_HOST).strip()
    model = (params.get("model") or cfg.get("ollama_model") or "").strip()

    ok, reason = await asyncio.to_thread(generator.check_available, host)
    if not ok:
        raise HTTPException(400, reason)
    try:
        models = await asyncio.to_thread(generator.list_models, host)
    except Exception as e:
        raise HTTPException(400, f"读取模型列表失败：{e}")
    if not models:
        raise HTTPException(400, "Ollama 未安装任何模型，请先执行 ollama pull <模型>")
    if not model:
        model = models[0]
    if model not in models:
        raise HTTPException(400, f"模型 {model} 未安装（可用：{'、'.join(models[:5])}）")

    if any(t.get("status") == "running" for t in LLM_TASKS.values()):
        raise HTTPException(409, "已有造句任务进行中，请等待完成")

    cfg.update({
        "ollama_model": model,
        "llm_json_path": "\n".join(str(t) for t in targets),
        "llm_example_count": str(example_count),
        "llm_sentence_count": str(sentence_count),
        "llm_level": level,
        "llm_categories": ", ".join(categories),
    })
    save_config(cfg)

    # 只保留最近 20 条任务记录
    while len(LLM_TASKS) >= 20:
        oldest = next(iter(LLM_TASKS))
        if LLM_TASKS[oldest].get("status") == "running":
            break
        LLM_TASKS.pop(oldest, None)

    task_id = uuid.uuid4().hex[:12]
    LLM_TASKS[task_id] = {
        "id": task_id,
        "status": "running",
        "message": "准备中…",
        "json_path": str(targets[0]),
        "json_paths": [str(t) for t in targets],
        "file_count": len(targets),
        "file_index": 0,
        "file_name": targets[0].name,
        "total_words": word_total,
        "done_words": 0,
        "current_word": "",
        "failed_words": [],
        "results": [],
        "error": None,
    }
    threading.Thread(
        target=_run_llm_task,
        args=(task_id, host, model, targets, example_count, sentence_count, level,
              ", ".join(categories)),
        daemon=True,
    ).start()
    return {"ok": True, "task_id": task_id, "json_path": str(targets[0]),
            "json_paths": [str(t) for t in targets], "file_count": len(targets),
            "total_words": word_total}


def _run_llm_task(task_id, host, model, targets, example_count, sentence_count,
                  level, themes=""):
    """逐文件逐词造例句：只改 Example / ExampleTranslator，每完成一词立即落盘"""
    task = LLM_TASKS.get(task_id)
    if not task:
        return
    try:
        total = int(task.get("total_words") or 0)
        multi = len(targets) > 1
        done = 0
        consecutive_fails = 0
        for ti, target in enumerate(targets):
            prefix = f"[文件 {ti + 1}/{len(targets)}] " if multi else ""
            task.update({"file_index": ti, "file_name": target.name,
                         "message": f"{prefix}读取 {target.name}…"})
            with open(target, "r", encoding="utf-8-sig") as f:
                words = json.load(f)
            indent = generator.detect_indent(target)
            for item in words:
                if not isinstance(item, dict):
                    continue
                word = (item.get("Word") or "").strip()
                if not word:
                    continue
                task.update({"current_word": word,
                             "message": f"{prefix}正在为「{word}」造例句（{done + 1}/{total}）…"})
                try:
                    pairs = generator.generate_word_examples(
                        host, model, word,
                        meaning=(item.get("Meaning") or "").strip(),
                        phonetic=(item.get("Phonetic") or "").strip(),
                        example_count=example_count,
                        sentence_count=sentence_count,
                        level=level,
                        themes=themes,
                    )
                except Exception as e:
                    logger.warning("替「%s」造例句失败：%s", word, e)
                    task["failed_words"].append(word)
                    consecutive_fails += 1
                    done += 1
                    task["done_words"] = done
                    if consecutive_fails >= MAX_CONSECUTIVE_LLM_FAILS:
                        raise RuntimeError(
                            f"连续 {consecutive_fails} 个单词造例句失败，已中止（最后一个失败：{e}）")
                    continue
                consecutive_fails = 0
                item["Example"] = pairs["Example"]
                item["ExampleTranslator"] = pairs["ExampleTranslator"]
                generator.save_words_json(target, words, indent=indent)
                task["results"].append({
                    "File": target.name,
                    "Word": word,
                    "Example": pairs["Example"],
                    "ExampleTranslator": pairs["ExampleTranslator"],
                })
                done += 1
                task["done_words"] = done
        failed = task.get("failed_words") or []
        cfg = load_config()
        cfg["last_example_json"] = str(targets[0])
        cfg["last_example_json_list"] = [str(t) for t in targets]
        save_config(cfg)
        msg = f"完成！共为 {done - len(failed)} 个单词重造例句"
        if multi:
            msg = f"完成！{len(targets)} 个文件、共为 {done - len(failed)} 个单词重造例句"
        if failed:
            msg += f"（{len(failed)} 个失败：{'、'.join(failed[:5])}）"
        task.update({"status": "done", "message": msg})
        logger.info("单词例句已写回：%s（%d 词，失败 %d 词）",
                    "、".join(t.name for t in targets), done, len(failed))
    except Exception as e:
        logger.exception("造句任务失败")
        task.update({"status": "error", "error": str(e), "message": "生成失败"})


@app.get("/api/llm/task/{task_id}")
async def llm_task_state(task_id: str):
    task = LLM_TASKS.get(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


# ── 启动入口 ─────────────────────────────────────────

if __name__ == "__main__":
    cfg = load_config()
    port = cfg.get("port", 8808)

    print("=" * 50)
    print("  Anki 单词牌组生成器 Web 服务已启动")
    print(f"  本机访问:   http://127.0.0.1:{port}")
    print("  按 Ctrl+C 停止服务")
    print("=" * 50)

    uvicorn.run(app, host="0.0.0.0", port=port)
