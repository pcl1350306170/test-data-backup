# -*- coding: utf-8 -*-
"""配置管理：data/config.json 读写、历史设备（与桌面版共享同一份 JSON）、只读迁移旧配置。"""
import json
import sys
import os
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent.parent   # adb_manager/
DATA_DIR = SERVICE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
UPLOAD_DIR = DATA_DIR / "apk_upload"

# 指向 py/ 目录，复用公共日志模块与共享历史
_PY_DIR = str(SERVICE_DIR.parents[1])
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)

try:
    from log_utils import get_logger
    logger = get_logger("adb_manager")
except Exception:
    class _DummyLogger:
        def info(self, *a, **kw): pass
        def warning(self, *a, **kw): pass
        def error(self, *a, **kw): pass
        def debug(self, *a, **kw): pass
    logger = _DummyLogger()

# ── 旧桌面脚本配置路径（只读迁移来源，不修改原文件）──
_YARWARD_JSON = Path(_PY_DIR) / "yarward" / "json"
LEGACY_QT_CONFIG = _YARWARD_JSON / "config_adb_device_manager.json"
LEGACY_SCRCPY_CONFIG = _YARWARD_JSON / "config_adb_device_manager_scrcpy.json"
# 共享历史：与桌面版使用同一份文件，保持两端互通
SHARED_HISTORY_PATH = _YARWARD_JSON / "config_adb_device_history.json"

MAX_HISTORY = 30

DEFAULT_CONFIG = {
    "port": 8807,
    "adb_dir": "",              # 含 adb.exe 的目录（QtScrcpy 或 scrcpy 目录均可）
    "qtscrcpy_exe": "",         # QtScrcpy.exe 完整路径
    "scrcpy_exe": "",           # 原生 scrcpy.exe 完整路径
    "device_ip": "192.168.1.100",
    "default_engine": "qtscrcpy",   # qtscrcpy | scrcpy
    "max_upload_mb": 500,           # 浏览器上传 APK 大小上限
    "install_timeout": 300,         # adb install 超时秒数
    "clear_device": {               # 清空设备（高危）可配置项
        "package": "com.yarward.ym801",
        "config_path": "/sdcard/ym801/config",
        "config_file": "YM801S.xml",
    },
}


def _merge_missing(cfg: dict) -> dict:
    """补齐缺失字段，兼容旧配置文件"""
    merged = DEFAULT_CONFIG.copy()
    merged.update(cfg or {})
    clear = DEFAULT_CONFIG["clear_device"].copy()
    clear.update((cfg or {}).get("clear_device", {}))
    merged["clear_device"] = clear
    return merged


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return _merge_missing(json.load(f))
        except Exception as e:
            logger.error(f"配置解析失败，将使用默认配置: {e}")
    cfg = DEFAULT_CONFIG.copy()
    save_config(cfg)
    logger.info("已创建默认配置文件")
    return _merge_missing(cfg)


def save_config(cfg: dict) -> bool:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
        return True
    except Exception as e:
        logger.error(f"保存配置失败: {e}")
        return False


# ────────────── 历史设备（共享文件） ──────────────

def normalize_history(history, max_history=MAX_HISTORY):
    if not isinstance(history, (list, tuple)):
        return []
    normalized = []
    for device in history:
        if not isinstance(device, str):
            continue
        device = device.strip()
        if device and device not in normalized:
            normalized.append(device)
    return normalized[:max_history]


def load_history() -> list:
    """读取共享历史；首次不存在时从桌面版旧配置只读迁移合并"""
    shared = []
    shared_exists = SHARED_HISTORY_PATH.exists()
    if shared_exists:
        try:
            with open(SHARED_HISTORY_PATH, "r", encoding="utf-8") as f:
                shared = f.read()
            shared = json.loads(shared) if isinstance(shared, str) else shared
        except Exception:
            shared = []
    # 尝试从旧配置补齐（含桌面版各自的历史）
    histories = [shared] if shared_exists else []
    if not shared_exists:
        for legacy in (LEGACY_QT_CONFIG, LEGACY_SCRCPY_CONFIG):
            if legacy.exists():
                try:
                    with open(legacy, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        histories.append(data.get("history_devices", []))
                except Exception as e:
                    logger.warning(f"旧历史读取失败: {legacy.name}, {e}")

    merged = []
    for history in histories:
        for device in normalize_history(history):
            if device not in merged:
                merged.append(device)
    merged = merged[:MAX_HISTORY]

    if merged and not shared_exists:
        save_history(merged)
    return merged


def save_history(history: list) -> bool:
    """原子写共享历史（与桌面版共用同一文件，保持互通）"""
    norm = normalize_history(history)
    try:
        SHARED_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SHARED_HISTORY_PATH.with_name(SHARED_HISTORY_PATH.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(norm, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SHARED_HISTORY_PATH)
        return True
    except Exception as e:
        logger.error(f"历史保存失败: {e}")
        return False


def add_to_history(ip: str) -> list:
    ip = (ip or "").strip()
    if not ip:
        return load_history()
    history = load_history()
    if ip in history:
        history.remove(ip)
    history.insert(0, ip)
    history = history[:MAX_HISTORY]
    save_history(history)
    return history


def remove_from_history(ip: str) -> list:
    ip = (ip or "").strip()
    history = load_history()
    if ip in history:
        history = [h for h in history if h != ip]
        save_history(history)
    return history


def migrate_legacy_paths(cfg: dict) -> dict:
    """若新配置未填路径，则从桌面版旧配置只读迁移（不改动原文件）"""
    changed = False
    for legacy in (LEGACY_QT_CONFIG, LEGACY_SCRCPY_CONFIG):
        if not legacy.exists():
            continue
        try:
            with open(legacy, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        if not cfg.get("adb_dir") and data.get("adb_dir"):
            cfg["adb_dir"] = data["adb_dir"]
            changed = True
        if not cfg.get("qtscrcpy_exe") and data.get("scrcpy_exe"):
            cfg["qtscrcpy_exe"] = data["scrcpy_exe"]
            changed = True
        if not cfg.get("scrcpy_exe") and data.get("scrcpy_dir"):
            candidate = Path(data["scrcpy_dir"]) / "scrcpy.exe"
            if candidate.exists():
                cfg["scrcpy_exe"] = str(candidate)
                changed = True
    if changed:
        save_config(cfg)
        logger.info("已从桌面版旧配置迁移路径信息")
    return cfg
