# -*- coding: utf-8 -*-
"""Windows 原生 toast：供脱离子进程汇报动作结果，任何失败都静默降级。

不能 print 到 stdout——一次性进程的 stdout 是 Flow 的 JSON-RPC 通道。
"""
import hashlib
import os
import sys

PLUGIN_DIR = os.path.abspath(os.path.dirname(__file__))
ICON = os.path.join(PLUGIN_DIR, "Images", "icon.png")
APP_NAME = "Hub Services"
AUMID = "PCL.HubServices." + hashlib.md5(b"hub-services").hexdigest()[:10]


def _register_aumid():
    """未注册的 AUMID 在 Win10/11 上发不出 toast，注册到 HKCU 即可。"""
    try:
        import winreg
        path = r"Software\Classes\AppUserModelId\%s" % AUMID
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, ICON)
    except Exception:
        pass


def show_toast(title, message):
    if sys.platform != "win32":
        return False
    try:
        from windows_toasts import (
            InteractableWindowsToaster, Toast, ToastDisplayImage, ToastDuration,
        )
        _register_aumid()
        toaster = InteractableWindowsToaster(APP_NAME, AUMID)
        toast = Toast()
        toast.text_fields = [title, (message or "")[:200]]
        toast.duration = ToastDuration.Short
        try:
            toast.AddImage(ToastDisplayImage.fromPath(ICON))
        except Exception:
            pass
        toaster.show_toast(toast)
        return True
    except Exception:
        return False
