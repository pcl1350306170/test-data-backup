# -*- coding: utf-8 -*-
"""SVN 目录详情弹窗（由 main.show_detail 以脱离子进程方式启动）。

用法：python detail_ui.py <base64(json)>
json = {"item": {"type_name","rel_path","url","local_path"}, "cfg": {...}}

Flow 的 python 插件是一次性进程，弹窗必须放在独立进程中，
否则 main.py 退出时窗口会被一起销毁。
"""
import base64
import json
import os
import subprocess
import sys
import tkinter as tk

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import notify
import plugin_log
from svn_client import svn_url_to_web

BG = "#f5f6f8"
LABEL_FG = "#666666"
URL_FONT = ("Microsoft YaHei UI", 9)
TITLE_FONT = ("Microsoft YaHei UI", 11, "bold")


def _spawn_checkout(item, cfg):
    """复用 checkout_runner（create=False：本地已存在则 update，否则检出+建前端）"""
    resolution = {
        "type": item.get("type_name", ""),
        "exists": True,
        "need_hospital": False,
        "order_no": "",
        "order_name": item.get("rel_path", "").rsplit("/", 1)[-1],
        "target_url": item.get("url", ""),
        "local_path": item.get("local_path", ""),
    }
    payload = base64.b64encode(json.dumps(
        {"resolution": resolution, "cfg": cfg, "create": False},
        ensure_ascii=False).encode("utf-8")).decode("ascii")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    subprocess.Popen(
        [sys.executable, os.path.join(HERE, "checkout_runner.py"), payload],
        creationflags=flags, close_fds=True,
    )


def _readonly_entry(parent, value):
    """可读可选中复制、但不能编辑的文本行"""
    e = tk.Entry(parent, state="normal", relief="flat", bg="#eef1f5",
                 font=URL_FONT, disabledforeground="#333333")
    e.insert(0, value)
    e.bind("<Key>", lambda _event: "break")
    e.bind("<<Paste>>", lambda _event: "break")
    e.bind("<<Cut>>", lambda _event: "break")
    return e


def build(item, cfg):
    url = item.get("url", "")
    local_path = item.get("local_path", "")
    checked = bool(local_path) and os.path.isdir(local_path)
    plugin_log.log("detail START: %s checked=%s" % (url, checked))

    root = tk.Tk()
    root.title("SVN 目录详情")
    root.configure(bg=BG)
    root.attributes("-topmost", True)
    root.resizable(False, False)

    frm = tk.Frame(root, bg=BG, padx=18, pady=14)
    frm.pack(fill="both", expand=True)

    status = "✔ 已检出到本地" if checked else "○ 尚未检出"
    head = tk.Frame(frm, bg=BG)
    head.pack(fill="x")
    tk.Label(head, text=f"【{item.get('type_name', '')}】{item.get('rel_path', '')}",
             font=TITLE_FONT, bg=BG, fg="#222222").pack(side="left")
    tk.Label(head, text=status, font=("Microsoft YaHei UI", 9),
             bg=BG, fg="#1a8a3c" if checked else "#b06a00").pack(side="right")

    body = tk.Frame(frm, bg=BG)
    body.pack(fill="x", pady=(10, 4))
    tk.Label(body, text="SVN 地址", font=URL_FONT, bg=BG, fg=LABEL_FG, anchor="w").pack(fill="x")
    _readonly_entry(body, url).pack(fill="x", pady=(1, 8))
    tk.Label(body, text="本地路径", font=URL_FONT, bg=BG, fg=LABEL_FG, anchor="w").pack(fill="x")
    _readonly_entry(body, local_path or "（未配置或未检出）").pack(fill="x", pady=(1, 4))

    hint = tk.Label(frm, text="", font=("Microsoft YaHei UI", 9), bg=BG, fg="#1a8a3c", anchor="w")
    hint.pack(fill="x")

    btns = tk.Frame(frm, bg=BG)
    btns.pack(fill="x", pady=(10, 0))

    def do_copy():
        # 复制网页格式地址（/!/#…），粘到浏览器直接能打开；成功即关窗，失败留窗提示
        if notify.copy_to_clipboard(svn_url_to_web(url)):
            root.destroy()
        else:
            hint.config(text="❌ 复制失败", fg="#c0392b")

    def do_open_local():
        if local_path and os.path.isdir(local_path):
            try:
                # 不用 explorer 命令行：混合斜杠路径会被它丢弃而回落到“文档”主页
                os.startfile(os.path.normpath(local_path))
                root.destroy()
            except Exception as e:
                hint.config(text=f"❌ 打开失败：{e}", fg="#c0392b")
        else:
            hint.config(text="本地目录不存在", fg="#c0392b")

    def do_checkout():
        try:
            _spawn_checkout(item, cfg)
        except Exception as e:
            plugin_log.log("detail checkout failed: %r" % e)
            hint.config(text=f"❌ 无法启动检出：{e}", fg="#c0392b")
            return
        plugin_log.log("detail: checkout spawned")
        notify.show_toast("⏳ 正在检出…", f"{item.get('rel_path', '')} 后台执行中")
        root.destroy()

    def do_open_web():
        # /svn/ 是 WebDAV 口，浏览器需转成 VisualSVN 的 /!/# 网页格式；打开即关窗
        try:
            os.startfile(svn_url_to_web(url))
            root.destroy()
        except Exception as e:
            hint.config(text=f"❌ 无法打开浏览器：{e}", fg="#c0392b")

    style = {"font": ("Microsoft YaHei UI", 9), "width": 12, "pady": 4}
    tk.Button(btns, text="复制地址", command=do_copy, **style).pack(side="left")
    tk.Button(btns, text="网页打开", command=do_open_web, **style).pack(side="left", padx=8)
    if checked:
        tk.Button(btns, text="打开检出目录", command=do_open_local, **style).pack(side="left")
        tk.Button(btns, text="已检出", state="disabled", **style).pack(side="left", padx=8)
    else:
        tk.Button(btns, text="检出到本地", command=do_checkout, **style).pack(side="left")
        tk.Button(btns, text="打开检出目录", state="disabled", **style).pack(side="left", padx=8)
    tk.Button(btns, text="关闭", command=root.destroy, **style).pack(side="right")

    root.update_idletasks()
    w, h = max(560, root.winfo_reqwidth()), root.winfo_reqheight()
    x = (root.winfo_screenwidth() - w) // 2
    y = (root.winfo_screenheight() - h) // 2 - 60
    root.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    root.lift()
    root.focus_force()
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    plugin_log.log("detail END: %s" % url)


def main():
    if len(sys.argv) < 2:
        plugin_log.log("detail_ui: no payload arg")
        return
    try:
        payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
    except Exception as e:
        plugin_log.log("detail_ui: payload decode failed: %r" % e)
        return
    build(payload.get("item") or {}, payload.get("cfg") or {})


if __name__ == "__main__":
    main()
