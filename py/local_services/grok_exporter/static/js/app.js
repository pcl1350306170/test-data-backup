/* Grok 会话导出工具 - 前端逻辑 */
(() => {
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const state = {
    loaded: false,
    path: '',
    size: 0,
    sessions: [],         // 元信息列表
    selected: new Set(),  // 选中的会话 index
    search: '',
    sortBy: 'index',
    sortDesc: false,
    taskId: null,
    polling: null,
    lastResultDir: '',
  };

  // 导出前编辑覆盖（按预览上下文隔离，仅内存保存；重新加载 JSON / 刷新页面后清空）
  const edits = new Map(); // contextKey -> { mode, format, index, selectedSig, optionsSig, text }

  // layer 弹层内容按 HTML 渲染，纯文本先转义并把换行变成 <br>
  function _layerEsc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\n/g, '<br>');
  }

  // ── 通用：toast / fetch 包装 ─────────────────────
  function toast(msg, type = '') {
    const icon = type === 'ok' ? 1 : (type === 'err' ? 2 : 0);
    layer.msg(_layerEsc(msg), { time: 3500, icon: icon });
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      ...opts,
      body: opts.body && typeof opts.body !== 'string' ? JSON.stringify(opts.body) : opts.body,
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        if (j && j.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  // ── ① 文件选择 ────────────────────────────────────
  $('#btn-pick-file').addEventListener('click', async () => {
    try {
      const r = await api('/api/pick_file', { method: 'POST', body: {} });
      if (r.path) { $('#path-input').value = r.path; await loadJson(r.path); }
    } catch (e) { toast('打开文件对话框失败：' + e.message, 'err'); }
  });

  $('#btn-load-path').addEventListener('click', async () => {
    const p = $('#path-input').value.trim();
    if (!p) return toast('请输入 JSON 文件路径', 'err');
    await loadJson(p);
  });

  $('#btn-reload').addEventListener('click', async () => {
    if (!state.path) return toast('尚未加载文件', 'err');
    await loadJson(state.path);
  });

  // 拖拽 → 上传文件
  const zone = $('#drop-zone');
  ['dragenter', 'dragover'].forEach(ev => zone.addEventListener(ev, (e) => {
    e.preventDefault(); e.stopPropagation();
    zone.classList.add('dragover');
  }));
  ['dragleave', 'drop'].forEach(ev => zone.addEventListener(ev, (e) => {
    e.preventDefault(); e.stopPropagation();
    zone.classList.remove('dragover');
  }));
  zone.addEventListener('drop', async (e) => {
    const file = e.dataTransfer.files && e.dataTransfer.files[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.json')) return toast('请拖入 .json 文件', 'err');
    await uploadFile(file);
  });

  async function uploadFile(file) {
    try {
      toast('上传中…');
      const fd = new FormData();
      fd.append('file', file);
      const res = await fetch('/api/upload', { method: 'POST', body: fd });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        throw new Error(j.detail || ('HTTP ' + res.status));
      }
      const data = await res.json();
      applyLoadResult(data);
      toast('上传解析完成', 'ok');
    } catch (e) {
      toast('上传失败：' + e.message, 'err');
    }
  }

  async function loadJson(path) {
    try {
      const data = await api('/api/load', { method: 'POST', body: { path } });
      applyLoadResult(data);
      toast('加载成功', 'ok');
    } catch (e) {
      $('#file-info').textContent = '加载失败：' + e.message;
      toast('加载失败：' + e.message, 'err');
    }
  }

  function applyLoadResult(data) {
    edits.clear();
    state.loaded = true;
    state.path = data.path;
    state.size = data.size;
    state.sessions = data.sessions;
    state.selected = new Set(data.sessions.map(s => s.index));
    $('#file-info').innerHTML = formatFileInfo(data);
    $('#stat-conv').textContent = data.summary.conversation_count;
    $('#stat-msg').textContent = data.summary.message_count;
    $('#stat-user').textContent = data.summary.human_count;
    $('#stat-grok').textContent = data.summary.grok_count;
    if (!$('#output-dir').value) $('#output-dir').value = data.default_output_dir;
    renderSessionTable();
  }

  function formatFileInfo(data) {
    const sizeMb = (data.size / 1024 / 1024).toFixed(2);
    return `<strong>路径：</strong>${data.path}<br><strong>大小：</strong>${data.size.toLocaleString()} 字节（${sizeMb} MB）`;
  }

  // ── ③ 会话表 ──────────────────────────────────────
  function filteredSortedSessions() {
    const q = state.search.trim().toLowerCase();
    let list = state.sessions.filter(s => !q || s.title.toLowerCase().includes(q));
    const k = state.sortBy;
    list.sort((a, b) => {
      const av = a[k], bv = b[k];
      if (av === bv) return a.index - b.index;
      return av < bv ? -1 : 1;
    });
    if (state.sortDesc) list.reverse();
    return list;
  }

  function renderSessionTable() {
    const tbody = $('#session-tbody');
    const list = filteredSortedSessions();
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="9" class="empty">' + (state.loaded ? '无匹配会话' : '尚未加载数据') + '</td></tr>';
    } else {
      tbody.innerHTML = list.map(s => `
        <tr data-index="${s.index}">
          <td><input type="checkbox" class="row-check" data-index="${s.index}" ${state.selected.has(s.index) ? 'checked' : ''}></td>
          <td>${s.index}</td>
          <td class="title-cell" title="${escapeAttr(s.title)}">${escapeHtml(s.title)}</td>
          <td class="w-num">${s.message_count}</td>
          <td class="w-num">${s.human_count}</td>
          <td class="w-num">${s.grok_count}</td>
          <td class="w-time">${s.create_time}</td>
          <td class="w-time">${s.modify_time}</td>
          <td><button class="link-btn" data-preview="${s.index}">预览</button></td>
        </tr>
      `).join('');
    }
    $$('#session-tbody .row-check').forEach(cb => {
      cb.addEventListener('change', () => {
        const idx = Number(cb.dataset.index);
        if (cb.checked) state.selected.add(idx); else state.selected.delete(idx);
        updateSelectionCount();
      });
    });
    $$('#session-tbody [data-preview]').forEach(btn => {
      btn.addEventListener('click', () => openPreview(Number(btn.dataset.preview)));
    });
    updateSelectionCount();
  }

  function updateSelectionCount() {
    $('#selection-count').textContent = `已选 ${state.selected.size} / ${state.sessions.length}`;
    $('#check-all').checked = state.sessions.length > 0 && state.selected.size === state.sessions.length;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function escapeAttr(s) { return escapeHtml(s); }

  $('#btn-select-all').addEventListener('click', () => {
    state.sessions.forEach(s => state.selected.add(s.index));
    renderSessionTable();
  });
  $('#btn-select-none').addEventListener('click', () => {
    state.selected.clear();
    renderSessionTable();
  });
  $('#check-all').addEventListener('change', (e) => {
    if (e.target.checked) state.sessions.forEach(s => state.selected.add(s.index));
    else state.selected.clear();
    renderSessionTable();
  });
  $('#search-input').addEventListener('input', (e) => { state.search = e.target.value; renderSessionTable(); });
  $('#sort-by').addEventListener('change', (e) => { state.sortBy = e.target.value; renderSessionTable(); });
  $('#sort-desc').addEventListener('change', (e) => { state.sortDesc = e.target.checked; renderSessionTable(); });

  // ── ⑤ 导出目录 ────────────────────────────────────
  $('#btn-pick-dir').addEventListener('click', async () => {
    try {
      const r = await api('/api/pick_dir', { method: 'POST', body: {} });
      if (r.path) $('#output-dir').value = r.path.replace(/\//g, '\\');
    } catch (e) { toast('打开目录对话框失败：' + e.message, 'err'); }
  });

  // ── ⑥ 导出操作 ────────────────────────────────────
  function collectOptions() {
    const formats = $$('.opt-format').filter(c => c.checked).map(c => c.value);
    const scope = ($$('input[name=scope]').find(c => c.checked) || {}).value || 'all';
    const org = ($$('input[name=org]').find(c => c.checked) || {}).value || 'individual';
    return {
      formats,
      scope,
      organization: org,
      output_dir: $('#output-dir').value.trim(),
      include_title: $('#opt-title').checked,
      include_time_meta: $('#opt-time-meta').checked,
      include_sender_label: $('#opt-sender-label').checked,
      include_timestamp: $('#opt-timestamp').checked,
      include_separator: $('#opt-separator').checked,
      preserve_markdown: $('#opt-preserve-md').checked,
    };
  }

  $('#btn-export').addEventListener('click', async () => {
    const opts = collectOptions();
    if (!opts.formats.length) return toast('请至少勾选一种导出格式', 'err');
    if (!state.selected.size) return toast('请至少选择一个会话', 'err');
    if (!state.loaded) return toast('请先加载 JSON 文件', 'err');

    // 汇总当前配置下适用的导出前编辑
    const selectedList = Array.from(state.selected);
    const sig = optionsSig(opts);
    const selSig = currentSelectedSig();
    const sessionOverrides = {};
    const rawSessionOv = collectSessionOverrides(opts, selectedList);
    for (const [k, v] of Object.entries(rawSessionOv)) {
      if (opts.formats.includes(k.split(':').pop())) sessionOverrides[k] = v;
    }
    const mergedOverrides = {};
    let mergedEditIgnored = false;
    for (const e of edits.values()) {
      if (e.mode !== 'merged' || e.optionsSig !== sig || e.selectedSig !== selSig) continue;
      if (opts.organization === 'merged' || opts.organization === 'both') {
        if (opts.formats.includes(e.format)) mergedOverrides[e.format] = e.text;
      } else {
        mergedEditIgnored = true;
      }
    }
    if (mergedEditIgnored) {
      toast('提示：当前组织方式不生成合并文件，合并预览的编辑不会生效');
    }

    $('#export-log').innerHTML = '';
    $('#export-result').classList.remove('show', 'ok', 'error');
    setProgress(0, '准备中…');
    $('#btn-export').disabled = true;
    $('#btn-cancel').disabled = false;

    try {
      const r = await api('/api/export', {
        method: 'POST',
        body: {
          options: opts,
          selected: selectedList,
          overrides: { session: sessionOverrides, merged: mergedOverrides },
        },
      });
      state.taskId = r.task_id;
      state.lastResultDir = r.output_dir;
      startPolling(r.task_id);
    } catch (e) {
      toast('启动导出失败：' + e.message, 'err');
      $('#btn-export').disabled = false;
      $('#btn-cancel').disabled = true;
    }
  });

  $('#btn-cancel').addEventListener('click', async () => {
    if (!state.taskId) return;
    try { await api('/api/cancel', { method: 'POST', body: { task_id: state.taskId } }); toast('已请求取消'); }
    catch (e) { toast('取消失败：' + e.message, 'err'); }
  });

  $('#btn-open-dir').addEventListener('click', async () => {
    const dir = state.lastResultDir || $('#output-dir').value.trim();
    if (!dir) return toast('导出目录为空', 'err');
    try { await api('/api/open_dir', { method: 'POST', body: { path: dir } }); }
    catch (e) { toast('打开失败：' + e.message, 'err'); }
  });

  function startPolling(taskId) {
    let cursor = 0;
    const tick = async () => {
      try {
        const r = await api(`/api/progress?task_id=${taskId}&since=${cursor}`);
        for (const ev of r.events) handleEvent(ev);
        cursor = r.next;
        if (r.done) {
          finishExport(r.result);
          return;
        }
      } catch (e) {
        logLine('轮询失败：' + e.message, 'err');
        finishExport({ error: e.message });
        return;
      }
      state.polling = setTimeout(tick, 600);
    };
    tick();
  }

  function handleEvent(ev) {
    const total = ev.total || 0;
    const cur = ev.current || 0;
    if (total) setProgress(cur / total * 100, `${ev.stage} · ${ev.title || ''} (${cur}/${total})`);
    if (ev.stage === 'ok') logLine(`[OK] ${ev.title}`, 'ok');
    else if (ev.stage === 'error') logLine(`[ERR] ${ev.title}: ${ev.error}`, 'err');
    else if (ev.stage === 'cancelled') logLine(`[CANCEL] ${ev.title}`, 'err');
    else if (ev.stage === 'fatal') logLine(`[FATAL] ${ev.error}`, 'err');
  }

  function finishExport(result) {
    clearTimeout(state.polling);
    state.polling = null;
    state.taskId = null;
    $('#btn-export').disabled = false;
    $('#btn-cancel').disabled = true;
    const box = $('#export-result');
    box.classList.add('show');
    if (result && result.error) {
      box.classList.add('error');
      box.textContent = '导出异常：' + result.error;
      setProgress(100, '失败');
      return;
    }
    const ok = result?.success || 0;
    const fail = result?.failed || 0;
    const cancel = result?.cancelled || 0;
    const files = (result?.files || []).length;
    if (fail === 0 && cancel === 0) {
      box.classList.add('ok');
      setProgress(100, '完成');
    } else {
      box.classList.add('error');
    }
    box.innerHTML = `成功 <strong>${ok}</strong> · 失败 <strong>${fail}</strong> · 取消 <strong>${cancel}</strong> · 文件 <strong>${files}</strong> 个<br>输出目录：${escapeHtml(result?.output_dir || '')}`;
    if ((result?.errors || []).length) {
      box.innerHTML += '<br>失败详情：<br>' + result.errors.map(e => `· ${escapeHtml(e.title)} — ${escapeHtml(e.error)}`).join('<br>');
    }
  }

  function setProgress(pct, text) {
    $('#progress-fill').style.width = Math.max(0, Math.min(100, pct)) + '%';
    if (text != null) $('#progress-text').textContent = text;
  }

  function logLine(text, cls = '') {
    const li = document.createElement('li');
    li.textContent = text;
    if (cls) li.className = cls;
    $('#export-log').appendChild(li);
    $('#export-log').scrollTop = $('#export-log').scrollHeight;
  }

  // ── 预览（可编辑：导出时用编辑文本） ──────────────────
  const previewCtx = { mode: 'single', index: 0, format: 'md', loading: false, requestId: 0 };

  function optionsSig(options) {
    const { output_dir, ...rest } = options;
    return JSON.stringify(rest);
  }

  function currentSelectedSig() {
    return Array.from(state.selected).sort((a, b) => a - b).join(',');
  }

  function previewContextKey(ctx, options) {
    const sig = optionsSig(options);
    return ctx.mode === 'single'
      ? `s|${ctx.format}|${ctx.index}|${sig}`
      : `m|${ctx.format}|${currentSelectedSig()}|${sig}`;
  }

  // 当前配置下适用的“单会话编辑”汇总（合并预览/导出时把单会话编辑同步进去）
  function collectSessionOverrides(options, selectedList) {
    const sig = optionsSig(options);
    const sel = selectedList ? new Set(selectedList) : null;
    const out = {};
    for (const e of edits.values()) {
      if (e.mode !== 'single' || e.optionsSig !== sig) continue;
      if (sel && !sel.has(e.index)) continue;
      out[`${e.index}:${e.format}`] = e.text;
    }
    return out;
  }

  function updatePreviewEditedState() {
    const hasEdit = edits.has(previewContextKey(previewCtx, collectOptions()));
    $('#preview-edited').classList.toggle('hidden', !hasEdit);
    $('#btn-reset-preview').disabled = !hasEdit || previewCtx.loading;
  }

  async function openPreview(index) {
    const sess = state.sessions.find(s => s.index === index);
    if (!sess) return;
    previewCtx.mode = 'single';
    previewCtx.index = index;
    previewCtx.format = $('#preview-format').value;
    $('#preview-title').textContent = '会话预览：' + sess.title;
    $('#preview-modal').classList.remove('hidden');
    await renderPreview();
  }

  async function openMergedPreview() {
    if (!state.loaded) return toast('请先加载 JSON 文件', 'err');
    if (!state.selected.size) return toast('请至少选择一个会话', 'err');
    previewCtx.mode = 'merged';
    previewCtx.format = $('#preview-format').value;
    $('#preview-title').textContent = `合并预览（已选 ${state.selected.size} 个会话 · 按创建时间正序）`;
    $('#preview-modal').classList.remove('hidden');
    await renderPreview();
  }

  async function renderPreview(forceFresh = false) {
    const ta = $('#preview-content');
    const options = collectOptions();
    const key = previewContextKey(previewCtx, options);
    // 已有编辑：直接显示编辑文本（所见即所得），不请求预览
    if (!forceFresh && edits.has(key)) {
      previewCtx.requestId += 1;
      previewCtx.loading = false;
      ta.readOnly = false;
      ta.value = edits.get(key).text;
      ta.placeholder = '';
      updatePreviewEditedState();
      return;
    }
    const reqId = ++previewCtx.requestId;
    previewCtx.loading = true;
    ta.readOnly = true;
    ta.value = '';
    ta.placeholder = '加载中…';
    updatePreviewEditedState();

    const body = {
      format: previewCtx.format,
      mode: previewCtx.mode,
      options,
      session_overrides: collectSessionOverrides(
        options, previewCtx.mode === 'merged' ? Array.from(state.selected) : undefined),
    };
    if (previewCtx.mode === 'single') body.index = previewCtx.index;
    else body.selected = Array.from(state.selected);
    try {
      const r = await api('/api/preview', { method: 'POST', body });
      if (reqId !== previewCtx.requestId) return;
      ta.value = r.text || '';
      ta.placeholder = r.text ? '' : '（当前配置下内容为空，可直接在此输入要导出的内容）';
    } catch (e) {
      if (reqId !== previewCtx.requestId) return;
      ta.value = '';
      ta.placeholder = '预览失败：' + e.message;
    } finally {
      if (reqId === previewCtx.requestId) {
        previewCtx.loading = false;
        ta.readOnly = false;
        updatePreviewEditedState();
      }
    }
  }

  // 编辑文本 → 记录到内存（按上下文隔离；有编辑时导出用编辑文本）
  $('#preview-content').addEventListener('input', () => {
    if (previewCtx.loading) return;
    const options = collectOptions();
    const key = previewContextKey(previewCtx, options);
    edits.set(key, {
      mode: previewCtx.mode,
      format: previewCtx.format,
      index: previewCtx.index,
      selectedSig: currentSelectedSig(),
      optionsSig: optionsSig(options),
      text: $('#preview-content').value,
    });
    updatePreviewEditedState();
  });

  $('#btn-reset-preview').addEventListener('click', () => {
    const options = collectOptions();
    edits.delete(previewContextKey(previewCtx, options));
    renderPreview(true);
    toast('已恢复原始渲染');
  });

  $('#preview-format').addEventListener('change', () => {
    previewCtx.format = $('#preview-format').value;
    renderPreview();
  });
  $('#btn-close-preview').addEventListener('click', () => {
    $('#preview-modal').classList.add('hidden');
  });
  $('#btn-preview-merged').addEventListener('click', openMergedPreview);

  $('#btn-copy-preview').addEventListener('click', async () => {
    const text = $('#preview-content').value;
    if (!text || previewCtx.loading) return toast('没有可复制的内容', 'err');
    try {
      await copyText(text);
      toast('已复制 ' + text.length + ' 个字符到剪贴板', 'ok');
    } catch (e) {
      toast('复制失败：' + e.message, 'err');
    }
  });

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise((resolve, reject) => {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.top = '-9999px';
      document.body.appendChild(ta);
      ta.focus(); ta.select();
      try {
        document.execCommand('copy') ? resolve() : reject(new Error('浏览器拒绝复制'));
      } catch (e) {
        reject(e);
      } finally {
        document.body.removeChild(ta);
      }
    });
  }

  // 点击遮罩关闭
  $('.modal-mask')?.addEventListener('click', () => $('#btn-close-preview').click());

  // ── 初始化：恢复上次状态 ─────────────────────────
  (async function init() {
    try {
      const st = await api('/api/state');
      if (st.loaded) {
        applyLoadResult({
          path: st.path, size: st.size,
          summary: st.summary, sessions: st.sessions,
          default_output_dir: st.default_output_dir,
        });
        $('#path-input').value = st.path;
        toast('已恢复上次加载的 JSON', 'ok');
      }
    } catch (e) {
      console.warn('恢复状态失败：', e);
    }
  })();
})();
