# -*- coding: utf-8 -*-
"""本地服务 Hub：统一入口，一键启停本机各 Web 服务。

- 端口 8700，绑定 0.0.0.0（局域网可见，暂不加口令）
- 服务注册表 services.json（新增服务只需加一条配置，无需改代码）
- 状态四态：Hub 启动中 / 外部占用（手动启动，Hub 不提供停止）/ 无响应（端口在但不应答，可强制重启）/ 已停止
- 启动后校验进程存活与端口就绪，失败则回滚状态记录；停止时按端口补杀残留占用者
- 启动绕过 start.bat 的 pause：直接执行注册表里的 cmd，日志落盘 hub/logs/
- 停止 taskkill /F /T 杀进程树（覆盖 uvicorn 派生的 conda worker 子进程）
- autostart: true 的服务在 Hub 启动后自动拉起（如 Java 后端）；进程脱离 Hub 控制台，关 Hub 不影响其存活
"""
import asyncio
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

# ── 路径与常量 ────────────────────────────────────────

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SERVICES_PATH = os.path.join(BASE_DIR, "services.json")
DATA_DIR = os.path.join(BASE_DIR, "data")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
STATIC_DIR = os.path.join(BASE_DIR, "static")

HUB_PORT = 8700
LOG_KEEP_PER_SERVICE = 10
_PROBE_POOL = ThreadPoolExecutor(max_workers=8)
_BUILDING = set()          # 正在打包的服务 id，防重复触发

_DETACHED = (subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
             if sys.platform == "win32" else 0)
# 打包是同步等待：不能用 DETACHED_PROCESS——实测它会让 .cmd（mvn/mvnw）的
# 输出重定向变成 0 字节，日志全空；java.exe 不受影响，故保留 _DETACHED 给后者。
_SYNC_FLAGS = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
               if sys.platform == "win32" else 0)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # 后台拉起 autostart 服务，不阻塞 Hub 绑定端口
    asyncio.create_task(_autostart_services())
    yield
    # 退出时不回收已拉起的服务：Java 后端被多个外部工具依赖，需独立存活


app = FastAPI(title="Local Service Hub", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ── 注册表 / 运行状态 ─────────────────────────────────

def load_raw() -> dict:
    with open(SERVICES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_registry() -> list:
    return load_raw().get("services", [])


def load_categories() -> list:
    """分组定义（左侧导航用）；服务未写 category 时由前端归入未分组。"""
    return load_raw().get("categories", [])


def load_state() -> dict:
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state: dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_PATH)


def _find(sid: str) -> dict:
    for svc in load_registry():
        if svc.get("id") == sid:
            return svc
    raise HTTPException(404, "服务未注册: %s" % sid)


# ── 探测 ─────────────────────────────────────────────

PROBE_TIMEOUT = 1.5      # TCP 连接超时：0.5s 会把"慢但仍活着"的服务误判成未运行
START_WAIT_SEC = 10.0    # 启动后等端口就绪的上限（Java 冷启动约 4~6s）


def port_open(port: int, host: str = "127.0.0.1", timeout: float = None) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout or PROBE_TIMEOUT):
            return True
    except OSError:
        return False


def http_alive(port: int, path: str = "/", timeout: float = 2.0, scheme: str = "http") -> bool:
    """HTTP/HTTPS 探测：能连上并返回任意状态码即视为存活。"""
    url = "%s://127.0.0.1:%d%s" % (scheme, port, path)
    try:
        ctx = None
        if scheme == "https":
            import ssl
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        req = urllib.request.Request(url, headers={"User-Agent": "svc-hub"})
        urllib.request.urlopen(req, timeout=timeout, context=ctx)
        return True
    except urllib.error.HTTPError:
        return True  # 有响应即存活
    except Exception:
        return False


def port_pid(port: int):
    """按监听端口反查 PID（netstat -ano）。"""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True,
                             encoding="gbk", errors="replace").stdout or ""
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" \
                and parts[3].upper() == "LISTENING" \
                and parts[1].endswith(":%d" % port):
            try:
                return int(parts[4])
            except ValueError:
                return None
    return None


def listening_map() -> dict:
    """一次 netstat 得到 {端口: PID}。

    比逐个 TCP 连接可靠：进程卡死时连接会超时，但内核里 LISTENING 还在，
    据此才能区分"真的没起来"与"端口被占但服务不应答"。
    """
    result = {}
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True,
                             encoding="gbk", errors="replace",
                             creationflags=_SYNC_FLAGS).stdout or ""
    except Exception:
        return result
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING":
            continue
        addr = parts[1]
        if ":" not in addr:
            continue
        try:
            result.setdefault(int(addr.rsplit(":", 1)[1]), int(parts[4]))
        except ValueError:
            continue
    return result


def proc_cmdline(pid: int) -> str:
    """查进程命令行，供接管时人工确认。"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             '(Get-CimInstance Win32_Process -Filter "ProcessId=%d").CommandLine' % pid],
            capture_output=True, encoding="utf-8", errors="replace", timeout=15)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _probe(svc: dict, listeners: dict = None) -> str:
    """返回 running | unresponsive | external | stopped

    listeners: 批量探测时共用的 {端口: PID}，避免每个服务各跑一次 netstat。
    """
    port = svc["port"]
    if listeners:
        if port not in listeners:
            return "stopped"
        if not port_open(port):
            # 端口在 LISTENING 但连不上：进程卡死/半死，需强制重启
            return "unresponsive"
    else:
        # netstat 不可用（极少见）：退化为 TCP 探测，至少不会把所有服务误判成未运行；
        # 代价是此时识别不出"端口在但不应答"的半死状态。
        if not port_open(port):
            return "stopped"
    rec = load_state().get(svc["id"])
    if rec:
        return "running" if http_alive(port, svc.get("health_path", "/"),
                                       scheme=svc.get("scheme", "http")) \
            else "unresponsive"
    return "external"


# ── 日志管理 ─────────────────────────────────────────

def _log_path(sid: str) -> str:
    return os.path.join(LOGS_DIR, "%s.log" % sid)


def _build_log_path(sid: str) -> str:
    return os.path.join(LOGS_DIR, "%s.build.log" % sid)


def _rotate_logs(sid: str):
    """历史日志保留最近 LOG_KEEP_PER_SERVICE 份。"""
    cur = _log_path(sid)
    if os.path.isfile(cur):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        try:
            os.rename(cur, os.path.join(LOGS_DIR, "%s_%s.log" % (sid, stamp)))
        except OSError:
            open(cur, "w").close()
    histories = sorted(
        [f for f in os.listdir(LOGS_DIR)
         if f.startswith(sid + "_") and f.endswith(".log")],
        reverse=True)
    for old in histories[LOG_KEEP_PER_SERVICE:]:
        try:
            os.unlink(os.path.join(LOGS_DIR, old))
        except OSError:
            pass


def _tail_log(sid: str, lines: int = 200, kind: str = "run") -> str:
    path = _build_log_path(sid) if kind == "build" else _log_path(sid)
    if not os.path.isfile(path):
        return ""
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 64 * 1024))
        data = f.read().decode("utf-8", errors="replace")
    return "\n".join(data.splitlines()[-lines:])


# ── 业务 jar 解析（cmd 里的 {jar} 占位） ─────────

def _is_biz_jar(path: str) -> bool:
    name = os.path.basename(path).lower()
    if not name.endswith(".jar"):
        return False
    return not (name.startswith("original-") or "-sources" in name or "-javadoc" in name)


def _newest_jar(svc: dict):
    """取 jar_dir 下最新的业务 jar；pom 升版本导致文件名变化时无需改配置。"""
    jd = svc.get("jar_dir") or "target"
    if not os.path.isabs(jd):
        jd = os.path.join(svc["path"], jd)
    best, best_mtime = None, -1.0
    for p in glob.glob(os.path.join(jd, "*.jar")):
        if not _is_biz_jar(p):
            continue
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if mt > best_mtime:
            best, best_mtime = p, mt
    return best


# ── 依赖预检 ───────────────────────────────────

def _resolve_check_target(svc: dict, target: str):
    """支持 "cfg:数据文件相对路径#配置键" 引用服务自己的配置，避免两处维护。"""
    if target.startswith("cfg:") and "#" in target:
        rel, key = target[4:].split("#", 1)
        cfg_path = os.path.join(svc["path"], rel.replace("/", os.sep))
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            return None, "读取 %s 失败: %s" % (rel, e)
        val = data.get(key)
        if not val:
            return None, "配置键 %s 不存在或为空" % key
        return str(val), None
    return target, None


def _run_checks(svc: dict) -> list:
    results = []
    for chk in svc.get("checks", []):
        ctype = chk.get("type")
        item = {"type": ctype, "label": chk.get("label") or chk.get("target", ""),
                "ok": False, "detail": ""}
        target, err = _resolve_check_target(svc, chk.get("target", ""))
        if err:
            item["detail"] = err
        elif ctype == "exe":
            found = shutil.which(target)
            item["ok"] = bool(found)
            item["detail"] = found or "PATH 中未找到"
        elif ctype == "file":
            item["ok"] = bool(target) and os.path.isfile(target)
            item["detail"] = target or "(空)"
        elif ctype == "dir":
            item["ok"] = bool(target) and os.path.isdir(target)
            item["detail"] = target or "(空)"
        elif ctype == "glob":
            # 相对路径按服务目录解析；排除 original-/sources/javadoc，与取 jar 的口径一致
            pattern = target or ""
            if pattern and not os.path.isabs(pattern):
                pattern = os.path.join(svc["path"], pattern.replace("/", os.sep))
            hits = [p for p in glob.glob(pattern) if _is_biz_jar(p)] if pattern else []
            item["ok"] = bool(hits)
            item["detail"] = os.path.basename(hits[0]) if hits else "无匹配: %s" % (pattern or "(空)")
        elif ctype == "url":
            try:
                urllib.request.urlopen(target, timeout=2)
                item["ok"] = True
                item["detail"] = target
            except Exception as e:
                item["detail"] = "%s (%s)" % (target, type(e).__name__)
        else:
            item["ok"] = True
            item["detail"] = "未知类型，跳过"
        results.append(item)
    return results


# ── 依赖保障（如 novel_agent 需要 Ollama） ────────────

def _ensure_deps(svc: dict):
    ensure = svc.get("ensure")
    if not ensure:
        return
    try:
        urllib.request.urlopen(ensure["probe_url"], timeout=2)
        return  # 依赖已在
    except Exception:
        pass
    subprocess.Popen(
        ensure["cmd"], cwd=ensure.get("cwd"),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=_DETACHED)
    time.sleep(ensure.get("wait_sec", 5))


# ── API ──────────────────────────────────────────────

@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/api/hub/info")
async def hub_info():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return {"port": HUB_PORT, "lan_ips": ips}


@app.get("/api/hub/export/quickfolder")
async def export_quickfolder():
    """生成 Flow Launcher QuickFolderOpen 配置片段（指向各服务自己的 start.bat）。"""
    entries = []
    for svc in load_registry():
        bat = os.path.join(svc["path"], "start.bat")
        entries.append({
            "name": "快速启动web页面-" + svc["name"],
            "keywords": [svc["id"]],
            "path": bat if os.path.isfile(bat) else svc["path"],
        })
    return {"entries": entries}


@app.get("/api/services")
async def services_status():
    raw = load_raw()
    reg = raw.get("services", [])
    state = load_state()
    loop = asyncio.get_event_loop()
    listeners = await loop.run_in_executor(_PROBE_POOL, listening_map)
    results = await asyncio.gather(*[
        loop.run_in_executor(_PROBE_POOL, lambda s=svc: _probe(s, listeners)) for svc in reg])
    out = []
    for svc, st in zip(reg, results):
        rec = state.get(svc["id"]) or {}
        alive = st in ("running", "unresponsive")
        owner = listeners.get(svc["port"], 0)
        out.append({
            "id": svc["id"],
            "name": svc["name"],
            "icon": svc.get("icon", "🖥"),
            "desc": svc.get("desc", ""),
            "category": svc.get("category", ""),
            "port": svc["port"],
            "scheme": svc.get("scheme", "http"),
            "path": svc["path"],
            "status": st,
            "started_at": rec.get("started_at", "") if alive else "",
            # 以端口真实占用者为准：记录里的 pid 可能是启动即退出留下的死 pid
            "pid": owner or (rec.get("pid", 0) if alive else 0),
            "owner_pid": owner,
            "claimed": bool(rec.get("claimed")) if alive else False,
            "cmdline": rec.get("cmdline", "") if alive else "",
            "has_build": bool(svc.get("build")),
            "build_label": (svc.get("build") or {}).get("label", "打包"),
            "building": svc["id"] in _BUILDING,
            # 拉取/切分支后要自动编译重启，没配 build 的仓库不给 git 入口
            "has_git": _is_git_repo(svc) and bool(svc.get("build")),
        })
    return {"services": out, "categories": raw.get("categories", [])}


@app.post("/api/services/{sid}/start")
async def start_service(sid: str, force: bool = False):
    svc = _find(sid)
    loop = asyncio.get_event_loop()
    # 用 netstat 判占用，而不是 TCP 连接：进程卡死时连接会超时，被误判成
    # "端口空闲"后就会再起一个实例去撞 10048 绑定失败，状态从此错乱。
    owner = (await loop.run_in_executor(_PROBE_POOL, listening_map)).get(svc["port"])
    if owner:
        raise HTTPException(409, "端口 %d 已被 PID %s 占用；若界面显示未运行，点「强制重启」清理后重试"
                            % (svc["port"], owner))

    checks = await loop.run_in_executor(_PROBE_POOL, _run_checks, svc)
    if not force and checks and not all(c["ok"] for c in checks):
        return {"ok": False, "need_confirm": True, "checks": checks}

    os.makedirs(LOGS_DIR, exist_ok=True)
    _rotate_logs(sid)

    env = dict(os.environ, PYTHONIOENCODING="utf-8", HUB_MANAGED="1")
    cmd = svc["cmd"]
    resolved = [cmd[0]] if os.path.isabs(cmd[0]) else [_which_or_fail(cmd[0])]
    cmd = resolved + cmd[1:]
    
    # 自动将 python.exe 替换为 pythonw.exe（无窗口解释器）
    if cmd and cmd[0].lower().endswith(("python.exe", "python")):
        pythonw = cmd[0].replace("python.exe", "pythonw.exe").replace("python", "pythonw")
        if os.path.isfile(pythonw):
            cmd[0] = pythonw

    # {jar} 占位：取 jar_dir 下最新的业务 jar，pom 升版本后无需改配置
    if any("{jar}" in a for a in cmd):
        jar = _newest_jar(svc)
        if not jar:
            raise HTTPException(500, "%s 下没有可用 jar，请先点打包" % (svc.get("jar_dir") or "target"))
        cmd = [a.replace("{jar}", jar) for a in cmd]

    def _do_start():
        _ensure_deps(svc)
        logf = open(_log_path(sid), "ab")
        proc = subprocess.Popen(
            cmd, cwd=svc["path"], stdout=logf, stderr=subprocess.STDOUT,
            env=env, creationflags=_DETACHED)
        state = load_state()
        state[sid] = {"pid": proc.pid,
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        save_state(state)

        # 启动后校验：进程必须活下来，端口必须在限期内就绪。
        # 否则（如 bind 失败 10048 启动即退）回滚记录，避免把死 pid
        # 留在 state 里，导致界面状态长期错乱、停止又杀不到人。
        wait = float(svc.get("start_wait_sec", START_WAIT_SEC))
        deadline = time.time() + wait
        while time.time() < deadline:
            rc = proc.poll()
            if rc is not None:
                st = load_state()
                st.pop(sid, None)
                save_state(st)
                return {"ok": False, "pid": proc.pid,
                        "detail": "进程启动即退出（退出码 %s），多为端口被占用或配置错误，详见日志" % rc}
            if port_open(svc["port"], timeout=0.5):
                return {"ok": True, "pid": proc.pid}
            time.sleep(0.4)
        return {"ok": True, "pid": proc.pid,
                "warning": "已拉起但 %d 秒内端口未就绪，可能仍在启动中" % int(wait)}

    res = await loop.run_in_executor(_PROBE_POOL, _do_start)
    if not res.get("ok"):
        raise HTTPException(500, res.get("detail") or "启动失败")
    out = {"ok": True, "pid": res["pid"]}
    if res.get("warning"):
        out["warning"] = res["warning"]
    return out


async def _autostart_services():
    """Hub 启动后拉起注册表里 autostart=true 的服务（如 Java 后端）。

    复用 start_service 的端口占用判定、依赖预检、日志落盘与状态登记，
    不另起一套启动路径。预检不通过只跳过并打印原因，不阻断 Hub 启动。
    """
    for svc in load_registry():
        if not svc.get("autostart"):
            continue
        sid = svc["id"]
        try:
            r = await start_service(sid)
        except HTTPException as e:
            print("  [autostart] 跳过 %s：%s" % (sid, e.detail))
            continue
        except Exception as e:
            print("  [autostart] 启动 %s 异常：%s: %s" % (sid, type(e).__name__, e))
            continue
        if not r.get("ok"):
            bad = "、".join(c["label"] for c in r.get("checks", []) if not c["ok"])
            print("  [autostart] 跳过 %s：预检未通过（%s）" % (sid, bad or "见预检项"))
            continue
        print("  [autostart] 已拉起 %s → pid %s，端口 %d" % (sid, r["pid"], svc["port"]))


@app.post("/api/services/{sid}/claim")
async def claim_service(sid: str):
    """接管：把手动启动（外部）的服务认领为 Hub 管理，之后可停止/看状态。"""
    svc = _find(sid)
    loop = asyncio.get_event_loop()
    pid = await loop.run_in_executor(_PROBE_POOL, port_pid, svc["port"])
    if not pid:
        raise HTTPException(409, "端口 %d 当前没有监听进程" % svc["port"])
    state = load_state()
    if state.get(sid):
        raise HTTPException(409, "该服务已在 Hub 管理中，无需重复接管")
    cmdline = await loop.run_in_executor(_PROBE_POOL, proc_cmdline, pid)
    state[sid] = {"pid": pid,
                  "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "claimed": True, "cmdline": cmdline[:300]}
    save_state(state)
    return {"ok": True, "pid": pid, "cmdline": cmdline[:300]}


@app.post("/api/services/{sid}/open_folder")
async def open_folder(sid: str):
    """在 Hub 所在机器上打开服务目录（仅本机访问有意义）。"""
    svc = _find(sid)
    p = os.path.normpath(svc["path"])
    if not os.path.isdir(p):
        raise HTTPException(404, "目录不存在: %s" % p)
    subprocess.Popen(["explorer", "/select,", p], creationflags=_DETACHED)
    return {"ok": True}


@app.get("/api/services/{sid}/check")
async def service_check(sid: str):
    svc = _find(sid)
    checks = await asyncio.get_event_loop().run_in_executor(
        _PROBE_POOL, _run_checks, svc)
    return {"checks": checks, "passed": all(c["ok"] for c in checks)}


@app.post("/api/services/{sid}/stop")
async def stop_service(sid: str):
    svc = _find(sid)
    state = load_state()
    rec = state.get(sid)
    if not rec:
        raise HTTPException(409, "该服务不是 Hub 启动的，无法停止；若端口被占用，请点「强制重启」")
    rec_pid = rec.get("pid")

    def _kill():
        killed = []
        if rec_pid:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(rec_pid)],
                           capture_output=True, creationflags=_DETACHED)
            killed.append(rec_pid)
        # 兜底：记录里的 pid 已失效（启动即退/被外部杀）时，端口可能仍被
        # 另一个实例占着，按端口反查真实占用者补杀，否则会“点了停止还在跑”。
        time.sleep(0.3)
        owner = listening_map().get(svc["port"])
        if owner and owner != rec_pid:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(owner)],
                           capture_output=True, creationflags=_DETACHED)
            killed.append(owner)
        return killed

    killed = await asyncio.get_event_loop().run_in_executor(_PROBE_POOL, _kill)
    state.pop(sid, None)
    save_state(state)
    return {"ok": True, "killed": killed}


@app.post("/api/services/{sid}/restart")
async def restart_service(sid: str):
    """强制重启：按端口反查真实占用者杀掉，清状态记录后再启动。

    用于端口被卡死/半死进程占着、普通启动被 409 挡住的自愈场景。
    """
    svc = _find(sid)
    loop = asyncio.get_event_loop()

    def _kill_owner():
        owner = listening_map().get(svc["port"])
        if owner:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(owner)],
                           capture_output=True, creationflags=_DETACHED)
        return owner

    owner = await loop.run_in_executor(_PROBE_POOL, _kill_owner)
    # 用 netstat 等端口真正释放：半死进程连不上但仍在 LISTENING，
    # 只看 TCP 连接会误判为已释放，后面又撞 10048。
    for _ in range(30):
        left = await loop.run_in_executor(_PROBE_POOL, listening_map)
        if svc["port"] not in left:
            break
        await asyncio.sleep(0.4)

    state = load_state()
    state.pop(sid, None)
    save_state(state)

    r = await start_service(sid, force=True)
    out = {"ok": True, "killed": owner, "pid": r.get("pid")}
    if r.get("warning"):
        out["warning"] = r["warning"]
    return out


@app.get("/api/services/{sid}/log")
async def service_log(sid: str, tail: int = 200, kind: str = "run"):
    _find(sid)
    return {"text": _tail_log(sid, tail, kind)}


def _run_build(svc: dict, spec: dict):
    """同步执行打包，返回 (是否成功, 说明)。

    mvn / mvnw 实为 .cmd 批处理，Popen 列表形式若不解析成完整路径会报 WinError 2；
    Maven 在 Windows 输出 GBK，故先落盘字节再择编码转 UTF-8，避免日志乱码。
    """
    cmd = list(spec.get("cmd") or [])
    if not cmd:
        return False, "build.cmd 未配置"
    exe = cmd[0]
    wrapper = os.path.join(svc["path"], exe + ".cmd")
    if os.path.isfile(wrapper):
        exe = wrapper
    else:
        found = shutil.which(exe)
        if not found:
            return False, "找不到 %s（请确认已安装并加入 PATH）" % cmd[0]
        exe = found
    cmd[0] = exe

    os.makedirs(LOGS_DIR, exist_ok=True)
    raw_path = os.path.join(LOGS_DIR, "_%s.build.raw" % svc["id"])
    with open(raw_path, "wb") as f:
        proc = subprocess.run(cmd, cwd=svc["path"], stdin=subprocess.DEVNULL,
                              stdout=f, stderr=subprocess.STDOUT,
                              creationflags=_SYNC_FLAGS)
    try:
        with open(raw_path, "rb") as f:
            data = f.read()
        text = None
        for enc in ("utf-8", "gbk"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = data.decode("utf-8", errors="replace")
        with open(_build_log_path(svc["id"]), "w", encoding="utf-8") as f:
            f.write(text)
    finally:
        try:
            os.unlink(raw_path)
        except OSError:
            pass
    return proc.returncode == 0, "退出码 %d（%s）" % (proc.returncode, os.path.basename(exe))


async def _build_and_restart(sid: str, svc: dict) -> dict:
    """停服 → 执行 build.cmd → 成功后重启。打包、拉取、切分支三条链路共用。"""
    loop = asyncio.get_event_loop()
    # 打包前必须先停：Windows 上运行中的 jar 会锁住 target，mvn 无法覆写
    if await loop.run_in_executor(_PROBE_POOL, port_open, svc["port"]):
        if not load_state().get(sid):
            raise HTTPException(409, "端口 %d 上的服务不是 Hub 启动的，请先「接管」再打包（打包前需停服）" % svc["port"])
        await stop_service(sid)
        for _ in range(20):
            if not await loop.run_in_executor(_PROBE_POOL, port_open, svc["port"]):
                break
            await asyncio.sleep(0.5)

    ok, detail = await loop.run_in_executor(_PROBE_POOL, _run_build, svc, svc["build"])
    log = _tail_log(sid, 300, "build")
    if not ok:
        return {"ok": False, "stage": "build", "detail": detail, "build_log": log}
    try:
        r = await start_service(sid, force=True)
    except HTTPException as e:
        return {"ok": False, "stage": "start", "detail": e.detail,
                "build_log": log}
    out = {"ok": bool(r.get("ok")), "stage": "start", "pid": r.get("pid"),
           "detail": detail, "build_log": log}
    if r.get("warning"):
        out["warning"] = r["warning"]
    return out


@app.post("/api/services/{sid}/build")
async def build_service(sid: str):
    """打包并重启：停止 → 执行 build.cmd → 成功后重新启动。

    打包失败时不自动重启（保留旧 jar 供人工判断），错误与日志一并返回。
    """
    svc = _find(sid)
    if not svc.get("build"):
        raise HTTPException(400, "该服务未配置 build")
    if sid in _BUILDING:
        raise HTTPException(409, "正在打包中，请稍候")
    _BUILDING.add(sid)
    try:
        return await _build_and_restart(sid, svc)
    finally:
        _BUILDING.discard(sid)


# ── Git：拉取 / 切分支 ───────────────────────────────

def _decode(raw: bytes) -> str:
    """git 在 Windows 下可能输出 GBK，依次尝试，避免中文分支名乱码。"""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _is_git_repo(svc: dict) -> bool:
    return os.path.isdir(os.path.join(svc["path"], ".git"))


def _git(svc: dict, args: list, timeout: int = 180):
    """在服务目录执行 git，返回 (returncode, stdout, stderr)。

    不做工作区预检：本地改动会被覆盖时 git 自己会拒绝并给出原因，
    这比在 Hub 侧猜规则更可靠，也不会误伤 application-local.yml 这类本地配置。
    """
    git = shutil.which("git")
    if not git:
        raise HTTPException(500, "找不到 git，请确认已安装并加入 PATH")
    try:
        proc = subprocess.run([git] + args, cwd=svc["path"], stdin=subprocess.DEVNULL,
                              capture_output=True, creationflags=_SYNC_FLAGS, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "git %s 超时（%d 秒），远程可能不可达" % (args[0], timeout))
    return proc.returncode, _decode(proc.stdout), _decode(proc.stderr)


def _require_git(svc: dict):
    if not _is_git_repo(svc):
        raise HTTPException(400, "%s 不是 git 仓库" % svc["path"])
    if not svc.get("build"):
        raise HTTPException(400, "该服务未配置 build，拉取/切分支后无法自动编译重启")


def _git_remotes(svc: dict) -> list:
    rc, out, _ = _git(svc, ["remote"], 30)
    return [r.strip() for r in out.splitlines() if r.strip()]


def _git_branches_sync(svc: dict, do_fetch: bool) -> dict:
    if do_fetch:
        _git(svc, ["fetch", "--all", "--prune"], 300)
    rc, out, _ = _git(svc, ["rev-parse", "--abbrev-ref", "HEAD"], 30)
    current = out.strip() if rc == 0 else ""
    rc, out, _ = _git(svc, ["status", "--porcelain"], 60)
    dirty = [l.rstrip() for l in out.splitlines() if l.strip()]

    rc, out, _ = _git(svc, ["branch", "--format=%(refname:short)\t%(upstream:short)\t%(upstream:track)"], 60)
    local = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        name = parts[0].strip()
        local.append({
            "name": name,
            "upstream": parts[1].strip() if len(parts) > 1 else "",
            "track": parts[2].strip() if len(parts) > 2 else "",
            "current": name == current,
        })

    remotes = _git_remotes(svc)
    rc, out, _ = _git(svc, ["branch", "-r", "--format=%(refname)"], 60)
    local_names = {b["name"] for b in local}
    remote = []
    prefix = "refs/remotes/"
    for line in out.splitlines():
        ref = line.strip()
        if not ref.startswith(prefix):
            continue
        name = ref[len(prefix):]
        # origin/HEAD 是指向默认分支的符号引用，不是分支；用 refname:short 时它
        # 会缩成裸的 "origin"，所以这里按全称判断
        if name.endswith("/HEAD"):
            continue
        short = name
        for r in remotes:
            if name.startswith(r + "/"):
                short = name[len(r) + 1:]
                break
        remote.append({"name": name, "short": short, "has_local": short in local_names})
    return {"current": current, "dirty": dirty, "local": local, "remote": remote}


@app.get("/api/services/{sid}/git/branches")
async def git_branches(sid: str, fetch: int = 0):
    svc = _find(sid)
    if not _is_git_repo(svc):
        raise HTTPException(400, "%s 不是 git 仓库" % svc["path"])
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_PROBE_POOL, _git_branches_sync, svc, bool(fetch))


@app.post("/api/services/{sid}/git/pull")
async def git_pull(sid: str):
    """拉取（只快进）→ 编译 → 重启。

    --ff-only：本地有未推送提交时直接拒绝，不会凭空多出一个 merge 提交。
    """
    svc = _find(sid)
    _require_git(svc)
    if sid in _BUILDING:
        raise HTTPException(409, "正在打包中，请稍候")
    _BUILDING.add(sid)
    loop = asyncio.get_event_loop()
    try:
        rc, out, err = await loop.run_in_executor(_PROBE_POOL, _git, svc, ["pull", "--ff-only"], 300)
        if rc != 0:
            return {"ok": False, "stage": "git", "detail": (err or out).strip()}
        res = await _build_and_restart(sid, svc)
        res["git"] = out.strip()
        return res
    finally:
        _BUILDING.discard(sid)


@app.post("/api/services/{sid}/git/checkout")
async def git_checkout(sid: str, branch: str = ""):
    """切分支 → 编译 → 重启。branch 可传本地分支名或 origin/xxx。

    传远程分支时剥掉 remote 前缀再 switch：直接 switch origin/xxx 会进
    detached HEAD，而这里要的是能继续拉取的本地跟踪分支。
    """
    svc = _find(sid)
    _require_git(svc)
    branch = (branch or "").strip()
    if not branch or branch.startswith("-") or any(c in branch for c in " \t\r\n"):
        raise HTTPException(400, "分支名不合法")
    if sid in _BUILDING:
        raise HTTPException(409, "正在打包中，请稍候")
    _BUILDING.add(sid)
    loop = asyncio.get_event_loop()
    try:
        remotes = await loop.run_in_executor(_PROBE_POOL, _git_remotes, svc)
        target = branch
        for r in remotes:
            if target.startswith(r + "/"):
                target = target[len(r) + 1:]
                break
        rc, out, err = await loop.run_in_executor(_PROBE_POOL, _git, svc, ["switch", target], 180)
        if rc != 0:
            return {"ok": False, "stage": "git", "detail": (err or out).strip()}
        res = await _build_and_restart(sid, svc)
        res["git"] = (out or err).strip()
        res["branch"] = target
        return res
    finally:
        _BUILDING.discard(sid)


def _which_or_fail(exe: str) -> str:
    import shutil
    found = shutil.which(exe)
    if not found:
        raise HTTPException(500, "找不到可执行文件: %s" % exe)
    return found


if __name__ == "__main__":
    import uvicorn
    print("=" * 52)
    print("  Local Service Hub — 本地服务大厅")
    print("  本机访问: http://127.0.0.1:%d" % HUB_PORT)
    print("=" * 52)
    uvicorn.run(app, host="0.0.0.0", port=HUB_PORT, log_level="info")
