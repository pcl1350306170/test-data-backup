# -*- coding: utf-8 -*-
"""小鹤双拼编码表：汉字名 → 双拼码串（供 ChromeBookmarks 插件匹配用）

键位为小鹤双拼标准方案（与用户实际输入一致：有=yb 道=dk 云=yp 好=hk 双=ud）。
pypinyin 缺失时本模块整体降级（可用 has_shuangpin() 判断），不影响插件原有匹配。
"""
import os
import re

# 韵母 → 键（小鹤）
_FINAL_KEY = {
    "a": "a", "o": "o", "e": "e", "i": "i", "u": "u", "v": "v",
    "ai": "l", "ei": "w", "ui": "v", "ao": "k", "ou": "b", "iu": "q",
    "ie": "x", "ue": "t", "ve": "t", "uo": "o",
    "an": "j", "en": "f", "in": "n", "un": "p", "vn": "p",
    "ang": "h", "eng": "g", "ing": "y", "ong": "s", "iong": "s",
    "uan": "r", "er": "r", "uang": "d", "iang": "d",
    "ua": "z", "ia": "z", "iao": "c", "ian": "m", "uai": "y",
}
# 特殊声母键
_INIT_KEY = {"zh": "v", "ch": "i", "sh": "u"}
# 声母表（按长度降序做最长前缀匹配）
_INITIALS = sorted(
    ["zh", "ch", "sh"] + list("bpmfdtnlgkhjqxrzcsyw"),
    key=len, reverse=True,
)
# 零声母且按全拼原样输入的双字母音节
_ZERRO_KEEP = {"ai", "ei", "ao", "ou", "an", "en", "er"}
# y/w 开头音节去声母后的正音映射（ye→ie 打 X，wai→uai 打 Y 等）
_Y_FIX = {"e": "ie", "an": "ian", "ao": "ao", "ang": "iang",
          "ong": "iong", "in": "in", "ing": "ing"}
_W_FIX = {"a": "ua", "o": "uo", "ai": "uai", "an": "uan",
          "ang": "uang", "en": "un"}

_SYL_RE = re.compile(r"[a-zü]+")


def _norm_syl(syl: str) -> str:
    return syl.replace("ü", "v").lower()


def syllable_to_code(syl: str) -> str:
    """单个拼音音节（无声调）→ 小鹤双拼两键；无法拆分时原样返回"""
    syl = _norm_syl(syl)
    if len(syl) == 1:
        # 单字母零声母叠键：啊=aa 哦=oo 额=ee
        return syl * 2 if syl in "aoe" else syl
    if syl in _ZERRO_KEEP:
        return syl
    init = ""
    for cand in _INITIALS:
        if syl.startswith(cand):
            init = cand
            break
    if init:
        final = syl[len(init):]
        key_init = _INIT_KEY.get(init, init)
        if not final:  # 音节只有声母（罕见，如 "m" 嗯）
            return syl
        # y/w 整体音节的韵母正音
        if init == "y" and final in _Y_FIX:
            final = _Y_FIX[final]
        elif init == "w" and final in _W_FIX:
            final = _W_FIX[final]
        if final in _FINAL_KEY:
            return key_init + _FINAL_KEY[final]
        return syl
    # 零声母三字母以上：首字母 + 韵母键（昂=ah）
    if syl in _FINAL_KEY:
        return syl[0] + _FINAL_KEY[syl]
    return syl


_cache = None


def _load_pypinyin():
    global _cache
    if _cache is not None:
        return _cache
    try:
        from pypinyin import lazy_pinyin, Style
        _cache = (lazy_pinyin, Style.NORMAL)
    except Exception:
        _cache = False
    return _cache


def has_shuangpin() -> bool:
    return _load_pypinyin() is not False


def text_to_code(text: str) -> str:
    """任意名称 → 双拼码串：汉字逐字转码，字母数字原样保留小写"""
    pp = _load_pypinyin()
    if pp is False:
        return ""
    lazy_pinyin, style = pp
    out = []
    try:
        for syl in lazy_pinyin(text, style=style):
            # lazy_pinyin 原样返回非中文片段（可能多字符），逐段处理
            if _SYL_RE.fullmatch(syl.replace("ü", "v")):
                for sub in _SYL_RE.findall(syl.replace("ü", "v")):
                    out.append(syllable_to_code(sub))
            else:
                seg = syl.lower()
                out.append(re.sub(r"[a-z0-9]", lambda m: m.group(), seg))
    except Exception:
        return ""
    return "".join(out)


def is_ascii_word(q: str) -> bool:
    """查询串适合作双拼码匹配（纯字母、长度>=2）"""
    return len(q) >= 2 and q.isascii() and q.isalpha()
