# -*- coding: utf-8 -*-
"""独立检出/新建执行器（脱离 Flow 插件短命进程，避免后台线程随进程退出被杀）。

用法：python checkout_runner.py <base64(json)>
json = {"resolution": {...}, "cfg": {...}, "create": bool}
"""
import base64
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import plugin_log
import notify
from svn_client import svn_info, svn_mkdir, svn_checkout, run_svn_command


def _svn_update(local_path, user, pwd):
    try:
        proc = subprocess.run(
            ["svn", "update", local_path,
             "--username", user, "--password", pwd, "--non-interactive"],
            capture_output=True, timeout=600,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        err = (proc.stderr or b"").decode("utf-8", errors="replace")
        out = (proc.stdout or b"").decode("utf-8", errors="replace")
        return proc.returncode == 0, (err or out)
    except Exception as e:
        return False, str(e)


def _clear_pending(type_name, order_no):
    try:
        d = plugin_log.load_pending()
        d.pop("%s|%s" % (type_name, order_no), None)
        plugin_log.save_pending(d)
    except Exception as e:
        plugin_log.log("runner clear pending failed: %r" % e)


# MessageBox 标志：是/否 + 问号图标 + 系统模态（置顶）+ 强制前台
_MB_YESNO = 0x00000004
_MB_ICONQUESTION = 0x00000020
_MB_SYSTEMMODAL = 0x00001000
_MB_SETFOREGROUND = 0x00010000
_MB_TOPMOST = 0x00040000
_IDYES = 6


def confirm_dialog(resolution):
    """屏幕中央置顶的“是/否”确认窗口（在脱离子进程中阻塞等待点击）。

    返回 True 表示用户点了“是”。x64 下必须显式声明 argtypes/restype，
    否则指针参数会被按 32 位 int 截断。
    """
    import ctypes
    from ctypes import wintypes

    order_name = resolution.get("order_name", "")
    lines = ["即将在 SVN 服务器上新建目录：", "", "    " + order_name]
    if resolution.get("need_hospital") and resolution.get("hospital_name"):
        lines.insert(2, "    （含医院目录 " + resolution["hospital_name"] + "）")
    lines += ["", "并检出到本地：", "    " + resolution.get("local_path", ""), "", "是否继续？"]
    msg = "\n".join(lines)
    try:
        user32 = ctypes.windll.user32
        user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
        user32.MessageBoxW.restype = ctypes.c_int
        ret = user32.MessageBoxW(
            None, msg, "确认新建 SVN 目录",
            _MB_YESNO | _MB_ICONQUESTION | _MB_SYSTEMMODAL | _MB_SETFOREGROUND | _MB_TOPMOST,
        )
    except Exception as e:
        plugin_log.log("runner confirm dialog failed: %r" % e)
        # 弹窗异常时保守处理：视为取消，避免误写服务器
        return False
    plugin_log.log("runner confirm dialog result=%s" % ret)
    return ret == _IDYES


def run(resolution, cfg, create):
    user = cfg.get("username", "")
    pwd = cfg.get("password", "")
    type_name = resolution.get("type", "")
    target_url = resolution["target_url"]
    local_path = resolution["local_path"]
    order_name = resolution["order_name"]
    order_no = resolution.get("order_no", "")
    plugin_log.log(
        "runner START: create=%s type=%s target=%s local=%s"
        % (create, type_name, target_url, local_path)
    )
    # 同一 stable_key 全程刷新同一条右下角通知；Reminder 常驻不自动收起，
    # 进度走 update 原地刷新（无弹出动画），终态 finalize 撤旧弹新
    tick = "%s|%s" % (type_name, order_name)
    norm_local = os.path.normpath(local_path)
    # runner 内通知全部同步发（wait=True）：保证 ⏳→进度→终态严格有序，
    # 且短命进程退出前终态一定送达
    notify.show_toast("⏳ 正在处理…", order_name, stable_key=tick,
                      on_click_path=norm_local, button_text="打开检出目录",
                      progress=None, status_text="准备中…", persistent=True, wait=True)
    state = {"last": 0.0, "n": 0}

    def _progress(count):
        state["n"] = count
        now = time.time()
        if now - state["last"] < 1.5:
            return
        state["last"] = now
        notify.show_toast("⏳ %s 检出中…" % type_name, order_name,
                          stable_key=tick, progress=None, wait=True,
                          progress_override="%d 个文件" % count,
                          status_text="已下载 %d 个文件…" % count)

    ok, err, updated = False, "", False
    try:
        # 新建操作先弹中央确认窗，点“是”才继续；取消则不做任何写操作
        if create and not confirm_dialog(resolution):
            plugin_log.log("runner: user canceled confirm")
            # wait=True：runner 随即退出，同步发避免守护线程被杀丢通知
            notify.show_toast("ℹ️ 已取消新建", order_name, wait=True)
            return
        if not local_path:
            raise Exception("未配置本地检出目录 local_checkout_dir")

        if create:
            # 病房：先确保医院目录存在
            if resolution.get("need_hospital") and resolution.get("hospital_url"):
                if not svn_info(resolution["hospital_url"], user, pwd):
                    ok, err = svn_mkdir(
                        resolution["hospital_url"], user, pwd,
                        "Auto create hospital dir for %s" % resolution.get("hospital_name", ""),
                    )
                    if not ok:
                        raise Exception("创建医院目录失败: %s" % err)
            # 再确保订单目录存在
            if not svn_info(target_url, user, pwd):
                ok, err = svn_mkdir(target_url, user, pwd, "Auto create for %s" % order_name)
                if not ok:
                    raise Exception("创建订单目录失败: %s" % err)
        else:
            # 非新建：本地已检出则更新，否则检出
            if os.path.isdir(local_path):
                ok, err = _svn_update(local_path, user, pwd)
                updated = True

        if not updated:
            ok, err = svn_checkout(target_url, local_path, user, pwd,
                                   progress_cb=_progress)
            if ok:
                try:
                    os.makedirs(os.path.join(local_path, "前端"), exist_ok=True)
                except Exception:
                    pass
    except Exception as e:
        ok, err = False, str(e)
        plugin_log.log("runner EXCEPTION: %r" % e)
    finally:
        _clear_pending(type_name, order_no)

    verb = "更新" if updated else "检出"
    plugin_log.log("runner FINISH: ok=%s updated=%s err=%s" % (ok, updated, (err or "")[:200]))
    if ok:
        notify.show_toast(
            "✅ %s %s完成" % (type_name, verb), "已打开：%s" % local_path,
            on_click_path=norm_local, button_text="打开检出目录",
            stable_key=tick, progress=1.0, finalize=True, wait=True,
            progress_override="%d 个文件" % state["n"] if state["n"] else "完成",
            status_text="%s %s完成" % (type_name, verb),
        )
        notify.open_folder(local_path)
    else:
        notify.show_toast("❌ %s %s失败" % (type_name, verb), err or "未知错误",
                          stable_key=tick, progress=0.0, status_text="失败",
                          finalize=True, wait=True)


def main():
    if len(sys.argv) < 2:
        plugin_log.log("runner: no payload arg")
        return
    try:
        payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
    except Exception as e:
        plugin_log.log("runner: payload decode failed: %r" % e)
        return
    run(payload["resolution"], payload["cfg"], bool(payload.get("create")))


if __name__ == "__main__":
    main()
