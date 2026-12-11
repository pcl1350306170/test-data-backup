# -*- coding: utf-8 -*-
"""Anki 卡组生成引擎（迁移自 py/other/单词库转Anki卡组.pyw）"""
import asyncio
import base64
import json
import logging
import shutil
import tempfile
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
# 主逻辑：生成 APKG
# ==============================
def generate_apkg(json_path, apkg_name, export_dir, tts_engine, tts_config,
                  progress_callback):
    """progress_callback(current, total, word) 在后台线程中被调用"""
    cv_session = None
    try:
        # utf-8-sig 兼容 Windows 工具导出的带 BOM 文件（原 .pyw 在此会直接报错）
        with open(json_path, 'r', encoding='utf-8-sig') as f:
            words_data = json.load(f)

        deck_id = abs(hash(apkg_name)) % (10 ** 10)
        deck = genanki.Deck(deck_id, apkg_name)
        media_files = []
        temp_dir = Path(tempfile.mkdtemp())
        total = len(words_data)

        # CosyVoice：整个任务共用一个批量会话，模型只加载一次
        if tts_engine == "cosyvoice":
            cv_session = cosyvoice.BatchSession(tts_config)
            cv_session.start()
            tts_config = {**tts_config, "_cv_session": cv_session}

        for idx, item in enumerate(words_data):
            word = item.get("Word", "").strip()
            if not word:
                progress_callback(idx + 1, total, word)
                continue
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

            # 处理图片
            img_example_path = ""
            if img_example:
                img_path = Path(img_example)
                if img_path.exists():
                    img_filename = img_path.name
                    target_img_path = temp_dir / img_filename
                    shutil.copy2(img_path, target_img_path)
                    media_files.append(str(target_img_path))
                    img_example_path = f"<img src='{img_filename}'>"
                else:
                    img_example_path = img_example

            # 生成音频
            word_clean = clean_filename(word)
            audio_path = ""
            example_audio_path = ""

            # Word audio
            audio_file = temp_dir / f"{word_clean}.mp3"
            if _synthesize_one(word, tts_engine, tts_config, audio_file):
                audio_path = f"[sound:{word_clean}.mp3]"
                media_files.append(str(audio_file))
            if tts_engine == "edge":
                time.sleep(0.5)

            # Example audio
            example_file = temp_dir / f"example_{word_clean}.mp3"
            if _synthesize_one(example, tts_engine, tts_config, example_file):
                example_audio_path = f"[sound:example_{word_clean}.mp3]"
                media_files.append(str(example_file))
            if tts_engine == "edge":
                time.sleep(0.5)

            note = genanki.Note(
                model=APKG_MODEL,
                fields=[
                    word, phonetic, meaning, example, example_translator,
                    audio_path, example_audio_path, ai_help, img_example_path
                ]
            )
            deck.add_note(note)
            progress_callback(idx + 1, total, word)

        export_path = Path(export_dir)
        export_path.mkdir(parents=True, exist_ok=True)
        apkg_path = export_path / f"{apkg_name}.apkg"
        genanki.Package(deck, media_files=media_files).write_to_file(apkg_path)
        shutil.rmtree(temp_dir, ignore_errors=True)
        logger.info(f"APKG generated: {apkg_path}")
        return str(apkg_path)

    except Exception as e:
        logger.exception("APKG generation failed")
        if 'temp_dir' in locals():
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise e
    finally:
        if cv_session:
            cv_session.close()
