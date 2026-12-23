# -*- coding: utf-8 -*-
"""CosyVoice 本地引擎接入层

- 环境配置实时共享读取 voice_tts/data/config.json（conda python/模型/仓库/参考音色目录）
- BatchSession 管理批量 worker 生命周期：模型加载一次，JSON-lines 逐条合成，用完退出
- ffmpeg 后处理：语速调整（atempo）+ WAV→MP3（逻辑迁移自 CosyVoice语音合成.py）
"""
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
BATCH_WORKER = BASE_DIR / "worker" / "cosyvoice_batch_worker.py"
SHARED_CONFIG = BASE_DIR.parent / "voice_tts" / "data" / "config.json"
WORKER_LOG = BASE_DIR / "data" / "logs" / "cosyvoice_worker.log"

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

# 与 GUI 脚本一致的选项
SPK_OPTIONS = ["中文女", "中文男", "英文女", "英文男", "日语男", "粤语女", "韩语女"]
STYLE_OPTIONS = ["", "开心", "温柔", "严肃", "活泼", "深情"]
SPEED_OPTIONS = ["0.8", "1.0", "1.2", "1.5"]
_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}

DEFAULT_PROMPT_TEXT = "清晨的风轻轻吹过山头，世间万物慢慢苏醒过来。接下来，我们就来看一看这里发生的有趣故事。"


# ── 共享环境配置 ─────────────────────────────────────

def load_shared_env():
    """实时读取 voice_tts 的环境配置，失败返回 {}"""
    try:
        with open(SHARED_CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return {
            "conda_python": cfg.get("conda_python", ""),
            "model_dir": cfg.get("model_dir", ""),
            "repo_dir": cfg.get("repo_dir", ""),
            "tts_dir": cfg.get("tts_dir", ""),
            "default_prompt_text": cfg.get("default_prompt_text") or DEFAULT_PROMPT_TEXT,
        }
    except Exception as e:
        logger.warning("读取 voice_tts 共享配置失败: %s", e)
        return {}


def availability():
    """返回 (是否可用, 不可用原因)"""
    env = load_shared_env()
    if not env:
        return False, f"无法读取 voice_tts 配置（{SHARED_CONFIG}）"
    if not env["conda_python"] or not Path(env["conda_python"]).is_file():
        return False, "conda python 不存在（voice_tts 配置）"
    if not env["model_dir"] or not Path(env["model_dir"]).is_dir():
        return False, "CosyVoice 模型目录不存在（voice_tts 配置）"
    if not env["repo_dir"] or not Path(env["repo_dir"]).is_dir():
        return False, "CosyVoice 仓库目录不存在（voice_tts 配置）"
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg 不在 PATH"
    if not BATCH_WORKER.is_file():
        return False, "批量 worker 脚本缺失"
    return True, ""


def load_prompt_texts(tts_dir):
    """读取参考音频对应文本字典（tts_dir/prompt_texts.json），失败返回 {}。

    字典键为音频文件名（或去后缀名），值为对应参考文本；
    保留键 _default 作为未登记音频的兜底文本（与 voice_tts 共享同一份字典）。
    """
    path = Path(tts_dir or "") / "prompt_texts.json"
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def prompt_text_for(audio_path, texts, default_text=""):
    """返回参考音频对应文本：按文件名/stem 查字典（忽略大小写），
    未登记时用字典 _default 或 default_text 兜底。
    """
    name = os.path.basename(str(audio_path or ""))
    stem = os.path.splitext(name)[0]
    low_name, low_stem = name.lower(), stem.lower()
    stem_match = None
    for key, val in texts.items():
        if str(key).startswith("_") or not isinstance(val, str) or not val.strip():
            continue
        low = str(key).lower()
        if low == low_name:
            return val
        if os.path.splitext(low)[0] == low_stem:
            stem_match = val
    if stem_match is not None:
        return stem_match
    fallback = texts.get("_default")
    if isinstance(fallback, str) and fallback.strip():
        return fallback
    return default_text or ""


def scan_prompt_audios():
    """扫描共享 tts_dir 下的参考音频，返回 [{name, path, text}]"""
    env = load_shared_env()
    tts_dir = Path(env.get("tts_dir") or "")
    texts = load_prompt_texts(str(tts_dir))
    default_text = env.get("default_prompt_text") or DEFAULT_PROMPT_TEXT
    result = []
    if tts_dir.is_dir():
        for f in sorted(tts_dir.iterdir()):
            if f.is_file() and f.suffix.lower() in _AUDIO_EXTS:
                result.append({"name": f.stem, "path": str(f),
                               "text": prompt_text_for(str(f), texts, default_text)})
    return result


def is_safe_prompt_path(path_str):
    """校验路径在 tts_dir 内且为音频（Windows 大小写不敏感，用 normcase）"""
    env = load_shared_env()
    tts_dir = env.get("tts_dir") or ""
    if not tts_dir or not path_str:
        return False
    p = Path(path_str)
    if p.suffix.lower() not in _AUDIO_EXTS or not p.is_file():
        return False
    return os.path.normcase(str(p.parent.resolve())) == os.path.normcase(str(Path(tts_dir).resolve()))


# ── ffmpeg 后处理（迁移自 GUI 脚本）──────────────────

def _build_atempo_filter(speed):
    """atempo 单次范围 0.5~2.0，超出则级联"""
    filters = []
    remain = float(speed)
    while remain > 2.0:
        filters.append("atempo=2.0")
        remain /= 2.0
    while remain < 0.5:
        filters.append("atempo=0.5")
        remain /= 0.5
    filters.append(f"atempo={remain:.4f}")
    return ",".join(filters)


def apply_speed(wav_path, speed):
    """ffmpeg atempo 调整语速；speed≈1.0 或失败时保持原样"""
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        return
    if abs(speed - 1.0) < 0.01 or not shutil.which("ffmpeg"):
        return
    tmp_path = str(wav_path) + ".tmp.wav"
    try:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", str(wav_path),
             "-filter:a", _build_atempo_filter(speed), tmp_path],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", creationflags=_NO_WINDOW)
        if proc.returncode == 0 and os.path.isfile(tmp_path):
            os.replace(tmp_path, wav_path)
        else:
            logger.error("ffmpeg 调速失败: %s", (proc.stderr or "")[-300:])
    finally:
        if os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def wav_to_mp3(wav_path, mp3_path):
    """ffmpeg 转 MP3，成功返回 True"""
    if not shutil.which("ffmpeg"):
        return False
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", str(wav_path),
         "-codec:a", "libmp3lame", "-qscale:a", "2", str(mp3_path)],
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", creationflags=_NO_WINDOW)
    if proc.returncode != 0 or not os.path.isfile(mp3_path):
        logger.error("ffmpeg 转 MP3 失败: %s", (proc.stderr or "")[-300:])
        return False
    return True


# ── 批量 worker 会话 ─────────────────────────────────

class BatchSession:
    """一次任务一个会话：拉起 worker → ready → 逐条 synth → close 释放内存"""

    def __init__(self, voice_cfg, ready_timeout=300):
        self.env = load_shared_env()
        self.voice_cfg = voice_cfg or {}
        self.ready_timeout = ready_timeout
        self.proc = None
        self._lines = queue.Queue()
        self._reader = None
        self._seq = 0
        self._stderr_fh = None
        self.mode = ""

    def start(self):
        ok, reason = availability()
        if not ok:
            raise RuntimeError(f"CosyVoice 不可用：{reason}")
        env = dict(os.environ)
        repo = self.env["repo_dir"]
        env["PYTHONPATH"] = os.pathsep.join(
            [repo, os.path.join(repo, "third_party", "Matcha-TTS"), env.get("PYTHONPATH", "")])
        env["PYTHONIOENCODING"] = "utf-8"

        cmd = [self.env["conda_python"], str(BATCH_WORKER),
               "--model_dir", self.env["model_dir"],
               "--spk", self.voice_cfg.get("spk") or "英文女"]
        style = (self.voice_cfg.get("style") or "").strip()
        if style:
            cmd += ["--style", style]
        prompt_audio = (self.voice_cfg.get("prompt_audio") or "").strip()
        prompt_text = (self.voice_cfg.get("prompt_text") or "").strip()
        if prompt_audio and prompt_text:
            cmd += ["--prompt_audio", prompt_audio, "--prompt_text", prompt_text]

        WORKER_LOG.parent.mkdir(parents=True, exist_ok=True)
        self._stderr_fh = open(WORKER_LOG, "a", encoding="utf-8")
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self._stderr_fh, text=True, encoding="utf-8",
            errors="replace", env=env, creationflags=_NO_WINDOW)
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()

        # 等待 ready（模型加载可能需要数十秒）；跳过库可能残留的非协议输出行
        deadline = time.monotonic() + self.ready_timeout
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                self.close()
                raise RuntimeError(f"CosyVoice 模型加载超时（>{self.ready_timeout}s），详见 {WORKER_LOG}")
            try:
                line = self._lines.get(timeout=remain)
            except queue.Empty:
                self.close()
                raise RuntimeError(f"CosyVoice 模型加载超时（>{self.ready_timeout}s），详见 {WORKER_LOG}")
            if line is None:
                self.close()
                raise RuntimeError(f"CosyVoice worker 启动即退出，详见 {WORKER_LOG}")
            try:
                msg = json.loads(line)
            except Exception:
                logger.debug("CosyVoice worker 非协议输出: %s", line[:200])
                continue
            if msg.get("type") == "fatal":
                self.close()
                raise RuntimeError(f"CosyVoice 启动失败：{msg.get('error')}")
            if msg.get("type") == "ready":
                self.mode = msg.get("mode", "")
                logger.info("CosyVoice batch worker ready, mode=%s", self.mode)
                return
            logger.debug("CosyVoice worker 未知消息: %s", line[:200])

    def _read_stdout(self):
        try:
            for line in self.proc.stdout:
                self._lines.put(line)
        except Exception:
            pass
        self._lines.put(None)  # EOF 哨兵

    def synth(self, text, out_wav, timeout=300):
        """合成一条，返回 (ok, error)"""
        if not self.proc or self.proc.poll() is not None:
            return False, "worker 进程已退出，详见 cosyvoice_worker.log"
        self._seq += 1
        rid = str(self._seq)
        req = json.dumps({"id": rid, "text": text, "output": str(out_wav)}, ensure_ascii=False)
        try:
            self.proc.stdin.write(req + "\n")
            self.proc.stdin.flush()
        except Exception as e:
            return False, f"写入 worker 失败: {e}"
        deadline = time.monotonic() + timeout
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                return False, f"单条合成超时（>{timeout}s）"
            try:
                line = self._lines.get(timeout=remain)
            except queue.Empty:
                return False, f"单条合成超时（>{timeout}s）"
            if line is None:
                return False, "worker 意外退出，详见 cosyvoice_worker.log"
            try:
                resp = json.loads(line)
            except Exception:
                logger.debug("CosyVoice worker 非协议输出: %s", line[:200])
                continue
            if resp.get("id") != rid:
                logger.debug("CosyVoice worker 不匹配响应: %s", line[:200])
                continue
            if resp.get("ok"):
                return True, ""
            return False, resp.get("error") or "未知错误"

    def close(self):
        if self.proc:
            try:
                if self.proc.poll() is None:
                    try:
                        self.proc.stdin.write('{"cmd": "exit"}\n')
                        self.proc.stdin.flush()
                        self.proc.stdin.close()
                    except Exception:
                        pass
                    try:
                        self.proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        self.proc.terminate()
                        try:
                            self.proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            self.proc.kill()
            finally:
                self.proc = None
        if self._stderr_fh:
            try:
                self._stderr_fh.close()
            except Exception:
                pass
            self._stderr_fh = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()


def synthesize_to_mp3(session, text, mp3_path, speed=1.0):
    """会话合成一条 → 调速 → 转 MP3，成功返回 True（wav 中间产物即转即删）"""
    mp3_path = Path(mp3_path)
    wav_path = mp3_path.with_suffix(".wav")
    ok, err = session.synth(text, wav_path)
    if not ok:
        logger.error("CosyVoice 合成失败 [%s]: %s", text[:30], err)
        return False
    apply_speed(wav_path, speed)
    converted = wav_to_mp3(wav_path, mp3_path)
    try:
        wav_path.unlink(missing_ok=True)
    except Exception:
        pass
    return converted
