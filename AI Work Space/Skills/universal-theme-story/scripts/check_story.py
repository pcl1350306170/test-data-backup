# -*- coding: utf-8 -*-
"""故事正文文风硬闸门检查器（universal-theme-story 配套）。

对写好的故事正文（.md / .txt / .pdf）执行「19.2 反回声循环与反感想盖章」的量化红线，
出现 error 即 exit 1 —— 此时不得生成 PDF、不得交付用户，必须回到写作阶段改写。

用法：
    python check_story.py 故事.md
    python check_story.py 故事故事.pdf --stats        # PDF 会自动抽文本
    python check_story.py 故事.md --min-chars 3000 --max-chars 4000   # 短篇另设区间
    python check_story.py 故事.md --lenient           # 老稿对比：error 降级为 warn

阈值来源见 ../SKILL.md 第 19.1 / 19.2 / 27.1 节。
"""
import argparse
import os
import re
import sys

# ---------------------------------------------------------------- 阈值（与 SKILL.md 19.2⑤ 对齐）
CHARS_MIN, CHARS_MAX = 7000, 9000   # 完整故事目标区间（用户另有要求时用命令行覆盖）
THINK_MAX = 3        # 「他想，……」感想盖章句
ECHO_MAX = 1         # 「复读词 + ？」独立追问
ECHO_SOFT_MAX = 12   # 复读后接了自己内容的追问（合格写法，但不可密集）
BECAUSE_MAX = 3      # 讲解模板句
OH_MAX = 5           # 「哦/嗯」独立应答
OPENER_MAX = 6       # 同一起手词（"重庆，"）重复次数
FRAGMENT_MAX = 150   # 「1-3 汉字 + 句读」碎片绝对数（告警线）
FRAG_PER_1000_MAX = 20   # 碎片密度硬上限：每千字 ≤ 20（超即电报体不合格）
FRAG_PER_1000_WARN = 12  # 每千字超过此值即偏多
SP_PER_1000_MAX = 4  # 「主谓拆开」（风，是咸的。星罗，给他……）每千字硬上限
WIDE_EYE_MAX = 3     # 「瞪大眼」类表情套路
DUI_MAX = 5          # 「对。」连环确认

# ---------------------------------------------------------------- 正则
HANZI = r"[\u4e00-\u9fff]"
THINK_RE = re.compile(r"(?:他|她|小糖糖|特菲|糖糖|汤姆|杰瑞|小泰克)(?:一下子|慢慢|忽然|悄悄)?想[，,]|心想|心里想")
BECAUSE_RE = re.compile(r"因为在|因为是|因为%s{0,8}，所以|所以有好多" % HANZI)
OH_RE = re.compile(r"(?:^|[，。！？])\s*(?:哦|嗯)\s*(?:[，。！？…]|$)")
LEAD_Q_RE = re.compile(r"^(%s{2,5})[？?]" % HANZI)
FRAGMENT_RE = re.compile(r"(?:^|[，。！？；、、])%s{1,3}[，。！？；]" % HANZI)
QUOTE_RE = re.compile(r"[“\"「『]([^”\"」』]{1,40})[”\"」』]")
SENT_OPEN_RE = re.compile(r"(?:^|[。！？…”»])([\u4e00-\u9fff]{2,5})，")
# 主谓拆开：「风，是咸的。」「星罗，给他一件外套。」——电报体最典型的形态
SP_SPLIT_RE = re.compile(r"(?:^|[。！？，、])(%s{1,4})，(是|有|在|叫|正|提着|拿着|抱着|背着|穿着|戴着|指着|看着|听着)" % HANZI)

# 常见过渡词：后接逗号不算电报体碎片
FRAGMENT_IGNORE = {
    "远处", "近处", "前面", "后面", "两边", "门口", "结果", "然后", "忽然",
    "这时", "此时", "请问", "只有", "可是", "但是", "而且", "一起", "慢慢",
    "轻轻", "一下", "大家", "我们", "你们", "他们", "接着", "于是", "后来",
    "现在", "今天", "明天", "原来", "果然", "居然", "幸好", "到底", "反正",
    "马上", "过了一会儿", "这时候",
}

# 不计入「起手词复读」的词：主角称呼（对话里被反复呼唤是正常的）与流程性用语
OPENER_IGNORE = {
    "小糖糖", "糖糖", "汤姆", "杰瑞", "特菲", "斯派克", "小泰克", "星罗",
    "小朋友", "小朋友们", "哈哈", "哈哈哈", "那么", "然后", "原来", "你看",
    "你们看", "没错", "是了", "接下来", "这时候", "过了一会儿", "第二天",
}
# 已知灌水/套路短语（出现即计，超阈值报错）
CLICHE_PATTERNS = {
    "因为有好多": 3,
    "每一站": 1,
    "他爱每一座": 0,
    "这就是今天的": 0,
    "今天的装备小插曲": 0,
    "瞪大眼": WIDE_EYE_MAX,
    "眼睛瞪得": WIDE_EYE_MAX,
    "咽了咽口水": 2,
    "心里暖洋洋": 1,
}
ENDING_TEMPLATE_RE = re.compile(r"(梦见|睡着了|做了个梦|闭上眼睛|睡吧)")


def load_text(path):
    """读取 .md/.txt/.pdf 为纯文本。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        try:
            import pymupdf  # PyMuPDF
        except ImportError:
            try:
                import fitz as pymupdf  # type: ignore
            except ImportError:
                raise SystemExit("[ERROR] 读取 PDF 需要 PyMuPDF（pip install pymupdf），"
                                 "或先手工导出同名 .txt 再检查。")
        with pymupdf.open(path) as doc:
            return "\n".join(page.get_text() for page in doc)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _hanzi(s):
    return re.findall(HANZI, s)


def _pos_of(text, offset):
    return text.count("\n", 0, offset) + 1


def check_story(text):
    """返回 (errors, warnings, stats)。"""
    errors, warnings = [], []
    n_hanzi = len(_hanzi(text))

    # 1) 字数区间
    if n_hanzi < CHARS_MIN:
        errors.append("正文仅 %d 字，低于目标下限 %d 字（短篇请用 --min-chars 明确区间）"
                      % (n_hanzi, CHARS_MIN))
    elif n_hanzi > CHARS_MAX:
        warnings.append("正文 %d 字，超过目标上限 %d 字" % (n_hanzi, CHARS_MAX))

    # 2) 感想盖章句
    thinks = list(THINK_RE.finditer(text))
    if len(thinks) > THINK_MAX:
        for m in thinks[:12]:
            errors.append("旁白感想句盖章（第%d行）：%s…"
                          % (_pos_of(text, m.start()), text[m.start():m.start() + 26].replace("\n", " ")))
        if len(thinks) > THINK_MAX:
            errors.append("全篇感想盖章句 %d 处，超过上限 %d 处" % (len(thinks), THINK_MAX))
    elif thinks:
        warnings.append("感想盖章句 %d 处（上限 %d）" % (len(thinks), THINK_MAX))

    # 3) 讲解模板句
    because = list(BECAUSE_RE.finditer(text))
    if len(because) > BECAUSE_MAX:
        for m in because[:10]:
            errors.append("讲解模板句（第%d行）：%s…"
                          % (_pos_of(text, m.start()), text[max(0, m.start() - 6):m.start() + 26].replace("\n", " ")))
        errors.append("全篇讲解模板句 %d 处，超过上限 %d 处" % (len(because), BECAUSE_MAX))
    elif because:
        warnings.append("讲解模板句 %d 处（上限 %d）" % (len(because), BECAUSE_MAX))

    # 4) 「哦/嗯」独立应答
    oh = len(OH_RE.findall(text))
    if oh > OH_MAX:
        errors.append("「哦/嗯」独立应答 %d 处，超过上限 %d 处" % (oh, OH_MAX))

    # 5) 回声式追问：引号内「复读前文词 + ？」
    echo_bare, echo_soft = [], []
    for m in QUOTE_RE.finditer(text):
        span = m.group(1)
        if not span.rstrip().endswith(("？", "?")):
            continue
        lead = LEAD_Q_RE.match(span.strip())
        if not lead:
            continue
        word = lead.group(1)
        ctx = "".join(_hanzi(text[max(0, m.start() - 600):m.start()]))
        if word not in ctx:
            continue
        rest = len(_hanzi(span)) - len(_hanzi(word))
        (echo_bare if rest <= 3 else echo_soft).append(
            (_pos_of(text, m.start()), word, span))
    if len(echo_bare) > ECHO_MAX:
        for p, w, s in echo_bare[:12]:
            errors.append("回声式追问（第%d行）「%s？」只复读对方用词，没有自己的信息：%s"
                          % (p, w, s[:24]))
        errors.append("全篇整块回声追问 %d 处，超过上限 %d 处" % (len(echo_bare), ECHO_MAX))
    elif echo_bare:
        warnings.append("回声式追问 %d 处（上限 %d）：%s"
                        % (len(echo_bare), ECHO_MAX, "、".join(w for _, w, _ in echo_bare)))
    if len(echo_soft) > ECHO_SOFT_MAX:
        warnings.append("「复读 + 自己猜测」式追问 %d 处，偏多（上限 %d），换一批不带复读的问法"
                        % (len(echo_soft), ECHO_SOFT_MAX))

    # 6) 起手词复读
    openers = {}
    for m in SENT_OPEN_RE.finditer(text):
        tok = m.group(1)
        if tok in OPENER_IGNORE:
            continue
        openers[tok] = openers.get(tok, 0) + 1
    for tok, c in sorted(openers.items(), key=lambda kv: -kv[1]):
        if c > OPENER_MAX:
            errors.append("起手词「%s，」重复 %d 次（上限 %d 次），机械挂钩：换个说法或删掉前缀"
                          % (tok, c, OPENER_MAX))

    # 7) 电报体碎片（按千字密度判定，避免长文天然多碎片）
    raw_frags = [m.group(0).strip("，。！？；、") for m in FRAGMENT_RE.finditer(text)]
    frags = [f for f in raw_frags if f not in FRAGMENT_IGNORE]
    per1000 = len(frags) * 1000.0 / max(1, n_hanzi)
    if per1000 > FRAG_PER_1000_MAX:
        sample = "、".join(frags[:10])
        errors.append("电报体碎片 %d 处（每千字 %.1f，硬上限 %d）：「%s……」——"
                      "把 1-3 字词块连成正常句子" % (len(frags), per1000, FRAG_PER_1000_MAX, sample))
    elif len(frags) > FRAGMENT_MAX or per1000 > FRAG_PER_1000_WARN:
        warnings.append("电报体碎片 %d 处（每千字 %.1f），偏多" % (len(frags), per1000))

    sp_hits = list(SP_SPLIT_RE.finditer(text))
    sp_per1000 = len(sp_hits) * 1000.0 / max(1, n_hanzi)
    if sp_per1000 > SP_PER_1000_MAX:
        for m in sp_hits[:8]:
            errors.append("主谓拆开（第%d行）：「%s」—— 去掉主语后的逗号，连成正常句子"
                          % (_pos_of(text, m.start()), m.group(0).strip()[:20]))
        errors.append("全篇「主谓拆开」%d 处（每千字 %.1f，上限 %d）"
                      % (len(sp_hits), sp_per1000, SP_PER_1000_MAX))
    elif sp_hits:
        warnings.append("「主谓拆开」%d 处（每千字 %.1f）" % (len(sp_hits), sp_per1000))

    dlg_frag = 0
    for m in QUOTE_RE.finditer(text):
        if len(FRAGMENT_RE.findall(m.group(1))) >= 4:
            dlg_frag += 1
    if dlg_frag:
        errors.append("对话引号内出现成串碎片断句 %d 处（人不会这样说话）" % dlg_frag)

    # 8) 已知套路短语
    cliche_hits = {}
    for pat, cap in CLICHE_PATTERNS.items():
        c = text.count(pat)
        if c:
            cliche_hits[pat] = c
        if c > cap:
            errors.append("套路短语「%s」出现 %d 次（上限 %d）" % (pat, c, cap))

    # 9) 连环「对。」确认
    dui = len(re.findall(r"[“\"」][^”\"」]{0,10}对。", text)) + text.count("对。”") + text.count("对。\"")
    if dui > DUI_MAX:
        warnings.append("「对。」连环确认 %d 处，偏多（上限 %d）" % (dui, DUI_MAX))

    # 10) 结尾模板
    tail = text[-400:]
    if ENDING_TEMPLATE_RE.search(tail):
        warnings.append("结尾出现「做梦/睡着」类收束，确认没有和上一篇重复（见 19.1⑤）")

    stats = {
        "中文字数": n_hanzi,
        "感想盖章句": len(thinks),
        "讲解模板句": len(because),
        "哦嗯独立应答": oh,
        "整块回声追问": len(echo_bare),
        "复读式追问": len(echo_soft),
        "起手词重复项": len([1 for c in openers.values() if c > OPENER_MAX]),
        "电报体碎片": "%d(每千字%.1f)" % (len(frags), per1000),
        "主谓拆开": "%d(每千字%.1f)" % (len(sp_hits), sp_per1000),
        "套路短语": sum(cliche_hits.values()),
    }
    return errors, warnings, stats


def main():
    global CHARS_MIN, CHARS_MAX
    ap = argparse.ArgumentParser(description="故事正文文风硬闸门（不过即 exit 1）")
    ap.add_argument("story", help="故事正文 .md / .txt / .pdf")
    ap.add_argument("--min-chars", type=int, default=CHARS_MIN, help="字数下限（默认 %d）" % CHARS_MIN)
    ap.add_argument("--max-chars", type=int, default=CHARS_MAX, help="字数上限（默认 %d）" % CHARS_MAX)
    ap.add_argument("--stats", action="store_true", help="打印各项计数")
    ap.add_argument("--lenient", action="store_true", help="老稿对比：error 降级为 warn")
    args = ap.parse_args()

    if not os.path.isfile(args.story):
        print("[ERROR] 文件不存在: %s" % args.story)
        return 1

    CHARS_MIN, CHARS_MAX = args.min_chars, args.max_chars

    text = load_text(args.story)
    errors, warnings, stats = check_story(text)

    if args.stats:
        print("[STATS] " + " | ".join("%s=%s" % (k, v) for k, v in stats.items()))
    for e in errors:
        print(("[WARN] " if args.lenient else "[FAIL] ") + e)
    for w in warnings:
        print("[WARN] %s" % w)
    print("[CHECK] 字数 %d → error %d 条，warn %d 条"
          % (stats["中文字数"], 0 if args.lenient else len(errors), len(warnings)))
    if errors and not args.lenient:
        print("[BLOCKED] 文风硬闸门未通过，禁止交付/生成 PDF。按 SKILL.md 19.2 改写后重跑。")
        return 1
    print("[OK] 文风硬闸门通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
