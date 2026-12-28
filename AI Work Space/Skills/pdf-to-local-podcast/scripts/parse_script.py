# -*- coding: utf-8 -*-
"""解析播客脚本(.md) -> 任务清单(.json)，并执行文风硬闸门检查。

播客脚本格式契约与文风规则见 ../references/script-format.md。
本脚本按契约解析，未知音色名会报错退出（避免生成时漏词）。

文风检查默认**阻断**（有 error 时 exit 1，不写 JSON）：
    - 整块回声式追问（「暗纹？」这种只复读对方两三个字 + 问号）
    - 复读式开头超密度（「暗纹？是刻在里面的花纹吗」属合格写法，但全篇限量）
    - 旁白感想句盖章（「他想，重庆真是一座特别的城市。」）
    - 讲解模板句（「因为是山城，所以……」「因为在X，所以有好多Y」）
    - 电报体碎片（「八个褶。红柱子。大轮船。」）→ 仅告警，人工判断
    - 整块纯应答词（「嗯。」「哦。」「对。」）、低于硬下限的碎块
    - 同一音色反复用同一起手词开块（「重庆，……」连说几十次）
    - 儿童台词以「≤5字短问句」开头的比例过高
    - 碎块化换时长（块均汉字数过低、短块过多、块间静音占比过高）
    - 成品时长与【目标时长】偏差超 ±10%（偏短一律改目标时长，禁止回填凑字）

用法：
    python parse_script.py 播客脚本.md [--out 任务清单.json]
    python parse_script.py 播客脚本.md --lint-only      # 只检查，不写 JSON
    python parse_script.py 播客脚本.md --lenient        # 老脚本临时放行（error 降级为 warn）
    python parse_script.py 播客脚本.md --stats          # 打印各项计数
    python parse_script.py --plan 源文.pdf              # 按源文实际汉字数推导可交付时长
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from voices import VOICE_TABLE  # noqa: E402

# 台词块行：[音色名] 台词内容
BLOCK_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(.+?)\s*$")
# 段标题：【第N段 标题】
SECTION_RE = re.compile(r"^\s*【(.*?)】\s*$")
# 信息键值行：键：值（仅头部区）
INFO_RE = re.compile(r"^\s*([^：:]{1,20})[：:]\s*(.+?)\s*$")

# ---------------------------------------------------------------- 硬闸门参数
# 儿童角色音色：回声式追问的高发人群，单独统计短问开头比例
CHILD_VOICES = {"萌萌", "雪花"}
# 语气词开头不计入回声（这些不是复读对方的词，但仍限总量）
INTERJECTIONS = set("咦啊哦哎嗯哈嘿哇呀喂唉诶")

BLOCK_MIN_CHARS = 6            # 单块汉字数硬下限
ECHO_BARE_MAX = 1              # 全篇允许的「整块只复读一个词 + ？」处数（一次性惊讶可接受）
ECHO_BARE_REMAIN_MAX = 3       # 复读词之外剩余汉字 ≤ 此值即视为「整块回声」
ECHO_PER_SECTION_MAX = 1       # 同一段允许的整块回声处数
ECHO_SOFT_MAX = 10             # 「复读开头 + 自己的猜测」全篇上限（合格写法，但不可密集）
THINK_MAX = 5                  # 全篇允许的旁白感想句次数
BECAUSE_MAX = 3                # 全篇允许的「因为是/因为在/所以有好多」讲解句次数
OH_REPLY_MAX = 5               # 全篇允许的「哦/嗯」独立应答次数
FRAG_PER_BLOCK_MIN = 3         # 单块内「1-3字短分句」达到此数才疑似电报体
FRAG_RATIO_MIN = 0.7           # 且短分句占全部分句的比例达到此值
FRAG_BLOCK_MAX_CHARS = 45      # 且该块不超过此字数（长块里的偶发短句不算）
CHILD_SHORT_Q_RATIO_MAX = 0.35  # 儿童台词「≤5字短问开头」比例硬上限
CHILD_SHORT_Q_RATIO_WARN = 0.25  # 儿童台词「≤5字短问开头」比例告警线
OPENER_REPEAT_MAX = 6          # 同一（音色 + 起手词）允许的开块次数
# 起手词白名单：节目流程性用语（每段都可能出现），不算机械重复
IGNORE_OPENERS = {
    "小朋友们", "小朋友", "哈哈", "哈哈哈", "嘿", "欸", "那么", "然后",
    "原来", "你看", "你们看", "没错", "是了", "好嘞", "走啦", "接着",
    "下一段", "接下来", "总结一下",
}
ECHO_LOOKBACK = 3              # 判断「回声」时回看几个块
ECHO_WORD_MIN, ECHO_WORD_MAX = 2, 5

# ---------------------------------------------------------------- 时长/碎块闸门
# 基数是「送去合成的字符数」（含标点、去空白），不是纯汉字数——标点会读成停顿。
# 两个已验证成品：
#   2026-10-12《清平乐·村居》 6650 字符 / 112 块 → 1455.2 秒  → 0.2121 秒/字符
#   2026-12 《北京京华》      8903 字符 / 241 块 → 1882.3 秒  → 0.2006 秒/字符
# 取两点均值 0.206，误差 ±3%。
SEC_PER_CHAR = 0.206
GAP_PER_BLOCK = 0.4
DUR_TOLERANCE = 0.10           # 成品时长与【目标时长】允许偏差 ±10%
AVG_HANZI_PER_BLOCK_MIN = 40   # 块均汉字数下限：低于此说明在用停顿和碎块换时长
SHORT_BLOCK_HANZI = 20         # 「短块」定义
SHORT_BLOCK_RATIO_MAX = 0.20   # 短块占比上限
GAP_SHARE_WARN = 0.06          # 块间静音占成品时长比例告警线
PLAN_BLOCK_AVG_HANZI = 50      # 规划阶段估算块数用的块均汉字数
PLAN_ROUND_MINUTES = 5         # 建议时长取整到 5 分钟
PLAN_MINUTES_MIN = 10          # 建议时长下限
PLAN_MINUTES_MAX = 30          # 建议时长上限（睡前场景，超过 30 分钟无意义）
# 脚本是源文的口语化改写，字符数通常少于散文原文。
# 实测 15 份「脚本字符 / 源文字符」= 0.62–1.21；干净批次（11-15）均值 0.87，
# 含灌水的老批次（01-07）脱水后约 0.69。取 0.85：宁可高估源文，让 ±10% 闸门再去收。
PLAN_SCRIPT_FACTOR = 0.85


def _hanzi(s):
    return re.findall(r"[\u4e00-\u9fff]", s)


def _norm(s):
    """去掉标点与空白，只留汉字，用于「是否复读了对方的词」比对。"""
    return "".join(_hanzi(s))


def _lead_token(text):
    """取块首个逗号/句号之前的起手词（1-5 汉字），用于「同一起手式」重复检查。"""
    m = re.match(r"^\s*([\u4e00-\u9fff]{1,5})[，,：:。]", text)
    return m.group(1) if m else None


def _target_minutes(info):
    """读脚本头部【目标时长】（兼容「30」「30分钟」「约 25 分钟」），取不到返回 None。"""
    m = re.search(r"\d+(?:\.\d+)?", str((info or {}).get("目标时长", "")))
    return float(m.group(0)) if m else None


def estimate_seconds(blocks):
    """实测口径估算成品秒数 → (秒数, 合成字符数, 汉字数, 块数)。

    字符数 = 含标点、去空白；标点在 TTS 里会读成停顿，所以按时长算要用字符数，
    按内容密度算（块均汉字、短块）才用汉字数。
    """
    chars = sum(len(re.sub(r"\s", "", b["text"])) for b in blocks)
    hanzi = sum(len(_hanzi(b["text"])) for b in blocks)
    return chars * SEC_PER_CHAR + len(blocks) * GAP_PER_BLOCK, chars, hanzi, len(blocks)


def read_source_text(path):
    """读源文全文：优先 PDF（pymupdf → pypdf），没有 PDF 库时接受 .txt/.md。"""
    try:
        import pymupdf
    except ImportError:
        pymupdf = None
    if pymupdf is not None:
        with pymupdf.open(path) as doc:
            return "".join(page.get_text() for page in doc)
    try:
        from pypdf import PdfReader
    except ImportError:
        PdfReader = None
    if PdfReader is not None:
        return "".join((pg.extract_text() or "") + "\n" for pg in PdfReader(path).pages)
    if path.lower().endswith((".txt", ".md")):
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    raise SystemExit("[ERROR] 读 PDF 需要 pymupdf 或 pypdf（pip install pymupdf）；"
                     "纯文本源请传 .txt/.md")


def plan_from_source(path):
    """脱水原则：目标时长由源文实际信息量推导，不是先定 30 分钟再往里灌水。"""
    text = read_source_text(path)
    n_src = len(re.sub(r"\s", "", text))
    n_hanzi = len(_hanzi(text))
    n_plan = int(n_src * PLAN_SCRIPT_FACTOR)
    est_blocks = max(1, int(round(n_plan / 1.15 / PLAN_BLOCK_AVG_HANZI)))
    minutes = (n_plan * SEC_PER_CHAR + est_blocks * GAP_PER_BLOCK) / 60
    # 向下取整并封顶 30：宁可短一档，也不要给作者留下「必须写够」的灌水压力
    suggested = min(PLAN_MINUTES_MAX,
                    max(PLAN_MINUTES_MIN,
                        int(minutes // PLAN_ROUND_MINUTES) * PLAN_ROUND_MINUTES))
    print("[PLAN] 源文：%d 汉字 / %d 字符（含标点，去空白）" % (n_hanzi, n_src))
    print("[PLAN] 按改写系数 %.2f 估脚本 ≈ %d 字符，预计成品 %.1f 分钟（约 %d 块）"
          % (PLAN_SCRIPT_FACTOR, n_plan, minutes, est_blocks))
    print("[PLAN] 建议脚本【目标时长】：%d 分钟（向下取整，上限 %d 分钟）"
          % (suggested, PLAN_MINUTES_MAX))
    print("[PLAN] 换算参考：每分钟 ≈ %.0f 字符 ≈ %.0f 汉字"
          % (n_plan / max(minutes, 0.1), n_plan / max(minutes, 0.1) * 0.87))
    if suggested < 30:
        print("[PLAN] 该源文撑不到 30 分钟：按 %d 分钟交付即可。"
              "禁止用感想句、复读追问或碎块回填把时长凑到 30 分钟。" % suggested)
    return n_src, suggested


LEAD_Q_RE = re.compile(r"^\s*([^，。！？、,.!?；;：：“”\s]{%d,%d})[？?]"
                       % (ECHO_WORD_MIN, ECHO_WORD_MAX))
ANY_LEAD_Q_RE = re.compile(r"^\s*([^，。！？、,.!?；;：：“”\s]{1,5})[？?]")
THINK_RE = re.compile(r"(?:他|她|小糖糖|特菲|糖糖)(?:一下子|慢慢)?想[，,]|心想|心里想")
BECAUSE_RE = re.compile(r"因为在|因为是|因为.{0,8}，所以|所以有好多")
OH_RE = re.compile(r"(?:^|[，。])\s*(?:哦|嗯)\s*(?:[，。!?？]|$)")
REPLY_ONLY_RE = re.compile(r"^(?:嗯|哦|对|是|好|真的|然后呢|为什么)[。？?！!，,]*$")
# 电报体：按句读切分后统计「1-2 字短分句」的密度
CLAUSE_SPLIT_RE = re.compile(r"[，。！？；、：:.!?]")
SHORT_CLAUSE_MAX_CHARS = 3     # 分句汉字数 ≤ 此值算「碎片」


def parse_script(md_path):
    """返回 (info_dict, blocks, warnings)。blocks 含内部字段 _section/_lineno。"""
    with open(md_path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    info = {}
    blocks = []
    warnings = []
    in_body = False
    pending_voice = None
    pending_text = []
    section = "（无段标题）"

    def flush():
        if pending_voice is not None:
            blocks.append({
                "idx": len(blocks) + 1,
                "voice": pending_voice,
                "text": "".join(pending_text),
                "_section": section,
                "_lineno": lineno,
            })

    lineno = 0
    for lineno, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        if line == "---":
            in_body = True
            continue

        # 头部区：仅记录键值信息
        if not in_body:
            m = INFO_RE.match(line)
            if m:
                info[m.group(1)] = m.group(2)
            continue

        # 注释
        if line.startswith("#"):
            continue

        # 段标题：先冲刷当前块（打断跨段同角色合并），再记录当前段
        m = SECTION_RE.match(line)
        if m:
            flush()
            pending_voice, pending_text = None, []
            section = m.group(1).strip()
            continue

        m = BLOCK_RE.match(line)
        if m:
            voice = m.group(1)
            text = m.group(2)
            if voice not in VOICE_TABLE:
                raise ValueError(
                    "第%d行：音色名「%s」不在音色表中（可用：%s）"
                    % (lineno, voice, "、".join(VOICE_TABLE.keys())))
            if pending_voice == voice:
                pending_text.append(text)
            else:
                flush()
                pending_voice = voice
                pending_text = [text]
        else:
            warnings.append("第%d行：无法识别（已跳过）：%s" % (lineno, raw[:60]))

    flush()

    if not blocks:
        hint = ""
        if "---" not in lines:
            hint = "（文件缺少 --- 分隔行：头部信息与台词块序列之间必须有 ---）"
        raise ValueError(
            "脚本中未解析到任何台词块%s，请检查标注格式（[音色名] 台词）" % hint)

    return info, blocks, warnings


def lint_script(blocks, info=None):
    """执行文风硬闸门，返回 (errors, warnings, stats)。

    errors 非空即视为不合格：默认不写 JSON、exit 1。
    info 传入脚本头部信息时会额外校验成品时长（±10%）与碎块化。
    """
    errors = []
    warnings = []

    echo_bare = []            # 整块只有「复读词 + ？」（硬伤）
    echo_soft = []            # 复读开头但后面带了自己的猜测（允许但要限量）
    short_q_child = 0         # 儿童台词中「短问开头」数
    child_blocks = 0
    think_hits = []           # (idx, voice, snippet)
    because_hits = 0
    oh_hits = 0
    tiny_hits = []
    reply_hits = []           # 整块只是一个应答词
    interj_hits = 0
    frag_hits = []            # (idx, voice, 碎片串, text) 电报体
    openers = {}

    def _echo_word(idx, text, voice):
        """块首若是「2-5 字 + ？」且该词出现在前 ECHO_LOOKBACK 块他人台词里 → 返回该词。"""
        m = LEAD_Q_RE.match(text)
        if not m:
            return None
        word = m.group(1)
        if word[0] in INTERJECTIONS and len(word) == 1:
            return None
        ctx = "".join(_norm(x["text"]) for x in
                      blocks[max(0, idx - ECHO_LOOKBACK):idx] if x["voice"] != voice)
        return word if _norm(word) and _norm(word) in ctx else None

    for i, b in enumerate(blocks):
        text = b["text"]
        voice = b["voice"]
        sec = b.get("_section", "")
        n_hanzi = len(_hanzi(text))

        # 1) 块长硬下限
        if n_hanzi < BLOCK_MIN_CHARS:
            tiny_hits.append((b["idx"], voice, text))

        # 2) 块首回声判定：分为「整块就是回声」与「回声 + 自己的猜测」
        word = _echo_word(i, text, voice)
        if word:
            rest = n_hanzi - len(_hanzi(word))
            hit = (b["idx"], voice, sec, word, text)
            if rest <= ECHO_BARE_REMAIN_MAX:
                echo_bare.append(hit)
            else:
                echo_soft.append(hit)

        # 3) 整块只是一个应答词（嗯。/哦。/对。）
        if REPLY_ONLY_RE.match(text.strip()):
            reply_hits.append((b["idx"], voice, text))
            oh_hits += 1

        # 4) 纯语气词开块（咦？/啊？）——不计回声，但控制总量
        m = LEAD_Q_RE.match(text)
        if m and m.group(1)[0] in INTERJECTIONS and len(m.group(1)) == 1:
            interj_hits += 1
        elif n_hanzi <= BLOCK_MIN_CHARS and text.rstrip().endswith(("？", "?")) \
                and not word:
            warnings.append("第%d块（%s）仅 %d 字且是问句，建议补出具体内容：%s"
                            % (b["idx"], voice, n_hanzi, text))

        # 5) 儿童角色的短问开头（不论是否复读）
        if voice in CHILD_VOICES:
            child_blocks += 1
            if ANY_LEAD_Q_RE.match(text):
                short_q_child += 1

        # 6) 旁白感想句 / 讲解模板句 / 应答词
        #    感想句不限音色：只要出现「他想，……」「小糖糖想，……」这种盖章句就算，
        #    因为这类句子本身就是叙述腔，放在任何角色的台词里都不像 spoken。
        found = list(THINK_RE.finditer(text))
        if found:
            # 同一块只算一处：一块里连写两个「他想，」属于同一盖章行为
            tm = found[0]
            think_hits.append((b["idx"], voice, sec,
                               text[max(0, tm.start()):tm.start() + 24]))
        because_hits += len(BECAUSE_RE.findall(text))
        oh_hits += len(OH_RE.findall(text))

        # 7) 起手词重复（同一音色反复用同一个词开块）
        tok = _lead_token(text)
        if tok and tok not in IGNORE_OPENERS:
            openers.setdefault((voice, tok), []).append((b["idx"], text[:26]))

        # 8) 电报体碎片：整块几乎全由「1-2 字 + 标点」的词块拼成
        #    （「凉茶，是广州人的宝贝。天气热，上火……」这类自然口语不算）
        clauses = [c for c in CLAUSE_SPLIT_RE.split(text) if _hanzi(c)]
        if clauses:
            shorts = [c for c in clauses if len(_hanzi(c)) <= SHORT_CLAUSE_MAX_CHARS]
            ratio = len(shorts) / len(clauses)
            if len(shorts) >= FRAG_PER_BLOCK_MIN and ratio >= FRAG_RATIO_MIN \
                    and n_hanzi <= FRAG_BLOCK_MAX_CHARS:
                frag_hits.append((b["idx"], voice, len(shorts),
                                  "|".join(c.strip() for c in shorts)[:28]))

    # ---- 阈值判定 ----
    # A) 整块就是回声（「暗纹？」这种）：出现即报错，全篇最多容忍 ECHO_BARE_MAX 处
    for h in echo_bare:
        errors.append("回声式追问（第%d块 %s/%s）整块只复读「%s？」，没有自己的信息：%s"
                      % (h[0], h[1], h[2], h[3], h[4][:30]))
    if len(echo_bare) > ECHO_BARE_MAX:
        errors.append("全篇「整块回声」%d 处，超过上限 %d 处" % (len(echo_bare), ECHO_BARE_MAX))
    per_sec_bare = {}
    for h in echo_bare:
        per_sec_bare[h[2]] = per_sec_bare.get(h[2], 0) + 1
    for sec, c in sorted(per_sec_bare.items(), key=lambda x: -x[1]):
        if c > ECHO_PER_SECTION_MAX:
            errors.append("同一段「%s」内整块回声 %d 次（同段上限 %d）"
                          % (sec, c, ECHO_PER_SECTION_MAX))

    # B) 复读开头但带了自己的猜测（「点心推车？是推着车卖的那种吗？」）：合格写法，只限密度
    if echo_soft:
        warnings.append("复读式开头（后接自己的猜测/追问）%d 处，上限 %d：%s"
                        % (len(echo_soft), ECHO_SOFT_MAX,
                           "、".join(h[3] for h in echo_soft[:12])))
        if len(echo_soft) > ECHO_SOFT_MAX:
            for h in echo_soft[ECHO_SOFT_MAX:]:
                errors.append("复读式开头过多（第%d块 %s/%s）「%s？」——改成不带复读的问法：%s"
                              % (h[0], h[1], h[2], h[3], h[4][:30]))

    for h in reply_hits:
        errors.append("整块只有应答词（第%d块 %s）：%s" % (h[0], h[1], h[2]))
    for h in frag_hits:
        warnings.append("电报体碎片（第%d块 %s）：%d 个 1-2 字短分句「%s」… 建议合并成正常句子"
                        % (h[0], h[1], h[2], h[3]))
    for h in tiny_hits:
        errors.append("第%d块（%s）仅 %d 字，低于 %d 字硬下限：%s"
                      % (h[0], h[1], len(_hanzi(h[2])), BLOCK_MIN_CHARS, h[2]))

    # 旁白感想句盖章：全篇允许 THINK_MAX 处（结尾一处可以），超出即逐条报错
    if len(think_hits) > THINK_MAX:
        for h in think_hits:
            errors.append("旁白感想句盖章（第%d块 %s/%s）：%s…"
                          % (h[0], h[1], h[2], h[3]))
        errors.append("全篇旁白感想句 %d 处，超过上限 %d 处" % (len(think_hits), THINK_MAX))
    elif think_hits:
        warnings.append("旁白感想句 %d 处（上限 %d）：%s"
                        % (len(think_hits), THINK_MAX,
                           "；".join(h[3] for h in think_hits)))

    if because_hits > BECAUSE_MAX:
        errors.append("讲解模板句（因为在/因为是/…，所以…/所以有好多）共 %d 处，超过上限 %d 处"
                      % (because_hits, BECAUSE_MAX))
    if oh_hits > OH_REPLY_MAX:
        errors.append("统一应答词（哦/嗯 独立成句）共 %d 处，超过上限 %d 处" % (oh_hits, OH_REPLY_MAX))
    if interj_hits > 6:
        warnings.append("语气词开头（咦？啊？哎？）%d 处，偏多" % interj_hits)

    if child_blocks:
        ratio = short_q_child / child_blocks
        if ratio > CHILD_SHORT_Q_RATIO_MAX:
            errors.append("儿童台词以「≤5字短问句」开头 %d/%d 块（%.0f%%），超过上限 %.0f%%；"
                          "把短问改成带具体猜测的长问句"
                          % (short_q_child, child_blocks, ratio * 100,
                             CHILD_SHORT_Q_RATIO_MAX * 100))
        elif ratio > CHILD_SHORT_Q_RATIO_WARN:
            warnings.append("儿童台词短问开头占比 %.0f%%（%d/%d），偏高，建议合并或改写"
                            % (ratio * 100, short_q_child, child_blocks))

    for (voice, tok), lst in sorted(openers.items(), key=lambda kv: -len(kv[1])):
        if len(lst) > OPENER_REPEAT_MAX:
            errors.append("同一音色「%s」以「%s，」开块 %d 次（上限 %d），机械起手式，"
                          "例：第%s块 %s"
                          % (voice, tok, len(lst), OPENER_REPEAT_MAX,
                             lst[0][0], lst[0][1]))

    for b in blocks:
        if len(b["text"]) > 200:
            warnings.append("第%d块（%s）%d 字，超过 200 字，建议拆块"
                            % (b["idx"], b["voice"], len(b["text"])))

    # ---- 碎块化与时长闸门（禁止用块间停顿换时长、禁止灌水凑时长）----
    est_sec, n_chars, n_hanzi, n_blocks = estimate_seconds(blocks)
    est_min = est_sec / 60
    avg_hanzi = n_hanzi / float(n_blocks)
    short_blocks = sum(1 for b in blocks if len(_hanzi(b["text"])) < SHORT_BLOCK_HANZI)
    short_ratio = short_blocks / float(n_blocks)
    gap_sec = n_blocks * GAP_PER_BLOCK
    gap_share = gap_sec / est_sec if est_sec else 0

    if avg_hanzi < AVG_HANZI_PER_BLOCK_MIN:
        errors.append("块均只有 %.1f 汉字（下限 %d），说明在用碎块和 400ms 块间静音撑时长："
                      "%d 块 / %.0f 秒纯停顿。把同一角色的连续短句合并成 40-120 汉字的整块，"
                      "而不是增加块数" % (avg_hanzi, AVG_HANZI_PER_BLOCK_MIN,
                                         n_blocks, gap_sec))
    if short_ratio > SHORT_BLOCK_RATIO_MAX:
        errors.append("不足 %d 汉字的短块占 %.0f%%（%d/%d，上限 %.0f%%）——"
                      "这些块几乎不带信息，合并进上下文或删掉"
                      % (SHORT_BLOCK_HANZI, short_ratio * 100, short_blocks, n_blocks,
                         SHORT_BLOCK_RATIO_MAX * 100))
    if gap_share > GAP_SHARE_WARN:
        warnings.append("块间静音占成品 %.1f%%（%d 块 × 0.4 秒 = %.0f 秒），偏"
                        "高会听成一段段空白" % (gap_share * 100, n_blocks, gap_sec))

    target_min = _target_minutes(info)
    if target_min:
        drift = (est_min - target_min) / target_min
        if abs(drift) > DUR_TOLERANCE:
            if drift > 0:
                errors.append("估算成品 %.1f 分钟，比目标时长 %g 分钟长 %.0f%%（超出 ±%.0f%%）。"
                              "删重复复述和感想句，不要删知识点"
                              % (est_min, target_min, drift * 100, DUR_TOLERANCE * 100))
            else:
                errors.append("估算成品 %.1f 分钟，比目标时长 %g 分钟短 %.0f%%（超出 ±%.0f%%）。"
                              "源文信息量只够 %.1f 分钟：把脚本头部【目标时长】改成 %d 后交付"
                              "（脱水交付），禁止用感想句、复读追问、碎块回填凑时长"
                              % (est_min, target_min, -drift * 100, DUR_TOLERANCE * 100,
                                 est_min, int(round(est_min))))

    stats = {
        "台词块": len(blocks),
        "字符数": n_chars,
        "汉字数": n_hanzi,
        "块均汉字": "%.1f" % avg_hanzi,
        "短块(<%d字)" % SHORT_BLOCK_HANZI: "%d/%d" % (short_blocks, n_blocks),
        "估算分钟": "%.1f" % est_min,
        "目标分钟": ("%g" % target_min) if target_min else "未填",
        "整块回声": len(echo_bare),
        "复读式开头": len(echo_soft),
        "纯应答块": len(reply_hits),
        "电报体块": len(frag_hits),
        "低于6字碎块": len(tiny_hits),
        "旁白感想句": len(think_hits),
        "讲解模板句": because_hits,
        "统一应答词": oh_hits,
        "儿童短问开头": "%d/%d" % (short_q_child, child_blocks),
        "重复起手式": len([1 for lst in openers.values() if len(lst) > OPENER_REPEAT_MAX]),
    }
    return errors, warnings, stats


def main():
    ap = argparse.ArgumentParser(description="解析播客脚本为任务清单 JSON（含文风/时长硬闸门）")
    ap.add_argument("script", nargs="?", help="播客脚本 .md 路径")
    ap.add_argument("--out", help="输出任务清单 .json 路径（默认同目录同名 .json）")
    ap.add_argument("--lint-only", action="store_true", help="只做文风检查，不写 JSON")
    ap.add_argument("--lenient", action="store_true",
                    help="临时放行：文风 error 降级为 warn（用于清洗旧脚本时的对比）")
    ap.add_argument("--stats", action="store_true", help="打印各项计数")
    ap.add_argument("--plan", metavar="源文",
                    help="按源文（PDF/.txt/.md）实际汉字数推导目标时长，不解析脚本")
    args = ap.parse_args()

    if args.plan:
        if not os.path.isfile(args.plan):
            print("[ERROR] 源文文件不存在: %s" % args.plan)
            return 1
        plan_from_source(args.plan)
        return 0 if not args.script else 0

    if not args.script:
        ap.print_usage()
        print("[ERROR] 缺少脚本路径；只想知道该做几分钟的播客，用 --plan 源文.pdf")
        return 1

    if not os.path.isfile(args.script):
        print("[ERROR] 脚本文件不存在: %s" % args.script)
        sys.exit(1)

    out_path = args.out or os.path.splitext(args.script)[0] + ".json"

    info, blocks, warnings = parse_script(args.script)
    errors, lint_warn, stats = lint_script(blocks, info)
    warnings = warnings + lint_warn

    if args.stats:
        print("[STATS] " + " | ".join("%s=%s" % (k, v) for k, v in stats.items()))

    for e in errors:
        print(("[WARN] " if args.lenient else "[FAIL] ") + e)
    for w in warnings:
        print("[WARN] %s" % w)

    total_chars = sum(len(b["text"]) for b in blocks)
    print("[CHECK] 文风检查：%d 块 / %d 汉字 / 估算 %.1f 分钟（目标 %s 分钟）→ "
          "error %d 条，warn %d 条"
          % (len(blocks), stats["汉字数"], float(stats["估算分钟"]),
             stats["目标分钟"], 0 if args.lenient else len(errors), len(warnings)))

    if args.lint_only:
        return 1 if (errors and not args.lenient) else 0

    if errors and not args.lenient:
        print("[BLOCKED] 存在 %d 条文风/时长硬闸门错误，未写出 JSON。"
              "请按 references/script-format.md 第 3 节（3.1 文风、3.2 时长与碎块）改写后重试；"
              "确需临时放行用 --lenient。" % len(errors))
        return 1

    duration_min = int(round(_target_minutes(info) or 30))
    data = {
        "book": info.get("书名", os.path.basename(args.script)),
        "duration_min": duration_min,
        "blocks": [{"idx": b["idx"], "voice": b["voice"], "text": b["text"]}
                   for b in blocks],
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print("[OK] 解析完成：共 %d 个台词块，%d 字" % (len(blocks), total_chars))
    print("[OK] 任务清单已写入: %s" % out_path)
    for b in blocks:
        print("  %03d [%s] %s" % (b["idx"], b["voice"], b["text"][:40]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
