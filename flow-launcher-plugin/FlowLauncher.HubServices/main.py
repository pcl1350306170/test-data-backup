# -*- coding: utf-8 -*-
"""Flow Launcher 插件：Hub Services（触发词 hub）

- 输入 hub 列出本地服务大厅里注册的全部服务，支持子串 / 前缀 / 拼音首字母模糊匹配
- 回车智能动作：未运行 → 启动；运行中/外部启动 → 默认浏览器打开；无响应 → 强制重启
- Ctrl+O（Flow 的"打开上下文菜单"键）→ 启停 / 重启 / 打开目录 / 打包并重启
- 状态缓存 cache_seconds 秒（默认 30）：/api/services 会实地探测每个服务，
  不能每敲一个字符就打一次

耗时动作（启动要等端口就绪，打包可能几分钟）交由 action_runner.py 在脱离子进程
里执行——插件本身是一次性进程，方法返回后即退出。
"""
import base64
import json
import os
import subprocess
import sys

PLUGIN_DIR = os.path.abspath(os.path.dirname(__file__))
sys.path.insert(0, PLUGIN_DIR)

from flowlauncher import FlowLauncher, FlowLauncherAPI

import hub_client
import shuangpin

ICON = "Images\\icon.png"

# 非 Windows 上这些常量不存在，取 0 兜底，避免 import 期就炸
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0)

STATUS_MARK = {
    "running": ("●", "运行中", "open_service", "⏎ 打开"),
    "external": ("◎", "外部启动", "open_service", "⏎ 打开"),
    "unresponsive": ("⚠", "无响应", "restart_service", "⏎ 强制重启"),
    "stopped": ("○", "未运行", "start_service", "⏎ 启动"),
}


def _subseq(needle, hay):
    """子序列模糊匹配：输入字符按顺序出现即可（拼音首字母场景）。"""
    it = iter(hay)
    return all(ch in it for ch in needle)


class HubServices(FlowLauncher):
    def __init__(self):
        self.services = []
        super().__init__()

    # ── 列表 ──────────────────────────────────────────────

    def query(self, param="", *_extra):
        q = (param or "").strip()

        if q.startswith("@"):
            return self._action_menu(q[1:].strip())

        services, meta = hub_client.get_services()
        self.services = services

        if not services:
            return [{
                "Title": "⚠ Hub 未启动",
                "SubTitle": "%s 不可达（%s）　⏎ 尝试启动 Hub"
                            % (hub_client.settings["hub_base"], meta.get("error") or "无响应"),
                "IcoPath": ICON,
                "JsonRPCAction": {"method": "start_hub", "parameters": []},
            }]

        items = []
        if not q:
            items.append({
                "Title": "🔄 刷新状态",
                "SubTitle": "立即重新探测全部服务（平时 %g 秒自动刷新一次）"
                            % float(hub_client.settings.get("cache_seconds") or 30),
                "IcoPath": ICON,
                "JsonRPCAction": {"method": "refresh", "parameters": [""]},
            })
            items.append({
                "Title": "🌐 打开 Hub 首页",
                "SubTitle": hub_client.settings["hub_base"],
                "IcoPath": ICON,
                "JsonRPCAction": {"method": "open_hub", "parameters": []},
            })
        if meta.get("stale"):
            items.append({
                "Title": "⚠ 状态可能过期",
                "SubTitle": "%s（缓存 %d 秒前）　⏎ 重试"
                            % (meta.get("error") or "Hub 无响应", meta.get("age") or 0),
                "IcoPath": ICON,
                "JsonRPCAction": {"method": "refresh", "parameters": [q]},
            })

        ranked = self._match(services, q)
        if not ranked and q:
            ranked = self._match_pinyin(services, q)

        if not ranked and q:
            items.append({
                "Title": "未找到匹配「%s」的服务" % q,
                "SubTitle": "共 %d 个服务，可输入服务名 / 端口号 / 英文 id 的一部分" % len(services),
                "IcoPath": ICON,
            })

        for _key, svc in ranked:
            items.append(self._service_item(svc))

        # 只剩一个候选时补一条显式入口（第一行仍是回车=智能动作），方便发现动作菜单
        if q and len(ranked) == 1:
            svc = ranked[0][1]
            items.append({
                "Title": "⚙ %s 的更多操作…" % (svc.get("name") or svc.get("id")),
                "SubTitle": "启动 / 停止 / 重启 / 打开目录 / 打包并重启　（也可用 Ctrl+O 直接呼出）",
                "IcoPath": ICON,
                "JsonRPCAction": {"method": "show_actions", "parameters": [svc.get("id")]},
            })
        return items

    def _service_item(self, svc):
        st = svc.get("status") or "stopped"
        mark, label, method, hint = STATUS_MARK.get(st, ("?", st, "start_service", ""))
        desc = (svc.get("desc") or "").strip()
        if len(desc) > 38:
            desc = desc[:37] + "…"
        sub = "端口 %s · %s" % (svc.get("port"), label)
        if desc:
            sub += " · " + desc
        sub += "　%s · Ctrl+O 更多" % hint
        return {
            "Title": "%s %s" % (mark, svc.get("name") or svc.get("id")),
            "SubTitle": sub,
            "IcoPath": ICON,
            "ContextData": [svc.get("id")],
            "JsonRPCAction": {"method": method, "parameters": [svc.get("id")]},
        }

    @staticmethod
    def _match(services, q):
        """返回 [(排序键, 服务)]：精确 > 前缀 > 子串 > 模糊。"""
        if not q:
            return [(0, s) for s in services]
        ql = q.lower()
        ranked = []
        for idx, s in enumerate(services):
            name = (s.get("name") or "").lower()
            sid = (s.get("id") or "").lower()
            desc = (s.get("desc") or "").lower()
            port = str(s.get("port") or "")
            if ql == name or ql == sid or ql == port:
                rank = 0
            elif name.startswith(ql) or sid.startswith(ql) or port.startswith(ql):
                rank = 1
            elif ql in name or ql in sid or ql in desc or ql in port:
                rank = 2
            elif _subseq(ql, name) or _subseq(ql, sid):
                rank = 3
            else:
                continue
            ranked.append(((rank, idx), s))
        ranked.sort(key=lambda x: x[0])
        return ranked

    @staticmethod
    def _match_pinyin(services, q):
        """常规匹配没命中时，用拼音首字母/全拼再试一次（如 wlgxwj → 局域网共享文件）。

        pypinyin 懒加载：常见路径（英文 id / 中文子串）不会多付导入开销；
        没装 pypinyin 也只是退化为无拼音匹配。
        """
        if not (q.isascii() and q.isalpha()):
            return []
        try:
            from pypinyin import Style, lazy_pinyin
        except Exception:
            return []
        ql = q.lower()
        ranked = []
        for idx, s in enumerate(services):
            for text in (s.get("name") or "", s.get("desc") or ""):
                if not text:
                    continue
                initials = "".join(lazy_pinyin(text, style=Style.FIRST_LETTER)).lower()
                full = "".join(lazy_pinyin(text)).lower()
                # 小鹤双拼码档：如 bfdb → 病房打包
                sp = shuangpin.text_to_code(text)
                if initials.startswith(ql) or ql in full or ql in sp:
                    ranked.append(((3, idx), s))
                    break
        ranked.sort(key=lambda x: x[0])
        return ranked

    # ── 动作菜单（Ctrl+O / hub @id / 单条匹配时的"更多操作"）────────

    def context_menu(self, data):
        sid = data[0] if isinstance(data, (list, tuple)) and data else ""
        return self._action_items(sid, with_back=False) if sid else []

    def _action_menu(self, sid):
        return self._action_items(sid, with_back=True)

    def _action_items(self, sid, with_back):
        svc = self._find(sid)
        if not svc:
            return [{
                "Title": "未找到服务「%s」" % sid,
                "SubTitle": "Esc 退出，或重新输入 hub 查看全部服务",
                "IcoPath": ICON,
            }]
        st = svc.get("status") or "stopped"
        alive = st in ("running", "external", "unresponsive")
        items = []

        def act(title, sub, method):
            items.append({
                "Title": title,
                "SubTitle": sub,
                "IcoPath": ICON,
                "JsonRPCAction": {"method": method, "parameters": [sid]},
            })

        if alive:
            act("⏹ 停止", "结束该服务的进程树", "stop_service")
            act("🔁 强制重启", "按端口反查真实占用者并杀掉后重新启动（可治卡死）", "restart_service")
        else:
            act("▶ 启动", "在后台拉起该服务（完成后弹通知）", "start_service")

        act("🌐 在浏览器打开", hub_client.service_url(svc), "open_service")
        act("📂 打开服务目录", svc.get("path") or "", "open_folder")
        if svc.get("has_build"):
            act("📦 打包并重启", "%s（停服 → 打包 → 成功后重启）"
                % (svc.get("build_label") or "mvn package"), "build_service")

        if with_back:
            items.append({
                "Title": "↩ 返回服务列表",
                "SubTitle": svc.get("name") or sid,
                "IcoPath": ICON,
                "JsonRPCAction": {"method": "back_to_list", "parameters": [sid]},
            })
        return items

    # ── 动作实现 ──────────────────────────────────────────

    def _find(self, sid):
        for s in self.services or []:
            if s.get("id") == sid:
                return s
        services, _ = hub_client.get_services()
        self.services = services
        for s in services:
            if s.get("id") == sid:
                return s
        return {}

    def _python_exe(self):
        exe = hub_client.settings.get("python_exe") or ""
        if exe and os.path.isfile(exe):
            return exe
        return sys.executable

    def _spawn(self, action, sid):
        """耗时动作交脱离子进程：本进程返回后会被 Flow 立即结束。"""
        svc = self._find(sid)
        payload = base64.b64encode(json.dumps(
            {"action": action, "sid": sid, "name": svc.get("name") or sid,
             "port": svc.get("port")},
            ensure_ascii=False).encode("utf-8")).decode("ascii")
        subprocess.Popen(
            [self._python_exe(), os.path.join(PLUGIN_DIR, "action_runner.py"), payload],
            cwd=PLUGIN_DIR, close_fds=True,
            creationflags=_NO_WINDOW | _NEW_GROUP | _DETACHED)

    def open_service(self, sid):
        svc = self._find(sid)
        if svc.get("port"):
            try:
                os.startfile(hub_client.service_url(svc))
            except Exception:
                pass

    def start_service(self, sid):
        self._spawn("start", sid)

    def stop_service(self, sid):
        self._spawn("stop", sid)

    def restart_service(self, sid):
        self._spawn("restart", sid)

    def build_service(self, sid):
        self._spawn("build", sid)

    def open_folder(self, sid):
        path = self._find(sid).get("path") or ""
        if path and os.path.isdir(path):
            try:
                os.startfile(path)
                return
            except Exception:
                pass
        # 回退：让 Hub 那边打开（同一台机器）
        hub_client.post_action("/api/services/%s/open_folder" % sid, timeout=20)

    def open_hub(self):
        try:
            os.startfile(hub_client.settings["hub_base"] + "/")
        except Exception:
            pass

    def refresh(self, query=""):
        hub_client.clear_cache()
        FlowLauncherAPI.change_query(("hub " + (query or "")).strip(), True)

    def show_actions(self, sid):
        FlowLauncherAPI.change_query("hub @%s" % sid, True)

    def back_to_list(self, sid):
        FlowLauncherAPI.change_query("hub %s" % sid, True)

    def start_hub(self):
        hub_dir = hub_client.settings.get("hub_dir") or ""
        bat = os.path.join(hub_dir, "start.bat")
        if not os.path.isfile(bat):
            return
        # 用用户自己的 start.bat：会开出带横幅的窗口，关闭窗口即停 Hub
        subprocess.Popen(["cmd", "/c", "start", "", bat], cwd=hub_dir,
                         close_fds=True, creationflags=_NO_WINDOW)


if __name__ == "__main__":
    HubServices()
