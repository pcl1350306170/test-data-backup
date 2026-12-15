/* 电子书工具箱（EPUB 合并 / TXT 替换 / TXT 合并 / EPUB 拆分 / EPUB 插图片 / EPUB 替换 / 图片转电子书）— 前端逻辑 */

const $ = (id) => document.getElementById(id);

const FIELDS = {
    txt_dir: "txtDir",
    image_dir: "imgDir",
    out_dir: "outDir",
    group_size: "groupSize",
    images_per_book: "perBook",
    cover_min_short: "coverMin",
    max_chapter_chars: "maxChars",
    sep: "sep",
    author: "author",
    epub_filename: "epubFilename",
    random_illu_count: "randCount",
    json_rules_path: "jsonRulesPath",
    db_config_path: "dbConfigPath",
    clean_out_dir: "cleanOutDir",
    merge_out_dir: "mergeOutDir",
    merge_filename: "mergeFilename",
    split_epub_path: "splitEpubPath",
    split_out_dir: "splitOutDir",
    split_target_mb: "splitTargetMb",
    split_count: "splitCount",
    insert_epub_path: "insertEpubPath",
    insert_img_dir: "insertImgDir",
    insert_out_dir: "insertOutDir",
    epub_replace_path: "epubReplacePath",
    epub_replace_cover: "epubReplaceCover",
    epub_replace_out_dir: "epubReplaceOutDir",
    img2book_dir: "img2bookDir",
    img2book_out_dir: "img2bookOutDir",
    img2book_name: "img2bookName",
};

const CHECKS = {
    strip_ads: "chkStripAds",
    normalize_paragraphs: "chkNormalize",
    remove_chapter_marks: "chkRemoveMarks",
    overwrite: "chkOverwrite",
    avoid_used: "chkAvoidUsed",
    avoid_used_in_task: "chkAvoidTask",
    delete_source: "chkDeleteSource",
    text_clean_enabled: "chkTextClean",
    use_json_rules: "chkUseJson",
    use_db_rules: "chkUseDb",
    clean_chapter_titles: "chkCleanChapters",
    remove_empty_lines: "chkRemoveEmpty",
    remove_duplicate_lines: "chkRemoveDuplicates",
    filter_bracket_lines: "chkFilterBrackets",
    replace_spaces: "chkReplaceSpaces",
    filter_abnormal_spaces: "chkFilterSpaces",
    fix_abnormal_line_breaks: "chkFixBreaks",
    merge_with_chapters: "chkMergeChapters",
};

let pollTimer = null;
let logCursor = 0;

/* 选中状态（均保持用户点击顺序） */
let txtFiles = [];        // [{name, bytes}]
let selectedTxts = [];    // 勾选的 txt 文件名（按勾选/拖拽后的顺序）
let dragTxtName = null;   // 正在拖拽排序的 txt 文件名
let coverSel = [];        // 手选封面图文件名
let illuSel = [];         // 手选插图池文件名
let imgItems = [];        // 当前页图片
let imgOffset = 0;
let lastTaskState = "idle";
let activeTab = "epub";
const IMG_LIMIT = 48;

const TAB_META = {
    epub: {
        title: "📚 电子书工具箱",
        subtitle: "自动按每组 N 个分本，或手动勾选几个 txt 合为一本；封面与插图可随机可手选，并记录图片使用情况",
        auto: "自动分组（按每组 N 个分本）",
        manual: "手动勾选（所选合为一本）",
        scan: "扫描并预览分组",
    },
    replace: {
        title: "📝 TXT 文档替换",
        subtitle: "按 JSON / 数据库词表替换敏感词，并按脚本顺序执行 7 项文本清洗；输出统一 UTF-8，可原地覆盖或导出到指定目录",
        auto: "自动处理（TXT 目录下全部 txt）",
        manual: "手动勾选（只处理勾选的 txt）",
        scan: "扫描 TXT 目录",
    },
    merge: {
        title: "📄 TXT 文档合并",
        subtitle: "把多个 TXT 按顺序合并成一个 TXT：每个文件作为一章（第0001章 文件名），统一输出 UTF-8",
        auto: "自动处理（TXT 目录下全部 txt，按文件名排序）",
        manual: "手动勾选（按勾选顺序合并）",
        scan: "扫描 TXT 目录",
    },
    split: {
        title: "✂️ EPUB 拆分",
        subtitle: "按目标大小（推荐漫画）或按 HTML 数量拆成多个「原文件名_序号.epub」，自动裁剪 OPF / NCX / 目录页死链",
    },
    insert: {
        title: "🖼️ EPUB 插图片",
        subtitle: "给已有 EPUB 逐章合并未以标点结尾的段落，并随机插入图片；输出「原文件名_插图.epub」，不改源文件",
    },
    epub_replace: {
        title: "🔤 EPUB 替换封面 / 关键字",
        subtitle: "用与 TXT 替换共用的 JSON / 数据库词表替换 EPUB 内部文本，可同时替换封面，输出「原文件名_modified.epub」",
    },
    img2book: {
        title: "🧩 图片转 EPUB / PDF",
        subtitle: "图片根目录下每个子目录作为一章（图片自然排序），生成 EPUB 或 PDF；总大小超过 300MB 自动按章节拆分",
    },
};

const TAB_SLOTS = {
    epub: { panel: "tabEpub", select: "epubSelectSlot", result: "epubExecSlot" },
    replace: { panel: "tabReplace", select: "replaceSelectSlot", rules: "replaceRulesSlot", result: "replaceExecSlot" },
    merge: { panel: "tabMerge", select: "mergeSelectSlot", result: "mergeResultSlot" },
    split: { panel: "tabSplit", result: "splitResultSlot" },
    insert: { panel: "tabInsert", result: "insertResultSlot" },
    epub_replace: { panel: "tabEpubReplace", rules: "epubReplaceRulesSlot", result: "epubReplaceResultSlot" },
    img2book: { panel: "tabImg2book", result: "img2bookResultSlot" },
};

/* ── 主题 ── */

function initTheme() {
    const saved = localStorage.getItem("epub_theme");
    const prefers = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const theme = saved || (prefers ? "dark" : "light");
    applyTheme(theme);
    $("themeToggle").onclick = () => {
        const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
        applyTheme(next);
        localStorage.setItem("epub_theme", next);
    };
}

function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    $("themeToggle").textContent = theme === "dark" ? "☀️" : "🌙";
}

/* ── 工具 ── */

function fmtSize(bytes) {
    if (!bytes) return "-";
    const mb = bytes / 1024 / 1024;
    return mb >= 1024 ? (mb / 1024).toFixed(2) + " GB" : mb.toFixed(1) + " MB";
}

async function api(url, body) {
    const opt = body === undefined ? {} : {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
    };
    const res = await fetch(url, opt);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || ("HTTP " + res.status));
    return data;
}

function thumbUrl(name, size) {
    return "/api/image?name=" + encodeURIComponent(name) + "&size=" + (size || 220);
}

function payload() {
    const out = {};
    for (const [key, id] of Object.entries(FIELDS)) {
        const el = $(id);
        out[key] = el.type === "number" ? Number(el.value || 0) : el.value.trim();
    }
    for (const [key, id] of Object.entries(CHECKS)) out[key] = $(id).checked;
    out.select_mode = $("modeManual").checked ? "manual" : "auto";
    out.split_mode = $("splitModeCount").checked ? "count" : "size";
    out.img2book_format = $("fmtPdf").checked ? "pdf" : "epub";
    out.selected_txts = selectedTxts.slice();
    out.cover_images = coverSel.slice();
    out.illustration_images = illuSel.slice();
    return out;
}

function fillForm(cfg) {
    for (const [key, id] of Object.entries(FIELDS)) {
        if (cfg[key] !== undefined) $(id).value = cfg[key];
    }
    for (const [key, id] of Object.entries(CHECKS)) $(id).checked = !!cfg[key];
    $("modeManual").checked = cfg.select_mode === "manual";
    $("modeAuto").checked = cfg.select_mode !== "manual";
    $("splitModeCount").checked = cfg.split_mode === "count";
    $("splitModeSize").checked = cfg.split_mode !== "count";
    $("fmtPdf").checked = cfg.img2book_format === "pdf";
    $("fmtEpub").checked = cfg.img2book_format !== "pdf";
    selectedTxts = (cfg.selected_txts || []).slice();
    coverSel = (cfg.cover_images || []).slice();
    illuSel = (cfg.illustration_images || []).slice();
}

/* ── 配置 ── */

async function loadConfig() {
    try {
        fillForm(await api("/api/config"));
    } catch (e) {
        console.warn("读取配置失败", e);
    }
}

/* ── 页签（左侧导航 + 左右两栏） ── */

function switchTab(name) {
    activeTab = TAB_META[name] ? name : "epub";
    const meta = TAB_META[activeTab];
    const slots = TAB_SLOTS[activeTab];
    document.querySelectorAll(".nav-tab").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.tab === activeTab);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === slots.panel);
    });
    document.body.dataset.tab = activeTab;
    // 共享卡片：选择 TXT / 替换规则 / 执行结果
    if (slots.select) {
        $(slots.select).appendChild($("txtSelectCard"));
        $("txtSelectCard").style.display = "";
    } else {
        $("txtSelectCard").style.display = "none";
    }
    if (slots.rules) $(slots.rules).appendChild($("replaceRulesCard"));
    $(slots.result).appendChild($("resultCard"));
    $("resultCard").style.display = "";
    // 标题与文案随页签切换
    $("pageTitle").textContent = meta.title;
    $("pageSubtitle").textContent = meta.subtitle;
    if (meta.auto) {
        $("modeAutoLabel").textContent = meta.auto;
        $("modeManualLabel").textContent = meta.manual;
        $("scanBtn").textContent = meta.scan;
    }
    localStorage.setItem("epub_tab", activeTab);
    // 还没跑过任务时，执行结果表头跟随当前页签
    if (!$("resultTbody").children.length) {
        const kind = activeTab === "epub" ? "bundle" : activeTab;
        $("resultTbody").dataset.count = "0";
        $("resultTbody").dataset.kind = kind;
        setResultHead(kind);
    }
    if (meta.auto) updateSelCount();
    if (activeTab === "img2book") updateImg2bookPreview();
}

/* ── 扫描 ── */

async function scan(force) {
    const btn = $("scanBtn");
    btn.disabled = true;
    $("scanHint").textContent = force ? "正在重建图片索引（近万张图约 10 秒）…" : "扫描中…";
    try {
        const data = await api("/api/scan", Object.assign(payload(), { force_rescan: !!force }));
        renderScan(data);
        $("scanHint").textContent = "";
    } catch (e) {
        $("scanHint").textContent = "扫描失败：" + e.message;
    } finally {
        btn.disabled = false;
    }
}

function renderScan(data) {
    txtFiles = data.files || [];
    renderTxtTable();
    renderChips();
    $("previewCard").style.display = isManual() ? "none" : "";
    const groups = data.groups || [];
    const tbody = $("groupTbody");
    tbody.innerHTML = "";
    const perBook = Number($("perBook").value || 0);
    for (const g of groups) {
        const tr = document.createElement("tr");
        tr.innerHTML = `
            <td class="c">${g.index}</td>
            <td class="name" title="${escapeHtml(g.names.join("\n"))}">${escapeHtml(g.title)}</td>
            <td class="c">${g.count}</td>
            <td class="c">${fmtSize(g.bytes)}</td>
            <td class="c">${perBook}</td>`;
        tbody.appendChild(tr);
    }
    const badge = $("previewBadge");
    badge.className = "badge badge-ok";
    badge.textContent = `${data.txt_count} 个 TXT → ${groups.length} 本 EPUB`;

    const img = data.images || {};
    const parts = [
        `图片库：${img.dir || "-"}`,
        `共 ${img.total || 0} 张`,
        `竖向 ${img.portrait || 0} 张`,
        `可用封面 ${img.covers || 0} 张${img.cached ? "（索引缓存命中）" : "（索引已重建）"}`,
    ];
    if (data.skipped && data.skipped.length) {
        parts.push(`已跳过非 txt：${data.skipped.join("、")}`);
    }
    $("imageInfo").textContent = parts.join(" ｜ ");

    const last = groups[groups.length - 1];
    $("groupSummary").textContent =
        `源合计 ${fmtSize(data.total_bytes)}，每组 ${data.group_size} 个，` +
        `末组 ${last ? last.count : 0} 个；预计插图总量约 ${groups.length * perBook} 张。`;
}

/* ── layer 弹层辅助 ── */
function _layerEsc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
        .replace(/>/g, "&gt;").replace(/\n/g, "<br>");
}

function lAlert(msg, icon = 0) {
    layer.alert(_layerEsc(msg), { title: "提示", icon: icon });
}

// layer.confirm 的 Promise 封装：确定 → true，取消/关闭 → false
function lConfirm(msg) {
    return new Promise((resolve) => {
        layer.confirm(_layerEsc(msg), { title: "确认", icon: 3, btn: ["确定", "取消"] }, (idx) => {
            layer.close(idx); resolve(true);
        }, (idx) => { layer.close(idx); resolve(false); });
    });
}

function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
}

/* ── TXT 勾选 ── */

function isManual() {
    return $("modeManual").checked;
}

function sepValue() {
    return $("sep").value.trim() || "·";
}

function filteredTxts() {
    const kw = $("txtSearch").value.trim().toLowerCase();
    if (!kw) return txtFiles;
    return txtFiles.filter((f) => f.name.toLowerCase().includes(kw));
}

function renderTxtTable() {
    const wrap = $("txtTableWrap");
    if (!txtFiles.length) {
        wrap.style.display = "none";
        updateSelCount();
        return;
    }
    wrap.style.display = "";
    const keep = wrap.scrollTop;
    const tbody = $("txtTbody");
    tbody.innerHTML = "";
    for (const f of filteredTxts()) {
        const order = selectedTxts.indexOf(f.name);
        const tr = document.createElement("tr");
        const orderCell = order >= 0
            ? `<button class="ord-btn" data-name="${escapeHtml(f.name)}" data-act="up" title="上移"${order === 0 ? " disabled" : ""}>↑</button>`
              + `<span class="ord-no">${order + 1}</span>`
              + `<button class="ord-btn" data-name="${escapeHtml(f.name)}" data-act="down" title="下移"${order === selectedTxts.length - 1 ? " disabled" : ""}>↓</button>`
            : "-";
        tr.innerHTML = `
            <td class="c"><input type="checkbox" data-name="${escapeHtml(f.name)}" ${order >= 0 ? "checked" : ""}></td>
            <td class="c order-cell">${orderCell}</td>
            <td class="name">${escapeHtml(f.name)}</td>
            <td class="c">${fmtSize(f.bytes)}</td>`;
        tr.querySelector("input").onchange = (e) => toggleTxt(e.target.dataset.name, e.target.checked);
        tr.querySelectorAll(".ord-btn").forEach((btn) => {
            btn.onclick = () => moveSelected(btn.dataset.name, btn.dataset.act);
        });
        if (order >= 0) {
            // 已勾选的行可拖拽到另一个勾选行上，直接调整合并顺序
            tr.draggable = true;
            tr.classList.add("sel-row");
            tr.title = "按住拖拽到其他勾选行可调整顺序";
            tr.ondragstart = (e) => {
                dragTxtName = f.name;
                tr.classList.add("dragging");
                e.dataTransfer.effectAllowed = "move";
                try { e.dataTransfer.setData("text/plain", f.name); } catch (_) { /* 旧浏览器 */ }
            };
            tr.ondragend = () => {
                dragTxtName = null;
                tr.classList.remove("dragging");
                tbody.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
            };
            tr.ondragover = (e) => {
                if (!dragTxtName || dragTxtName === f.name) return;
                e.preventDefault();
                e.dataTransfer.dropEffect = "move";
                tr.classList.add("drag-over");
            };
            tr.ondragleave = () => tr.classList.remove("drag-over");
            tr.ondrop = (e) => {
                e.preventDefault();
                if (!dragTxtName || dragTxtName === f.name) return;
                moveSelectedTo(dragTxtName, order);
            };
        }
        tbody.appendChild(tr);
    }
    wrap.scrollTop = keep;
    updateSelCount();
}

function moveSelected(name, act) {
    const i = selectedTxts.indexOf(name);
    if (i < 0) return;
    const j = act === "up" ? i - 1 : i + 1;
    if (j < 0 || j >= selectedTxts.length) return;
    [selectedTxts[i], selectedTxts[j]] = [selectedTxts[j], selectedTxts[i]];
    renderTxtTable();
    saveSoon();
}

function moveSelectedTo(name, targetOrder) {
    const from = selectedTxts.indexOf(name);
    if (from < 0) return;
    const t = Math.max(0, Math.min(targetOrder, selectedTxts.length - 1));
    if (from === t) return;
    selectedTxts.splice(from, 1);
    selectedTxts.splice(t, 0, name);
    dragTxtName = null;
    renderTxtTable();
    saveSoon();
}

function toggleTxt(name, on) {
    const i = selectedTxts.indexOf(name);
    if (on && i < 0) selectedTxts.push(name);
    if (!on && i >= 0) selectedTxts.splice(i, 1);
    renderTxtTable();
    saveSoon();
}

function selectFiltered() {
    for (const f of filteredTxts()) {
        if (!selectedTxts.includes(f.name)) selectedTxts.push(f.name);
    }
    renderTxtTable();
    saveSoon();
}

function invertFiltered() {
    for (const f of filteredTxts()) {
        const i = selectedTxts.indexOf(f.name);
        if (i >= 0) selectedTxts.splice(i, 1);
        else selectedTxts.push(f.name);
    }
    renderTxtTable();
    saveSoon();
}

function clearSelected() {
    selectedTxts = [];
    renderTxtTable();
    saveSoon();
}

function updateEpubNameHint() {
    const raw = $("epubFilename").value.trim();
    const box = $("epubFilenameHint");
    if (!raw) {
        box.textContent = "留空 = 按书名（用「书名字符分隔符」拼接各 TXT 文件名）命名。";
        return;
    }
    const name = raw.replace(/\.epub$/i, "").trim();
    if (!name) {
        box.textContent = "文件名为空，将按书名自动命名。";
        return;
    }
    const parts = [`输出文件名：${name}.epub（同时作为书籍标题）`];
    if (/[\\/:*?"<>|]/.test(name)) parts.push("含非法字符 \\ / : * ? \" < > | 时会被替换为 _");
    if (isManual()) {
        parts.push("手动合为一本，生效");
    } else if (txtFiles.length) {
        const gs = Math.max(1, Number($("groupSize").value || 10));
        const books = Math.ceil(txtFiles.length / gs);
        parts.push(books === 1
            ? `当前 ${txtFiles.length} 个 TXT → 1 本，生效`
            : `当前 ${txtFiles.length} 个 TXT → ${books} 本，自定义名不生效`);
    } else {
        parts.push("自动模式下仅生成 1 本时生效，多本时忽略");
    }
    box.textContent = parts.join("；");
}

function updateSelCount() {
    const map = new Map(txtFiles.map((f) => [f.name, f.bytes]));
    let bytes = 0;
    for (const n of selectedTxts) bytes += map.get(n) || 0;
    $("selCount").textContent = txtFiles.length
        ? `已选 ${selectedTxts.length} 个（${fmtSize(bytes)}）` : "尚未扫描";
    const badge = $("modeBadge");
    badge.className = isManual() ? "badge badge-warn" : "badge";
    if (isManual()) {
        badge.textContent = activeTab === "epub" ? "手动：所选合为一本"
            : (activeTab === "replace" ? "手动：只处理勾选的 TXT" : "手动：按勾选顺序合并");
    } else {
        badge.textContent = activeTab === "epub"
            ? "自动：每组 " + ($("groupSize").value || 10) + " 个分本"
            : (activeTab === "replace" ? "自动：处理目录全部 TXT" : "自动：合并目录全部 TXT");
    }
    updateMergePreview();
    updateEpubNameHint();

    const box = $("manualPreview");
    if (!isManual()) {
        box.style.display = "none";
        return;
    }
    box.style.display = "";
    if (!selectedTxts.length) {
        box.textContent = activeTab === "epub"
            ? "还没有勾选 txt：勾中的几个会合并为一本 EPUB（书名按勾选顺序用分隔符拼接）。"
            : (activeTab === "replace"
                ? "还没有勾选 txt：勾中的文件会被替换/清洗后输出（不生成 EPUB）。"
                : "还没有勾选 txt：勾中的文件会按勾选顺序合并为一个 TXT。");
        return;
    }
    if (activeTab === "replace") {
        box.textContent = `将处理 ${selectedTxts.length} 个勾选的 TXT（替换/清洗后输出，不合并）`;
        return;
    }
    if (activeTab === "merge") {
        box.textContent = `将按勾选顺序合并 ${selectedTxts.length} 个 TXT 为 1 个文件（表格 ↑ ↓ 或拖拽可调顺序）`;
        return;
    }
    const title = selectedTxts.map((n) => n.replace(/\.txt$/i, "")).join(sepValue());
    box.textContent = `将合为一本，书名：${title.length > 160 ? title.slice(0, 160) + "…" : title}`;
}

/* ── TXT 文档合并预览 ── */

function fmtStampNow() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}

function mergeOutputName() {
    let name = $("mergeFilename").value.trim();
    if (!name) name = fmtStampNow();
    if (!name.toLowerCase().endsWith(".txt")) name += ".txt";
    return name;
}

function updateMergePreview() {
    const dir = $("mergeOutDir").value.trim();
    const name = mergeOutputName();
    $("mergeFilePreview").textContent = dir
        ? `最终输出：${dir.replace(/[\\/]+$/, "")}\\${name}`
        : `（请先填写输出目录）${name}`;

    const withCh = $("chkMergeChapters").checked;
    const names = isManual() ? selectedTxts.slice() : txtFiles.map((f) => f.name);
    const badge = $("mergeBadge");
    badge.className = "badge" + (names.length ? " badge-ok" : "");
    badge.textContent = withCh ? `${names.length} 章` : `${names.length} 个文件`;
    $("mergePreviewTitle").textContent = withCh ? "章节目录预览" : "合并顺序预览";
    if (!names.length) {
        $("mergeSummary").textContent = isManual()
            ? "还没有勾选 txt：在上方「选择 TXT」勾选要合并的文件（表格里 ↑ ↓ 或拖拽可调整顺序）。"
            : "尚未扫描 TXT 目录：先在上方「选择 TXT」点击扫描。";
        $("mergePreview").textContent = "";
        return;
    }
    const map = new Map(txtFiles.map((f) => [f.name, f.bytes]));
    let bytes = 0;
    for (const n of names) bytes += map.get(n) || 0;
    const sizePart = txtFiles.length ? `，约 ${fmtSize(bytes)}` : "";
    $("mergeSummary").textContent = withCh
        ? `共 ${names.length} 个文件${sizePart}；将生成 ${names.length} 章，输出文件名：${name}`
        : `共 ${names.length} 个文件${sizePart}；不生成章节，按顺序直接拼接，输出文件名：${name}`;
    const lines = names.slice(0, 300).map((n, i) => withCh
        ? `第${String(i + 1).padStart(4, "0")}章 ${n.replace(/\.txt$/i, "")}`
        : `${String(i + 1).padStart(4, "0")}. ${n}`);
    if (names.length > 300) lines.push(`… 其余 ${names.length - 300} 个文件省略`);
    $("mergePreview").textContent = lines.join("\n");
}

function onModeChange() {
    $("previewCard").style.display = isManual() ? "none" : "";
    updateSelCount();
    saveSoon();
}

/* ── 图片选择 ── */

function gridVisible() {
    return $("browseBox").style.display !== "none";
}

function toggleBrowse() {
    const box = $("browseBox");
    const open = box.style.display === "none";
    box.style.display = open ? "" : "none";
    $("browseToggle").textContent = open ? "✕ 收起图片库" : "🖼 浏览图片库";
    if (open && !imgItems.length) loadImages(true);
}

async function loadImages(reset) {
    if (!gridVisible()) return;
    if (reset) imgOffset = 0;
    const grid = $("imgGrid");
    grid.innerHTML = '<div class="grid-empty">加载中（首次需建立图片索引，约 10 秒）…</div>';
    const q = new URLSearchParams({
        offset: imgOffset,
        limit: IMG_LIMIT,
        orientation: $("imgOrientation").value,
        keyword: $("imgSearch").value.trim(),
        hide_used: $("chkHideUsed").checked ? "true" : "false",
    });
    try {
        const res = await fetch("/api/images?" + q.toString());
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || ("HTTP " + res.status));
        imgItems = data.items || [];
        renderGrid();
        $("imgPageInfo").textContent = `命中 ${data.matched} / 全库 ${data.total} 张，已用 ${data.used_total} 张`;
        $("imgPrevBtn").disabled = imgOffset <= 0;
        $("imgNextBtn").disabled = imgOffset + IMG_LIMIT >= data.matched;
    } catch (e) {
        imgItems = [];
        grid.innerHTML = `<div class="grid-empty">图片列表加载失败：${escapeHtml(e.message)}</div>`;
    }
}

function renderGrid() {
    const grid = $("imgGrid");
    if (!gridVisible()) return;
    grid.innerHTML = "";
    if (!imgItems.length) {
        grid.innerHTML = '<div class="grid-empty">没有匹配的图片</div>';
        return;
    }
    for (const it of imgItems) {
        const ci = coverSel.indexOf(it.name);
        const ii = illuSel.indexOf(it.name);
        const used = it.used || 0;
        const tile = document.createElement("div");
        tile.className = "img-tile" + (ci >= 0 ? " is-cover" : "")
            + (ii >= 0 ? " is-illu" : "") + (used ? " is-used" : "");
        const order = ci >= 0 ? `<span class="tile-order">封 ${ci + 1}</span>`
            : (ii >= 0 ? '<span class="tile-order">插</span>' : "");
        tile.innerHTML = `
            ${order}
            ${used ? `<span class="tile-used" title="已被使用 ${used} 次">用 ${used}</span>` : ""}
            <img loading="lazy" src="${thumbUrl(it.name)}"
                 title="${escapeHtml(it.name + "  " + it.w + "×" + it.h + (used ? "  已用 " + used + " 次" : ""))}">
            <div class="img-name">${escapeHtml(it.name)}${it.portrait ? "" : "（非竖向）"}</div>
            <div class="tile-btns">
                <button class="tile-btn ${ci >= 0 ? "active-cover" : ""}" data-act="cover">封面</button>
                <button class="tile-btn ${ii >= 0 ? "active-illu" : ""}" data-act="illu">插图</button>
            </div>`;
        tile.querySelector('[data-act="cover"]').onclick = () => toggleImage(coverSel, it.name, "cover");
        tile.querySelector('[data-act="illu"]').onclick = () => toggleImage(illuSel, it.name, "illu");
        grid.appendChild(tile);
    }
}

/* ── 随机按钮 ── */

async function randomCover() {
    try {
        const q = "?role=cover&count=1&avoid_used=" + ($("chkAvoidUsed").checked ? "true" : "false");
        const data = await api("/api/images/random" + q);
        if (!data.names.length) {
            lAlert("没随机到图片：" + (data.note || "封面池为空"));
            return;
        }
        if (!coverSel.includes(data.names[0])) coverSel.push(data.names[0]);
        renderGrid();
        renderChips();
        saveSoon();
        $("imgPageInfo").textContent = `已随机一张封面（封面池 ${data.pool} 张）`;
    } catch (e) {
        lAlert("随机封面失败：" + e.message);
    }
}

async function randomIllu() {
    const count = Number($("randCount").value || 0);
    if (!count) {
        lAlert("请先填「随机张数」");
        return;
    }
    try {
        const q = "?role=illustration&count=" + encodeURIComponent(count)
            + "&avoid_used=" + ($("chkAvoidUsed").checked ? "true" : "false");
        const data = await api("/api/images/random" + q);
        if (!data.names.length) {
            lAlert("没随机到图片：" + (data.note || "图片库为空"));
            return;
        }
        let added = 0;
        for (const n of data.names) {
            if (!illuSel.includes(n)) {
                illuSel.push(n);
                added += 1;
            }
        }
        renderGrid();
        renderChips();
        saveSoon();
        $("imgPageInfo").textContent = `随机 ${data.names.length} 张，新增 ${added} 张进插图池`
            + (data.note ? "（" + data.note + "）" : "");
    } catch (e) {
        lAlert("随机插图失败：" + e.message);
    }
}

/* ── 使用记录 ── */

async function refreshUsage() {
    try {
        const data = await api("/api/usage");
        const s = data.summary || {};
        $("usageBadge").className = "badge" + (s.images ? " badge-ok" : "");
        $("usageBadge").textContent = `已用 ${s.images || 0} 张`;
        $("usageSummary").textContent = s.images
            ? `累计 ${s.images} 张图被用过，共 ${s.uses} 次；涉及 ${s.books} 次生成，最近 ${s.last_at || "-"}`
            : "还没有使用记录：生成成功后会自动把封面与插图记进来，之后随机默认避开。";

        const log = $("usageLog");
        log.innerHTML = "";
        for (const r of data.log || []) {
            const tr = document.createElement("tr");
            tr.innerHTML = `
                <td class="c">${escapeHtml((r.at || "").slice(5, 16))}</td>
                <td class="name">${escapeHtml(r.book || "")}</td>
                <td class="name">${escapeHtml(r.cover || "-")}</td>
                <td class="c">${r.images || 0}</td>`;
            log.appendChild(tr);
        }
        if (!(data.log || []).length) {
            log.innerHTML = '<tr><td colspan="4" class="c">暂无</td></tr>';
        }

        const top = $("usageTop");
        top.innerHTML = "";
        for (const t of data.top || []) {
            const tr = document.createElement("tr");
            tr.innerHTML = `
                <td class="name">${escapeHtml(t.name)}</td>
                <td class="c">${t.used}</td>
                <td class="c">${t.as_cover || 0}</td>
                <td class="c">${escapeHtml((t.last_at || "").slice(5, 10))}</td>`;
            top.appendChild(tr);
        }
        if (!(data.top || []).length) {
            top.innerHTML = '<tr><td colspan="4" class="c">暂无</td></tr>';
        }
    } catch (e) {
        $("usageSummary").textContent = "读取使用记录失败：" + e.message;
    }
}

function toggleImage(arr, name, which) {
    const i = arr.indexOf(name);
    if (i >= 0) arr.splice(i, 1);
    else arr.push(name);
    renderGrid();
    renderChips();
    saveSoon();
    void which;
}

function addPageToIllu() {
    let added = 0;
    for (const it of imgItems) {
        if (!illuSel.includes(it.name)) {
            illuSel.push(it.name);
            added += 1;
        }
    }
    renderGrid();
    renderChips();
    saveSoon();
    $("imgPageInfo").textContent = `本页新增 ${added} 张进插图池`;
}

function renderChips() {
    $("coverCount").textContent = coverSel.length;
    $("illuCount").textContent = illuSel.length;
    $("coverChips").innerHTML = coverSel.length
        ? coverSel.map((n, i) => chipHtml("cover", i, n)).join("")
        : "未手选 → 竖向随机";
    $("illuChips").innerHTML = illuSel.length
        ? illuSel.slice(0, 80).map((n, i) => chipHtml("illu", i, n)).join("")
        + (illuSel.length > 80 ? `<span class="chip-label">…共 ${illuSel.length} 张</span>` : "")
        : "未手选 → 全库随机";
    const badge = $("imgBadge");
    badge.className = "badge" + (coverSel.length || illuSel.length ? " badge-ok" : "");
    badge.textContent = `封面 ${coverSel.length} · 插图池 ${illuSel.length}`;
}

function chipHtml(which, i, name) {
    return `<span class="chip thumb-chip" data-which="${which}" data-idx="${i}" title="点击移除">
        <img loading="lazy" src="${thumbUrl(name, 96)}"><span class="idx">${i + 1}</span>${escapeHtml(name)}</span>`;
}

function onChipClick(e) {
    const el = e.target.closest(".chip");
    if (!el) return;
    const arr = el.dataset.which === "cover" ? coverSel : illuSel;
    arr.splice(Number(el.dataset.idx), 1);
    renderGrid();
    renderChips();
    saveSoon();
}

let saveTimer = null;

function saveSoon() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
        api("/api/config", payload()).catch(() => {});
    }, 900);
}

/* ── 任务 ── */

async function start() {
    if (isManual() && !selectedTxts.length) {
        lAlert("手动模式下请先勾选至少 1 个 txt 文件");
        return;
    }
    if ($("chkDeleteSource").checked) {
        const n = isManual() ? selectedTxts.length
            : (txtFiles.length ? txtFiles.length : Number($("groupSize").value || 0));
        if (!(await lConfirm("勾选了“合并成功后删除原 txt”：\n写入 EPUB 成功的原文件会被真删除（不可恢复），失败或跳过的不动。\n本目录共 "
            + (n || "?") + " 个 txt，确定继续？"))) return;
    }
    $("startBtn").disabled = true;
    try {
        await api("/api/task/start", payload());
        resetTaskOutput();
    } catch (e) {
        lAlert("启动失败：" + e.message);
        $("startBtn").disabled = false;
    }
}

function resetTaskOutput() {
    logCursor = 0;
    $("logBox").textContent = "";
    $("resultTbody").innerHTML = "";
    delete $("resultTbody").dataset.count;
    delete $("resultTbody").dataset.kind;
    $("revealBtn").style.display = "none";
    startPolling();
}

async function startReplace() {
    if (isManual() && !selectedTxts.length) {
        lAlert("手动模式下请先勾选至少 1 个 txt 文件");
        return;
    }
    const outRaw = $("cleanOutDir").value.trim();
    const anyRule = $("chkUseJson").checked || $("chkUseDb").checked;
    const cleanIds = ["chkCleanChapters", "chkRemoveEmpty", "chkFixBreaks",
        "chkRemoveDuplicates", "chkFilterBrackets", "chkReplaceSpaces", "chkFilterSpaces"];
    const anyClean = cleanIds.some((id) => $(id).checked);
    if (!anyRule && !anyClean) {
        if (!(await lConfirm("没有勾选任何替换规则或清洗项，只会把 TXT 转码为 UTF-8，是否继续？"))) return;
    }
    if (!outRaw) {
        if (!(await lConfirm("「仅处理 TXT」的输出目录留空：\n将直接覆盖原 TXT 文件（统一转成 UTF-8，不可恢复），确定继续？"))) return;
    }
    $("replaceBtn").disabled = true;
    try {
        await api("/api/replace/start", payload());
        resetTaskOutput();
    } catch (e) {
        lAlert("启动失败：" + e.message);
        $("replaceBtn").disabled = false;
    }
}

async function startMerge() {
    if (isManual() && !selectedTxts.length) {
        lAlert("手动模式下请先勾选至少 1 个 txt 文件");
        return;
    }
    if (!$("mergeOutDir").value.trim()) {
        lAlert("请先填写「合并输出」的输出目录");
        $("mergeOutDir").focus();
        return;
    }
    $("mergeBtn").disabled = true;
    try {
        await api("/api/merge/start", payload());
        resetTaskOutput();
    } catch (e) {
        lAlert("启动失败：" + e.message);
        $("mergeBtn").disabled = false;
    }
}

async function startSplit() {
    if (!$("splitEpubPath").value.trim()) {
        lAlert("请先填写要拆分的 EPUB 文件或目录路径");
        $("splitEpubPath").focus();
        return;
    }
    $("splitBtn").disabled = true;
    try {
        await api("/api/epub/split/start", payload());
        resetTaskOutput();
    } catch (e) {
        lAlert("启动失败：" + e.message);
        $("splitBtn").disabled = false;
    }
}

async function startInsert() {
    if (!$("insertEpubPath").value.trim()) {
        lAlert("请先填写要插入图片的 EPUB 文件或目录路径");
        $("insertEpubPath").focus();
        return;
    }
    $("insertBtn").disabled = true;
    try {
        await api("/api/epub/insert/start", payload());
        resetTaskOutput();
    } catch (e) {
        lAlert("启动失败：" + e.message);
        $("insertBtn").disabled = false;
    }
}

async function startEpubReplace() {
    if (!$("epubReplacePath").value.trim()) {
        lAlert("请先填写要替换的 EPUB 文件或目录路径");
        $("epubReplacePath").focus();
        return;
    }
    if (!$("chkUseJson").checked && !$("chkUseDb").checked && !$("epubReplaceCover").value.trim()) {
        if (!(await lConfirm("没有启用任何替换规则，也没有填写新封面：\n将只重新打包生成 EPUB 副本（内容不变），确定继续？"))) return;
    }
    $("epubReplaceBtn").disabled = true;
    try {
        await api("/api/epub/replace/start", payload());
        resetTaskOutput();
    } catch (e) {
        lAlert("启动失败：" + e.message);
        $("epubReplaceBtn").disabled = false;
    }
}

async function startImg2book() {
    if (!$("img2bookDir").value.trim()) {
        lAlert("请先填写图片根目录");
        $("img2bookDir").focus();
        return;
    }
    $("img2bookBtn").disabled = true;
    try {
        await api("/api/img2book/start", payload());
        resetTaskOutput();
    } catch (e) {
        lAlert("启动失败：" + e.message);
        $("img2bookBtn").disabled = false;
    }
}

/* ── 图片转电子书：扫描预览与路径辅助 ── */

function parentDir(p) {
    const clean = String(p || "").trim().replace(/[\\/]+$/, "");
    const i = Math.max(clean.lastIndexOf("\\"), clean.lastIndexOf("/"));
    return i > 0 ? clean.slice(0, i) : clean;
}

function baseName(p) {
    const clean = String(p || "").trim().replace(/[\\/]+$/, "");
    const i = Math.max(clean.lastIndexOf("\\"), clean.lastIndexOf("/"));
    return i >= 0 ? clean.slice(i + 1) : clean;
}

function dirOfInput(raw) {
    const p = String(raw || "").trim();
    if (!p) return "";
    return /\.epub$/i.test(p) ? parentDir(p) : p.replace(/[\\/]+$/, "");
}

function img2bookOutDirValue() {
    const raw = $("img2bookOutDir").value.trim();
    if (raw) return raw;
    const dir = $("img2bookDir").value.trim();
    if (!dir) return "";
    return parentDir(dir) + "\\" + baseName(dir) + "_输出";
}

function updateImg2bookPreview() {
    const dir = $("img2bookDir").value.trim();
    const outDir = img2bookOutDirValue();
    const fmt = $("fmtPdf").checked ? "pdf" : "epub";
    let name = $("img2bookName").value.trim();
    if (!name && dir) name = baseName(dir);
    if (!name) name = "（输入目录名）";
    $("img2bookOutPreview").textContent = outDir
        ? `预计输出：${outDir}\\${name}.${fmt}（超过 300MB 时自动追加 _part1 / _part2）`
        : `预计输出：${name}.${fmt}（请填写图片根目录或输出目录）`;
}

async function scanImg2book() {
    if (!$("img2bookDir").value.trim()) {
        lAlert("请先填写图片根目录");
        $("img2bookDir").focus();
        return;
    }
    const btn = $("img2bookScanBtn");
    btn.disabled = true;
    $("img2bookScanHint").textContent = "扫描中…";
    try {
        const data = await api("/api/img2book/scan", payload());
        renderImg2bookScan(data);
        $("img2bookScanHint").textContent = "";
    } catch (e) {
        $("img2bookScanHint").textContent = "扫描失败：" + e.message;
    } finally {
        btn.disabled = false;
    }
}

function renderImg2bookScan(data) {
    const tbody = $("img2bookTbody");
    tbody.innerHTML = "";
    (data.chapters || []).forEach((c, i) => {
        const tr = document.createElement("tr");
        tr.innerHTML = `
            <td class="c">${i + 1}</td>
            <td class="name">${escapeHtml(c.name)}</td>
            <td class="c">${c.count}</td>
            <td class="c">${fmtSize(c.bytes)}</td>`;
        tbody.appendChild(tr);
    });
    $("img2bookTableWrap").style.display = "";
    const chapters = data.chapters || [];
    const groups = data.groups || [];
    const badge = $("img2bookBadge");
    badge.className = "badge badge-ok";
    badge.textContent = `${chapters.length} 章 · ${data.total_images || 0} 张图`;
    let text = `共 ${chapters.length} 章、${data.total_images || 0} 张图片、${fmtSize(data.total_bytes)}；`;
    if (groups.length > 1) {
        text += `超过 300MB，将自动按章节拆成 ${groups.length} 个文件：`
            + groups.map((g) => `第${g.index}部分 ${g.chapters} 章/${fmtSize(g.bytes)}`).join("，");
    } else {
        text += "不超过 300MB，输出为 1 个文件";
    }
    $("img2bookSummary").textContent = text;
}

async function previewRules() {
    const btn = $("rulesBtn");
    btn.disabled = true;
    $("rulesHint").textContent = "正在加载规则…";
    try {
        const data = await api("/api/rules", payload());
        const lines = [];
        const parts = [];
        for (const [key, label] of [["json", "JSON"], ["db", "数据库"]]) {
            const info = data[key] || {};
            if (!info.enabled) {
                parts.push(label + "未启用");
                continue;
            }
            if (info.ok) {
                parts.push(`${label} ${info.count} 条`);
                lines.push(`【${label}】${info.path}（${info.count} 条）`);
                for (const [o, n] of info.preview || []) lines.push(`  ${o} → ${n}`);
                if (info.count > (info.preview || []).length) lines.push(`  … 共 ${info.count} 条规则`);
            } else {
                parts.push(`${label}加载失败`);
                lines.push(`【${label}】${info.path} 加载失败：${info.error}`);
            }
        }
        parts.push(`合并后 ${data.total || 0} 条`);
        $("rulesHint").textContent = parts.join(" ｜ ");
        const box = $("rulesPreview");
        box.style.display = lines.length ? "" : "none";
        box.textContent = lines.join("\n");
        saveSoon();
    } catch (e) {
        $("rulesHint").textContent = "加载规则失败：" + e.message;
    } finally {
        btn.disabled = false;
    }
}

async function stop() {
    $("stopBtn").disabled = true;
    try {
        await api("/api/task/stop", {});
    } catch (e) {
        console.warn(e);
    }
}

function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(poll, 1200);
    poll();
}

async function poll() {
    try {
        const st = await api("/api/task/status");
        renderTask(st);
        if (st.state !== "running") {
            clearInterval(pollTimer);
            pollTimer = null;
        }
    } catch (e) {
        console.warn("状态查询失败", e);
    }
}

function renderTask(st) {
    const running = st.state === "running";
    ["startBtn", "replaceBtn", "mergeBtn", "splitBtn", "insertBtn",
     "epubReplaceBtn", "img2bookBtn"].forEach((id) => { $(id).disabled = running; });
    $("stopBtn").disabled = !running;

    const badge = $("stateBadge");
    const map = {
        idle: ["空闲", "badge"], running: ["运行中", "badge badge-warn"],
        done: ["完成", "badge badge-ok"], stopped: ["已停止", "badge badge-warn"],
        error: ["出错", "badge badge-err"], empty: ["无数据", "badge"],
    };
    const [label, cls] = map[st.state] || [st.state, "badge"];
    badge.textContent = label;
    badge.className = cls;

    const pct = st.percent || 0;
    $("progressFill").style.width = pct + "%";
    $("progressText").textContent = pct + "%";
    if (st.current) $("currentText").textContent = st.current;

    const secs = st.elapsed || 0;
    const unit = (st.kind === "bundle" || !st.kind) ? "本" : "个";
    let pmsg = `${st.idx || 0}/${st.total || 0} ${unit}｜成功 ${st.done || 0}｜失败 ${st.failed || 0}`;
    if (st.kind === "replace" || st.kind === "epub_replace") pmsg += `｜替换 ${st.replaced || 0} 处`;
    if (st.removed) pmsg += `｜已删原 txt ${st.removed}`;
    pmsg += `｜用时 ${Math.round(secs)}s` + (st.message ? "｜" + st.message : "");
    $("progressMsg").textContent = pmsg;

    const logs = st.logs || [];
    const box = $("logBox");
    if (logs.length < logCursor) {
        // 服务端日志超出上限被裁剪，整体重绘避免重复
        box.textContent = logs.join("\n") + (logs.length ? "\n" : "");
        logCursor = logs.length;
    } else if (logs.length > logCursor) {
        box.textContent += logs.slice(logCursor).join("\n") + "\n";
        logCursor = logs.length;
    }
    box.scrollTop = box.scrollHeight;

    const shownKind = (st.results && st.results.length)
        ? (st.kind || "bundle")
        : (activeTab === "epub" ? "bundle" : activeTab);
    renderResults(st.results || [], shownKind);
    $("revealBtn").style.display = st.state === "idle" ? "none" : "";

    // 任务刚结束：刷新使用记录（图片库展开时才重画已用角标）；其它工具任务不涉及图片
    if (lastTaskState === "running" && st.state !== "running"
        && (st.kind === "bundle" || !st.kind)) {
        refreshUsage();
        if (activeTab === "epub" && gridVisible()) loadImages();
    }
    lastTaskState = st.state;
}

function setResultHead(mode) {
    if (mode === "replace") {
        $("resultHead").innerHTML = `<tr>
            <th>文件名</th>
            <th style="width:80px">替换</th>
            <th style="width:90px">大小</th>
            <th style="width:70px">状态</th>
        </tr>`;
    } else if (mode === "epub_replace") {
        $("resultHead").innerHTML = `<tr>
            <th>输出文件</th>
            <th style="width:80px">替换</th>
            <th style="width:90px">大小</th>
            <th style="width:70px">状态</th>
        </tr>`;
    } else if (mode === "merge") {
        $("resultHead").innerHTML = `<tr>
            <th>输出文件</th>
            <th style="width:80px">源文件</th>
            <th style="width:90px">大小</th>
            <th style="width:70px">状态</th>
        </tr>`;
    } else if (mode === "split" || mode === "insert" || mode === "img2book") {
        $("resultHead").innerHTML = `<tr>
            <th>输出文件</th>
            <th style="width:76px">章节</th>
            <th style="width:70px">插图</th>
            <th style="width:90px">大小</th>
            <th style="width:70px">状态</th>
        </tr>`;
    } else {
        $("resultHead").innerHTML = `<tr>
            <th>书名</th>
            <th style="width:70px">章节</th>
            <th style="width:70px">插图</th>
            <th style="width:90px">大小</th>
            <th style="width:70px">状态</th>
        </tr>`;
    }
}

function renderResults(results, kind) {
    const tbody = $("resultTbody");
    const mode = kind || "bundle";
    if (tbody.dataset.count === String(results.length) && tbody.dataset.kind === mode) return;
    tbody.dataset.count = String(results.length);
    tbody.dataset.kind = mode;
    setResultHead(mode);
    tbody.innerHTML = "";
    for (const r of results) {
        const tr = document.createElement("tr");
        const stateMap = {
            ok: ["完成", "state-ok"], skipped: ["已存在", "state-skip"], failed: ["失败", "state-fail"],
        };
        const [text, cls] = stateMap[r.state] || [r.state, ""];
        if (mode === "replace" || mode === "epub_replace") {
            tr.innerHTML = `
                <td class="name">${escapeHtml(r.book)}</td>
                <td class="c">${r.replaced || 0}</td>
                <td class="c">${fmtSize(r.size)}</td>
                <td class="c ${cls}">${text}</td>`;
        } else if (mode === "merge") {
            tr.innerHTML = `
                <td class="name">${escapeHtml(r.book)}</td>
                <td class="c">${r.chapters || 0}</td>
                <td class="c">${fmtSize(r.size)}</td>
                <td class="c ${cls}">${text}</td>`;
        } else if (mode === "split" || mode === "insert" || mode === "img2book") {
            tr.innerHTML = `
                <td class="name">${escapeHtml(r.book)}</td>
                <td class="c">${r.chapters || 0}</td>
                <td class="c">${r.images || 0}</td>
                <td class="c">${fmtSize(r.size)}</td>
                <td class="c ${cls}">${text}</td>`;
        } else {
            tr.innerHTML = `
                <td class="name">${escapeHtml(r.book)}</td>
                <td class="c">${r.chapters || "-"}</td>
                <td class="c">${r.images || "-"}</td>
                <td class="c">${fmtSize(r.size)}</td>
                <td class="c ${cls}">${text}</td>`;
        }
        tbody.appendChild(tr);
    }
}

/* ── 初始化 ── */

window.addEventListener("DOMContentLoaded", async () => {
    initTheme();
    await loadConfig();
    $("scanBtn").onclick = () => scan(false);
    $("rescanBtn").onclick = () => scan(true);
    $("startBtn").onclick = start;
    $("replaceBtn").onclick = startReplace;
    $("mergeBtn").onclick = startMerge;
    $("splitBtn").onclick = startSplit;
    $("insertBtn").onclick = startInsert;
    $("epubReplaceBtn").onclick = startEpubReplace;
    $("img2bookBtn").onclick = startImg2book;
    $("img2bookScanBtn").onclick = scanImg2book;
    $("rulesBtn").onclick = previewRules;
    $("stopBtn").onclick = stop;
    $("revealBtn").onclick = async () => {
        let path = "";
        if (activeTab === "replace") path = $("cleanOutDir").value.trim() || $("txtDir").value.trim();
        else if (activeTab === "merge") path = $("mergeOutDir").value.trim();
        else if (activeTab === "split") path = $("splitOutDir").value.trim() || dirOfInput($("splitEpubPath").value);
        else if (activeTab === "insert") path = $("insertOutDir").value.trim() || dirOfInput($("insertEpubPath").value);
        else if (activeTab === "epub_replace") path = $("epubReplaceOutDir").value.trim() || dirOfInput($("epubReplacePath").value);
        else if (activeTab === "img2book") path = img2bookOutDirValue();
        else path = $("outDir").value.trim();
        try {
            await api("/api/reveal", { path });
        } catch (e) {
            lAlert("打开失败：" + e.message);
        }
    };

    // 页签切换（左右布局：左导航 + 右内容，内容区左右两栏）
    document.querySelectorAll(".nav-tab").forEach((btn) => {
        btn.onclick = () => switchTab(btn.dataset.tab);
    });
    $("gotoReplaceBtn").onclick = () => switchTab("replace");

    // TXT 勾选
    $("modeAuto").onchange = onModeChange;
    $("modeManual").onchange = onModeChange;
    $("txtSearch").oninput = renderTxtTable;
    $("selPageBtn").onclick = selectFiltered;
    $("selInvertBtn").onclick = invertFiltered;
    $("selNoneBtn").onclick = clearSelected;
    $("groupSize").onchange = updateSelCount;
    $("sep").onchange = updateSelCount;
    // 目录改完就记住，否则缩略图接口仍按旧图库解析
    ["txtDir", "imgDir", "outDir", "jsonRulesPath", "dbConfigPath", "cleanOutDir"].forEach((id) => {
        $(id).onchange = saveSoon;
    });
    ["chkTextClean", "chkUseJson", "chkUseDb", "chkCleanChapters", "chkRemoveEmpty",
     "chkFixBreaks", "chkRemoveDuplicates", "chkFilterBrackets", "chkReplaceSpaces",
     "chkFilterSpaces"].forEach((id) => { $(id).onchange = saveSoon; });
    $("mergeOutDir").oninput = () => { updateMergePreview(); saveSoon(); };
    $("mergeFilename").oninput = () => { updateMergePreview(); saveSoon(); };
    $("chkMergeChapters").onchange = () => { updateMergePreview(); saveSoon(); };
    $("epubFilename").oninput = () => { updateEpubNameHint(); saveSoon(); };

    // 新工具输入：参数自动保存
    ["splitEpubPath", "splitOutDir", "splitTargetMb", "splitCount",
     "insertEpubPath", "insertImgDir", "insertOutDir",
     "epubReplacePath", "epubReplaceCover", "epubReplaceOutDir"].forEach((id) => {
        $(id).onchange = saveSoon;
    });
    ["splitModeSize", "splitModeCount"].forEach((id) => { $(id).onchange = saveSoon; });
    ["img2bookDir", "img2bookOutDir", "img2bookName"].forEach((id) => {
        $(id).oninput = () => { updateImg2bookPreview(); saveSoon(); };
        $(id).onchange = () => { updateImg2bookPreview(); saveSoon(); };
    });
    ["fmtEpub", "fmtPdf"].forEach((id) => {
        $(id).onchange = () => { updateImg2bookPreview(); saveSoon(); };
    });

    // 图片选择
    $("browseToggle").onclick = toggleBrowse;
    $("randCoverBtn").onclick = randomCover;
    $("randIlluBtn").onclick = randomIllu;
    $("imgSearchBtn").onclick = () => loadImages(true);
    $("imgSearch").onkeydown = (e) => { if (e.key === "Enter") loadImages(true); };
    $("imgOrientation").onchange = () => loadImages(true);
    $("chkHideUsed").onchange = () => loadImages(true);
    $("imgPrevBtn").onclick = () => { imgOffset = Math.max(0, imgOffset - IMG_LIMIT); loadImages(); };
    $("imgNextBtn").onclick = () => { imgOffset += IMG_LIMIT; loadImages(); };
    $("illuPageBtn").onclick = addPageToIllu;
    $("clearCoverBtn").onclick = () => { coverSel = []; renderGrid(); renderChips(); saveSoon(); };
    $("clearIlluBtn").onclick = () => { illuSel = []; renderGrid(); renderChips(); saveSoon(); };
    $("coverChips").onclick = onChipClick;
    $("illuChips").onclick = onChipClick;

    // 使用记录
    $("usageRefreshBtn").onclick = () => { refreshUsage(); loadImages(); };
    $("usageClearBtn").onclick = async () => {
        if (!(await lConfirm("确定清空图片使用记录？清空后所有图都会被视为未使用，随机不再避开旧图。"))) return;
        try {
            await api("/api/usage/clear", {});
            refreshUsage();
            loadImages();
        } catch (e) {
            lAlert("清空失败：" + e.message);
        }
    };

    switchTab(localStorage.getItem("epub_tab") || "epub");
    renderChips();
    onModeChange();
    updateImg2bookPreview();
    refreshUsage();

    // 页面刷新时如果任务还在跑，自动接管轮询
    const st = await api("/api/task/status").catch(() => null);
    if (st) {
        renderTask(st);
        if (st.state === "running") startPolling();
    }
});
