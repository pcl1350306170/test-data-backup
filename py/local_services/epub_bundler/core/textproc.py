# -*- coding: utf-8 -*-
"""文本清洗与章节切分。

两种行级清洗：
  · strip_ads  —— 去掉盗版站广告行与纯符号分隔线（知轩藏书这类抬头）
  · normalize  —— 把被硬换行打断的同一段落重新粘回去（小说 txt 常见）

章节切分以原文章节标记为准（第X章 / 第X回 / 第X节 / 第X卷 / Chapter N），
标记数量不足时回退「按字数切片」。参考脚本「1 个 txt = 1 章 + 超大再按大小切」
的做法会让 15MB 的小说在目次里显示成几十个「书名（23）」，这里不做那种退化。
"""
import re

# 可视为段落结束的中文标点：命中即冲刷当前缓冲行
_SENT_END = "。！？；：”’》】」』…—"
# 纯符号分隔线（= - — ─ * # ~ 等重复出现）
_SEP_LINE = re.compile(r"^[=\-_*#~—─━·\s]{4,}$")
# 盗版站广告抬头特征
_AD_HINTS = ("知轩藏书", "zxcs8", "更多精校小说", "www.zxcs", "请记住本书首发域名")
# 章节标记
_CHAP_RE = re.compile(
    r"^(?:第[0-9零一二三四五六七八九十百千万两〇]{1,12}[章节回]"
    r"|第[0-9零一二三四五六七八九十百千万两〇]{1,6}卷"
    r"|[Cc]hapter\s*\d{1,4})"
)
_HEAD_MAX_LEN = 60          # 章节标题长度上限，超长视为正文
_BUF_HARD_LIMIT = 1200      # 无标点长行的兜底冲刷阈值


def is_separator(line):
    return bool(_SEP_LINE.match(line))


def is_ad_line(line):
    return any(h in line for h in _AD_HINTS)


def is_heading(line):
    """判断是否为章节标题行；候选行先按长度与标点粗筛，避免逐行跑正则。"""
    s = line.strip()
    if not s or len(s) > _HEAD_MAX_LEN:
        return False
    if s[-1] in "。，、！？":
        return False
    first = s[0]
    if first not in "第Cc":
        return False
    return bool(_CHAP_RE.match(s))


def _join_wrapped(a, b):
    """粘合硬换行：中英混排时英文单词间补空格，中文直接相连。"""
    if a and b and a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum():
        return a + " " + b
    return a + b


class ParagraphBuilder:
    """把物理行流式归一成段落列表，不整篇驻留中间态。"""

    def __init__(self, normalize=True):
        self.normalize = normalize
        self.paras = []
        self._buf = ""

    def _flush(self):
        if self._buf:
            self.paras.append(self._buf)
            self._buf = ""

    def feed(self, line):
        s = line.strip()
        if not s:
            self._flush()
            return
        if not self.normalize:
            self.paras.append(s)
            return
        self._buf = _join_wrapped(self._buf, s) if self._buf else s
        if s[-1] in _SENT_END or len(self._buf) >= _BUF_HARD_LIMIT:
            self._flush()

    def finish(self):
        self._flush()
        return self.paras


def split_book(text, book_name, cfg):
    """把一本 txt 切成章节列表：[{"title": str, "paras": [str, ...]}, ...]

    cfg 需包含：max_chapter_chars / min_chapter_marks / remove_chapter_marks /
                strip_ads / normalize_paragraphs
    """
    normalize = cfg.get("normalize_paragraphs", True)
    strip_ads = cfg.get("strip_ads", True)
    drop_marks = cfg.get("remove_chapter_marks", False)
    max_chars = max(1000, int(cfg.get("max_chapter_chars", 20000)))
    min_marks = max(1, int(cfg.get("min_chapter_marks", 3)))

    chapters = []                  # 已定稿章节
    cur_title = None
    builder = ParagraphBuilder(normalize)
    marks = 0

    def commit(title):
        paras = builder.finish()
        if paras:
            chapters.append({"title": title, "paras": paras})
        builder.paras = []
        builder._buf = ""

    for raw_line in text.splitlines():
        if strip_ads and (is_separator(raw_line) or is_ad_line(raw_line)):
            continue
        if is_heading(raw_line):
            marks += 1
            if drop_marks:
                # 清除原有标识：不建新章，标识行本身丢弃，正文并入当前章
                continue
            if builder.paras or builder._buf:
                # 首个标记之前的引言内容（书名/作者/简介）自成一章
                commit(cur_title or "%s · 简介" % book_name)
            cur_title = "%s · %s" % (book_name, raw_line.strip())
            continue
        builder.feed(raw_line)

    if cur_title is None:
        paras = builder.finish()
        if not paras:
            return []
        # 全书没有任何章节标记：按字数切分片
        return _split_by_size(paras, book_name, max_chars)

    commit(cur_title)

    if marks < min_marks:
        flat = []
        for ch in chapters:
            flat.extend(ch["paras"])
        return _split_by_size(flat, book_name, max_chars)
    return _split_long(chapters, max_chars)


def _split_long(chapters, max_chars):
    """单章超过 max_chars 时再切成（1）（2）分片，避免阅读器加载困难。"""
    out = []
    for ch in chapters:
        total = sum(len(p) for p in ch["paras"])
        if total <= max_chars:
            out.append(ch)
            continue
        piece, size, part = [], 0, 1
        for p in ch["paras"]:
            if piece and size + len(p) > max_chars:
                out.append({"title": "%s（%d）" % (ch["title"], part), "paras": piece})
                part += 1
                piece, size = [], 0
            piece.append(p)
            size += len(p)
        if piece:
            out.append({"title": "%s（%d）" % (ch["title"], part), "paras": piece})
    return out


def _split_by_size(paras, book_name, max_chars):
    """无章节标记的小说：按字数切成「书名（1）（2）」；只有一片时不加序号。"""
    out, piece, size, part = [], [], 0, 1
    for p in paras:
        if piece and size + len(p) > max_chars:
            out.append({"title": "%s（%d）" % (book_name, part), "paras": piece})
            part += 1
            piece, size = [], 0
        piece.append(p)
        size += len(p)
    if piece:
        out.append({"title": "%s（%d）" % (book_name, part), "paras": piece})
    if len(out) == 1:
        out[0]["title"] = book_name
    return out
