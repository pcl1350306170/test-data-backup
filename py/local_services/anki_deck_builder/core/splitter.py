# -*- coding: utf-8 -*-
"""英语句子拆分引擎（迁移自 py/other/Anki长句拆单词.pyw）

拆句 → 过滤（短词/过滤词/词库已有）→ 小写词条追加写回词库 JSON，
与卡组生成共用同一份词库文件格式，形成「攒词 → 出卡」流水线。
"""
import json
import re

# 默认过滤词（沿用原脚本停用词表）
DEFAULT_EXCLUDE_WORDS = [
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "is", "are", "was", "were", "be", "been", "have",
    "has", "had", "do", "does", "did", "will", "would", "could", "should",
    "may", "might", "must", "can", "this", "that", "these", "those", "i",
    "you", "he", "she", "it", "we", "they", "me", "him", "her", "us",
    "them", "my", "your", "his", "its", "our", "their", "mine", "yours",
    "hers", "ours", "theirs",
]

MIN_WORD_LEN = 3


def read_library(word_file_path):
    """读取词库 JSON（utf-8-sig 兼容带 BOM 文件），必须是数组

    完全空白的新建文件视为空词库，便于直接往新文件里攒词。
    """
    with open(word_file_path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    if not content.strip():
        return []
    data = json.loads(content)
    if not isinstance(data, list):
        raise ValueError("词库 JSON 顶层必须是数组")
    return data


def library_words(word_list):
    """词库中全部单词的小写集合"""
    return {item.get("Word", "").strip().lower()
            for item in word_list if item.get("Word", "").strip()}


def parse_exclude_text(text):
    """过滤词文本（换行或逗号分隔）→ 去重小写列表"""
    words = set()
    for part in (text or "").split(','):
        for word in part.split('\n'):
            word = word.strip().lower()
            if word:
                words.add(word)
    return sorted(words)


def split_sentence(sentence):
    """拆句为单词，按小写去重、保留首次出现顺序（跳过长度<3）"""
    seen = set()
    result = []
    for word in re.findall(r'\b[a-zA-Z]+\b', sentence):
        lower_word = word.lower()
        if lower_word not in seen and len(lower_word) >= MIN_WORD_LEN:
            seen.add(lower_word)
            result.append(word)
    return result


def merge_exclude_words(exclude_words, word_list):
    """把词库单词并入过滤词（保留原有），返回排序后的小写列表"""
    return sorted(set(exclude_words) | library_words(word_list))


def split_and_write(word_file_path, sentence, exclude_words):
    """拆分句子并写回词库，返回 {added, skipped, logs, exclude_words}

    exclude_words 为当前过滤词小写集合；写回后过滤词自动并入全部词库单词。
    """
    word_list = read_library(word_file_path)
    exclude_set = {w.strip().lower() for w in exclude_words if w.strip()}
    existing_lower = library_words(word_list)

    logs = []
    added = skipped = 0
    for word in split_sentence(sentence):
        lower_word = word.lower()
        if len(lower_word) < MIN_WORD_LEN:
            skipped += 1
            logs.append(f"跳过短单词: {word} (长度<{MIN_WORD_LEN})")
            continue
        if lower_word in exclude_set:
            skipped += 1
            logs.append(f"跳过过滤词: {word}")
            continue
        if lower_word in existing_lower:
            skipped += 1
            logs.append(f"跳过已存在单词: {word}")
            continue
        # 统一存小写形式，字段结构与原脚本一致
        word_list.append({
            "Word": lower_word,
            "Phonetic": "",
            "Meaning": "",
            "Example": "",
            "ExampleTranslator": "",
            "AIHelp": "",
            "Audio": "",
            "ExampleAudio": "",
            "imgExample": "",
        })
        existing_lower.add(lower_word)
        added += 1
        logs.append(f"添加新单词: {lower_word}")

    with open(word_file_path, "w", encoding="utf-8") as f:
        json.dump(word_list, f, ensure_ascii=False, indent=2)

    updated_exclude = merge_exclude_words(sorted(exclude_set), word_list)
    logs.append(f"拆分完成！新增: {added}, 跳过: {skipped}")
    logs.append(f"拆分后更新过滤词：总计过滤词: {len(updated_exclude)} 个")
    return {
        "added": added,
        "skipped": skipped,
        "logs": logs,
        "exclude_words": updated_exclude,
    }
