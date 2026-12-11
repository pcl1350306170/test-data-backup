# -*- coding: utf-8 -*-
"""
CosyVoice 批量 TTS Worker（anki_deck_builder 专用）
====================================================
必须在 CosyVoice 专用 conda 环境中运行，由 core/cosyvoice.py 拉起。
与共享版 cosyvoice_tts_worker.py 的区别：模型只加载一次，
通过 stdin/stdout JSON-lines 协议逐条合成，任务结束 EOF 退出释放内存。
共享版 worker 不受本文件影响。

协议：
  启动成功 -> stdout: {"type": "ready", "mode": "sft|instruct2|zero_shot"}
  启动失败 -> stdout: {"type": "fatal", "error": "..."} 并以非零码退出
  请求     <- stdin:  {"id": "1", "text": "...", "output": "绝对路径.wav"}
  响应     -> stdout: {"id": "1", "ok": true, "mode": "..."}
                      {"id": "1", "ok": false, "error": "..."}
  退出     <- stdin:  {"cmd": "exit"} 或 EOF

推理模式优先级（与共享版一致）：
  1. --prompt_audio + --prompt_text -> zero-shot 音色复刻
  2. --style 非空 -> instruct2 情感指令（失败降级 SFT）
  3. 默认 -> SFT 预置音色
"""
import argparse
import json
import os
import sys

# 协议专用输出通道：模型加载/推理时三方库会向 stdout 打印噪声，
# main() 里把 sys.stdout 重定向到 stderr（进日志），_emit 始终写真实 stdout
_REAL_STDOUT = sys.stdout


def _emit(obj):
    _REAL_STDOUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    _REAL_STDOUT.flush()


def _save_first_chunk(generator, output_path, sample_rate):
    """收集全部音频片段拼接保存为 wav（与共享版一致）"""
    import torch
    import torchaudio
    chunks = [chunk["tts_speech"] for chunk in generator]
    if not chunks:
        return False
    audio = chunks[0] if len(chunks) == 1 else torch.cat(chunks, dim=-1)
    torchaudio.save(output_path, audio, sample_rate)
    return True


def _load_model(model_dir):
    from cosyvoice.cli.cosyvoice import CosyVoice, CosyVoice2, CosyVoice3
    name = os.path.basename(model_dir.rstrip("/\\")).lower()
    if "cosyvoice3" in name or "fun-cosyvoice3" in name:
        return CosyVoice3(model_dir, load_jit=False, load_trt=False, fp16=False)
    if "cosyvoice2" in name or "cosyvoice-2" in name:
        return CosyVoice2(model_dir, load_jit=False, load_trt=False, fp16=False)
    return CosyVoice(model_dir)


def _prepare_prompt_audio(prompt_audio):
    """非 WAV 参考音频先转 16k 单声道 WAV（一次性），返回可用路径"""
    ext = os.path.splitext(prompt_audio)[1].lower()
    if ext == ".wav":
        return prompt_audio, None
    import subprocess
    import tempfile
    tmp_fd, tmp_wav = tempfile.mkstemp(suffix=".wav")
    os.close(tmp_fd)
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", prompt_audio,
         "-ar", "16000", "-ac", "1", "-acodec", "pcm_s16le", tmp_wav],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg 转换参考音频失败: %s" % (proc.stderr or "")[-300:])
    return tmp_wav, tmp_wav


def _load_prompt_tensor(audio_path):
    """预加载参考音频 tensor（16k），失败返回 None 走路径模式"""
    try:
        from cosyvoice.utils.file_utils import load_wav
        return load_wav(audio_path, 16000)
    except Exception:
        pass
    try:
        import torchaudio
        speech, sr = torchaudio.load(audio_path)
        if sr != 16000:
            speech = torchaudio.transforms.Resample(orig_freq=sr, new_freq=16000)(speech)
        return speech.squeeze(0)
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model_dir", required=True)
    ap.add_argument("--spk", default="中文女")
    ap.add_argument("--style", default="")
    ap.add_argument("--prompt_audio", default="")
    ap.add_argument("--prompt_text", default="")
    args = ap.parse_args()

    # 库的 print 噪声全部转入 stderr（由父进程写入 worker 日志），保证协议流纯净
    sys.stdout = sys.stderr

    style = (args.style or "").strip()
    prompt_audio = (args.prompt_audio or "").strip()
    prompt_text = (args.prompt_text or "").strip()

    try:
        cv = _load_model(args.model_dir)
    except Exception as e:
        _emit({"type": "fatal", "error": "模型加载失败: %s" % e})
        sys.exit(3)

    # 启动时一次性准备 zero-shot 素材
    mode = "sft"
    prompt_path = None
    prompt_tmp = None
    prompt_tensor = None
    if prompt_audio and prompt_text:
        if not os.path.isfile(prompt_audio):
            _emit({"type": "fatal", "error": "参考音频不存在: %s" % prompt_audio})
            sys.exit(5)
        if not hasattr(cv, "inference_zero_shot"):
            _emit({"type": "fatal", "error": "当前模型不支持 zero-shot，请用 CosyVoice2/3"})
            sys.exit(5)
        try:
            prompt_path, prompt_tmp = _prepare_prompt_audio(prompt_audio)
            prompt_tensor = _load_prompt_tensor(prompt_path)
            mode = "zero_shot"
        except Exception as e:
            _emit({"type": "fatal", "error": "参考音频准备失败: %s" % e})
            sys.exit(5)
    elif style and hasattr(cv, "inference_instruct2"):
        mode = "instruct2"

    _emit({"type": "ready", "mode": mode})

    def synth_one(text, output):
        if mode == "zero_shot":
            # 优先路径模式（与共享版 worker 一致）；部分版本把 tensor 误判为文件路径
            # （Invalid file: tensor(...)），失败后再降级 tensor 模式
            try:
                ok = _save_first_chunk(
                    cv.inference_zero_shot(text, prompt_text, prompt_path, stream=False),
                    output, cv.sample_rate)
                return ok, "zero_shot"
            except Exception as path_err:
                if prompt_tensor is None:
                    raise
                print("COSYVOICE_WARN zero_shot_path_mode_failed_trying_tensor: %s" % path_err,
                      file=sys.stderr)
                ok = _save_first_chunk(
                    cv.inference_zero_shot(text, prompt_text, prompt_tensor, stream=False),
                    output, cv.sample_rate)
                return ok, "zero_shot(tensor)"
        if mode == "instruct2":
            instruct_text = "用%s的语气说这段话。" % style
            try:
                ok = _save_first_chunk(
                    cv.inference_instruct2(text, instruct_text, args.spk, stream=False),
                    output, cv.sample_rate)
                return ok, "instruct2"
            except Exception as e:
                print("COSYVOICE_WARN instruct2_failed_fallback_sft: %s" % e, file=sys.stderr)
                ok = _save_first_chunk(
                    cv.inference_sft(text, args.spk, stream=False),
                    output, cv.sample_rate)
                return ok, "sft(fallback)"
        ok = _save_first_chunk(
            cv.inference_sft(text, args.spk, stream=False),
            output, cv.sample_rate)
        return ok, "sft"

    # 主循环：逐条读请求，单条失败不退出
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            _emit({"id": None, "ok": False, "error": "请求解析失败: %s" % e})
            continue
        if req.get("cmd") == "exit":
            break
        rid, text, output = req.get("id"), req.get("text", ""), req.get("output", "")
        if not text or not output:
            _emit({"id": rid, "ok": False, "error": "缺少 text/output"})
            continue
        try:
            ok, used = synth_one(text, output)
            if ok and os.path.isfile(output) and os.path.getsize(output) > 0:
                _emit({"id": rid, "ok": True, "mode": used})
            else:
                _emit({"id": rid, "ok": False, "error": "合成产出为空"})
        except Exception as e:
            _emit({"id": rid, "ok": False, "error": str(e)[-500:]})

    if prompt_tmp and os.path.isfile(prompt_tmp):
        try:
            os.remove(prompt_tmp)
        except Exception:
            pass


if __name__ == "__main__":
    main()
