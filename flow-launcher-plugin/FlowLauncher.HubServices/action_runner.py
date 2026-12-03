# -*- coding: utf-8 -*-
"""脱离父进程执行 Hub 动作。

Flow 插件是一次性进程：main.py 里的方法返回后进程立刻退出，所以耗时动作
（启动最长等 10 秒、打包可能几分钟）必须交给独立进程，否则请求会被中途掐断。
参数用 base64(json) 走 argv，避免中文/引号转义问题。
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

import hub_client
import notify

# action: (中文名, 接口路径模板, 超时秒)
ACTIONS = {
    "start": ("启动", "/api/services/%s/start", 150),
    "stop": ("停止", "/api/services/%s/stop", 40),
    "restart": ("强制重启", "/api/services/%s/restart", 200),
    "build": ("打包并重启", "/api/services/%s/build", 1800),
}


def _answers(port, path="/", timeout=2.0):
    """直接检查服务是否真的应答（不经 Hub）。"""
    try:
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                     headers={"User-Agent": "flow-hub-plugin"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as r:
            r.read(64)
        return True
    except urllib.error.HTTPError:
        return True   # 有响应（含 401/404）就算活着
    except Exception:
        return False


def main():
    if len(sys.argv) < 2:
        return
    payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
    action = payload.get("action") or ""
    sid = payload.get("sid") or ""
    name = payload.get("name") or sid
    if action not in ACTIONS:
        return

    # 保险：Hub 长跑后探活可能整体失真（实测过：服务直连 0.01s 返回 200，
    # Hub 却报全部无响应）。此时若照着状态去强杀，会误杀健康服务。
    port = payload.get("port")
    if action == "restart" and port and _answers(int(port)):
        hub_client.clear_cache()
        notify.show_toast("ℹ 未重启 · %s" % name,
                          "服务实际应答正常，可能是 Hub 状态失真；打开 Hub 页刷新或重启 Hub 即可")
        return

    label, path_fmt, timeout = ACTIONS[action]
    ok, msg = hub_client.post_action(path_fmt % sid, timeout=timeout)
    hub_client.clear_cache()   # 下次查询立刻反映新状态
    notify.show_toast("%s %s · %s" % ("✅" if ok else "❌", label, name), msg)


if __name__ == "__main__":
    main()
