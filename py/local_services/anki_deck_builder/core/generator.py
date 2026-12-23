# -*- coding: utf-8 -*-
"""本地大模型造句引擎（Ollama）

按主题类别调用 Ollama /api/chat 批量生成英文句子（含中文翻译、关键词），
产出句子 JSON：条目以 Sentence 为主字段，卡组生成时自动识别走句子卡模板。
"""
import json
import os
import re
from pathlib import Path

import httpx

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
LEVELS = ["初级", "中级", "高级"]
PRESET_CATEGORIES = ["职场", "家庭", "国际关系", "史诗战争"]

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


def build_prompt(category, count, level):
    """拼一个类别的造句提示词：只要求输出 JSON 数组"""
    return (
        f"请生成 {count} 个关于「{category}」主题的英文句子，难度：{level}。\n"
        "要求：\n"
        "1. 每个句子是完整、地道、对英语学习者实用的英文句子（12~25 个单词），场景与主题紧密相关；\n"
        "2. 每个句子给出对应的中文翻译；\n"
        "3. 提取句中 1~3 个值得学习的关键词或短语，用英文逗号分隔；\n"
        "4. 只输出 JSON 数组本身，不要任何解释文字或 Markdown 代码块标记，格式严格如下：\n"
        '[{"Sentence": "英文句子", "Translation": "中文翻译", "Keywords": "word1, word2"}]\n'
        f"共输出 {count} 个对象。"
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


def normalize_sentences(items, category=""):
    """规整条目：Sentence 必填、按小写去重、补默认字段"""
    result = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        sentence = str(item.get("Sentence") or item.get("sentence") or "").strip()
        if not sentence:
            continue
        key = sentence.lower()
        if key in seen:
            continue
        seen.add(key)
        translation = str(item.get("Translation") or item.get("translation") or "").strip()
        keywords = item.get("Keywords")
        if keywords is None:
            keywords = item.get("keywords") or ""
        if isinstance(keywords, list):
            keywords = ", ".join(str(k).strip() for k in keywords if str(k).strip())
        result.append({
            "Sentence": sentence,
            "Translation": translation,
            "Category": category,
            "Keywords": str(keywords).strip(),
            "AIHelp": "",
            "imgExample": "",
        })
    return result


def generate_category(host, model, category, count, level, timeout=_TIMEOUT):
    """调用 Ollama 为一个类别造句，返回规整后的句子列表（失败自动重试一次）"""
    host = (host or DEFAULT_OLLAMA_HOST).rstrip("/")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": build_prompt(category, count, level)}],
        "stream": False,
        "options": {"temperature": 0.8, "num_predict": max(1024, count * 200)},
    }
    last_err = None
    for _ in range(2):
        try:
            with httpx.Client(timeout=timeout) as client:
                r = client.post(host + "/api/chat", json=payload)
                r.raise_for_status()
                content = (r.json().get("message") or {}).get("content") or ""
            sentences = normalize_sentences(_loads_array(content), category)
            if sentences:
                return sentences
            last_err = "模型返回内容为空"
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(f"类别「{category}」造句失败：{last_err}")


def save_sentences(path, sentences):
    """utf-8 写句子 JSON（先写临时文件再替换，避免留下半截文件）"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sentences, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path
