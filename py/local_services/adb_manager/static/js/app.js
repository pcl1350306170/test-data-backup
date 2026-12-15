/* ADB 设备管理前端逻辑 */
const $ = (id) => document.getElementById(id);

let lastLogcatChannel = null;
let deviceCache = [];

/* ── 工具函数 ── */
function _layerEsc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\n/g, '<br>');
}

function toast(title, msg, level = 'info', dur = 4000) {
    const icon = level === 'success' ? 1 : (level === 'error' ? 2 : 0);
    layer.msg('<b>' + _layerEsc(title) + '</b> ' + _layerEsc(msg || ''), { time: dur, icon: icon });
}

// layer.confirm 的 Promise 封装：确定 → true，取消/关闭 → false
function lConfirm(msg) {
    return new Promise(resolve => {
        layer.confirm(_layerEsc(msg), { title: '确认', icon: 3, btn: ['确定', '取消'] }, idx => {
            layer.close(idx); resolve(true);
        }, idx => { layer.close(idx); resolve(false); });
    });
}

function opLog(msg) {
    const box = $('opLog');
    const time = new Date().toLocaleTimeString();
    box.textContent += `[${time}] ${msg}\n`;
    box.scrollTop = box.scrollHeight;
}

async function api(path, opts = {}) {
    const res = await fetch(path, opts);
    if (!res.ok) {
        const txt = await res.text();
        throw new Error(txt || `HTTP ${res.status}`);
    }
    return res.json();
}

/* ── 配置相关 ── */
async function loadConfig() {
    const { config, history } = await api('/api/config');
    $('adbDir').value = config.adb_dir || '';
    $('qtscrcpyExe').value = config.qtscrcpy_exe || '';
    $('scrcpyExe').value = config.scrcpy_exe || '';
    $('deviceIp').value = config.device_ip || '';
    $('engineSelect').value = config.default_engine || 'qtscrcpy';
    if (config.clear_device) {
        $('clearPackage').value = config.clear_device.package || '';
        $('clearPath').value = config.clear_device.config_path || '';
        $('clearFile').value = config.clear_device.config_file || '';
    }
    renderHistory(history);
    refreshDevices();
}

async function saveConfig() {
    const payload = {
        adb_dir: $('adbDir').value.trim(),
        qtscrcpy_exe: $('qtscrcpyExe').value.trim(),
        scrcpy_exe: $('scrcpyExe').value.trim(),
        device_ip: $('deviceIp').value.trim(),
        default_engine: $('engineSelect').value,
        clear_device: {
            package: $('clearPackage').value.trim(),
            config_path: $('clearPath').value.trim(),
            config_file: $('clearFile').value.trim(),
        },
    };
    await api('/api/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    });
    toast('已保存', '配置已更新', 'success');
    refreshDevices();
}

function renderHistory(list) {
    const sel = $('historySelect');
    sel.innerHTML = '<option value="">— 历史设备 —</option>';
    (list || []).forEach(ip => {
        const o = document.createElement('option');
        o.value = ip; o.textContent = ip;
        sel.appendChild(o);
    });
}

$('historySelect').addEventListener('change', e => {
    if (e.target.value) $('deviceIp').value = e.target.value;
});

/* ── 设备列表 ── */
async function refreshDevices() {
    const data = await api('/api/devices');
    deviceCache = data.devices;
    const pill = $('adbStatus');
    if (!data.adb_ready) {
        pill.textContent = 'ADB 未配置';
        pill.className = 'status-pill bad';
    } else {
        pill.textContent = `ADB 就绪 · ${data.devices.length} 台设备`;
        pill.className = 'status-pill ok';
    }
    renderDevices(data.devices);
    renderDeviceSelects(data.devices);
}

function renderDevices(list) {
    const tbody = $('deviceTable').querySelector('tbody');
    tbody.innerHTML = '';
    if (!list.length) {
        tbody.innerHTML = '<tr><td colspan="3" style="color:var(--muted)">当前无已连接设备</td></tr>';
        return;
    }
    list.forEach(d => {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td class="chk"><input type="checkbox" class="dev-chk" value="${d.id}"></td>
            <td class="mono">${d.id}</td>
            <td class="state-${d.state}">${d.state}</td>`;
        tbody.appendChild(tr);
    });
}

function renderDeviceSelects(devices) {
    const ready = devices.filter(d => d.state === 'device');
    ['installDeviceSelect', 'clearDeviceSelect'].forEach(id => {
        const sel = $(id);
        sel.innerHTML = '';
        if (!ready.length) {
            sel.innerHTML = '<option value="">无可用设备</option>';
            return;
        }
        ready.forEach(d => {
            const o = document.createElement('option');
            o.value = d.id; o.textContent = d.id;
            sel.appendChild(o);
        });
    });
}

$('checkAll').addEventListener('change', e => {
    document.querySelectorAll('.dev-chk').forEach(cb => cb.checked = e.target.checked);
});

function selectedDevices() {
    return [...document.querySelectorAll('.dev-chk:checked')].map(cb => cb.value);
}

/* ── 连接 / 断开 / 投屏 ── */
async function connect() {
    const ip = $('deviceIp').value.trim();
    if (!ip) { toast('提示', '请输入设备 IP', 'warning'); return; }
    try {
        const r = await api('/api/connect', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ip }),
        });
        if (r.ok) { toast('连接成功', ip, 'success'); opLog(`✅ 连接 ${ip}`); }
        else { toast('连接失败', r.msg, 'error'); opLog(`❌ 连接失败: ${r.msg}`); }
        renderHistory(r.history);
        refreshDevices();
    } catch (e) { toast('错误', e.message, 'error'); }
}

async function disconnectSelected() {
    const sel = selectedDevices();
    if (!sel.length) { toast('提示', '请先勾选设备', 'info'); return; }
    for (const id of sel) {
        const r = await api('/api/disconnect', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ device_id: id }),
        });
        opLog(r.ok ? `🔌 已断开 ${id}` : `⚠️ 断开 ${id} 失败`);
    }
    refreshDevices();
}

async function disconnectAll() {
    if (!deviceCache.length) { toast('提示', '无已连接设备', 'info'); return; }
    if (!(await lConfirm(`确定断开所有 ${deviceCache.length} 台设备？`))) return;
    const r = await api('/api/disconnect_all', { method: 'POST' });
    opLog(r.ok ? `⛔ ${r.msg}` : '⚠️ 断开所有失败');
    refreshDevices();
}

async function launchScrcpy() {
    const engine = $('engineSelect').value;
    const r = await api('/api/scrcpy', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ engine }),
    });
    toast(r.ok ? '投屏' : '投屏失败', r.msg, r.ok ? 'success' : 'error');
    opLog((r.ok ? '✅ ' : '❌ ') + r.msg);
}

async function openEdgeInspect() {
    try {
        const r = await api('/api/edge_inspect', { method: 'POST' });
        toast(r.ok ? 'Edge 调试' : '启动失败', r.ok ? r.msg + '\n' + (r.edge || '') : r.msg, r.ok ? 'success' : 'error');
        opLog((r.ok ? '✅ ' : '❌ ') + r.msg);
    } catch (e) { toast('错误', e.message, 'error'); }
}

/* ── APK 安装 ── */
document.querySelectorAll('input[name="apkSrc"]').forEach(r => {
    r.addEventListener('change', () => {
        const upload = r.value === 'upload' && r.checked;
        $('uploadRow').classList.toggle('hidden', !upload);
        $('pathRow').classList.toggle('hidden', upload);
    });
});

async function installApk() {
    const serial = $('installDeviceSelect').value;
    if (!serial) { toast('提示', '请选择目标设备', 'warning'); return; }
    const src = document.querySelector('input[name="apkSrc"]:checked').value;

    $('installBtn').disabled = true;
    $('installProgress').classList.remove('hidden');
    opLog(`📲 开始安装 → ${serial}`);

    try {
        let resp;
        const fd = new FormData();
        fd.append('serial', serial);
        if (src === 'upload') {
            const f = $('apkFile').files[0];
            if (!f) throw new Error('请选择 APK 文件');
            fd.append('file', f);
        } else {
            fd.append('apk_path', $('apkPath').value.trim());
        }
        resp = await api('/api/install', { method: 'POST', body: fd });

        // 订阅 SSE
        const es = new EventSource(`/api/install/progress?channel=${resp.channel}`);
        es.onmessage = e => {
            const d = JSON.parse(e.data);
            if (d.type === 'complete') {
                es.close();
                $('installProgress').classList.add('hidden');
                $('installBtn').disabled = false;
                if (d.ok) { toast('安装成功', `${resp.apk_name} → ${serial}`, 'success'); opLog(`✅ 安装成功: ${resp.apk_name}`); }
                else { toast('安装失败', d.output, 'error', 8000); opLog(`❌ 安装失败: ${d.output}`); }
            }
        };
        es.onerror = () => { es.close(); $('installProgress').classList.add('hidden'); $('installBtn').disabled = false; };
    } catch (e) {
        toast('安装失败', e.message, 'error');
        opLog(`❌ ${e.message}`);
        $('installProgress').classList.add('hidden');
        $('installBtn').disabled = false;
    }
}

/* ── 清空设备 ── */
async function clearDevice() {
    const serial = $('clearDeviceSelect').value;
    if (!serial) { toast('提示', '请选择目标设备', 'warning'); return; }
    if (!(await lConfirm(`⚠️ 高危操作\n将清空设备 ${serial} 的配置并重启！\n确认继续？`))) return;

    $('clearBtn').disabled = true;
    const box = $('clearLog');
    box.classList.remove('hidden');
    box.textContent = '';

    const r = await api('/api/clear_device', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device_id: serial }),
    });

    const es = new EventSource(`/api/clear_device/progress?channel=${r.channel}`);
    es.onmessage = e => {
        const d = JSON.parse(e.data);
        if (d.type === 'log') { box.textContent += d.msg + '\n'; box.scrollTop = box.scrollHeight; }
        if (d.type === 'complete') { es.close(); $('clearBtn').disabled = false; refreshDevices(); }
    };
    es.onerror = () => { es.close(); $('clearBtn').disabled = false; };
}

/* ── logcat 流 ── */
function startLogcat() {
    const sel = selectedDevices();
    const ip = sel[0] || $('deviceIp').value.trim();
    if (!ip) { toast('提示', '请先选择设备或输入 IP', 'warning'); return; }
    if (lastLogcatChannel) {
        api('/api/logcat/stop', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ channel: lastLogcatChannel }),
        }).catch(() => {});
    }

    const box = $('logcatBox');
    box.textContent = `连接 ${ip} logcat...\n`;

    // logcat 是 GET SSE，channel 由服务端在流首条消息返回
    const es = new EventSource(`/api/logcat?serial=${encodeURIComponent(ip)}`);
    // 服务端返回首条含 channel 的消息（我们没做这一步，用 URL 内嵌）
    // 改用 fetch-based SSE 以拿到 channel
    es.close();
    fetchLogcatStream(ip);
}

async function fetchLogcatStream(ip) {
    const box = $('logcatBox');
    try {
        const res = await fetch(`/api/logcat?serial=${encodeURIComponent(ip)}`);
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        // 从第一条消息中无法获取 channel，但我们可以在停止时直接断流：这里用 AbortController
        const ctrl = new AbortController();
        window.__logcatCtrl = ctrl;
        const stopBtn = $('logcatStop');
        stopBtn.onclick = () => { ctrl.abort(); };

        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split('\n\n');
            buffer = lines.pop();
            for (const raw of lines) {
                if (!raw.startsWith('data: ')) continue;
                try {
                    const d = JSON.parse(raw.slice(6));
                    if (d.type === 'line') { box.textContent += d.msg + '\n'; box.scrollTop = box.scrollHeight; }
                    if (d.type === 'closed') { box.textContent += '\n[logcat 已结束]\n'; }
                } catch {}
            }
        }
    } catch (e) {
        if (e.name !== 'AbortError') box.textContent += `\n[logcat 停止: ${e.message}]\n`;
    }
}

/* ── 事件绑定 ── */
$('saveConfig').addEventListener('click', saveConfig);
$('connectBtn').addEventListener('click', connect);
$('refreshBtn').addEventListener('click', refreshDevices);
$('disconnectSel').addEventListener('click', disconnectSelected);
$('disconnectAll').addEventListener('click', disconnectAll);
$('scrcpyBtn').addEventListener('click', launchScrcpy);
$('edgeBtn').addEventListener('click', openEdgeInspect);
$('logcatBtn').addEventListener('click', startLogcat);
$('installBtn').addEventListener('click', installApk);
$('refreshInstall').addEventListener('click', refreshDevices);
$('clearBtn').addEventListener('click', clearDevice);

/* ── 启动 ── */
loadConfig();
