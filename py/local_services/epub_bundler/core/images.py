# -*- coding: utf-8 -*-
"""图片库：竖向图索引（用于封面）、纯随机抽取（用于插图）。

图片库有近万张图，每次启动都重新读一遍图头大约 9 秒，因此把「文件名 + 尺寸」
落到 data/cache/portrait_index.json，用 (文件数, 最新修改时间) 作为失效签名。
插图按需求「完全随机不限制」处理：random.choices 允许重复，不做去重。
"""
import json
import os
import random
import time
from pathlib import Path

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


def scan_folder(folder):
    """列出目录下（单层）所有可用图片，按文件名排序保证可复现。"""
    d = Path(folder)
    if not d.is_dir():
        return []
    files = [p for p in d.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXTS]
    return sorted(files, key=lambda p: p.name)


def _signature(files):
    newest = 0.0
    for p in files:
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return [len(files), round(newest, 3)]


def build_index(folder, cache_path, force=False):
    """返回 {"dir","total","portrait":[[name,w,h],...],"sig","no_pil"}"""
    files = scan_folder(folder)
    if not files:
        return {"dir": str(folder), "total": 0, "portrait": [], "sig": [], "no_pil": False}

    sig = _signature(files)
    cache_path = Path(cache_path)
    if not force and cache_path.exists():
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("dir") == str(folder) and cached.get("sig") == sig:
                cached["from_cache"] = True
                return cached
        except Exception:
            pass

    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None
    except Exception:
        # 没有 Pillow 就不做方向判定，全部当封面候选
        index = {"dir": str(folder), "total": len(files),
                 "portrait": [[p.name, 0, 0] for p in files],
                 "sig": sig, "no_pil": True, "from_cache": False}
        _save(cache_path, index)
        return index

    portrait = []
    for p in files:
        try:
            with Image.open(p) as im:
                w, h = im.size
        except Exception:
            continue
        if h > w * 1.05:                     # 留 5% 容差，近似方形不算竖向
            portrait.append([p.name, w, h])

    index = {"dir": str(folder), "total": len(files), "portrait": portrait,
             "sig": sig, "no_pil": False, "from_cache": False,
             "built_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _save(cache_path, index)
    return index


def _save(cache_path, index):
    try:
        cache_path = Path(cache_path)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False)
        os.replace(tmp, cache_path)
    except Exception:
        pass


def cover_pool(index, min_short=400):
    """封面候选：竖向且短边 >= min_short；不足时逐级放宽。"""
    folder = Path(index["dir"])
    items = index.get("portrait") or []
    if not items:
        return []
    no_pil = index.get("no_pil")
    if no_pil:
        return [str(folder / it[0]) for it in items]

    for limit in (min_short, min(min_short, 600), min(min_short, 400), 0):
        pool = [str(folder / it[0]) for it in items if min(it[1], it[2]) >= limit]
        if pool:
            return pool
    return []


def pick_many(pool, k):
    """纯随机抽取 k 张，允许重复（需求：完全随机不限制）。"""
    if not pool or k <= 0:
        return []
    return random.choices(pool, k=min(k, 10 * len(pool)))


def pick_cover(pool):
    return random.choice(pool) if pool else None


def distribute(total, weights):
    """最大余额法把 total 按权重分给各桶，保证合计等于 total。"""
    n = len(weights)
    if n == 0 or total <= 0:
        return [0] * n
    s = float(sum(weights)) or 1.0
    raw = [total * w / s for w in weights]
    base = [int(x) for x in raw]
    remain = total - sum(base)
    order = sorted(range(n), key=lambda i: raw[i] - base[i], reverse=True)
    for i in order[:remain]:
        base[i] += 1
    return base
