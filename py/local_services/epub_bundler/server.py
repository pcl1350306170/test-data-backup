# -*- coding: utf-8 -*-
"""TXT 合辑转 EPUB Web 服务 — 每 N 个 txt 合并为一本电子书，随机封面 + 随机插图。"""
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from core import config as cfg_mod
from core import images, tasks

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="TXT 合辑转 EPUB")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

PARAM_KEYS = (
    "txt_dir", "image_dir", "out_dir", "group_size", "images_per_book",
    "cover_min_short", "max_chapter_chars", "remove_chapter_marks",
    "strip_ads", "normalize_paragraphs", "overwrite", "author", "sep",
)


def _params_from(body, base=None):
    """从请求体挑出任务参数，缺失项回落到当前配置。"""
    src = dict(base or cfg_mod.load_config())
    for key in PARAM_KEYS:
        if key in body and body[key] is not None:
            src[key] = body[key]
    return src


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/ping")
async def ping():
    return {"ok": True, "service": "epub_bundler"}


@app.get("/api/config")
async def get_config():
    return cfg_mod.load_config()


@app.post("/api/config")
async def update_config(body: dict):
    current = cfg_mod.load_config()
    current.update(_params_from(body, current))
    cfg_mod.save_config(current)
    return {"ok": True, "config": current}


@app.post("/api/scan")
def scan(body: dict):
    """扫描 TXT 目录并预览分组；顺带统计图片库（竖向索引有缓存）。"""
    cfg = cfg_mod.load_config()
    params = _params_from(body, cfg)
    txt_dir = Path(params["txt_dir"])
    img_dir = Path(params["image_dir"])

    if not txt_dir.is_dir():
        raise HTTPException(400, "TXT 目录不存在：%s" % txt_dir)
    txts = sorted((p for p in txt_dir.iterdir()
                   if p.is_file() and p.suffix.lower() == ".txt"), key=lambda p: p.name)
    if not txts:
        raise HTTPException(400, "该目录下没有 .txt 文件：%s" % txt_dir)

    group_size = max(1, int(params.get("group_size", 10)))
    sep = params.get("sep") or "·"
    groups = []
    for i in range(0, len(txts), group_size):
        chunk = txts[i:i + group_size]
        title = sep.join(p.stem for p in chunk)
        groups.append({
            "index": len(groups) + 1,
            "title": title,
            "count": len(chunk),
            "bytes": sum(p.stat().st_size for p in chunk),
            "names": [p.name for p in chunk],
        })

    img_info = {"dir": str(img_dir), "total": 0, "portrait": 0, "covers": 0, "cached": True}
    if img_dir.is_dir():
        index = images.build_index(img_dir, cfg_mod.CACHE_DIR / "portrait_index.json",
                                  force=bool(body.get("force_rescan")))
        cover_pool = images.cover_pool(index, int(params.get("cover_min_short", 400)))
        img_info.update({"total": index.get("total", 0),
                         "portrait": len(index.get("portrait") or []),
                         "covers": len(cover_pool),
                         "cached": bool(index.get("from_cache"))})

    skipped = sorted(p.name for p in txt_dir.iterdir()
                     if p.is_file() and p.suffix.lower() != ".txt")

    for key, value in (("recent_txt_dirs", str(txt_dir)),
                       ("recent_image_dirs", str(img_dir)),
                       ("recent_out_dirs", params.get("out_dir") or "")):
        if value:
            cfg_mod.push_recent(key, value)

    return {"ok": True, "txt_count": len(txts),
            "total_bytes": sum(p.stat().st_size for p in txts),
            "group_size": group_size, "groups": groups,
            "images": img_info, "skipped": skipped}


@app.post("/api/task/start")
async def task_start(body: dict):
    if tasks.TASKS.is_running():
        raise HTTPException(400, "已有任务正在运行")
    cfg = cfg_mod.load_config()
    params = _params_from(body, cfg)
    if not Path(params["out_dir"]).parent.exists():
        raise HTTPException(400, "输出目录的上级路径不存在：%s" % params["out_dir"])
    cfg.update(params)
    cfg_mod.save_config(cfg)
    try:
        tasks.TASKS.start(tasks.run_bundle, cfg, params)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/task/status")
async def task_status():
    return tasks.TASKS.snapshot()


@app.post("/api/task/stop")
async def task_stop():
    if not tasks.TASKS.is_running():
        return {"ok": True, "message": "当前没有运行中的任务"}
    tasks.TASKS.stop()
    return {"ok": True}


@app.post("/api/reveal")
async def reveal(body: dict):
    path = (body.get("path") or "").strip()
    if not path:
        raise HTTPException(400, "缺少 path")
    target = Path(path)
    if target.is_file():
        os.system('explorer /select,"%s"' % target)
        return {"ok": True}
    if target.is_dir():
        os.startfile(str(target))          # noqa: 仅本机使用
        return {"ok": True}
    raise HTTPException(404, "路径不存在")


if __name__ == "__main__":
    cfg = cfg_mod.load_config()
    port = cfg.get("port", 8806)
    print("=" * 56)
    print("  TXT 合辑转 EPUB 服务已启动")
    print("  本机访问: http://127.0.0.1:%d" % port)
    print("  按 Ctrl+C 停止服务")
    print("=" * 56)
    uvicorn.run(app, host="0.0.0.0", port=port)
