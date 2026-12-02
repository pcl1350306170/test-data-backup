# -*- coding: utf-8 -*-
"""ADB 操作引擎：连接/断开/设备列表/安装/清空/投屏/logcat 流。所有子进程调用隐藏控制台窗口。"""
import subprocess
import sys
import threading
from pathlib import Path

from .config_manager import logger

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class AdbEngine:
    def __init__(self, config: dict):
        self.config = config

    # ── 路径解析 ──
    @property
    def adb_exe(self):
        adb_dir = (self.config.get("adb_dir") or "").strip()
        return Path(adb_dir) / "adb.exe" if adb_dir else None

    def adb_ready(self) -> bool:
        exe = self.adb_exe
        return bool(exe and exe.exists())

    # ── 基础命令 ──
    def run(self, args, timeout=30):
        if not self.adb_ready():
            return -1, "", "ADB 路径未设置或 adb.exe 不存在"
        try:
            result = subprocess.run(
                [str(self.adb_exe)] + list(args),
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, creationflags=_NO_WINDOW,
            )
            return result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired:
            return -1, "", "命令超时"
        except Exception as e:
            return -1, "", str(e)

    # ── 连接 / 断开 ──
    def connect(self, ip: str):
        code, out, err = self.run(["connect", ip])
        ok = code == 0 and ("connected" in out.lower() or "already connected" in out.lower())
        return ok, (out or err).strip()

    def disconnect(self, device_id: str):
        code, out, err = self.run(["disconnect", device_id])
        return code == 0, (out or err).strip()

    def disconnect_all(self):
        code, out, err = self.run(["disconnect"])
        return code == 0, (out or err).strip()

    def list_devices(self, only_ready=False):
        code, out, _ = self.run(["devices"])
        devices = []
        if code == 0:
            for line in out.strip().splitlines():
                line = line.strip()
                if "\t" in line:
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        dev_id, state = parts[0], parts[1]
                        if only_ready and state != "device":
                            continue
                        devices.append({"id": dev_id, "state": state})
        return devices

    # ── 投屏 ──
    def launch_projection(self, engine_type: str = None):
        engine_type = engine_type or self.config.get("default_engine", "qtscrcpy")
        if engine_type == "scrcpy":
            exe = self.config.get("scrcpy_exe", "").strip()
            args = ["--no-audio"]
        else:
            exe = self.config.get("qtscrcpy_exe", "").strip()
            args = []
        if not exe or not Path(exe).exists():
            return False, f"未找到投屏程序：{exe or '(未配置)'}"
        try:
            exe_path = Path(exe)
            subprocess.Popen([str(exe_path)] + args, cwd=str(exe_path.parent),
                             creationflags=_NO_WINDOW)
            return True, f"已启动 {engine_type} 投屏"
        except Exception as e:
            return False, f"启动失败: {e}"

    # ── APK 安装（后台线程 + 回调）──
    def install_async(self, apk_path: str, serial: str, on_done):
        """on_done(code, out, err) 在后台线程执行完后回调"""
        timeout = int(self.config.get("install_timeout", 300))

        def _worker():
            code, out, err = self.run(
                ["-s", serial, "install", "-r", "-d", apk_path], timeout=timeout
            )
            try:
                on_done(code, out, err)
            except Exception as e:
                logger.error(f"安装回调异常: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    # ── 清空设备（清配置 + 重启）──
    def clear_device(self, serial: str, on_event=None):
        clear_cfg = self.config.get("clear_device", {})
        package = clear_cfg.get("package", "com.yarward.ym801")
        cfg_path = clear_cfg.get("config_path", "/sdcard/ym801/config")
        cfg_file = clear_cfg.get("config_file", "YM801S.xml")

        def emit(msg):
            if on_event:
                on_event(msg)

        emit(f"正在连接 {serial} ...")
        self.run(["connect", serial])

        commands = [
            f"cd {cfg_path}",
            f"rm -rf {cfg_file}",
            f"pm clear {package}",
        ]
        full_cmd = " && ".join(commands)
        try:
            result = subprocess.run(
                [str(self.adb_exe), "-s", serial, "shell", full_cmd],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=60, creationflags=_NO_WINDOW,
            )
            if result.returncode != 0:
                emit(f"⚠️ 清理配置出错: {(result.stderr or result.stdout).strip()}")
            else:
                emit("配置已清理")
        except Exception as e:
            emit(f"⚠️ 清理配置异常: {e}")

        emit("正在重启设备 ...")
        code, _, err = self.run(["-s", serial, "reboot"])
        if code == 0:
            emit("✅ 设备已重启")
            return True, "设备已重启"
        emit(f"❌ 重启失败: {err}")
        return False, err

    # ── logcat 流式输出 ──
    def logcat_stream(self, serial: str, stop_event: threading.Event):
        """生成器：逐行产出 logcat 输出；通过 stop_event 停止。"""
        self.run(["connect", serial])
        proc = subprocess.Popen(
            [str(self.adb_exe), "-s", serial, "logcat", "-v", "threadtime"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=_NO_WINDOW,
        )
        try:
            for line in iter(proc.stdout.readline, ""):
                if stop_event.is_set():
                    break
                if line:
                    yield line.rstrip("\n")
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            proc.wait()
