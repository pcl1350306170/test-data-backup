# -*- coding: utf-8 -*-
"""TXT 文本替换与清洗——移植自 py/book/txt文本替换.py。

替换规则来源：
  · JSON 映射文件（默认 py/book/json/novelMapping.json，{旧: 新}）
  · MySQL 视图 v_pornographic_novel_replacement_string（连接配置 py/json/DB_CONFIG.json）
合并时数据库规则覆盖同键 JSON；所有规则按 key 长度降序一次正则替换。

清洗顺序与脚本一致（每一步可选）：
  清理章节标题 → 清除空换行 → 修复非正常换行 → 清除重复行 → 过滤括号行
  → 删除所有空格 → 过滤文本间非正常空格 → 替换词表
"""
import json
import re
from pathlib import Path

from . import config as cfg_mod

_PREVIEW_LIMIT = 20

# 与脚本一致：删除包含「第N章 / 第N节 / 第N.」的整行（只认阿拉伯数字）
_CHAPTER_RE = re.compile(r"^.*第\d+[章\.点节].*$")
_INDENT_RE = re.compile(r"^(\s*)")

_BRACKET_PAIRS = {
    "(": ")", "[": "]", "{": "}",
    "（": "）", "【": "】", "《": "》",
    "「": "」", "『": "』",
}

_END_PUNCT = set(
    "。，、；：？！…—～·《》〈〉「」『』【】（）〔〕"   # 中文标点
    ".,;:?!()[]{}<>-_~"                              # 英文标点
    "\"'"                                            # 英文引号
    "\u201c\u201d\u2018\u2019"                      # 中文弯引号 “” ‘’
)

# (配置键, 中文名)，顺序即脚本执行顺序
CLEAN_STEPS = (
    ("clean_chapter_titles", "清理章节标题"),
    ("remove_empty_lines", "清除空换行"),
    ("fix_abnormal_line_breaks", "修复非正常换行"),
    ("remove_duplicate_lines", "清除重复行"),
    ("filter_bracket_lines", "过滤括号行"),
    ("replace_spaces", "删除所有空格"),
    ("filter_abnormal_spaces", "过滤非正常空格"),
)

_STAT_FMT = (
    ("replace", "替换 %d 处"),
    ("chapter_lines", "删章节标题行 %d"),
    ("empty_lines", "删空行 %d"),
    ("merged_breaks", "合并换行 %d"),
    ("duplicate_lines", "删重复行 %d"),
    ("bracket_lines", "删括号行 %d"),
    ("spaces", "删空格 %d"),
    ("abnormal_spaces", "删非正常空格 %d"),
)


# ── 规则加载 ──

def load_json_rules(path):
    """读取 {旧: 新} JSON 映射；格式错误抛异常。"""
    with open(Path(path), "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("JSON 规则必须是 {旧: 新} 对象")
    rules = {}
    for old, new in data.items():
        key = str(old)
        if not key:
            continue
        rules[key] = "" if new is None else str(new)
    return rules


def load_db_config(path):
    with open(Path(path), "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("DB 配置格式错误")
    return cfg


def load_db_rules(path):
    """读取数据库替换规则；连接/查询失败抛异常，由调用方决定降级。"""
    db = load_db_config(path)
    try:
        import pymysql
    except ImportError as e:
        raise RuntimeError("缺少 pymysql，请 pip install pymysql") from e
    conn = pymysql.connect(
        host=db["host"], port=int(db.get("port", 3306)),
        user=db["user"], password=db["password"],
        database=db["database"], charset=db.get("charset", "utf8mb4"),
        connect_timeout=5, read_timeout=20,
    )
    try:
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT `old`, `new` FROM v_pornographic_novel_replacement_string")
            rows = cursor.fetchall()
        finally:
            cursor.close()
    finally:
        conn.close()
    rules = {}
    for old, new in rows:
        if old is None:
            continue
        key = str(old)
        if not key:
            continue
        rules[key] = "" if new is None else str(new)
    return rules


def compile_rules(rules):
    """编译为单条交替正则（key 长的在前，避免部分匹配）；无规则返回 None。"""
    keys = [k for k in (rules or {}) if k]
    if not keys:
        return None
    keys.sort(key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(k) for k in keys))
    mapping = {k: rules[k] for k in keys}
    return pattern, mapping


def build_rules(params, log):
    """按开关加载 JSON / DB 规则并合并（DB 覆盖同键 JSON），返回 (compiled, 条数)。"""
    rules = {}
    if params.get("use_json_rules"):
        path = (params.get("json_rules_path") or "").strip() or cfg_mod.DEFAULT_JSON_RULES_PATH
        try:
            jr = load_json_rules(path)
            rules.update(jr)
            log("JSON 替换规则：%s（%d 条）" % (path, len(jr)))
        except Exception as e:
            log("[警告] JSON 替换规则加载失败（已跳过）：%s（%s）" % (path, e))
    if params.get("use_db_rules"):
        path = (params.get("db_config_path") or "").strip() or cfg_mod.DEFAULT_DB_CONFIG_PATH
        try:
            dr = load_db_rules(path)
            rules.update(dr)
            log("数据库替换规则：%s 视图 v_pornographic_novel_replacement_string（%d 条）"
                % (path, len(dr)))
        except Exception as e:
            fallback = "，仅使用 JSON 规则" if rules else "，不做替换"
            log("[警告] 数据库替换规则加载失败（已降级%s）：%s" % (fallback, e))
    if rules:
        log("替换规则合计 %d 条（同键时数据库覆盖 JSON）" % len(rules))
    return compile_rules(rules), len(rules)


def probe_rules(params):
    """页面「预览替换规则」：分别返回 JSON / DB 的条数与前 20 条（不暴露 DB 密码）。"""
    out = {"json": {"enabled": False}, "db": {"enabled": False}, "total": 0}
    merged = {}
    if params.get("use_json_rules"):
        path = (params.get("json_rules_path") or "").strip() or cfg_mod.DEFAULT_JSON_RULES_PATH
        info = {"enabled": True, "path": path, "ok": False, "count": 0, "preview": [], "error": ""}
        try:
            rules = load_json_rules(path)
            merged.update(rules)
            info.update({"ok": True, "count": len(rules),
                         "preview": [[k, v] for k, v in list(rules.items())[:_PREVIEW_LIMIT]]})
        except Exception as e:
            info["error"] = str(e)
        out["json"] = info
    if params.get("use_db_rules"):
        path = (params.get("db_config_path") or "").strip() or cfg_mod.DEFAULT_DB_CONFIG_PATH
        info = {"enabled": True, "path": path, "ok": False, "count": 0, "preview": [], "error": ""}
        try:
            rules = load_db_rules(path)
            merged.update(rules)
            info.update({"ok": True, "count": len(rules),
                         "preview": [[k, v] for k, v in list(rules.items())[:_PREVIEW_LIMIT]]})
        except Exception as e:
            info["error"] = str(e)
        out["db"] = info
    out["total"] = len(merged)
    return out


# ── 各项清洗（算法与 txt文本替换.py 一致） ──

def clean_chapter_lines(content):
    out, removed = [], 0
    for line in content.split("\n"):
        if _CHAPTER_RE.match(line.strip()):
            removed += 1
        else:
            out.append(line)
    return "\n".join(out), removed


def remove_empty_lines(content):
    lines = content.split("\n")
    kept = [ln for ln in lines if ln.strip()]
    return "\n".join(kept), len(lines) - len(kept)


def remove_duplicate_lines(content):
    seen = set()
    out = []
    removed = 0
    for line in content.split("\n"):
        s = line.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(line)
        elif not s:
            out.append(line)
        else:
            removed += 1
    return "\n".join(out), removed


def filter_bracket_lines(content):
    out = []
    removed = 0
    for line in content.split("\n"):
        s = line.strip()
        if s and any(len(s) >= 2 and s.startswith(a) and s.endswith(b)
                     for a, b in _BRACKET_PAIRS.items()):
            removed += 1
        else:
            out.append(line)
    return "\n".join(out), removed


def replace_spaces(content):
    n = content.count(" ")
    return content.replace(" ", ""), n


def filter_abnormal_spaces(content):
    removed = 0
    out = []
    for line in content.split("\n"):
        m = _INDENT_RE.match(line)
        indent = m.group(1) if m else ""
        rest = line[len(indent):]
        removed += rest.count(" ")
        out.append(indent + rest.replace(" ", ""))
    return "\n".join(out), removed


def fix_abnormal_line_breaks(content):
    merged = []
    count = 0
    for line in content.split("\n"):
        if not line.strip():
            merged.append(line)
            continue
        if not merged:
            merged.append(line)
            continue
        prev = merged[-1].rstrip()
        if not prev:
            merged.append(line)
            continue
        if prev[-1] in _END_PUNCT:
            merged.append(line)
        else:
            merged[-1] = prev + line.lstrip()
            count += 1
    return "\n".join(merged), count


def replace_text(content, compiled):
    if not compiled:
        return content, 0
    pattern, mapping = compiled
    count = 0

    def _sub(match):
        nonlocal count
        count += 1
        return mapping[match.group(0)]

    return pattern.sub(_sub, content), count


# ── 组合入口 ──

def process_text(content, params, compiled, on_log=None):
    """按脚本顺序执行清洗与替换；返回 (新文本, stats)。"""
    stats = {}
    emit = on_log or (lambda _s: None)
    content = content.replace("\r\n", "\n").replace("\r", "\n")

    if params.get("clean_chapter_titles"):
        content, n = clean_chapter_lines(content)
        stats["chapter_lines"] = n
        if n:
            emit("  - 共删除 %d 行章节标题" % n)
    if params.get("remove_empty_lines"):
        content, n = remove_empty_lines(content)
        stats["empty_lines"] = n
        if n:
            emit("  - 共删除 %d 个空行" % n)
    if params.get("fix_abnormal_line_breaks"):
        content, n = fix_abnormal_line_breaks(content)
        stats["merged_breaks"] = n
        if n:
            emit("  - 共合并 %d 处非正常换行" % n)
    if params.get("remove_duplicate_lines"):
        content, n = remove_duplicate_lines(content)
        stats["duplicate_lines"] = n
        if n:
            emit("  - 共删除 %d 个重复行" % n)
    if params.get("filter_bracket_lines"):
        content, n = filter_bracket_lines(content)
        stats["bracket_lines"] = n
        if n:
            emit("  - 共删除 %d 个括号行" % n)
    if params.get("replace_spaces"):
        content, n = replace_spaces(content)
        stats["spaces"] = n
        if n:
            emit("  - 已删除所有空格（共 %d 个）" % n)
    if params.get("filter_abnormal_spaces"):
        content, n = filter_abnormal_spaces(content)
        stats["abnormal_spaces"] = n
        if n:
            emit("  - 已过滤非正常空格（共 %d 个）" % n)

    content, n = replace_text(content, compiled)
    stats["replace"] = n
    return content, stats


def format_stats(stats):
    parts = [fmt % stats[k] for k, fmt in _STAT_FMT if stats.get(k)]
    return "，".join(parts) if parts else "无改动"


def has_clean_steps(params):
    return any(bool(params.get(flag)) for flag, _ in CLEAN_STEPS)


def enabled_clean_summary(params):
    names = [label for flag, label in CLEAN_STEPS if params.get(flag)]
    return "、".join(names) if names else "无"
