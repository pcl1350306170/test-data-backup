# -*- coding: utf-8 -*-
"""Hub API 客户端：带本地缓存的只读/动作调用，供 Flow 插件的一次性进程反复使用。

缓存必须落 %TEMP%：Flow 每次查询都是新进程，进程内缓存没有意义；也不能放插件
目录，因为 Flow 会监听插件目录变动并重载插件。缓存写入用临时文件 + os.replace，
避免多个并发查询进程读到半截 JSON。
"""
import json
import os
import tempfile
import time
import urllib.error
import urllib.request

PLUGIN_DIR = os.path.abspath(os.path.dirname(__file__))
DEFAULT_SETTINGS = {
    "hub_base": "http://127.0.0.1:8700",
    "hub_dir": r"D:\CODE\Python\test-data-backup\py\local_services\hub",
    "python_exe": "",
    "cache_seconds": 30,
}


def load_settings() -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    try:
        with open(os.path.join(PLUGIN_DIR, "settings.json"), "r", encoding="utf-8") as f:
            cfg.update(json.load(f) or {})
    except Exception:
        pass
    cfg["hub_base"] = str(cfg.get("hub_base") or DEFAULT_SETTINGS["hub_base"]).rstrip("/")
    return cfg


settings = load_settings()
CACHE_FILE = os.path.join(tempfile.gettempdir(), "flow_hub_services.json")


def _read_cache():
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("services"), list):
            return data
    except Exception:
        pass
    return None


def _write_cache(services):
    try:
        tmp = CACHE_FILE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "services": services}, f, ensure_ascii=False)
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def clear_cache():
    """动作执行后清缓存，保证下次查询看到的是最新状态。"""
    try:
        if os.path.exists(CACHE_FILE):
            os.remove(CACHE_FILE)
    except Exception:
        pass


def _request(url, method="GET", timeout=2.0):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "flow-hub-plugin"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return True, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(body).get("detail")
        except Exception:
            detail = body.strip()[:200]
        return False, {"status": e.code, "detail": detail or ("HTTP %d" % e.code)}
    except Exception as e:
        return False, {"status": 0, "detail": "%s: %s" % (type(e).__name__, e)}


def get_services(force=False):
    """返回 (services, meta)。

    meta: {"age": 缓存秒数, "stale": 是否用了过期缓存, "error": 取数失败原因}
    30 秒内直接读缓存——Hub 的 /api/services 会实地探测每个服务，不能每敲一个
    字符就打一次。
    """
    ttl = float(settings.get("cache_seconds") or 30)
    cache = _read_cache()
    if cache and not force:
        age = time.time() - float(cache.get("ts") or 0)
        if age < ttl:
            return cache["services"], {"age": int(age), "stale": False, "error": ""}

    ok, payload = _request(settings["hub_base"] + "/api/services", timeout=5.0)
    if ok and isinstance(payload, dict) and isinstance(payload.get("services"), list):
        services = payload["services"]
        _write_cache(services)
        return services, {"age": 0, "stale": False, "error": ""}

    detail = (payload or {}).get("detail") or "Hub 无响应"
    if cache:
        age = time.time() - float(cache.get("ts") or 0)
        return cache["services"], {"age": int(age), "stale": True, "error": detail}
    return [], {"age": 0, "stale": True, "error": detail}


def post_action(path, timeout=120.0):
    """调用动作接口，返回 (ok, 可读消息)。"""
    ok, payload = _request(settings["hub_base"] + path, method="POST", timeout=timeout)
    if ok:
        if isinstance(payload, dict):
            if payload.get("ok") is False:
                return False, payload.get("detail") or "操作未成功"
            msg = "完成"
            if payload.get("pid"):
                msg = "PID %s" % payload["pid"]
            if payload.get("warning"):
                msg = "%s（%s）" % (msg, payload["warning"])
            if payload.get("killed"):
                msg = "%s，已结束旧进程 %s" % (msg, payload["killed"])
            return True, msg
        return True, "完成"
    return False, (payload or {}).get("detail") or "操作失败"


def service_url(svc: dict) -> str:
    """固定用 127.0.0.1 打开：本机访问，不依赖网卡 IP 变动。"""
    return "http://127.0.0.1:%s/" % svc.get("port")
