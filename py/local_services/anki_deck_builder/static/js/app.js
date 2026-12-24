// Anki 单词牌组生成器 - 前端逻辑
const $ = (id) => document.getElementById(id);

// ── 主题切换 ──────────────────────────────────────────
function initTheme() {
    const saved = localStorage.getItem('anki_builder_theme');
    const dark = saved ? saved === 'dark'
        : window.matchMedia('(prefers-color-scheme: dark)').matches;
    applyTheme(dark ? 'dark' : 'light');
}

function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    $('theme-toggle').textContent = theme === 'dark' ? '☀️' : '🌙';
}

$('theme-toggle').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    localStorage.setItem('anki_builder_theme', next);
});
initTheme();

// ── 引擎定义 ──────────────────────────────────────────
const ENGINE_LABELS = {
    edge: 'Edge TTS（推荐，免费稳定）',
    cosyvoice: 'CosyVoice 本地（离线，可选音色/复刻）',
    gtts: 'gTTS（非官方，有风险）',
    google_cloud: 'Google Cloud TTS（需API密钥）',
    qwen3: 'Qwen3-TTS（需API密钥）',
};
let engineAvail = {};
let engineReasons = {};

function renderEngines(current) {
    const box = $('engine-radios');
    box.innerHTML = '';
    let chosen = current;
    const availNames = Object.keys(ENGINE_LABELS).filter(n => engineAvail[n]);
    if (!availNames.includes(chosen)) chosen = availNames[0] || 'edge';
    for (const name of Object.keys(ENGINE_LABELS)) {
        const label = document.createElement('label');
        const ok = engineAvail[name];
        const why = ok ? '' : (name === 'cosyvoice' && engineReasons.cosyvoice
            ? `（${engineReasons.cosyvoice}）` : '（依赖未安装）');
        label.innerHTML = `<input type="radio" name="tts-engine" value="${name}"
            ${name === chosen ? 'checked' : ''} ${ok ? '' : 'disabled'}>
            <span class="${ok ? '' : 'disabled'}">${ENGINE_LABELS[name]}${why}</span>`;
        box.appendChild(label);
    }
    toggleEngineExtras();
    box.querySelectorAll('input').forEach(r => r.addEventListener('change', toggleEngineExtras));
}

function currentEngine() {
    const r = document.querySelector('input[name="tts-engine"]:checked');
    return r ? r.value : '';
}

function toggleEngineExtras() {
    const e = currentEngine();
    $('google-cred-item').hidden = e !== 'google_cloud';
    $('qwen-key-item').hidden = e !== 'qwen3';
    $('cosyvoice-item').hidden = e !== 'cosyvoice';
    if (e === 'cosyvoice' && !cvOptionsLoaded) loadCosyvoiceOptions();
}

// ── 页签切换 ────────────────────────────────────────
function switchTab(name) {
    document.querySelectorAll('.tab-btn').forEach(b =>
        b.classList.toggle('active', b.dataset.tab === name));
    document.querySelectorAll('.tab-page').forEach(p =>
        p.hidden = p.id !== 'tab-' + name);
}

document.querySelectorAll('.tab-btn').forEach(b =>
    b.addEventListener('click', () => switchTab(b.dataset.tab)));

// ── 配置加载 ──────────────────────────────────────────
let savedCfg = {};

async function loadAll() {
    try {
        const [cfg, eng] = await Promise.all([
            fetch('/api/config').then(r => r.json()),
            fetch('/api/engines').then(r => r.json()),
        ]);
        engineAvail = eng.available || {};
        engineReasons = eng.reasons || {};
        $('json-path').value = (cfg.last_json_list && cfg.last_json_list.length)
            ? cfg.last_json_list.join('\n')
            : (cfg.last_json || '');
        updateBatchHint();
        $('apkg-name').value = cfg.last_apkg_name || '';
        $('export-dir').value = cfg.export_dir || '';
        $('google-cred-path').value = cfg.google_cred_path || '';
        $('qwen-api-key').value = cfg.qwen_api_key || '';
        savedCfg = cfg;
        renderEngines(cfg.tts_engine);
        // 长句拆单词页：回填配置 + 启动时自动更新过滤词（对应原 GUI 行为）
        $('word-file-path').value = cfg.word_file_path || '';
        $('exclude-text').value = (cfg.exclude_words || []).join('\n');
        if (cfg.word_file_path) loadLibrary(true);
        // 造句页：回填配置 + 检查本地模型
        $('llm-json-path').value = cfg.llm_json_path || '';
        $('llm-categories').value = cfg.llm_categories || '职场, 家庭, 国际关系, 史诗战争';
        $('llm-example-count').value = cfg.llm_example_count || '1';
        $('llm-sentence-count').value = cfg.llm_sentence_count || '1';
        $('llm-level').value = cfg.llm_level || '中级';
        lastExampleJsons = (cfg.last_example_json_list && cfg.last_example_json_list.length)
            ? cfg.last_example_json_list
            : (cfg.last_example_json ? [cfg.last_example_json] : []);
        $('btn-llm-to-generate').disabled = !lastExampleJsons.length;
        updateLlmBatchHint();
        loadLlmStatus();
        // 未完成的任务（暂停/停止/关机中断），并接管仍在运行的任务进度
        const jobs = await loadJobs();
        const running = jobs.find(j => j.status === 'running');
        if (running && !currentTaskId) attachRunningJob(running);
    } catch (e) {
        showError('加载配置失败：' + e.message);
    }
}

// ── 批量输入：每行一个 JSON 路径（自动去掉「复制为路径」自带的引号）────
function parseJsonPathLines(text) {
    const seen = new Set();
    const out = [];
    for (const raw of (text || '').split(/\r?\n/)) {
        let p = raw.trim();
        if (!p) continue;
        p = p.replace(/^["']+|["']+$/g, '').trim();
        if (!p) continue;
        const key = p.toLowerCase();
        if (seen.has(key)) continue;
        seen.add(key);
        out.push(p);
    }
    return out;
}

function collectJsonPaths() {
    return parseJsonPathLines($('json-path').value);
}

function updateBatchHint() {
    const paths = collectJsonPaths();
    const n = paths.length;
    $('batch-hint').textContent = n ? `已识别 ${n} 个文件` : '';
    // 多个文件时卡组名自动取自文件名，无需手填
    const batch = n > 1;
    $('apkg-name').disabled = batch;
    $('apkg-name-hint').textContent = batch
        ? '批量模式：每个 JSON 生成一个 apkg，名称自动取自文件名'
        : '';
}

$('json-path').addEventListener('input', updateBatchHint);

// ── 上传 JSON ─────────────────────────────────────────
$('btn-upload').addEventListener('click', () => $('file-input').click());
$('file-input').addEventListener('change', async () => {
    const files = Array.from($('file-input').files || []);
    if (!files.length) return;
    $('btn-upload').disabled = true;
    const added = [];
    try {
        for (const file of files) {
            const fd = new FormData();
            fd.append('file', file);
            const res = await fetch('/api/upload', { method: 'POST', body: fd });
            const data = await res.json();
            if (!res.ok) throw new Error(`${file.name}：${data.detail || '上传失败'}`);
            added.push(data.path);
            if (files.length === 1 && !$('apkg-name').value.trim()) {
                $('apkg-name').value = file.name.replace(/\.json$/i, '');
            }
            showToast(`已上传 ${file.name}（${data.count} 条单词）`);
        }
        const existing = collectJsonPaths();
        $('json-path').value = existing.concat(added).join('\n');
        updateBatchHint();
    } catch (e) {
        showError(e.message);
    } finally {
        $('btn-upload').disabled = false;
        $('file-input').value = '';
    }
});

// ── 生成任务 ──────────────────────────────────────────
let generating = false;
let lastExportDir = '';
let currentTaskId = null;
let currentEs = null;
let taskStatus = '';      // running / paused / stopped / done / error
let haltRequested = '';   // '' / paused / stopped

$('btn-generate').addEventListener('click', async () => {
    if (generating) return;
    const paths = collectJsonPaths();
    const params = {
        json_paths: paths,
        apkg_name: $('apkg-name').value.trim(),
        export_dir: $('export-dir').value.trim(),
        tts_engine: currentEngine(),
        google_cred_path: $('google-cred-path').value.trim(),
        qwen_api_key: $('qwen-api-key').value.trim(),
    };
    if (params.tts_engine === 'cosyvoice') Object.assign(params, collectCvParams());
    if (!paths.length) return showError('请填写至少一个单词 JSON 路径，或点「上传 JSON」');
    if (paths.length === 1 && !params.apkg_name) return showError('请输入 APKG 名称');
    if (!params.export_dir) return showError('请填写导出目录');

    generating = true;
    lastExportDir = params.export_dir;
    hideError();
    $('btn-generate').disabled = true;
    $('progress-card').hidden = false;
    $('result-area').hidden = true;
    $('gen-log').textContent = '';
    setProgress(0, '正在启动...');

    try {
        const res = await fetch('/api/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(params),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || '启动生成失败');
        taskStatus = 'running';
        haltRequested = '';
        watchTask(data.task_id);
        updateTaskControls();
    } catch (e) {
        finishGenerate();
        showError(e.message);
    }
});

function watchTask(taskId) {
    if (currentEs) { currentEs.close(); currentEs = null; }
    currentTaskId = taskId;
    const es = new EventSource(`/api/task/${taskId}/progress`);
    currentEs = es;
    es.onmessage = (ev) => {
        const d = JSON.parse(ev.data);
        if (d.type === 'progress' || d.type === 'state') {
            if (d.status && d.status !== 'running') return;
            taskStatus = 'running';
            haltRequested = d.halt_requested || '';
            setProgress(d.percent || 0,
                `生成中 ${d.current || 0}/${d.total || '?'}`,
                d.word, d.kind);
            $('progress-file').textContent = (d.file_count || 1) > 1
                ? `文件 ${(d.file_index || 0) + 1}/${d.file_count}：${d.file_name || ''}` +
                  `（本文件 ${d.file_current || 0}/${d.file_total || '?'}）`
                : (d.file_name ? `文件：${d.file_name}` : '');
            updateTaskControls();
        } else if (d.type === 'done') {
            const files = d.files || [];
            const okCount = files.filter(f => f.status === 'done').length;
            setProgress(100, files.length > 1
                ? `完成！已导出 ${okCount}/${files.length} 个卡组`
                : '完成！卡组已导出到所选目录');
            $('progress-word').textContent = '';
            $('progress-file').textContent = '';
            renderResultFiles(taskId, files);
            $('result-area').hidden = false;
            finishGenerate('done');
            es.close();
        } else if (d.type === 'paused' || d.type === 'stopped') {
            haltRequested = '';
            setProgress(d.percent || 0,
                d.type === 'paused'
                    ? '已暂停：已合成的音频已保留，可随时继续'
                    : '已停止：已合成的音频已保留，可随时继续',
                d.word);
            finishGenerate(d.type);
            es.close();
        } else if (d.type === 'error') {
            setProgress(0, '失败');
            finishGenerate('error');
            showError('生成失败：' + (d.error || '未知错误'));
            es.close();
        } else if (d.type === 'logs') {
            // 订阅/重连时的全量日志回放：替换面板内容（避免重复追加）
            const box = $('gen-log');
            const lines = d.lines || [];
            box.textContent = lines.length ? lines.join('\n') + '\n' : '';
            box.scrollTop = box.scrollHeight;
        } else if (d.type === 'log') {
            appendGenLog(d.message);
        }
    };
    es.onerror = () => { es.close(); currentEs = null; };
}

function appendGenLog(line) {
    const box = $('gen-log');
    if (!box) return;
    box.textContent += line + '\n';
    box.scrollTop = box.scrollHeight;
}

$('btn-clear-gen-log').addEventListener('click', () => {
    $('gen-log').textContent = '';
});

function setProgress(percent, label, word, kind) {
    $('progress-fill').style.width = percent + '%';
    $('progress-percent').textContent = percent + '%';
    if (label) $('progress-label').textContent = label;
    const kindLabel = kind === 'sentence' ? '句子' : '单词';
    $('progress-word').textContent = word ? `当前${kindLabel}：${word}` : '';
}

function finishGenerate(status) {
    generating = false;
    taskStatus = status || '';
    haltRequested = '';
    $('btn-generate').disabled = false;
    updateTaskControls();
    loadJobs();
}

// ── 任务结果下载列表 ────────────────
function renderResultFiles(taskId, files) {
    const box = $('result-files');
    box.innerHTML = '';
    const list = files && files.length ? files : [{ status: 'done', apkg_name: '' }];
    list.forEach((f, idx) => {
        if (f.status !== 'done') return;
        const a = document.createElement('a');
        a.className = 'primary';
        a.href = `/api/task/${taskId}/download?index=${idx}`;
        a.textContent = list.length > 1
            ? `⬇ ${f.apkg_name || 'APKG'}.apkg`
            : '⬇ 下载 APKG';
        box.appendChild(a);
    });
}

// ── 暂停 / 继续 / 停止 ────────────────────────────────
function updateTaskControls() {
    const running = taskStatus === 'running';
    const resumable = taskStatus === 'paused' || taskStatus === 'stopped';
    $('task-controls').hidden = !(running || resumable);
    $('btn-pause').hidden = !running;
    $('btn-stop').hidden = !running;
    $('btn-resume').hidden = !resumable;
    $('btn-pause').disabled = !!haltRequested;
    $('btn-stop').disabled = !!haltRequested;
    $('task-halt-hint').textContent = haltRequested
        ? (haltRequested === 'paused' ? '暂停中…当前这条音频合成完就停'
                                      : '停止中…当前这条音频合成完就停')
        : '';
}

async function taskAction(action) {
    if (!currentTaskId) return;
    try {
        const res = await fetch(`/api/task/${currentTaskId}/${action}`, { method: 'POST' });
        const d = await res.json();
        if (!res.ok) throw new Error(d.detail || '操作失败');
        if (action === 'resume') {
            haltRequested = '';
            taskStatus = 'running';
            $('result-area').hidden = true;
            watchTask(currentTaskId);
        } else {
            haltRequested = action === 'pause' ? 'paused' : 'stopped';
        }
        updateTaskControls();
        loadJobs();
    } catch (e) {
        showToast('⚠ ' + e.message);
    }
}

$('btn-pause').addEventListener('click', () => taskAction('pause'));
$('btn-stop').addEventListener('click', () => taskAction('stop'));
$('btn-resume').addEventListener('click', () => taskAction('resume'));

// ── 未完成的任务 ──────────────────────────────────────
const JOB_STATUS_TEXT = {
    running: '运行中',
    paused: '已暂停',
    stopped: '已停止',
    interrupted: '上次被中断（关机/强退）',
    error: '出错',
};

function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
        c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

async function loadJobs() {
    try {
        const d = await fetch('/api/jobs').then(r => r.json());
        const jobs = d.jobs || [];
        renderJobs(jobs);
        return jobs;
    } catch (e) {
        return [];
    }
}

function renderJobs(jobs) {
    const box = $('jobs-list');
    box.innerHTML = '';
    $('jobs-card').hidden = !jobs.length;
    for (const job of jobs) {
        const row = document.createElement('div');
        row.className = 'job-item';

        const info = document.createElement('div');
        info.className = 'job-info';
        const fileInfo = (job.file_count || 0) > 1
            ? ` · 文件 ${job.status === 'done' ? job.file_count : (job.file_index || 0) + 1}/${job.file_count}`
            : '';
        info.innerHTML = `<b>${escapeHtml(job.apkg_name || '(未命名)')}</b>` +
            `<span class="job-status">${escapeHtml(JOB_STATUS_TEXT[job.status] || job.status)}${escapeHtml(fileInfo)}</span>` +
            `<div class="hint">${escapeHtml(job.json_path || '')}` +
            ((job.file_count || 0) > 1 ? ` 等 ${job.file_count} 个文件` : '') + `</div>` +
            (job.error ? `<div class="hint">⚠ ${escapeHtml(job.error)}</div>` : '');

        const btns = document.createElement('div');
        btns.className = 'job-btns';
        const running = job.status === 'running';

        const resumeBtn = document.createElement('button');
        resumeBtn.className = 'secondary small';
        resumeBtn.textContent = '▶ 继续';
        resumeBtn.disabled = running;
        resumeBtn.addEventListener('click', () => resumeJob(job.id));

        const delBtn = document.createElement('button');
        delBtn.className = 'secondary small';
        delBtn.textContent = '🗑 丢弃';
        delBtn.disabled = running;
        delBtn.addEventListener('click', () => discardJob(job.id, job.apkg_name));

        btns.append(resumeBtn, delBtn);
        row.append(info, btns);
        box.appendChild(row);
    }
}

async function resumeJob(id) {
    try {
        const res = await fetch(`/api/task/${id}/resume`, { method: 'POST' });
        const d = await res.json();
        if (!res.ok) throw new Error(d.detail || '继续失败');
        generating = true;
        taskStatus = 'running';
        haltRequested = '';
        $('btn-generate').disabled = true;
        $('progress-card').hidden = false;
        $('result-area').hidden = true;
        setProgress(0, '正在继续任务…');
        watchTask(id);
        updateTaskControls();
        loadJobs();
        showToast('已继续任务，已合成的音频不会重复合成');
    } catch (e) {
        showToast('⚠ ' + e.message);
    }
}

async function discardJob(id, name) {
    if (!(await lConfirm(`确定丢弃任务「${name || id}」？已合成的音频会一并删除。`))) return;
    try {
        const res = await fetch(`/api/task/${id}`, { method: 'DELETE' });
        const d = await res.json();
        if (!res.ok) throw new Error(d.detail || '丢弃失败');
        if (currentTaskId === id) {
            currentTaskId = null;
            taskStatus = '';
            haltRequested = '';
            updateTaskControls();
        }
        loadJobs();
        showToast('任务已丢弃');
    } catch (e) {
        showToast('⚠ ' + e.message);
    }
}

$('btn-refresh-jobs').addEventListener('click', loadJobs);

function attachRunningJob(job) {
    generating = true;
    taskStatus = 'running';
    haltRequested = '';
    $('btn-generate').disabled = true;
    $('progress-card').hidden = false;
    $('result-area').hidden = true;
    setProgress(0, '检测到进行中的任务，已接管进度显示…');
    watchTask(job.id);
    updateTaskControls();
}

$('btn-open-dir').addEventListener('click', async () => {
    try {
        const res = await fetch('/api/open-dir', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path: lastExportDir }),
        });
        if (!res.ok) {
            const d = await res.json();
            throw new Error(d.detail || '打开失败');
        }
    } catch (e) {
        showError(e.message);
    }
});

// ── 提示组件 ──────────────────────────────────────────
function showError(msg) {
    $('error-card').hidden = false;
    $('error-msg').textContent = '⚠ ' + msg;
}

function hideError() {
    $('error-card').hidden = true;
}

function showToast(msg) {
    layer.msg(_layerEsc(msg), { time: 3000 });
}

function _layerEsc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\n/g, '<br>');
}

// layer.confirm 的 Promise 封装：确定 → true，取消/关闭 → false
function lConfirm(msg) {
    return new Promise(resolve => {
        layer.confirm(_layerEsc(msg), { title: '确认', icon: 3, btn: ['确定', '取消'] }, idx => {
            layer.close(idx); resolve(true);
        }, idx => { layer.close(idx); resolve(false); });
    });
}

// ── CosyVoice 音色面板 ────────────────────────────────
let cvOptionsLoaded = false;
let cvDefaultPromptText = '';
let cvPromptTexts = {};
let cvPreviewUrl = null;

function fillSelect(sel, options, current, emptyLabel) {
    sel.innerHTML = '';
    if (emptyLabel !== undefined) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = emptyLabel;
        sel.appendChild(opt);
    }
    for (const v of options) {
        const opt = document.createElement('option');
        opt.value = typeof v === 'string' ? v : v.path;
        opt.textContent = typeof v === 'string' ? (v || '无（普通音色）') : v.name;
        sel.appendChild(opt);
    }
    sel.value = current || '';
    if (sel.selectedIndex < 0) sel.selectedIndex = 0;
}

async function loadCosyvoiceOptions() {
    try {
        const opt = await fetch('/api/cosyvoice/options').then(r => r.json());
        cvDefaultPromptText = opt.default_prompt_text || '';
        cvPromptTexts = {};
        (opt.prompts || []).forEach(p => { cvPromptTexts[p.path] = p.text || ''; });
        fillSelect($('cv-spk'), opt.spk_options || [], savedCfg.cosyvoice_spk || '英文女');
        fillSelect($('cv-style'), opt.style_options || [], savedCfg.cosyvoice_style || '');
        fillSelect($('cv-speed'), opt.speed_options || [], savedCfg.cosyvoice_speed || '1.0');
        fillSelect($('cv-prompt-audio'), opt.prompts || [],
            savedCfg.cosyvoice_prompt_audio || '', '不复刻（使用预置音色）');
        $('cv-prompt-text').value = savedCfg.cosyvoice_prompt_text || '';
        $('cv-prompt-hint').textContent = opt.prompts && opt.prompts.length
            ? `参考音色目录：${opt.tts_dir}（${opt.prompts.length} 个音频，与 voice_tts 共享）`
            : `参考音色目录为空或不可读：${opt.tts_dir || '未配置'}`;
        cvOptionsLoaded = true;
    } catch (e) {
        showToast('⚠ 加载 CosyVoice 选项失败：' + e.message);
    }
}

function collectCvParams() {
    return {
        spk: $('cv-spk').value,
        style: $('cv-style').value,
        speed: $('cv-speed').value,
        prompt_audio: $('cv-prompt-audio').value,
        prompt_text: $('cv-prompt-text').value.trim(),
    };
}

// 选中参考音频时直接覆盖为该音频对应的参考文本（来自 prompt_texts.json 字典）
$('cv-prompt-audio').addEventListener('change', () => {
    const path = $('cv-prompt-audio').value;
    if (path) {
        $('cv-prompt-text').value = cvPromptTexts[path] || cvDefaultPromptText || '';
    } else {
        $('cv-prompt-text').value = '';
    }
});

$('btn-prompt-play').addEventListener('click', () => {
    const path = $('cv-prompt-audio').value;
    if (!path) return showToast('⚠ 请先选择一个参考音频');
    const audio = $('cv-audio');
    audio.src = '/api/cosyvoice/prompt-play?path=' + encodeURIComponent(path);
    audio.hidden = false;
    audio.play().catch(() => {});
});

$('btn-cv-preview').addEventListener('click', async () => {
    const btn = $('btn-cv-preview');
    const status = $('cv-preview-status');
    if (btn.disabled) return;
    if (generating) return showToast('⚠ 生成任务进行中，请等待完成后再试听');
    const params = collectCvParams();
    if (params.prompt_audio && !params.prompt_text) {
        return showToast('⚠ 音色复刻需填写参考音频对应的文字内容');
    }
    btn.disabled = true;
    status.textContent = '正在加载模型并合成…（首次约 1~2 分钟，请耐心等待）';
    try {
        const res = await fetch('/api/cosyvoice/preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(params),
        });
        if (!res.ok) {
            const d = await res.json().catch(() => ({}));
            throw new Error(d.detail || `试听失败（HTTP ${res.status}）`);
        }
        const blob = await res.blob();
        if (cvPreviewUrl) URL.revokeObjectURL(cvPreviewUrl);
        cvPreviewUrl = URL.createObjectURL(blob);
        const audio = $('cv-audio');
        audio.src = cvPreviewUrl;
        audio.hidden = false;
        audio.play().catch(() => {});
        status.textContent = '试听已就绪，可调整参数后重新合成';
    } catch (e) {
        status.textContent = '';
        showToast('⚠ ' + e.message);
    } finally {
        btn.disabled = false;
    }
});

// ── 长句拆单词（迁移自 Anki长句拆单词.pyw）────────────
function splitLog(msg) {
    const ts = new Date().toLocaleString('zh-CN', { hour12: false });
    const box = $('split-log');
    box.textContent += `[${ts}] ${msg}\n`;
    box.scrollTop = box.scrollHeight;
}

async function postJson(url, body) {
    const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || '请求失败');
    return data;
}

async function loadLibrary(silent) {
    const path = $('word-file-path').value.trim();
    if (!path) {
        if (!silent) splitLog('⚠ 请先填写词库文件路径');
        return;
    }
    try {
        const d = await postJson('/api/split/load-file', { word_file_path: path });
        $('exclude-text').value = d.exclude_words.join('\n');
        const msg = `${silent ? '自动更新' : '加载'}过滤词：词库 ${d.library_count} 个单词，新增过滤词 ${d.new_exclude} 个，总计 ${d.exclude_words.length} 个`;
        splitLog(msg);
        if (!silent) showToast(msg);
    } catch (e) {
        splitLog('⚠ ' + e.message);
        if (!silent) showToast('⚠ ' + e.message);
    }
}

$('btn-load-lib').addEventListener('click', () => loadLibrary(false));

$('btn-upload-lib').addEventListener('click', () => $('lib-file-input').click());
$('lib-file-input').addEventListener('change', async () => {
    const file = $('lib-file-input').files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    try {
        const res = await fetch('/api/upload', { method: 'POST', body: fd });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || '上传失败');
        $('word-file-path').value = data.path;
        splitLog(`已上传词库 ${file.name}（${data.count} 条），拆分结果将写回上传副本`);
        await loadLibrary(false);
    } catch (e) {
        splitLog('⚠ ' + e.message);
        showToast('⚠ ' + e.message);
    } finally {
        $('lib-file-input').value = '';
    }
});

$('btn-split').addEventListener('click', async () => {
    const sentence = $('sentence-text').value.trim();
    if (!sentence) return showToast('⚠ 请输入要拆分的句子');
    const path = $('word-file-path').value.trim();
    if (!path) return showToast('⚠ 请先选择词库文件');
    $('btn-split').disabled = true;
    try {
        const d = await postJson('/api/split', {
            word_file_path: path,
            sentence,
            exclude_text: $('exclude-text').value,
        });
        d.logs.forEach(splitLog);
        $('exclude-text').value = d.exclude_words.join('\n');
        showToast(`拆分完成！新增 ${d.added}，跳过 ${d.skipped}`);
    } catch (e) {
        splitLog('⚠ ' + e.message);
        showToast('⚠ ' + e.message);
    } finally {
        $('btn-split').disabled = false;
    }
});

$('btn-save-exclude').addEventListener('click', async () => {
    try {
        const d = await postJson('/api/split/config', {
            exclude_text: $('exclude-text').value,
            word_file_path: $('word-file-path').value.trim(),
        });
        $('exclude-text').value = d.exclude_words.join('\n');
        splitLog(`配置已保存（过滤词 ${d.exclude_words.length} 个）`);
        showToast('过滤词已保存');
    } catch (e) {
        showToast('⚠ ' + e.message);
    }
});

$('btn-to-generate').addEventListener('click', () => {
    const path = $('word-file-path').value.trim();
    if (!path) return showToast('⚠ 请先选择词库文件');
    $('json-path').value = path;
    updateBatchHint();
    switchTab('generate');
    showToast('已填入生成页，可直接生成 APKG');
});

$('btn-clear-log').addEventListener('click', () => {
    $('split-log').textContent = '';
    splitLog('日志已清空');
});

// ── 本地大模型造句（Ollama）：逐词重造单词 JSON 的 Example/ExampleTranslator ──
let lastExampleJsons = [];
let llmPolling = null;

function updateLlmBatchHint() {
    const n = parseJsonPathLines($('llm-json-path').value).length;
    $('llm-batch-hint').textContent = n ? `已识别 ${n} 个文件` : '';
}

$('llm-json-path').addEventListener('input', updateLlmBatchHint);

function parseCategories(text) {
    const seen = new Set();
    const out = [];
    for (const raw of (text || '').split(/[,，、;；\n]+/)) {
        const c = raw.trim();
        if (c && !seen.has(c)) { seen.add(c); out.push(c); }
    }
    return out;
}

async function loadLlmStatus() {
    const status = $('llm-status');
    const sel = $('llm-model');
    try {
        const d = await fetch('/api/llm/status').then(r => r.json());
        renderLlmPresets(d.preset_categories || []);
        if (d.available && (d.models || []).length) {
            fillSelect(sel, d.models, savedCfg.ollama_model || '');
            status.textContent = `Ollama 在线（${d.host}），${d.models.length} 个模型可选`;
        } else {
            sel.innerHTML = '<option value="">（无可用模型）</option>';
            status.textContent = d.available
                ? '⚠ Ollama 在线但没有已安装的模型（请先 ollama pull <模型>）'
                : `⚠ 本地模型不可用：${d.reason}`;
        }
    } catch (e) {
        status.textContent = `⚠ 检查本地模型失败：${e.message}`;
    }
}

function renderLlmPresets(presets) {
    const row = $('llm-preset-row');
    row.innerHTML = '';
    (presets || []).forEach(name => {
        const b = document.createElement('button');
        b.className = 'secondary small';
        b.textContent = '+' + name;
        b.addEventListener('click', () => {
            const cats = parseCategories($('llm-categories').value);
            if (!cats.includes(name)) cats.push(name);
            $('llm-categories').value = cats.join(', ');
        });
        row.appendChild(b);
    });
}

$('btn-save-categories').addEventListener('click', async () => {
    const cats = parseCategories($('llm-categories').value);
    try {
        const d = await postJson('/api/llm/config', { categories: cats });
        $('llm-categories').value = d.categories.join(', ');
        savedCfg.llm_categories = d.categories.join(', ');
        showToast(`主题已保存（${d.categories.length} 个）`);
    } catch (e) {
        showToast('⚠ ' + e.message);
    }
});

$('btn-llm-upload').addEventListener('click', () => $('llm-file-input').click());
$('llm-file-input').addEventListener('change', async () => {
    const files = Array.from($('llm-file-input').files || []);
    if (!files.length) return;
    const added = [];
    try {
        for (const file of files) {
            const fd = new FormData();
            fd.append('file', file);
            const res = await fetch('/api/upload', { method: 'POST', body: fd });
            const data = await res.json();
            if (!res.ok) throw new Error(`${file.name}：${data.detail || '上传失败'}`);
            added.push(data.path);
        }
        const existing = parseJsonPathLines($('llm-json-path').value);
        const keys = new Set(existing.map(p => p.toLowerCase()));
        const merged = existing.concat(added.filter(p => !keys.has(p.toLowerCase())));
        $('llm-json-path').value = merged.join('\n');
        updateLlmBatchHint();
        showToast(`已上传 ${files.length} 个文件，造句将写回上传副本`);
    } catch (e) {
        showToast('⚠ ' + e.message);
    } finally {
        $('llm-file-input').value = '';
    }
});

$('btn-llm-generate').addEventListener('click', async () => {
    const btn = $('btn-llm-generate');
    if (btn.disabled) return;
    const jsonPaths = parseJsonPathLines($('llm-json-path').value);
    if (!jsonPaths.length) return showToast('⚠ 请填写单词 JSON 文件路径');
    const exampleCount = parseInt($('llm-example-count').value, 10);
    if (!(exampleCount >= 1 && exampleCount <= 10)) return showToast('⚠ 每词例句数需为 1~10');
    const sentenceCount = parseInt($('llm-sentence-count').value, 10);
    if (!(sentenceCount >= 1 && sentenceCount <= 5)) return showToast('⚠ 每例句句子数需为 1~5');
    const params = {
        json_paths: jsonPaths,
        categories: parseCategories($('llm-categories').value),
        example_count: exampleCount,
        sentence_count: sentenceCount,
        level: $('llm-level').value,
        model: $('llm-model').value,
    };
    btn.disabled = true;
    hideError();
    $('llm-preview-card').hidden = true;
    $('llm-progress-card').hidden = false;
    $('llm-progress-label').textContent = '正在启动…';
    try {
        const d = await postJson('/api/llm/generate', params);
        const paths = d.json_paths || (d.json_path ? [d.json_path] : []);
        $('llm-result-path').textContent = paths.length > 1
            ? `共 ${paths.length} 个文件：` + paths.join('；')
            : (paths[0] || '');
        pollLlmTask(d.task_id);
    } catch (e) {
        $('llm-progress-card').hidden = true;
        btn.disabled = false;
        showError(e.message);
        showToast('⚠ ' + e.message);
    }
});

function pollLlmTask(taskId) {
    if (llmPolling) clearInterval(llmPolling);
    const finish = (err) => {
        clearInterval(llmPolling);
        llmPolling = null;
        $('btn-llm-generate').disabled = false;
        $('llm-progress-card').hidden = true;
        if (err) showError(err);
    };
    const tick = async () => {
        try {
            const res = await fetch(`/api/llm/task/${taskId}`);
            const t = await res.json();
            if (!res.ok) throw new Error(t.detail || '查询任务失败');
            $('llm-progress-label').textContent = t.message || '生成中…';
            if (t.status === 'done') {
                finish();
                lastExampleJsons = (t.json_paths && t.json_paths.length)
                    ? t.json_paths
                    : (t.json_path ? [t.json_path] : []);
                const totalInfo = `共 ${t.total_words || 0} 词，已重造 ${(t.results || []).length} 词`;
                $('llm-result-path').textContent = lastExampleJsons.length > 1
                    ? `${lastExampleJsons.length} 个文件（${totalInfo}）：` + lastExampleJsons.join('；')
                    : (lastExampleJsons[0] || '') + `（${totalInfo}）`;
                $('btn-llm-to-generate').disabled = !lastExampleJsons.length;
                renderExamplePreview(t.results || []);
                showToast(t.message || '造句完成');
            } else if (t.status === 'error') {
                finish('造句失败：' + (t.error || '未知错误'));
            }
        } catch (e) {
            finish('造句任务查询失败：' + e.message);
        }
    };
    tick();
    llmPolling = setInterval(tick, 1500);
}

function renderExamplePreview(results) {
    const box = $('llm-preview');
    box.innerHTML = '';
    $('llm-preview-card').hidden = !results.length;
    if (!results.length) return;
    const hasFile = results.some(r => r.File);
    const table = document.createElement('table');
    table.className = 'preview-table';
    table.innerHTML = '<tr>' + (hasFile ? '<th>文件</th>' : '') +
        '<th>单词</th><th>例句（Example）</th><th>例句翻译（ExampleTranslator）</th></tr>';
    for (const r of results) {
        const tr = document.createElement('tr');
        tr.innerHTML = (hasFile ? `<td>${escapeHtml(r.File || '')}</td>` : '') +
            `<td>${escapeHtml(r.Word || '')}</td>` +
            `<td class="en">${escapeHtml(r.Example || '')}</td>` +
            `<td>${escapeHtml(r.ExampleTranslator || '')}</td>`;
        table.appendChild(tr);
    }
    box.appendChild(table);
    const note = document.createElement('div');
    note.className = 'hint';
    note.textContent = '已直接写回原 JSON（只改了 Example / ExampleTranslator），点「填入生成页」即可制作卡组。';
    box.appendChild(note);
}

$('btn-llm-to-generate').addEventListener('click', () => {
    if (!lastExampleJsons.length) return showToast('⚠ 还没有已造句的 JSON');
    $('json-path').value = lastExampleJsons.join('\n');
    updateBatchHint();
    switchTab('generate');
    showToast(lastExampleJsons.length > 1
        ? `已填入生成页（${lastExampleJsons.length} 个文件），可直接批量生成 APKG`
        : '已填入生成页，可直接生成 APKG');
});

loadAll();
