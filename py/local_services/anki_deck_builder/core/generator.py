# -*- coding: utf-8 -*-
"""本地大模型例句引擎（Ollama）

读取通用单词 JSON，逐词调用本地大模型造英文例句（含中文翻译），
只回写每个词条的 Example / ExampleTranslator 字段，其余字段与 JSON 结构保持原样。
每个单词可造多个例句（用 \n 分隔），每个例句可由多句话组成。
"""
import json
import os
import re
from pathlib import Path

import httpx

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
LEVELS = ["初级", "中级", "高级"]
PRESET_CATEGORIES = ["职场", "家庭", "国际关系", "史诗战争"]
# 每词例句数 / 每例句句子数 取值范围
EXAMPLE_COUNT_RANGE = (1, 10)
SENTENCE_COUNT_RANGE = (1, 5)

# 单次请求超时：连接 10s，读取 600s（纯 CPU 推理较慢）
_TIMEOUT = httpx.Timeout(600, connect=10)


def check_available(host, timeout=3):
    """探测 Ollama 是否在线 → (ok, reason)"""
    host = (host or DEFAULT_OLLAMA_HOST).rstrip("/")
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(host + "/api/version")
            r.raise_for_status()
        return True, ""
    except Exception as e:
        return False, f"无法连接 Ollama（{host}）：{e.__class__.__name__}"


def list_models(host, timeout=5):
    """GET /api/tags → 已安装模型名列表"""
    host = (host or DEFAULT_OLLAMA_HOST).rstrip("/")
    with httpx.Client(timeout=timeout) as client:
        r = client.get(host + "/api/tags")
        r.raise_for_status()
        data = r.json()
    return [m.get("name") for m in data.get("models") or [] if m.get("name")]


def build_prompt(word, meaning, phonetic, example_count, sentence_count, level, themes=""):
    """拼一个单词的造句提示词：只要求输出 JSON 数组

    themes 为场景/题材提示（逗号分隔，可为空 = 不限场景）。
    """
    ctx = []
    if phonetic:
        ctx.append(f"音标：{phonetic}")
    if meaning:
        ctx.append(f"释义：{meaning}")
    ctx_text = ("\n" + "\n".join(ctx)) if ctx else ""
    themes = (themes or "").strip()
    theme_text = (
        f"场景/题材：{themes}（每个例句都应围绕这些主题场景造；主题有多个时，各例句尽量分散覆盖不同主题）\n"
        if themes else ""
    )
    return (
        f"请为英语单词 \"{word}\" 造 {example_count} 个英文例句，难度：{level}。{ctx_text}\n"
        f"{theme_text}"
        "要求：\n"
        f"1. 每个例句都必须用上该单词（可变形），且每个例句由 {sentence_count} 句话组成，语境自然连贯、对英语学习者实用；\n"
        "2. 每个例句给出对应的完整中文翻译；\n"
        "3. 只输出 JSON 数组本身，不要任何解释文字或 Markdown 代码块标记，格式严格如下：\n"
        '[{"Example": "英文例句", "ExampleTranslator": "中文翻译"}]\n'
        f"共输出 {example_count} 个对象。"
    )


def _strip_fences(text):
    """去掉 Markdown 代码围栏"""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
    return text.strip()


def _loads_array(text):
    """尽量把模型回复解析成数组；失败抛 ValueError

    容错顺序：直接解析 → 截取首尾方括号之间 → 再顺手修掉尾逗号。
    """
    text = _strip_fences(text)
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end > start:
        candidate = text[start:end + 1]
        for fixed in (candidate, re.sub(r",\s*([\]}])", r"\1", candidate)):
            try:
                data = json.loads(fixed)
                if isinstance(data, list):
                    return data
            except Exception:
                continue
    raise ValueError("模型回复中未找到合法的 JSON 数组")


def normalize_examples(items, example_count=None):
    """规整模型返回的例句条目：Example 必填、按小写去重、补空翻译"""
    result = []
    seen = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        example = str(item.get("Example") or item.get("example") or "").strip()
        if not example:
            continue
        key = example.lower()
        if key in seen:
            continue
        seen.add(key)
        translator = item.get("ExampleTranslator")
        if translator is None:
            translator = item.get("exampleTranslator")
        if translator is None:
            translator = item.get("Translation") or item.get("translation") or ""
        result.append({
            "Example": example,
            "ExampleTranslator": str(translator).strip(),
        })
    if example_count:
        result = result[:example_count]
    return result


def generate_word_examples(host, model, word, meaning="", phonetic="",
                           example_count=1, sentence_count=1, level="中级",
                           themes="", timeout=_TIMEOUT):
    """调用 Ollama 为一个单词造例句（失败自动重试一次）

    返回 {"Example": "例句1\\n例句2", "ExampleTranslator": "翻译1\\n翻译2"}，
    多例句用 \n 分隔，行序一一对应；themes 为场景/题材提示（可空）。
    """
    host = (host or DEFAULT_OLLAMA_HOST).rstrip("/")
    prompt = build_prompt(word, meaning, phonetic, example_count, sentence_count,
                          level, themes)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"temperature": 0.8,
                    "num_predict": max(512, example_count * sentence_count * 160)},
    }
    last_err = None
    for _ in range(2):
        try:
            with httpx.Client(timeout=timeout) as client:
                r = client.post(host + "/api/chat", json=payload)
                r.raise_for_status()
                content = (r.json().get("message") or {}).get("content") or ""
            pairs = normalize_examples(_loads_array(content), example_count)
            if pairs:
                return {
                    "Example": "\n".join(p["Example"] for p in pairs),
                    "ExampleTranslator": "\n".join(p["ExampleTranslator"] for p in pairs),
                }
            last_err = "模型返回内容为空"
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(f"「{word}」造例句失败：{last_err}")


def backup_file(path):
    """首次修改前把原 JSON 备份为 .bak（已有备份则不覆盖，保留最初版本）"""
    path = Path(path)
    bak = path.with_name(path.name + ".bak")
    if not bak.exists():
        bak.write_bytes(path.read_bytes())
    return bak


def detect_indent(path, default=4):
    """从原 JSON 文件第二个非空行推断缩进宽度，写回时保持原文件风格"""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
        for line in text.splitlines()[1:]:
            stripped = line.lstrip(" ")
            if stripped and stripped != line:
                return len(line) - len(stripped)
    except Exception:
        pass
    return default


def _has_bom(path):
    try:
        with open(path, "rb") as f:
            return f.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


def save_words_json(path, words, create_backup=True, indent=4):
    """原子写回单词 JSON（写前备份原文件；保持原文件缩进与 BOM 风格）"""
    path = Path(path)
    encoding = "utf-8-sig" if (path.exists() and _has_bom(path)) else "utf-8"
    if create_backup and path.exists():
        backup_file(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding=encoding) as f:
        json.dump(words, f, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)
    return path
