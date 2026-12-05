# -*- coding: utf-8 -*-
"""病房前端升级：本地解压升级包 → SFTP 逐文件上传到 /home/data/web，逻辑迁自 病房升级.pyw。

与门诊升级（upgrade.py）的关键差异：
- 门诊 = 上传 zip + 服务器端跑 publish_front.sh 发布
- 病房 = 本地解压压缩包 → sftp 递归上传目录（远端不跑发布脚本），且升级前先 cp 备份

支持 4 种前端升级项（都归"前端"，可多选，对应桌面版勾选）：
  web      → /home/data/web          备份 assets/static/login.html/index.html/home.html
  kanban   → /home/data/web/ntv      备份整个 ntv
  bedhead  → /home/data/web/a10/bedhead   本地目录直接覆盖 / 压缩包备份清空上传
  bedside  → /home/data/web/a10/bedside   同上

实现要点：
- 复用 upgrade.py 的 testServer.json 读写、_connect、resolve_auth（病房默认密码另传一组）
- WardUpgradeEngine 继承 PackEngine，线程 / SSE / 日志环形缓冲 / 停止 / 状态快照全部复用
- 一次 SSH 连接跑完所有勾选项；每文件上传推字节级进度；停止直接关连接中断阻塞
- 升级目录（本地）里的包按固定命名规则自动探测，也可在页面手动改路径
"""
import os
import shlex
import tarfile
import tempfile
import threading
import time
import traceback
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, Query
from fastapi.responses import StreamingResponse

from . import browse, notify, util, vcs
from .engine import Aborted, PackEngine
from .upgrade import _connect, load_servers, resolve_auth, save_server

try:
    import paramiko
except ImportError:
    paramiko = None

# ── 远程路径 / 备份约定（与桌面版 病房升级.pyw 完全一致）──────────
WEB_REMOTE_PATH = "/home/data/web"
WEB_BACKUP_ITEMS = ["assets", "static", "login.html", "index.html", "home.html"]
BACKUP_BASE_PATH = "/home/data/web/bak"
KANBAN_REMOTE_PATH = "/home/data/web/ntv"
BEDHEAD_REMOTE_PATH = "/home/data/web/a10/bedhead"
BEDSIDE_REMOTE_PATH = "/home/data/web/a10/bedside"

# 桌面版病房升级用的默认 SSH 密码轮试列表（与门诊不同）；服务器随时可能改密，会逐个自动重试
WARD_SSH_PASSWORDS = ("Huawei@123", "rd2021+", "yh123456", "yahua3585668", "yahua@3585668")

# 每个升级项：key → 中文标签 + 远程目录 + 包探测规则
#   packages  : 依次尝试的固定包名（命中即用，压缩包 → 解压上传）
#   pkg_glob  : 通配找包（取最新，压缩包 → 解压上传）
#   dir_names : 优先识别的本地子目录（目录 → 直接覆盖上传）
OPTION_DEFS = {
    "web": {
        "label": "Web 前端", "remote": WEB_REMOTE_PATH,
        "packages": ["web.zip", "web.tar.gz", "web.tgz", "dist.tar.gz"],
        "pkg_glob": "", "dir_names": [],
    },
    "kanban": {
        "label": "看板", "remote": KANBAN_REMOTE_PATH,
        "packages": [], "pkg_glob": "ntv-*.tar.gz", "dir_names": [],
    },
    "bedhead": {
        "label": "床头", "remote": BEDHEAD_REMOTE_PATH,
        "packages": [], "pkg_glob": "bedhead-*.tar.gz", "dir_names": ["床头", "bedhead"],
    },
    "bedside": {
        "label": "床旁", "remote": BEDSIDE_REMOTE_PATH,
        "packages": [], "pkg_glob": "bedside-*.tar.gz", "dir_names": ["床旁", "bedside"],
    },
}
OPTION_ORDER = ("web", "bedhead", "bedside", "kanban")

_servers_lock = threading.Lock()   # 预留：save_server 内部已有锁，此处与门诊一致


# ── 升级目录扫描：把本地目录映射成每项的升级源 ──────────────────

def _first_existing(base, names):
    for n in names:
        p = base / n
        if p.is_file():
            return p
    return None


def _newest_glob(base, pattern):
    if not pattern:
        return None
    matches = sorted(base.glob(pattern))
    return matches[-1] if matches else None


def _local_dir(base, names):
    for n in names:
        d = base / n
        if d.is_dir():
            return d
    return None


def scan_dir(upgrade_dir):
    """扫描本地升级目录，返回每个升级项的探测结果（页面据此回填、可手改）。"""
    base = Path(str(upgrade_dir or "").strip().strip('"'))
    if not base.is_dir():
        raise HTTPException(400, "升级目录不存在：%s" % base)
    out = {}
    for key in OPTION_ORDER:
        rule = OPTION_DEFS[key]
        found = None
        kind = ""
        # 目录型优先（床头/床旁），否则按固定包名、再按通配找压缩包
        d = _local_dir(base, rule["dir_names"])
        if d is not None:
            found, kind = d, "dir"
        else:
            pkg = _first_existing(base, rule["packages"]) or _newest_glob(base, rule["pkg_glob"])
            if pkg is not None:
                found, kind = pkg, "package"
        out[key] = {
            "key": key, "label": rule["label"], "remote": rule["remote"],
            "found": bool(found), "kind": kind,
            "path": str(found) if found else "",
            "name": found.name if found else "",
        }
    return {"upgrade_dir": str(base), "options": out}


# ── 升级引擎 ──────────────────────────────────────────────────────

class WardUpgradeEngine(PackEngine):
    """病房前端升级：复用父类线程 / SSE / 日志 / 停止，业务在 _run 里。"""

    TITLE = "病房前端升级"
    HISTORY_KEY = "upgrade_history_records"
    LAST_SERVER_KEY = "upgrade_last_server"
    TIMEOUT_KEY = "upgrade_timeout"
    DONE_TITLE = "✅ 前端升级完成"
    ROUTE_PREFIX = "/api/upgrade"
    STATE_ATTR = "upgrade_engine"
    DEDUP_FIELD = "_dedup_key"

    def __init__(self, profile, store):
        super().__init__(profile, store)
        self._ssh = None

    # ── 任务控制 ──────────────────────────────────────

    def start(self, params):
        if self.busy():
            return False, "已有升级任务在进行中，请等待完成或先停止", []
        if paramiko is None:
            return False, "参数校验未通过", ["缺少 paramiko 依赖，请先 pip install paramiko"]
        params = params or {}
        host = str(params.get("host") or "").strip()
        username = str(params.get("username") or "").strip() or "root"
        password = str(params.get("password") or "")
        tasks = params.get("tasks") or []
        errors = []
        if not host:
            errors.append("请填写服务器地址")
        if not isinstance(tasks, list) or not tasks:
            errors.append("请至少勾选一项升级内容")
        else:
            for t in tasks:
                key = str((t or {}).get("key") or "")
                kind = str((t or {}).get("kind") or "")
                path = str((t or {}).get("path") or "").strip().strip('"')
                if key not in OPTION_DEFS:
                    errors.append("未知升级项：%s" % key)
                    continue
                if kind not in ("dir", "package"):
                    errors.append("%s：升级类型非法（%s）" % (OPTION_DEFS[key]["label"], kind))
                elif not path:
                    errors.append("%s：未指定升级包/目录" % OPTION_DEFS[key]["label"])
                elif kind == "package" and not Path(path).is_file():
                    errors.append("%s：升级包不存在：%s" % (OPTION_DEFS[key]["label"], path))
                elif kind == "dir" and not Path(path).is_dir():
                    errors.append("%s：升级目录不存在：%s" % (OPTION_DEFS[key]["label"], path))
        if errors:
            return False, "参数校验未通过", errors

        normalized = {"host": host, "username": username, "password": password,
                      "tasks": [{"key": str(t["key"]), "kind": str(t["kind"]),
                                 "path": str(t["path"]).strip().strip('"')} for t in tasks]}
        self.status = "running"
        self.task_id = uuid.uuid4().hex[:8]
        self.started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self.finished_at = ""
        self.elapsed = 0
        self.error = ""
        self.params = normalized
        self.stage = {"name": "", "index": 0, "total": 0}
        self.last_result = {"host": host}
        self._stop_event.clear()
        with self._log_lock:
            self.logs = []
        self.store.update({self.LAST_SERVER_KEY: host})
        self._thread = threading.Thread(target=self._run, args=(normalized,), daemon=True)
        self._thread.start()
        self._emit({"type": "start", "task_id": self.task_id,
                    "params": {k: v for k, v in normalized.items() if k != "password"}})
        return True, "", []

    def stop(self):
        ok = super().stop()
        if ok and self._ssh:
            try:
                self._ssh.close()
            except Exception:
                pass
        return ok

    # ── 执行细节 ──────────────────────────────────────

    def _check_stop(self):
        if self._stop_event.is_set():
            raise Aborted("用户已停止任务")

    def _ensure_remote_dir(self, sftp, remote):
        try:
            sftp.stat(remote)
            return
        except IOError:
            pass
        parent = remote.rsplit("/", 1)[0]
        if parent and parent != remote:
            self._ensure_remote_dir(sftp, parent)
        try:
            sftp.mkdir(remote)
            self.log("📁 创建远程目录: %s" % remote)
        except IOError:
            pass

    def _rm_contents(self, ssh, remote):
        """用 shell 删除目录内容（保留目录本身）。中文/GBK 文件名交由服务器处理，
        避免 paramiko sftp.listdir 以 utf-8 strict 解码远程文件名抛 UnicodeDecodeError。"""
        r = remote.rstrip("/")
        self._exec(ssh, "rm -rf %s/* %s/.[!.]* %s/..?* 2>/dev/null || true" % (r, r, r))

    def _remote_nonempty(self, ssh, remote):
        """shell 判断目录是否非空（不 listdir，规避文件名编码问题）。"""
        _, stdout, _ = ssh.exec_command("ls -A %s 2>/dev/null | head -n 1" % remote.rstrip("/"))
        out = (stdout.read() or b"").decode("utf-8", "replace").strip()
        return bool(out)

    def _exec(self, ssh, cmd):
        self.log("▶ %s" % cmd)
        stdin, stdout, stderr = ssh.exec_command(cmd)
        code = stdout.channel.recv_exit_status()
        err = (stderr.read() or b"").decode("utf-8", "replace").strip()
        if err:
            self.log("   [stderr] %s" % err[:300])
        return code

    # ── 快路：整包上传 + 远端解压（代替上千次小文件往返）──────

    def _upload_file(self, sftp, local, remote):
        size = os.path.getsize(str(local))
        state = {"last": 0.0}

        def _cb(sent, tot):
            self._check_stop()
            now = time.time()
            if now - state["last"] < 0.4 and sent < tot:
                return
            state["last"] = now
            self._emit({"type": "progress", "index": 1, "total": 1,
                        "file": Path(str(local)).name,
                        "percent": round(sent * 100.0 / (tot or 1), 1)})

        self.log("⬆️ 整包上传: %s（%s）" % (Path(str(local)).name, util.human_size(size)))
        sftp.put(str(local), remote, callback=_cb)

    def _fast_deploy(self, ssh, sftp, archive, target, sub_name=None, strip=True):
        """上传压缩包到 /tmp → 服务器 shell 解压 → cp -a 进目标目录。

        zip 用 unzip（先探测存在否，没有则交给 tar 报错触发回退），其余交给
        `tar -xf` 自动识别（GNU tar 能吃未压缩的伪 .gz，如 web 的 dist.tar.gz）。
        任何一步非 0 退出都返回 False，由调用方回退旧的本地解压逐文件上传。
        """
        arc = "/tmp/ward_%s_%d.pkg" % (self.task_id, int(time.time() * 1000) % 1000000)
        stage = arc + "_d"
        qa, qs, qt = shlex.quote(arc), shlex.quote(stage), shlex.quote(target.rstrip("/"))
        try:
            self._upload_file(sftp, archive, arc)
        except Exception as e:
            if self._stop_event.is_set():
                raise
            self.log("⚠️ 整包上传失败（%s），回退逐文件上传" % e)
            return False
        if sub_name:
            sel = ('d=$(find %s -maxdepth 3 -type d -name %s | head -n 1); '
                   'if [ -n "$d" ]; then src="$d"; fi; ' % (qs, shlex.quote(sub_name)))
        elif strip:
            # 同本地 _strip_wrapper：单一顶层目录则剥壳，最多 5 层
            sel = ('i=0; while [ $i -lt 5 ]; do n=$(ls -A "$src" | wc -l | tr -d " "); '
                   'if [ "$n" != "1" ]; then break; fi; o=$(ls -A "$src"); '
                   'if [ ! -d "$src/$o" ]; then break; fi; src="$src/$o"; '
                   'i=$((i+1)); done; ')
        else:
            sel = ""
        script = (
            "set -e; "
            "rm -rf %s; mkdir -p %s; "
            "if [ \"$(head -c 2 %s)\" = 'PK' ] && command -v unzip >/dev/null 2>&1; then "
            "unzip -oq %s -d %s; else tar -xf %s -C %s; fi; "
            "src=%s; %s"
            "cp -a \"$src\"/. %s/"
            % (qs, qs, qa, qa, qs, qa, qs, qs, sel, qt))
        self.log("📦 服务器端解压并部署到 %s" % target)
        code = self._exec(ssh, script)
        self._exec(ssh, "rm -rf %s %s 2>/dev/null || true" % (qa, qs))
        if code != 0:
            self.log("⚠️ 服务器端解压/部署失败（退出码 %s），回退逐文件上传" % code)
        return code == 0

    def _tar_dir_local(self, local_dir):
        """本地目录打成未压缩 tar（arcname='.'，内容在包根），失败返回 None。"""
        fd, name = tempfile.mkstemp(prefix="ward_up_", suffix=".tar")
        os.close(fd)
        try:
            with tarfile.open(name, "w") as tf:
                tf.add(str(local_dir), arcname=".")
            return name
        except Exception as e:
            self.log("⚠️ 本地目录打包失败（%s），将逐文件上传" % e)
            Path(name).unlink(missing_ok=True)
            return None

    def _count_files(self, local_dir):
        n = 0
        for _, _, files in os.walk(local_dir):
            n += len(files)
        return max(n, 1)

    def _upload_dir(self, sftp, local_dir, remote_dir):
        """递归上传本地目录，边传边推字节级进度（供 SSE 进度条）。"""
        total_files = self._count_files(local_dir)
        state = {"done": 0, "last": 0.0}
        self._walk_upload(sftp, local_dir, remote_dir, total_files, state)

    def _walk_upload(self, sftp, local_dir, remote_dir, total_files, state):
        self._ensure_remote_dir(sftp, remote_dir)
        for item in sorted(os.listdir(local_dir)):
            self._check_stop()
            local_path = os.path.join(local_dir, item)
            remote_path = "%s/%s" % (remote_dir.rstrip("/"), item)
            if os.path.isdir(local_path):
                self._walk_upload(sftp, local_path, remote_path, total_files, state)
            elif os.path.isfile(local_path):
                size = os.path.getsize(local_path)
                last = {"t": 0.0}

                def _cb(sent, tot, _sz=size):
                    self._check_stop()
                    now = time.time()
                    if now - last["t"] < 0.3 and sent < tot:
                        return
                    last["t"] = now
                    self._emit({"type": "file_progress", "file": item,
                                "sent": sent, "size": tot,
                                "percent": round(sent * 100.0 / (tot or 1), 1)})

                sftp.put(local_path, remote_path, callback=_cb)
                state["done"] += 1
                if time.time() - state["last"] >= 0.3 or state["done"] == total_files:
                    state["last"] = time.time()
                    self._emit({"type": "progress", "index": state["done"],
                                "total": total_files, "file": item,
                                "percent": round(state["done"] * 100.0 / total_files, 1)})

    @staticmethod
    def _extract(archive_path, dest_dir):
        """按魔字节智能解压（gzip / zip / bzip2，失败再依次尝试各格式）。"""
        with open(archive_path, "rb") as f:
            header = f.read(4)

        def _tar(mode):
            with tarfile.open(archive_path, mode) as tf:
                try:
                    tf.extractall(dest_dir, filter="fully_trusted")
                except TypeError:      # 老版本 Python 无 filter 参数
                    tf.extractall(dest_dir)

        try:
            if header[:2] == b"\x1f\x8b":
                _tar("r:gz")
                return
            if header[:2] == b"PK":
                with zipfile.ZipFile(archive_path, "r") as zf:
                    zf.extractall(dest_dir)
                return
            if header[:2] == b"BZ":
                _tar("r:bz2")
                return
        except (tarfile.TarError, zipfile.BadZipFile, OSError):
            pass
        # 魔字节未命中或失败：依次尝试各格式
        def _zip():
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(dest_dir)
        for fn in (lambda: _tar("r:gz"), lambda: _tar("r:"),
                   lambda: _tar("r:bz2"), _zip):
            try:
                fn()
                return
            except Exception:
                continue
        raise RuntimeError("无法解压 %s，请确认是 tar.gz / tgz / zip 包" % os.path.basename(archive_path))

    @staticmethod
    def _strip_wrapper(tmpdir):
        """持续剥掉单一包装目录，返回真正的内容根。"""
        content = Path(tmpdir)
        while True:
            children = list(content.iterdir())
            if len(children) == 1 and children[0].is_dir():
                content = children[0]
            else:
                break
        return content

    # ── 各类升级流程 ──────────────────────────────────

    def _do_web(self, ssh, sftp, package):
        self._ensure_remote_dir(sftp, WEB_REMOTE_PATH)
        backup = "%s/web_%s" % (BACKUP_BASE_PATH, datetime.now().strftime("%Y%m%d_%H%M%S"))
        self._ensure_remote_dir(sftp, backup)
        self.log("💾 Web 备份目录: %s" % backup)
        for item in WEB_BACKUP_ITEMS:
            remote_item = "%s/%s" % (WEB_REMOTE_PATH, item)
            try:
                sftp.stat(remote_item)
                self.log("备份: %s" % item)
                self._exec(ssh, "cp -r %s %s/" % (remote_item, backup))
            except IOError:
                self.log("跳过（不存在）: %s" % item)
        self.log("🧹 清理服务器文件…")
        self._check_stop()
        self._exec(ssh, "cd %s && rm -rf %s 2>/dev/null || true"
                   % (WEB_REMOTE_PATH, " ".join(WEB_BACKUP_ITEMS)))
        if self._fast_deploy(ssh, sftp, package, WEB_REMOTE_PATH):
            self.log("✅ Web 前端升级完成")
            return
        self.log("↩️ 回退：本地解压 + 逐文件上传")
        with tempfile.TemporaryDirectory() as tmpdir:
            self.log("📦 解压升级包…")
            self._extract(package, tmpdir)
            content = self._strip_wrapper(tmpdir)
            self.log("⬆️ 上传到 %s" % WEB_REMOTE_PATH)
            self._upload_dir(sftp, str(content), WEB_REMOTE_PATH)
        self.log("✅ Web 前端升级完成")

    def _do_kanban(self, ssh, sftp, package):
        exists = True
        try:
            sftp.stat(KANBAN_REMOTE_PATH)
        except IOError:
            exists = False
            self.log("%s 不存在，自动创建" % KANBAN_REMOTE_PATH)
        self._ensure_remote_dir(sftp, KANBAN_REMOTE_PATH)
        backup = "%s/ntv_%s" % (BACKUP_BASE_PATH, datetime.now().strftime("%Y%m%d_%H%M%S"))
        self._ensure_remote_dir(sftp, backup)
        if exists:
            self.log("💾 看板备份: %s" % backup)
            self._exec(ssh, "cp -r %s/. %s/" % (KANBAN_REMOTE_PATH, backup))
        self.log("🧹 清空 %s" % KANBAN_REMOTE_PATH)
        self._check_stop()
        self._rm_contents(ssh, KANBAN_REMOTE_PATH)
        if self._fast_deploy(ssh, sftp, package, KANBAN_REMOTE_PATH, sub_name="ntv"):
            self.log("✅ 看板升级完成")
            return
        self.log("↩️ 回退：本地解压 + 逐文件上传")
        with tempfile.TemporaryDirectory() as tmpdir:
            self.log("📦 解压看板升级包…")
            self._extract(package, tmpdir)
            ntv = None
            extracted = list(Path(tmpdir).iterdir())
            if len(extracted) == 1 and extracted[0].is_dir() and extracted[0].name == "ntv":
                ntv = extracted[0]
            else:
                for item in Path(tmpdir).rglob("ntv"):
                    if item.is_dir():
                        ntv = item
                        break
            if ntv is None:
                ntv = self._strip_wrapper(tmpdir)
                self.log("⚠️ 未找到 ntv 子目录，使用解压根目录")
            self.log("⬆️ 上传到 %s" % KANBAN_REMOTE_PATH)
            self._upload_dir(sftp, str(ntv), KANBAN_REMOTE_PATH)
        self.log("✅ 看板升级完成")

    def _do_device(self, ssh, sftp, kind, path, remote, label):
        """床头 / 床旁：dir 直接覆盖上传；package 备份→清空→解压上传。"""
        self._ensure_remote_dir(sftp, remote)
        if kind == "dir":
            self.log("📁 %s 本地目录整包上传到 %s" % (label, remote))
            tarf = self._tar_dir_local(path)
            if tarf:
                try:
                    if self._fast_deploy(ssh, sftp, tarf, remote, strip=False):
                        self.log("✅ %s 升级完成" % label)
                        return
                finally:
                    Path(tarf).unlink(missing_ok=True)
            self.log("↩️ 回退：本地目录逐文件覆盖上传")
            self._upload_dir(sftp, path, remote)
            self.log("✅ %s 升级完成" % label)
            return
        backup = "%s/%s_%s" % (BACKUP_BASE_PATH, Path(remote).name,
                               datetime.now().strftime("%Y%m%d_%H%M%S"))
        self._ensure_remote_dir(sftp, backup)
        if self._remote_nonempty(ssh, remote):
            self.log("💾 %s 备份: %s" % (label, backup))
            self._exec(ssh, "cp -r %s/. %s/" % (remote, backup))
        else:
            self.log("ℹ️ %s 目标目录为空，跳过备份" % label)
        self.log("🧹 清空 %s" % remote)
        self._check_stop()
        self._rm_contents(ssh, remote)
        if self._fast_deploy(ssh, sftp, path, remote):
            self.log("✅ %s 升级完成" % label)
            return
        self.log("↩️ 回退：本地解压 + 逐文件上传")
        with tempfile.TemporaryDirectory() as tmpdir:
            self.log("📦 解压 %s 升级包…" % label)
            self._extract(path, tmpdir)
            content = self._strip_wrapper(tmpdir)
            self.log("⬆️ 上传到 %s" % remote)
            self._upload_dir(sftp, str(content), remote)
        self.log("✅ %s 升级完成" % label)

    # ── 主流程 ────────────────────────────────────────

    def _run(self, params):
        start_ts = time.time()
        host = params["host"]
        tasks = params["tasks"]
        total = len(tasks)
        self.log("=" * 52)
        self.log("🚀 %s 任务 %s 开始" % (self.TITLE, self.task_id))
        try:
            self._set_stage("验证服务器凭据", 0, total)
            auth = resolve_auth(host, params.get("username"), params.get("password"),
                                log=self.log, passwords=WARD_SSH_PASSWORDS, retry_all=True)
            if auth["status"] != "ok":
                raise RuntimeError(auth.get("message") or "无法连接服务器")
            host, username, password = auth["host"], auth["username"], auth["password"]
            self.log("正在连接服务器 %s（%s）…" % (host, username))
            ssh = _connect(host, username, password, timeout=10)
            self._ssh = ssh
            labels = []
            try:
                sftp = ssh.open_sftp()
                for i, t in enumerate(tasks, 1):
                    self._check_stop()
                    rule = OPTION_DEFS[t["key"]]
                    self._set_stage("%s 升级" % rule["label"], i, total)
                    if t["key"] == "web":
                        self._do_web(ssh, sftp, t["path"])
                    elif t["key"] == "kanban":
                        self._do_kanban(ssh, sftp, t["path"])
                    else:
                        self._do_device(ssh, sftp, t["kind"], t["path"], rule["remote"], rule["label"])
                    labels.append(rule["label"])
                sftp.close()
            finally:
                self._ssh = None
                try:
                    ssh.close()
                except Exception:
                    pass
            if self.status == "stopping":
                raise Aborted("任务已停止")

            self.status = "done"
            names = "、".join(labels)
            self.last_result.update({
                "host": host, "username": username, "options": names,
                "package_name": "%s ← %s" % (host, names),
            })
            self.log("🎉 服务器 %s 前端升级完成（%s），用时 %.1fs"
                     % (host, names, time.time() - start_ts))
            record = {
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "server": host, "username": username, "options": names,
                "upgrade_dir": str(Path(tasks[0]["path"]).parent) if tasks else "",
                "_dedup_key": "%s_%s" % (host, names),
            }
            count = self.store.add_history(record, self.DEDUP_FIELD, key=self.HISTORY_KEY)
            self.log("📚 已记入升级历史（当前 %d 条）" % count)
            self._emit({"type": "complete", "result": dict(self.last_result),
                        "elapsed": round(time.time() - start_ts, 1)})
            notify.native_done(self.profile.TITLE, dict(self.last_result),
                               self.store.load(), title_text=self.DONE_TITLE)
        except Aborted as e:
            self.status = "stopped"
            self.error = str(e)
            self.log("🛑 任务已停止：%s" % e)
            self._emit({"type": "stopped", "error": self.error})
        except Exception as e:
            if self.status == "stopping":
                self.status = "stopped"
                self.error = "任务已停止（连接已断开）"
                self.log("🛑 任务已停止（连接已断开）")
                self._emit({"type": "stopped", "error": self.error})
            else:
                self.status = "error"
                self.error = "%s: %s" % (type(e).__name__, e)
                self.log("❌ 升级失败：%s" % self.error)
                for line in traceback.format_exc().splitlines()[-8:]:
                    self.log("   " + line)
                self._emit({"type": "error", "error": self.error})
        finally:
            self.elapsed = round(time.time() - start_ts, 1)
            self.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
            self._ssh = None
            self.log("=" * 52)
            self._emit({"type": "finish", "status": self.status, "elapsed": self.elapsed})


# ── 路由（仅病房服务挂载）───────────────────────────────────────

def attach_ward_upgrade_routes(app, profile, store, engine, sse_timeout=30):
    import asyncio
    import json

    prefix = engine.ROUTE_PREFIX

    @app.get(prefix + "/servers")
    def upgrade_servers():
        data = load_servers()
        servers = [{"host": h, "name": (v or {}).get("name") or "root",
                    "password": (v or {}).get("password") or ""}
                   for h, v in data.items()]
        servers.sort(key=lambda s: s["host"])
        return {"servers": servers, "last_server": store.load().get(engine.LAST_SERVER_KEY, "")}

    @app.post(prefix + "/server/save")
    def upgrade_server_save(data: dict):
        host = str((data or {}).get("host") or "").strip()
        password = str((data or {}).get("password") or "").strip()
        username = str((data or {}).get("username") or "").strip() or "root"
        if not host or not password:
            raise HTTPException(400, "请填写服务器地址和密码")
        save_server(host, username, password)
        store.update({engine.LAST_SERVER_KEY: host})
        return {"ok": True, "host": host}

    @app.post(prefix + "/auth")
    def upgrade_auth(data: dict):
        data = data or {}
        return resolve_auth(data.get("host"), data.get("username"),
                            data.get("password"), log=engine.log,
                            passwords=WARD_SSH_PASSWORDS, retry_all=True)

    @app.post(prefix + "/scan")
    def upgrade_scan(data: dict):
        """扫描本地升级目录，自动探测各项升级源（页面回填后可手改）。"""
        cfg = store.load()
        upgrade_dir = str((data or {}).get("upgrade_dir") or "").strip()
        try:
            browse.check_root(upgrade_dir, profile.roots(cfg))
        except browse.PathDenied as e:
            raise HTTPException(400, str(e))
        result = scan_dir(upgrade_dir)
        store.update({"upgrade_dir": result["upgrade_dir"]})
        return result

    @app.post(prefix + "/search")
    def upgrade_search(data: dict):
        """关键字搜 SVN 订单目录，每项附上含升级包的「前端」子目录路径，点选即可扫描。"""
        cfg = store.load()
        base = cfg.get("svn_base_dir", "")
        keyword = str((data or {}).get("keyword") or "").strip()
        if not keyword:
            raise HTTPException(400, "请输入关键字")
        dirs = vcs.dirs_by_name(base, keyword)   # 已按 mtime 倒序，首个即最新
        for d in dirs:
            try:
                d["package_dir"] = str(vcs.frontend_subdir(Path(d["path"])))
            except Exception:
                d["package_dir"] = d["path"]
        return {"keyword": keyword, "dirs": dirs, "base": base, "total": len(dirs),
                "notice": "" if dirs else
                "未找到包含「%s」的目录（基础目录：%s）" % (keyword, base)}

    @app.post(prefix + "/start")
    def upgrade_start(data: dict):
        ok, message, errors = engine.start(data or {})
        if not ok:
            raise HTTPException(400 if errors else 409,
                                {"message": message, "errors": errors})
        return {"ok": True, "task_id": engine.task_id, "status": engine.status}

    @app.get(prefix + "/status")
    def upgrade_status():
        return engine.get_status()

    @app.post(prefix + "/stop")
    def upgrade_stop():
        if not engine.stop():
            raise HTTPException(409, "当前没有在进行的升级任务")
        return {"ok": True, "status": engine.status}

    @app.get(prefix + "/progress")
    async def upgrade_progress():
        queue = engine.subscribe()

        async def stream():
            try:
                init = {"type": "init", "status": engine.get_status()}
                yield "data: %s\n\n" % json.dumps(init, ensure_ascii=False)
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=sse_timeout)
                    except asyncio.TimeoutError:
                        yield 'data: %s\n\n' % json.dumps({"type": "heartbeat"})
                        continue
                    yield "data: %s\n\n" % json.dumps(event, ensure_ascii=False)
                    if event.get("type") == "finish":
                        break
            except asyncio.CancelledError:
                pass
            finally:
                engine.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    @app.get(prefix + "/history")
    def upgrade_history():
        records = store.history(engine.HISTORY_KEY)
        return {"records": records, "total": len(records)}

    @app.delete(prefix + "/history")
    def upgrade_history_delete(index: int = Query(...)):
        result = store.delete_history(index, key=engine.HISTORY_KEY)
        if not result.get("ok"):
            raise HTTPException(400, result.get("error", "删除失败"))
        return result

    setattr(app.state, engine.STATE_ATTR, engine)
