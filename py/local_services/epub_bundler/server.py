# -*- coding: utf-8 -*-
"""TXT 合辑转 EPUB Web 服务 — 按组或手动勾选合并，封面/插图可随机可手选，并记录图片使用情况。"""
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from core import config as cfg_mod
from core import images, tasks, usage

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="TXT 合辑转 EPUB")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

PARAM_KEYS = (
    "txt_dir", "image_dir", "out_dir", "group_size", "images_per_book",
    "cover_min_short", "max_chapter_chars", "remove_chapter_marks",
    "strip_ads", "normalize_paragraphs", "overwrite", "author", "sep",
    "select_mode", "selected_txts", "cover_images", "illustration_images",
    "random_illu_count", "avoid_used", "avoid_used_in_task", "delete_source",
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

    # 供页面勾选：600+ 个文件也就几十 KB，一次给完比分页简单
    files = [{"name": p.name, "bytes": p.stat().st_size} for p in txts]

    # 先记住扫描时页面上的参数（/api/images 与 /api/image 以配置里的图库为准），
    # 再追加最近目录（push_recent 会重读磁盘，顺序反了会互相覆盖）
    cfg.update(params)
    cfg_mod.save_config(cfg)

    for key, value in (("recent_txt_dirs", str(txt_dir)),
                       ("recent_image_dirs", str(img_dir)),
                       ("recent_out_dirs", params.get("out_dir") or "")):
        if value:
            cfg_mod.push_recent(key, value)

    return {"ok": True, "txt_count": len(txts),
            "total_bytes": sum(p.stat().st_size for p in txts),
            "group_size": group_size, "groups": groups, "files": files,
            "images": img_info, "skipped": skipped}


@app.get("/api/images")
def list_images(offset: int = 0, limit: int = 60, orientation: str = "all",
                keyword: str = "", hide_used: bool = False):
    """图片浏览：按方向/关键字/是否已用筛选后分页，缩略图走 /api/image。"""
    cfg = cfg_mod.load_config()
    img_dir = Path(cfg["image_dir"])
    if not img_dir.is_dir():
        raise HTTPException(400, "图片库目录不存在：%s" % img_dir)
    index = images.build_index(img_dir, cfg_mod.CACHE_DIR / "portrait_index.json")
    used = usage.used_counts()
    skip = set(used) if hide_used else None
    page, total, all_count = images.browse(index, keyword, orientation, offset, limit, skip)
    return {
        "ok": True, "dir": str(img_dir), "total": all_count,
        "matched": total, "offset": offset, "used_total": len(used),
        "from_cache": bool(index.get("from_cache")),
        "items": [{"name": n, "w": w, "h": h,
                   "portrait": bool(h > w * 1.05),
                   "used": used.get(n, 0)} for n, w, h in page],
    }


@app.get("/api/images/random")
def random_images(count: int = 1, role: str = "cover", avoid_used: bool = True):
    """页面「随机」按钮：role=cover 从竖向封面池抽，否则从全库抽。"""
    cfg = cfg_mod.load_config()
    img_dir = Path(cfg["image_dir"])
    if not img_dir.is_dir():
        raise HTTPException(400, "图片库目录不存在：%s" % img_dir)
    index = images.build_index(img_dir, cfg_mod.CACHE_DIR / "portrait_index.json")
    if role == "cover":
        pool = [Path(p).name for p in images.cover_pool(
            index, int(cfg.get("cover_min_short", 400)))]
    else:
        pool = [p.name for p in images.scan_folder(img_dir)]
    if not pool:
        raise HTTPException(400, "没有可随机的图片（封面池为空？可放宽「封面短边下限」）")
    used = usage.used_counts() if avoid_used else {}
    names, note = images.random_pick(pool, max(1, min(500, int(count))), used, avoid_used)
    return {"ok": True, "names": names, "note": note, "pool": len(pool),
            "role": role, "avoid_used": avoid_used}


@app.get("/api/usage")
def get_usage():
    """使用记录：汇总 + 最近生成的书 + 用得最多的图。"""
    data = usage.load()
    log = list(reversed(data.get("log") or []))[:60]
    top = sorted(data["images"].items(),
                 key=lambda kv: (-int(kv[1].get("used", 0)), kv[0]))[:20]
    return {"ok": True, "summary": usage.summary(), "log": log,
            "top": [dict(v, name=n) for n, v in top]}


@app.post("/api/usage/clear")
def clear_usage():
    usage.clear()
    cfg_mod.logger.info("图片使用记录已清空")
    return {"ok": True}


@app.get("/api/image")
def get_image(name: str, size: int = 220):
    """缩略图（首次访问时生成并缓存到 data/cache/thumbs）。"""
    cfg = cfg_mod.load_config()
    img_dir = Path(cfg["image_dir"])
    if not name or any(sep in name for sep in ("/", "\\", "..")):
        raise HTTPException(400, "非法图片名")
    src = img_dir / name
    if not src.is_file():
        raise HTTPException(404, "图片不存在")
    size = max(48, min(640, int(size or 220)))
    thumb = images.thumbnail(src, cfg_mod.THUMB_DIR, size)
    return FileResponse(thumb, headers={"Cache-Control": "max-age=86400"})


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
