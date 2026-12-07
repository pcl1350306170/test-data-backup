# -*- coding: utf-8 -*-
"""配置管理：默认值、读写、公共日志（复用 py/log_utils.py，导入失败静默降级）。"""
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent          # epub_bundler/
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
CACHE_DIR = DATA_DIR / "cache"
THUMB_DIR = CACHE_DIR / "thumbs"        # 页面浏览用的缩略图缓存

_PY_DIR = str(BASE_DIR.parents[1])                          # 指向 py/ 目录
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)

try:
    from log_utils import get_logger
    logger = get_logger("epub_bundler")
except Exception:
    class _DummyLogger:
        def info(self, *a, **kw): pass
        def warning(self, *a, **kw): pass
        def error(self, *a, **kw): pass
        def debug(self, *a, **kw): pass
    logger = _DummyLogger()

DEFAULT_CONFIG = {
    "port": 8806,                                    # 服务端口（8800~8805 已占用）
    "txt_dir": r"D:\FILES\共享\网络文学20年-130位大神作家作品",   # TXT 来源目录
    "image_dir": r"D:\FILES\IMG\健身girl",            # 封面与插图图片库
    "out_dir": r"D:\FILES\共享\网络文学20年-EPUB",     # EPUB 输出目录
    "group_size": 10,                                # 每本 EPUB 合并的 TXT 个数
    "images_per_book": 100,                          # 每本 EPUB 随机插图数量
    "cover_min_short": 400,                          # 封面竖向图短边下限（像素）
    "max_chapter_chars": 20000,                      # 单章最大字数，超出再切分片
    "min_chapter_marks": 3,                          # 章节标记少于此值则回退按字数切
    "remove_chapter_marks": False,                   # 清除原文章节标识行
    "strip_ads": True,                               # 清洗开头广告/分隔线
    "normalize_paragraphs": True,                    # 合并硬换行、连续空行压成一段
    "overwrite": False,                              # 输出 EPUB 已存在时是否覆盖
    "author": "",                                    # dc:creator，留空不写作者
    "sep": "·",                                      # 书名字符串分隔符
    "select_mode": "auto",          # auto=按每组 N 个分本；manual=勾选的合为一本
    "selected_txts": [],            # 手动模式勾选的 txt 文件名（按选中顺序）
    "cover_images": [],             # 手选封面图文件名（多张按书的顺序轮换），空=竖向随机
    "illustration_images": [],      # 手选插图池文件名，空=全库纯随机
    "random_illu_count": 20,        # 「随机插图」按钮一次抽几张
    "avoid_used": True,             # 页面随机（封面/插图）默认避开已用过的图
    "avoid_used_in_task": False,    # 批量生成时也逐本避开已用图（保持旧行为默认关）
    "delete_source": False,         # 合并成功后删除已并入的原 txt（危险，默认关）
    "recent_txt_dirs": [],
    "recent_image_dirs": [],
    "recent_out_dirs": [],
}


def _merge(saved):
    merged = DEFAULT_CONFIG.copy()
    if isinstance(saved, dict):
        merged.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
    return merged


def load_config():
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return _merge(json.load(f))
        except Exception as e:
            logger.error("加载配置失败，使用默认配置: %s", e)
            return DEFAULT_CONFIG.copy()
    return DEFAULT_CONFIG.copy()


def save_config(cfg):
    """原子写入（仅保留已知键，避免脏键累积）"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        clean = {k: cfg[k] for k in DEFAULT_CONFIG if k in cfg}
        tmp = CONFIG_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
        logger.info("配置已保存: %s", CONFIG_PATH)
    except Exception as e:
        logger.error("保存配置失败: %s", e)


def push_recent(key, value, limit=10):
    """记录最近使用的目录，去重后置顶"""
    cfg = load_config()
    items = [x for x in cfg.get(key, []) if x and x != value]
    items.insert(0, value)
    cfg[key] = items[:limit]
    save_config(cfg)
