# -*- coding: utf-8 -*-
"""编码探测与文本读取。

这批语料实测是混合编码（gb18030 423 / utf-8 172 / utf-16 9 / utf-8-sig 3），
参考脚本的「utf-8 -> gbk -> chardet」链路会把带 BOM 的 utf-16 读成乱码，
因此这里改为 BOM 优先 + 增量解码试错（避免样本被多字节字符截断误判），
最后才退回 chardet 兜底。
"""
import codecs
from pathlib import Path

# BOM 判定必须按长前缀优先：utf-32 的 BOM 以 utf-16 的 BOM 开头
_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

_CANDIDATES = ("utf-8", "gb18030", "big5-hkscs")
_SAMPLE = 512 * 1024


def detect_encoding(path):
    """返回最可能的编码名；判不出时退回 utf-8。"""
    with open(path, "rb") as f:
        raw = f.read(_SAMPLE)

    for bom, enc in _BOMS:
        if raw.startswith(bom):
            return enc

    for enc in _CANDIDATES:
        dec = codecs.getincrementaldecoder(enc)(errors="strict")
        try:
            dec.decode(raw, final=False)      # final=False：容忍样本尾部被截断
            return enc
        except UnicodeDecodeError:
            continue

    try:
        import chardet
        with open(path, "rb") as f:
            head = f.read(1024 * 1024)
        guessed = (chardet.detect(head) or {}).get("encoding")
        if guessed:
            return guessed
    except Exception:
        pass
    return "utf-8"


def read_text(path):
    """读取文本，返回 (text, encoding)。解码失败时降级 replace 并标注。"""
    p = Path(path)
    enc = detect_encoding(p)
    try:
        return p.read_text(encoding=enc), enc
    except (UnicodeDecodeError, LookupError):
        return p.read_text(encoding=enc, errors="replace"), enc + "?"
