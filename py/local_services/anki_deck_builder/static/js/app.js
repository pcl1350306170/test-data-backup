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
        $('json-path').value = cfg.last_json || '';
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
    } catch (e) {
        showError('加载配置失败：' + e.message);
    }
}

// ── 上传 JSON ─────────────────────────────────────────
$('btn-upload').addEventListener('click', () => $('file-input').click());
$('file-input').addEventListener('change', async () => {
    const file = $('file-input').files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    $('btn-upload').disabled = true;
    try {
        const res = await fetch('/api/upload', { method: 'POST', body: fd });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || '上传失败');
        $('json-path').value = data.path;
        if (!$('apkg-name').value.trim()) {
            $('apkg-name').value = file.name.replace(/\.json$/i, '');
        }
        showToast(`已上传 ${file.name}（${data.count} 条单词）`);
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

$('btn-generate').addEventListener('click', async () => {
    if (generating) return;
    const params = {
        json_path: $('json-path').value.trim(),
        apkg_name: $('apkg-name').value.trim(),
        export_dir: $('export-dir').value.trim(),
        tts_engine: currentEngine(),
        google_cred_path: $('google-cred-path').value.trim(),
        qwen_api_key: $('qwen-api-key').value.trim(),
    };
    if (params.tts_engine === 'cosyvoice') Object.assign(params, collectCvParams());
    if (!params.json_path) return showError('请填写单词 JSON 文件路径，或点「上传 JSON」');
    if (!params.apkg_name) return showError('请输入 APKG 名称');
    if (!params.export_dir) return showError('请填写导出目录');

    generating = true;
    lastExportDir = params.export_dir;
    hideError();
    $('btn-generate').disabled = true;
    $('progress-card').hidden = false;
    $('result-area').hidden = true;
    setProgress(0, '正在启动...');

    try {
        const res = await fetch('/api/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(params),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || '启动生成失败');
        watchTask(data.task_id);
    } catch (e) {
        finishGenerate();
        showError(e.message);
    }
});

function watchTask(taskId) {
    const es = new EventSource(`/api/task/${taskId}/progress`);
    es.onmessage = (ev) => {
        const d = JSON.parse(ev.data);
        if (d.type === 'progress' || d.type === 'state') {
            if (d.status && d.status !== 'running') return;
            setProgress(d.percent || 0,
                `生成中 ${d.current || 0}/${d.total || '?'}（Edge TTS 合成就绪需等待，请耐心等待）`,
                d.word);
        } else if (d.type === 'done') {
            setProgress(100, '完成！卡组已导出到所选目录');
            $('progress-word').textContent = '';
            $('result-area').hidden = false;
            $('btn-download').href = `/api/task/${taskId}/download`;
            finishGenerate();
            es.close();
        } else if (d.type === 'error') {
            setProgress(0, '失败');
            finishGenerate();
            showError('生成失败：' + (d.error || '未知错误'));
            es.close();
        }
    };
    es.onerror = () => { es.close(); };
}

function setProgress(percent, label, word) {
    $('progress-fill').style.width = percent + '%';
    $('progress-percent').textContent = percent + '%';
    if (label) $('progress-label').textContent = label;
    $('progress-word').textContent = word ? `当前单词：${word}` : '';
}

function finishGenerate() {
    generating = false;
    $('btn-generate').disabled = false;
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
    const t = document.createElement('div');
    t.className = 'toast';
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => t.classList.add('show'), 10);
    setTimeout(() => { t.classList.remove('show'); setTimeout(() => t.remove(), 300); }, 3000);
}

// ── CosyVoice 音色面板 ────────────────────────────────
let cvOptionsLoaded = false;
let cvDefaultPromptText = '';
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

// 选中参考音频时自动预填默认文本（与 GUI 行为一致）
$('cv-prompt-audio').addEventListener('change', () => {
    if ($('cv-prompt-audio').value && !$('cv-prompt-text').value.trim()) {
        $('cv-prompt-text').value = cvDefaultPromptText;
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
    switchTab('generate');
    showToast('已填入生成页，可直接生成 APKG');
});

$('btn-clear-log').addEventListener('click', () => {
    $('split-log').textContent = '';
    splitLog('日志已清空');
});

loadAll();
