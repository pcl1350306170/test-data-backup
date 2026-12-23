# -*- coding: utf-8 -*-
"""Anki 卡组生成引擎（迁移自 py/other/单词库转Anki卡组.pyw）"""
import asyncio
import base64
import json
import logging
import os
import shutil
import time
from pathlib import Path

import genanki

from . import cosyvoice

try:
    from gtts import gTTS
except ImportError:
    gTTS = None

try:
    import edge_tts
except ImportError:
    edge_tts = None

try:
    from google.cloud import texttospeech as google_tts
except ImportError:
    google_tts = None

try:
    import httpx
except ImportError:
    httpx = None

logger = logging.getLogger(__name__)

# ==============================
# Anki 笔记类型定义
# ==============================
MODEL_ID = 1607392319
APKG_MODEL = genanki.Model(
    MODEL_ID,
    'Vocab with Audio',
    fields=[
        {'name': 'Word'},
        {'name': 'Phonetic'},
        {'name': 'Meaning'},
        {'name': 'Example'},
        {'name': 'ExampleTranslator'},
        {'name': 'Audio'},
        {'name': 'ExampleAudio'},
        {'name': 'AIHelp'},
        {'name': 'imgExample'},
    ],
    templates=[
        {
            'name': 'Card 1',
            'qfmt': '{{Word}}<br>{{Audio}}',
            'afmt': '''{{Audio}}{{Word}}<br>{{Phonetic}}<br><br>{{Meaning}}<br><br>{{ExampleAudio}}<i>{{Example}}</i><br>{{ExampleTranslator}}<br><br>{{AIHelp}}<br><br>{{imgExample}}<br><br>''',
        },
    ],
    css='''.card {
        font-family: Arial, sans-serif;
        font-size: 20px;
        text-align: center;
        color: #333;
        background-color: #fff;
    }'''
)

# 句子卡笔记类型（句子 JSON：Sentence/Translation/Keywords/Audio/AIHelp/imgExample）
SENTENCE_MODEL_ID = 1607392320
APKG_SENTENCE_MODEL = genanki.Model(
    SENTENCE_MODEL_ID,
    'Sentence with Audio',
    fields=[
        {'name': 'Sentence'},
        {'name': 'Translation'},
        {'name': 'Keywords'},
        {'name': 'Audio'},
        {'name': 'AIHelp'},
        {'name': 'imgExample'},
    ],
    templates=[
        {
            'name': 'Card 1',
            'qfmt': '{{Sentence}}<br><br>{{Audio}}',
            'afmt': '{{Audio}}{{Sentence}}<br><br>{{Translation}}<br><br>{{Keywords}}<br><br>{{AIHelp}}<br>{{imgExample}}',
        },
    ],
    css='''.card {
        font-family: Arial, sans-serif;
        font-size: 20px;
        text-align: center;
        color: #333;
        background-color: #fff;
    }'''
)

# TTS 引擎可用性（供前端展示）
ENGINE_NAMES = ["edge", "cosyvoice", "gtts", "google_cloud", "qwen3"]


def engine_availability():
    return {
        "edge": edge_tts is not None,
        "cosyvoice": cosyvoice.availability()[0],
        "gtts": gTTS is not None,
        "google_cloud": google_tts is not None,
        "qwen3": httpx is not None,
    }


# ==============================
# 工具函数
# ==============================
def simple_meaning_fallback(word):
    return f"unknown meaning of '{word}'"


def simple_example_fallback(word, meaning):
    if "unknown" in meaning:
        return f"I need to learn the word '{word}'."
    return f"The word '{word}' means {meaning.lower()}."


def clean_filename(text):
    return "".join(c if c.isalnum() else "_" for c in text)[:30]


def example_display_text(text):
    """例句写进卡面字段：多例句换行转 <br>（Anki 按 HTML 渲染）"""
    return (text or "").replace("\r\n", "\n").replace("\n", "<br>")


def example_speech_text(text):
    """例句送 TTS：多例句换行转空格，连成一段读出来"""
    return " ".join(line.strip() for line in (text or "").splitlines() if line.strip())


def detect_deck_kind(words_data):
    """判断 JSON 走句子卡还是单词卡：有任一条目带 Sentence 字段即句子卡"""
    for item in words_data:
        if isinstance(item, dict) and (item.get("Sentence") or "").strip():
            return "sentence"
    return "word"


# ==============================
# TTS 引擎实现
# ==============================
async def synthesize_edge(text, lang, output_path):
    """使用 Edge TTS（免费），增加重试和延迟"""
    if not edge_tts:
        return False
    voice_map = {
        'en': 'en-US-JennyNeural',
        'zh': 'zh-CN-XiaoxiaoNeural',
    }
    voice = voice_map.get(lang, 'en-US-JennyNeural')
    max_retries = 3
    delay = 0.5
    for attempt in range(max_retries):
        try:
            communicate = edge_tts.Communicate(text, voice)
            await communicate.save(output_path)
            if Path(output_path).exists() and Path(output_path).stat().st_size > 0:
                logger.info(f"Edge TTS success: {output_path}")
                await asyncio.sleep(delay)
                return True
            else:
                logger.warning(f"Edge TTS returned empty file: {output_path}")
        except Exception as e:
            logger.error(f"Edge TTS attempt {attempt+1} failed: {e}")
            if attempt < max_retries - 1:
                await asyncio.sleep(delay * (attempt + 1))
                continue
    logger.error(f"Edge TTS failed after {max_retries} attempts for: {text}")
    return False


def synthesize_google_cloud(text, lang, output_path, credentials_json=None):
    """使用 Google Cloud TTS（需凭据）"""
    if not google_tts or not credentials_json:
        return False
    try:
        import os
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = credentials_json
        client = google_tts.TextToSpeechClient()
        synthesis_input = google_tts.SynthesisInput(text=text)
        voice = google_tts.VoiceSelectionParams(
            language_code="en-US" if lang == "en" else "zh-CN",
            ssml_gender=google_tts.SsmlVoiceGender.NEUTRAL
        )
        audio_config = google_tts.AudioConfig(audio_encoding=google_tts.AudioEncoding.MP3)
        response = client.synthesize_speech(
            input=synthesis_input,
            voice=voice,
            audio_config=audio_config
        )
        with open(output_path, "wb") as out:
            out.write(response.audio_content)
        logger.info(f"Google Cloud TTS success: {output_path}")
        return True
    except Exception as e:
        logger.error(f"Google Cloud TTS failed: {e}")
        return False


def synthesize_gtts(text, lang, output_path):
    """使用 gTTS（非官方，有风险）"""
    if not gTTS:
        return False
    try:
        tts = gTTS(text=text, lang=lang, slow=False)
        tts.save(output_path)
        time.sleep(1.2)
        return True
    except Exception as e:
        logger.error(f"gTTS failed: {e}")
        time.sleep(2)
        return False


def synthesize_qwen3_tts(text, lang, output_path, api_key):
    """使用 通义千问 DashScope TTS (Qwen3-TTS)"""
    if not httpx or not api_key:
        return False

    model = "cosyvoice-v1"
    voice = "longxiaochun"

    url = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/text-to-speech"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": model,
        "input": {
            "text": text
        },
        "parameters": {
            "voice": voice,
            "sample_rate": 24000,
            "format": "mp3",
            "volume": 1.0,
            "speech_rate": 1.0
        }
    }

    try:
        with httpx.Client(timeout=30) as client:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            result = response.json()
            audio_b64 = result['output']['results'][0]['audio']
            audio_data = base64.b64decode(audio_b64)
            with open(output_path, "wb") as f:
                f.write(audio_data)
            if Path(output_path).exists() and Path(output_path).stat().st_size > 0:
                logger.info(f"Qwen3 TTS success: {output_path}")
                time.sleep(0.5)  # 遵守速率限制
                return True
            else:
                logger.warning(f"Qwen3 TTS returned empty file: {output_path}")
                return False
    except Exception as e:
        logger.error(f"Qwen3 TTS failed for '{text}': {e}")
        return False


def _synthesize_one(text, tts_engine, tts_config, audio_file):
    """按引擎分发一条文本的合成，返回是否成功"""
    if tts_engine == "cosyvoice":
        session = tts_config.get("_cv_session")
        if not session:
            return False
        return cosyvoice.synthesize_to_mp3(
            session, text, audio_file, tts_config.get("speed", 1.0))
    if tts_engine == "gtts":
        return synthesize_gtts(text, 'en', str(audio_file))
    if tts_engine == "edge" and edge_tts:
        return asyncio.run(synthesize_edge(text, 'en', str(audio_file)))
    if tts_engine == "google_cloud":
        return synthesize_google_cloud(text, 'en', str(audio_file),
                                       tts_config.get("google_cred_path"))
    if tts_engine == "qwen3":
        return synthesize_qwen3_tts(text, 'en', str(audio_file),
                                    tts_config.get("qwen_api_key"))
    return False


# ==============================
# 任务：可断点续跑的 APKG 生成
# ==============================
MEDIA_DIR_NAME = "media"


def job_media_dir(job_dir):
    return Path(job_dir) / MEDIA_DIR_NAME


def save_manifest(job_dir, manifest):
    """原子写任务清单（体积很小，可频繁保存）"""
    manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = Path(job_dir) / "manifest.json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    os.replace(tmp, Path(job_dir) / "manifest.json")


def load_manifest(job_dir):
    with open(Path(job_dir) / "manifest.json", "r", encoding="utf-8") as f:
        return json.load(f)


def media_names(idx, word):
    """带序号前缀，避免清洗后同名的单词互相覆盖音频"""
    clean = clean_filename(word)
    return f"{idx:04d}_{clean}.mp3", f"{idx:04d}_example_{clean}.mp3"


def _usable(path):
    p = Path(path)
    try:
        return p.is_file() and p.stat().st_size > 0
    except OSError:
        return False


def _resolve_img_example(img_example, idx, media_dir, media_files):
    """配图字段处理：本机图片复制进卡组媒体目录，否则（网址/路径不存在）原样嵌入"""
    if not img_example:
        return ""
    img_path = Path(img_example)
    if not img_path.exists():
        return img_example
    target_img = media_dir / f"{idx:04d}_{img_path.name}"
    if not _usable(target_img):
        try:
            shutil.copy2(img_path, target_img)
        except Exception as e:
            logger.warning("复制配图失败 %s: %s", img_path, e)
    if _usable(target_img):
        media_files.append(str(target_img))
        return f"<img src='{target_img.name}'>"
    return img_example


class JobAborted(Exception):
    """致命错误（如 worker 连续失败），整个任务需要停下"""


MAX_CONSECUTIVE_FAILS = 5
# 每处理完 N 个 JSON 就重启一次 CosyVoice worker，长跑释放显存/内存
CV_RECYCLE_FILES = 3


def _start_cv_session(tts_config):
    session = cosyvoice.BatchSession(tts_config)
    session.start()
    return session


def ensure_files_meta(manifest, json_paths, apkg_names):
    """补齐每个 JSON 的元信息（状态 + 词数），只在新任务时读一次文件"""
    files = manifest.get("files") or []
    if not files:
        for i, p in enumerate(json_paths):
            try:
                with open(p, "r", encoding="utf-8-sig") as f:
                    words = len(json.load(f))
            except Exception:
                words = 0
            files.append({
                "json_path": p,
                "apkg_name": apkg_names[i] if i < len(apkg_names) else Path(p).stem,
                "status": "pending",
                "words": words,
                "done_words": 0,
                "apkg_path": None,
                "error": None,
            })
    else:
        for i, p in enumerate(json_paths):
            name = apkg_names[i] if i < len(apkg_names) else Path(p).stem
            if i < len(files):
                files[i].update({"json_path": p, "apkg_name": name})
            else:
                files.append({"json_path": p, "apkg_name": name, "status": "pending",
                              "words": 0, "done_words": 0, "apkg_path": None, "error": None})
    manifest["files"] = files
    manifest["total"] = sum(int(f.get("words") or 0) for f in files)
    return files


def run_job(job_dir, manifest, progress_callback, halt_check, log_callback=None):
    """执行/续跑一个生成任务（可含多个 JSON）

    返回 {"status": "done|paused|stopped", "apkg_paths": [...], "apkg_path": 最后一个}

    - 每个 JSON 生成一个独立 apkg，整批共用一个 CosyVoice worker（模型只加载一次）
    - 音频落在 job_dir/media/fNN/，文件存在且非空即视为完成，天然断点续跑
    - halt_check() 在每条音频合成前调用，返回 "paused"/"stopped" 则立即收尾
    - progress_callback(current, total, word, extra)，current/total 为整批词数口径
    - log_callback(msg)：逐词逐步的中文步骤日志（同时写入日志文件），可为 None
    """
    job_dir = Path(job_dir)
    params = manifest["params"]
    json_paths = params.get("json_paths") or [params["json_path"]]
    apkg_names = params.get("apkg_names") or [Path(p).stem for p in json_paths]
    export_dir = params["export_dir"]
    tts_engine = params["tts_engine"]
    tts_config = dict(params.get("tts_config") or {})

    files = ensure_files_meta(manifest, json_paths, apkg_names)
    total_all = int(manifest.get("total") or 0)
    done_before = 0
    apkg_paths = [f.get("apkg_path") for f in files]
    halted = None
    cv_session = None
    export_path = Path(export_dir)
    export_path.mkdir(parents=True, exist_ok=True)
    progress_callback(0, total_all, "", None)  # 先把总数推给前端

    def emit_log(msg):
        """步骤日志：写入日志文件（data/logs）并推送给前端日志面板"""
        logger.info(msg)
        if log_callback:
            try:
                log_callback(msg)
            except Exception:
                pass

    emit_log(f"任务开始：{len(json_paths)} 个文件，共 {total_all} 个词条，TTS 引擎：{tts_engine}")

    try:
        # CosyVoice：整批共用一个批量会话，模型只加载一次
        pending = [f for f in files if f.get("status") != "done"]
        if tts_engine == "cosyvoice" and pending:
            cv_session = _start_cv_session(tts_config)
            tts_config["_cv_session"] = cv_session

        def restart_session():
            """重建 CosyVoice worker（长跑释放内存 / 崩溃恢复）"""
            nonlocal cv_session
            if cv_session:
                try:
                    cv_session.close()
                except Exception:
                    pass
            cv_session = _start_cv_session(tts_config)
            tts_config["_cv_session"] = cv_session

        def synth(text, out):
            """合成一条；worker 意外退出时自动重启并重试一次"""
            ok = _synthesize_one(text, tts_engine, tts_config, out)
            if ok or tts_engine != "cosyvoice":
                return ok
            session = tts_config.get("_cv_session")
            if session and session.proc and session.proc.poll() is not None:
                logger.warning("CosyVoice worker 已退出，重启后重试：%s", text[:30])
                try:
                    restart_session()
                except Exception as e:
                    logger.error("重启 CosyVoice worker 失败：%s", e)
                    return False
                return _synthesize_one(text, tts_engine, tts_config, out)
            return False

        files_since_restart = 0
        for fi, (json_path, apkg_name) in enumerate(zip(json_paths, apkg_names)):
            state = files[fi]
            if state.get("status") == "done":
                emit_log(f"跳过已完成文件：{Path(json_path).name}")
                done_before += int(state.get("words") or 0)
                continue

            # 每处理 N 个文件重启一次 worker：长时间批量推理时防止内存只涨不降
            if (tts_engine == "cosyvoice" and cv_session
                    and files_since_restart >= CV_RECYCLE_FILES):
                logger.info("已处理 %d 个文件，重启 CosyVoice worker 释放内存", files_since_restart)
                restart_session()
                files_since_restart = 0

            media_dir = job_media_dir(job_dir) / f"f{fi:02d}"
            media_dir.mkdir(parents=True, exist_ok=True)
            emit_log(f"开始处理文件 {fi + 1}/{len(json_paths)}：{Path(json_path).name}"
                     f"（{state.get('words') or 0} 个词条，引擎：{tts_engine}）")
            state.update({"status": "running", "error": None})
            save_manifest(job_dir, manifest)

            try:
                with open(json_path, "r", encoding="utf-8-sig") as f:
                    words_data = json.load(f)
                file_total = len(words_data)
                if file_total != int(state.get("words") or 0):
                    total_all += file_total - int(state.get("words") or 0)
                    state["words"] = file_total

                kind = detect_deck_kind(words_data)
                emit_log(f"{Path(json_path).name}：{file_total} 个词条，"
                         f"识别为{'句子卡' if kind == 'sentence' else '单词卡'}")
                deck = genanki.Deck(abs(hash(apkg_name)) % (10 ** 10), apkg_name)
                media_files = []
                fails = 0

                for idx, item in enumerate(words_data):
                    extra = {
                        "file_index": fi,
                        "file_count": len(json_paths),
                        "file_name": Path(json_path).name,
                        "file_current": idx + 1,
                        "file_total": file_total,
                        "kind": kind,
                    }
                    if kind == "sentence":
                        sentence = (item.get("Sentence") or "").strip()
                        if not sentence:
                            progress_callback(done_before + idx + 1, total_all, "", extra)
                            continue
                        tag = f"[{idx + 1}/{file_total}] {sentence[:30]}"
                        emit_log(f"{tag}：开始处理")
                        translation = (item.get("Translation") or "").strip()
                        keywords = (item.get("Keywords") or "").strip()
                        ai_help = (item.get("AIHelp") or "").strip()
                        img_example = (item.get("imgExample") or "").strip()

                        audio_name = f"{idx:04d}_sentence.mp3"
                        audio_file = media_dir / audio_name
                        if not _usable(audio_file):
                            halted = halt_check()
                            if halted:
                                break
                            emit_log(f"{tag}：合成句子音频…")
                            ok = synth(sentence, audio_file)
                            emit_log(f"{tag}：句子音频{'完成' if ok else '合成失败'}")
                            fails = 0 if ok else fails + 1
                            if tts_engine == "edge":
                                time.sleep(0.5)
                            if fails >= MAX_CONSECUTIVE_FAILS:
                                raise JobAborted(
                                    f"连续 {fails} 条音频合成失败，已中止（详见日志，稍后点「继续」即可接着跑）")
                        else:
                            emit_log(f"{tag}：句子音频已存在，跳过")

                        audio_path = f"[sound:{audio_name}]" if _usable(audio_file) else ""
                        if _usable(audio_file):
                            media_files.append(str(audio_file))
                        img_example_path = _resolve_img_example(
                            img_example, idx, media_dir, media_files)
                        emit_log(f"{tag}：写入卡片")
                        deck.add_note(genanki.Note(
                            model=APKG_SENTENCE_MODEL,
                            fields=[sentence, translation, keywords, audio_path,
                                    ai_help, img_example_path]
                        ))
                        progress_callback(done_before + idx + 1, total_all,
                                          sentence[:40], extra)
                        continue

                    word = (item.get("Word") or "").strip()
                    if not word:
                        progress_callback(done_before + idx + 1, total_all, "", extra)
                        continue
                    tag = f"[{idx + 1}/{file_total}] {word}"
                    emit_log(f"{tag}：开始处理")
                    phonetic = item.get("Phonetic", "").strip()
                    meaning = item.get("Meaning", "").strip()
                    example = item.get("Example", "").strip()
                    example_translator = item.get("ExampleTranslator", "").strip()
                    ai_help = item.get("AIHelp", "").strip()
                    img_example = item.get("imgExample", "").strip()

                    if not meaning:
                        meaning = simple_meaning_fallback(word)
                    if not example:
                        example = simple_example_fallback(word, meaning)
                    if not example_translator:
                        example_translator = example

                    word_name, example_name = media_names(idx, word)
                    audio_file = media_dir / word_name
                    example_file = media_dir / example_name

                    # 单词音频（已存在则跳过，续跑不重复合成）
                    if not _usable(audio_file):
                        halted = halt_check()
                        if halted:
                            break
                        emit_log(f"{tag}：合成单词音频…")
                        ok = synth(word, audio_file)
                        emit_log(f"{tag}：单词音频{'完成' if ok else '合成失败'}")
                        fails = 0 if ok else fails + 1
                        if tts_engine == "edge":
                            time.sleep(0.5)
                        if fails >= MAX_CONSECUTIVE_FAILS:
                            raise JobAborted(
                                f"连续 {fails} 条音频合成失败，已中止（详见日志，稍后点「继续」即可接着跑）")
                    else:
                        emit_log(f"{tag}：单词音频已存在，跳过")

                    # 例句音频
                    if not _usable(example_file):
                        halted = halt_check()
                        if halted:
                            break
                        emit_log(f"{tag}：合成例句音频…")
                        ok = synth(example_speech_text(example), example_file)
                        emit_log(f"{tag}：例句音频{'完成' if ok else '合成失败'}")
                        fails = 0 if ok else fails + 1
                        if tts_engine == "edge":
                            time.sleep(0.5)
                        if fails >= MAX_CONSECUTIVE_FAILS:
                            raise JobAborted(
                                f"连续 {fails} 条音频合成失败，已中止（详见日志，稍后点「继续」即可接着跑）")
                    else:
                        emit_log(f"{tag}：例句音频已存在，跳过")

                    audio_path = f"[sound:{word_name}]" if _usable(audio_file) else ""
                    example_audio_path = f"[sound:{example_name}]" if _usable(example_file) else ""
                    if _usable(audio_file):
                        media_files.append(str(audio_file))
                    if _usable(example_file):
                        media_files.append(str(example_file))

                    # 配图
                    img_example_path = _resolve_img_example(
                        img_example, idx, media_dir, media_files)

                    emit_log(f"{tag}：写入卡片")
                    deck.add_note(genanki.Note(
                        model=APKG_MODEL,
                        fields=[
                            word, phonetic, meaning, example_display_text(example),
                            example_display_text(example_translator),
                            audio_path, example_audio_path, ai_help, img_example_path
                        ]
                    ))
                    progress_callback(done_before + idx + 1, total_all, word, extra)

                if halted:
                    emit_log("已按请求中断：已合成的音频全部保留，可点「继续」接着跑")
                    state.update({"status": "pending", "done_words": 0})
                    save_manifest(job_dir, manifest)
                else:
                    apkg_path = export_path / f"{apkg_name}.apkg"
                    emit_log(f"正在打包导出 APKG：{apkg_path.name}…")
                    genanki.Package(deck, media_files=media_files).write_to_file(apkg_path)
                    logger.info("APKG generated: %s", apkg_path)
                    emit_log(f"卡组已导出：{apkg_path}")
                    state.update({"status": "done", "apkg_path": str(apkg_path),
                                  "done_words": file_total})
                    apkg_paths[fi] = str(apkg_path)
                    done_before += file_total
                    files_since_restart += 1
                    save_manifest(job_dir, manifest)

            except JobAborted:
                raise
            except Exception as e:
                logger.exception("生成 %s 失败", apkg_name)
                emit_log(f"文件 {Path(json_path).name} 处理失败：{e}")
                state.update({"status": "error", "error": str(e)})
                done_before += int(state.get("words") or 0)
                save_manifest(job_dir, manifest)

            if halted:
                break

        if halted:
            manifest["status"] = halted
            save_manifest(job_dir, manifest)
            logger.info("任务 %s 已%s，已完成内容保留在 %s", manifest.get("id"), halted, job_dir)
            return {"status": halted, "apkg_paths": [p for p in apkg_paths if p],
                    "apkg_path": None, "error": None}

        written = [p for p in apkg_paths if p]
        failed = [f for f in files if f.get("status") != "done"]
        if failed:
            names = "、".join(Path(f["json_path"]).name for f in failed[:3])
            msg = f"{len(failed)} 个文件未完成：{names}（可点「继续」重试）"
            manifest["status"] = "error"
            manifest["error"] = msg
            save_manifest(job_dir, manifest)
            return {"status": "error", "apkg_paths": written,
                    "apkg_path": written[-1] if written else None, "error": msg}

        manifest["status"] = "done"
        save_manifest(job_dir, manifest)
        return {"status": "done", "apkg_paths": written,
                "apkg_path": written[-1] if written else None, "error": None}

    except JobAborted as e:
        logger.error("任务 %s 中止：%s", manifest.get("id"), e)
        emit_log(f"任务中止：{e}")
        manifest["status"] = "error"
        manifest["error"] = str(e)
        save_manifest(job_dir, manifest)
        raise
    except Exception as e:
        logger.exception("APKG generation failed")
        emit_log(f"任务出错：{e}")
        manifest["status"] = "error"
        manifest["error"] = str(e)
        save_manifest(job_dir, manifest)
        raise e
    finally:
        if cv_session:
            cv_session.close()

