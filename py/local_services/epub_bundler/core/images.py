# -*- coding: utf-8 -*-
"""图片库：索引（尺寸/方向）、浏览分页、缩略图缓存、随机与手选抽取。

图片库有近万张图，每次启动都重新读一遍图头大约 9 秒，因此把「文件名 + 尺寸」
落到 data/cache/portrait_index.json（签名 = 文件数 + 最新修改时间）。
索引 v2 同时保存全量 items 与竖向 portrait，供页面浏览筛选使用；
浏览时走缩略图（data/cache/thumbs），避免浏览器拉取原图（1.8GB 量级）。

抽取规则：
  · 封面：未手选时从竖向图按短边阈值随机；手选多张则按书的顺序轮换
  · 插图：未手选时全库纯随机（random.choices 允许重复）；
    手选后只在勾选的池里随机，池小于需求数量时自然循环复用
"""
import hashlib
import json
import os
import random
import time
from pathlib import Path

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
INDEX_VERSION = 2
THUMB_SIZE = 220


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
    """返回 {"dir","total","items":[[name,w,h],...],"portrait":[...],"sig","no_pil"}"""
    files = scan_folder(folder)
    if not files:
        return {"dir": str(folder), "total": 0, "items": [], "portrait": [],
                "sig": [], "no_pil": False, "from_cache": False}

    sig = _signature(files)
    cache_path = Path(cache_path)
    if not force and cache_path.exists():
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if (cached.get("dir") == str(folder) and cached.get("sig") == sig
                    and cached.get("v") == INDEX_VERSION and cached.get("items")):
                cached["from_cache"] = True
                return cached
        except Exception:
            pass

    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None
    except Exception:
        # 没有 Pillow 就不做方向判定，全部当封面候选
        index = {"dir": str(folder), "total": len(files), "v": INDEX_VERSION,
                 "items": [[p.name, 0, 0] for p in files],
                 "portrait": [[p.name, 0, 0] for p in files],
                 "sig": sig, "no_pil": True, "from_cache": False}
        _save(cache_path, index)
        return index

    items, portrait = [], []
    for p in files:
        try:
            with Image.open(p) as im:
                w, h = im.size
        except Exception:
            continue
        items.append([p.name, w, h])
        if h > w * 1.05:                     # 留 5% 容差，近似方形不算竖向
            portrait.append([p.name, w, h])

    index = {"dir": str(folder), "total": len(items), "v": INDEX_VERSION,
             "items": items, "portrait": portrait,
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
    """纯随机抽取 k 张，允许重复（未手选时的默认策略）。"""
    if not pool or k <= 0:
        return []
    return random.choices(pool, k=min(k, 10 * len(pool)))


def pick_cover(pool):
    return random.choice(pool) if pool else None


def random_pick(pool, count, used=None, avoid_used=True):
    """随机抽 count 张（不重复）。

    avoid_used=True 时先排除已用过的图；若未用过的已被抽完则回退全库，
    并在返回的提示里说明，避免用户误以为“随机不生效”。
    """
    count = int(count or 0)
    if not pool or count <= 0:
        return [], ("图片库为空" if not pool else "")
    fresh = [n for n in pool if not (used or {}).get(n)] if avoid_used else list(pool)
    note = ""
    if not fresh:
        fresh = list(pool)
        note = "未用过的图已经用尽，本次从全库随机"
    k = min(count, len(fresh))
    if k < count and not note:
        note = "可用图片不足，本次实际随机 %d 张（请求 %d 张）" % (k, count)
    return random.sample(fresh, k), note


def pick_rotating(pool, index_no):
    """手选封面多张时按书的序号轮换；池为空返回 None。"""
    if not pool:
        return None
    return pool[(index_no - 1) % len(pool)]


def resolve_names(folder, names):
    """把页面传来的文件名解析为目录内的真实文件路径（忽略不存在/越界项）。"""
    d = Path(folder)
    out = []
    for raw in names or []:
        name = str(raw).strip()
        if not name or any(sep in name for sep in ("/", "\\", "..")):
            continue
        p = d / name
        if p.is_file() and p.suffix.lower() in IMG_EXTS:
            out.append(str(p))
    return out


def browse(index, keyword="", orientation="all", offset=0, limit=60, skip=None):
    """按方向与文件名关键字筛选并分页，返回 (页内条目, 命中总数, 全库总数)。

    skip：需要隐去的名字集合（例如已用过的图），在分页前过滤。
    """
    items = index.get("items") or index.get("portrait") or []
    if not items:
        return [], 0, 0
    if skip:
        items = [it for it in items if it[0] not in skip]
    if index.get("no_pil"):
        pool = items
    elif orientation == "portrait":
        pool = [it for it in items if it[2] > it[1] * 1.05]
    elif orientation == "landscape":
        pool = [it for it in items if it[1] > it[2] * 1.05]
    elif orientation == "square":
        pool = [it for it in items if it[1] and abs(it[1] - it[2]) <= it[1] * 0.05]
    else:
        pool = items
    kw = (keyword or "").strip().casefold()
    if kw:
        pool = [it for it in pool if kw in it[0].casefold()]
    total = len(pool)
    offset = max(0, int(offset))
    limit = max(1, min(500, int(limit)))
    return pool[offset:offset + limit], total, len(items)


def thumbnail(src_path, thumbs_dir, size=THUMB_SIZE):
    """生成（并缓存）缩略图；缓存键含文件名 + mtime + 尺寸。

    失败时回退到原图，保证页面不会出现破图。
    """
    src = Path(src_path)
    try:
        mtime = int(src.stat().st_mtime)
    except OSError:
        return src
    key = hashlib.md5(("%s|%d|%d" % (src.name, mtime, size)).encode("utf-8")).hexdigest()[:20]
    dst = Path(thumbs_dir) / (key + ".jpg")
    if dst.exists():
        return dst
    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None
        thumbs_dir = Path(thumbs_dir)
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im.thumbnail((size, size))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            tmp = thumbs_dir / (key + ".tmp.jpg")
            im.save(tmp, "JPEG", quality=78)
        os.replace(tmp, dst)
        return dst
    except Exception:
        return src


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
