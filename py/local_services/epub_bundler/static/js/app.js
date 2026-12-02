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
};

const CHECKS = {
    strip_ads: "chkStripAds",
    normalize_paragraphs: "chkNormalize",
    remove_chapter_marks: "chkRemoveMarks",
    overwrite: "chkOverwrite",
};

let pollTimer = null;
let logCursor = 0;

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

function payload() {
    const out = {};
    for (const [key, id] of Object.entries(FIELDS)) {
        const el = $(id);
        out[key] = el.type === "number" ? Number(el.value || 0) : el.value.trim();
    }
    for (const [key, id] of Object.entries(CHECKS)) out[key] = $(id).checked;
    return out;
}

function fillForm(cfg) {
    for (const [key, id] of Object.entries(FIELDS)) {
        if (cfg[key] !== undefined) $(id).value = cfg[key];
    }
    for (const [key, id] of Object.entries(CHECKS)) $(id).checked = !!cfg[key];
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
    $("previewCard").style.display = "";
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

/* ── 任务 ── */

async function start() {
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
        `${st.idx || 0}/${st.total || 0} 本｜成功 ${st.done || 0}｜失败 ${st.failed || 0}｜用时 ${Math.round(secs)}s` +
        (st.message ? "｜" + st.message : "");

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
    // 页面刷新时如果任务还在跑，自动接管轮询
    const st = await api("/api/task/status").catch(() => null);
    if (st) {
        renderTask(st);
        if (st.state === "running") startPolling();
    }
});
