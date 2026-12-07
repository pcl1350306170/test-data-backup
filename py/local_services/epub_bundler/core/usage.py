# -*- coding: utf-8 -*-
"""图片使用记录：记录每张图被用于哪本书、用作封面还是插图、累计几次。

写在 data/usage.json（运行时产物，不入库）。用途有两个：
  · 页面网格里标出「已用 N 次」，一眼看出哪些图还没用过
  · 「随机」按钮默认避开已用过的图，池子被用空时自动回退全库
"""
import json
import os
import threading
import time

from .config import DATA_DIR, logger

USAGE_PATH = DATA_DIR / "usage.json"
_LOG_CAP = 300
_LOCK = threading.Lock()


def load():
    with _LOCK:
        if USAGE_PATH.exists():
            try:
                with open(USAGE_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("images"), dict):
                    data.setdefault("log", [])
                    return data
            except Exception as e:
                logger.error("读取使用记录失败，按空记录处理: %s", e)
        return {"images": {}, "log": []}


def _save(data):
    """原子写入（调用方已持锁）"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = USAGE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, USAGE_PATH)


def record(cover_name, image_names, book):
    """生成成功后记账：封面 +1（as_cover），每张插图 +1（as_image）。"""
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    with _LOCK:
        try:
            data = json.loads(USAGE_PATH.read_text(encoding="utf-8")) \
                if USAGE_PATH.exists() else {"images": {}, "log": []}
        except Exception:
            data = {"images": {}, "log": []}
        images = data.setdefault("images", {})
        roles = [(cover_name, "as_cover")] + [(n, "as_image") for n in image_names]
        for name, role in roles:
            if not name:
                continue
            it = images.setdefault(name, {"used": 0, "as_cover": 0, "as_image": 0,
                                          "last_at": "", "last_book": ""})
            it["used"] += 1
            it[role] = it.get(role, 0) + 1
            it["last_at"] = now
            it["last_book"] = book
        data["log"] = data.get("log", [])
        data["log"].append({"at": now, "book": book, "cover": cover_name or "",
                            "images": len([n for n in image_names if n])})
        if len(data["log"]) > _LOG_CAP:
            del data["log"][:len(data["log"]) - _LOG_CAP]
        try:
            _save(data)
        except Exception as e:
            logger.error("保存使用记录失败: %s", e)
        return data


def used_counts():
    """{图片名: 已用次数}，供列表接口与随机过滤使用。"""
    return {n: int(v.get("used", 0)) for n, v in load()["images"].items()}


def clear():
    with _LOCK:
        try:
            if USAGE_PATH.exists():
                USAGE_PATH.unlink()
        except Exception as e:
            logger.error("清空使用记录失败: %s", e)


def summary():
    data = load()
    images = data["images"]
    return {
        "images": len(images),
        "uses": sum(int(v.get("used", 0)) for v in images.values()),
        "books": len(data.get("log", [])),
        "last_at": max([v.get("last_at", "") for v in images.values()] or [""]),
    }
