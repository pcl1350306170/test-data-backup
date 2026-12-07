/* TXT 合辑转 EPUB — 前端逻辑 */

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
    random_illu_count: "randCount",
};

const CHECKS = {
    strip_ads: "chkStripAds",
    normalize_paragraphs: "chkNormalize",
    remove_chapter_marks: "chkRemoveMarks",
    overwrite: "chkOverwrite",
    avoid_used: "chkAvoidUsed",
    avoid_used_in_task: "chkAvoidTask",
    delete_source: "chkDeleteSource",
};

let pollTimer = null;
let logCursor = 0;

/* 选中状态（均保持用户点击顺序） */
let txtFiles = [];        // [{name, bytes}]
let selectedTxts = [];    // 勾选的 txt 文件名
let coverSel = [];        // 手选封面图文件名
let illuSel = [];         // 手选插图池文件名
let imgItems = [];        // 当前页图片
let imgOffset = 0;
let lastTaskState = "idle";
const IMG_LIMIT = 48;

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
        tr.innerHTML = `
            <td class="c"><input type="checkbox" data-name="${escapeHtml(f.name)}" ${order >= 0 ? "checked" : ""}></td>
            <td class="c">${order >= 0 ? order + 1 : "-"}</td>
            <td class="name">${escapeHtml(f.name)}</td>
            <td class="c">${fmtSize(f.bytes)}</td>`;
        tr.querySelector("input").onchange = (e) => toggleTxt(e.target.dataset.name, e.target.checked);
        tbody.appendChild(tr);
    }
    wrap.scrollTop = keep;
    updateSelCount();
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

function updateSelCount() {
    const map = new Map(txtFiles.map((f) => [f.name, f.bytes]));
    let bytes = 0;
    for (const n of selectedTxts) bytes += map.get(n) || 0;
    $("selCount").textContent = txtFiles.length
        ? `已选 ${selectedTxts.length} 个（${fmtSize(bytes)}）` : "尚未扫描";
    const badge = $("modeBadge");
    badge.className = isManual() ? "badge badge-warn" : "badge";
    badge.textContent = isManual()
        ? "手动：所选合为一本"
        : "自动：每组 " + ($("groupSize").value || 10) + " 个分本";

    const box = $("manualPreview");
    if (!isManual()) {
        box.style.display = "none";
        return;
    }
    box.style.display = "";
    if (!selectedTxts.length) {
        box.textContent = "还没有勾选 txt：勾中的几个会合并为一本 EPUB（书名按勾选顺序用分隔符拼接）。";
        return;
    }
    const title = selectedTxts.map((n) => n.replace(/\.txt$/i, "")).join(sepValue());
    box.textContent = `将合为一本，书名：${title.length > 160 ? title.slice(0, 160) + "…" : title}`;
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
            alert("没随机到图片：" + (data.note || "封面池为空"));
            return;
        }
        if (!coverSel.includes(data.names[0])) coverSel.push(data.names[0]);
        renderGrid();
        renderChips();
        saveSoon();
        $("imgPageInfo").textContent = `已随机一张封面（封面池 ${data.pool} 张）`;
    } catch (e) {
        alert("随机封面失败：" + e.message);
    }
}

async function randomIllu() {
    const count = Number($("randCount").value || 0);
    if (!count) {
        alert("请先填「随机张数」");
        return;
    }
    try {
        const q = "?role=illustration&count=" + encodeURIComponent(count)
            + "&avoid_used=" + ($("chkAvoidUsed").checked ? "true" : "false");
        const data = await api("/api/images/random" + q);
        if (!data.names.length) {
            alert("没随机到图片：" + (data.note || "图片库为空"));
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
        alert("随机插图失败：" + e.message);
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
        alert("手动模式下请先勾选至少 1 个 txt 文件");
        return;
    }
    if ($("chkDeleteSource").checked) {
        const n = isManual() ? selectedTxts.length
            : (txtFiles.length ? txtFiles.length : Number($("groupSize").value || 0));
        if (!confirm("勾选了“合并成功后删除原 txt”：\n写入 EPUB 成功的原文件会被真删除（不可恢复），失败或跳过的不动。\n本目录共 "
            + (n || "?") + " 个 txt，确定继续？")) return;
    }
    $("startBtn").disabled = true;
    try {
        await api("/api/task/start", payload());
        logCursor = 0;
        $("logBox").textContent = "";
        $("resultTbody").innerHTML = "";
        startPolling();
    } catch (e) {
        alert("启动失败：" + e.message);
        $("startBtn").disabled = false;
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
    $("startBtn").disabled = running;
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
    $("progressMsg").textContent =
        `${st.idx || 0}/${st.total || 0} 本｜成功 ${st.done || 0}｜失败 ${st.failed || 0}` +
        (st.removed ? `｜已删原 txt ${st.removed}` : "") +
        `｜用时 ${Math.round(secs)}s` + (st.message ? "｜" + st.message : "");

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

    renderResults(st.results || []);
    $("revealBtn").style.display = st.state === "idle" ? "none" : "";

    // 任务刚结束：刷新使用记录（图片库展开时才重画已用角标）
    if (lastTaskState === "running" && st.state !== "running") {
        refreshUsage();
        if (gridVisible()) loadImages();
    }
    lastTaskState = st.state;
}

function renderResults(results) {
    const tbody = $("resultTbody");
    if (tbody.dataset.count === String(results.length)) return;
    tbody.dataset.count = String(results.length);
    tbody.innerHTML = "";
    for (const r of results) {
        const tr = document.createElement("tr");
        const stateMap = {
            ok: ["完成", "state-ok"], skipped: ["已存在", "state-skip"], failed: ["失败", "state-fail"],
        };
        const [text, cls] = stateMap[r.state] || [r.state, ""];
        tr.innerHTML = `
            <td class="name">${escapeHtml(r.book)}</td>
            <td class="c">${r.chapters || "-"}</td>
            <td class="c">${r.images || "-"}</td>
            <td class="c">${fmtSize(r.size)}</td>
            <td class="c ${cls}">${text}</td>`;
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
    $("stopBtn").onclick = stop;
    $("revealBtn").onclick = async () => {
        try {
            await api("/api/reveal", { path: $("outDir").value.trim() });
        } catch (e) {
            alert("打开失败：" + e.message);
        }
    };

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
    ["txtDir", "imgDir", "outDir"].forEach((id) => { $(id).onchange = saveSoon; });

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
        if (!confirm("确定清空图片使用记录？清空后所有图都会被视为未使用，随机不再避开旧图。")) return;
        try {
            await api("/api/usage/clear", {});
            refreshUsage();
            loadImages();
        } catch (e) {
            alert("清空失败：" + e.message);
        }
    };

    renderChips();
    onModeChange();
    refreshUsage();

    // 页面刷新时如果任务还在跑，自动接管轮询
    const st = await api("/api/task/status").catch(() => null);
    if (st) {
        renderTask(st);
        if (st.state === "running") startPolling();
    }
});
