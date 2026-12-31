/**
 * 设置页逻辑
 */
const $ = (id) => document.getElementById(id);

function showMsg(text, ok) {
    const el = $('msg');
    el.textContent = text;
    el.className = 'msg ' + (ok ? 'ok' : 'err');
    setTimeout(() => { el.className = 'msg'; }, 4000);
}

function linesToArray(text) {
    return text.split('\n').map((s) => s.trim()).filter(Boolean);
}

function safeJson(text, fallback) {
    try {
        const v = JSON.parse(text || '{}');
        return (v && typeof v === 'object') ? v : fallback;
    } catch (e) {
        return null;
    }
}

async function load() {
    const cfg = await ConfigManager.getConfig();
    $('oaBaseUrl').value = cfg.oaBaseUrl;
    $('attendUrl').value = cfg.attendUrl;

    $('attEnabled').checked = !!cfg.attendance.enabled;
    const att = cfg.attendance || {};
    const inW = att.inWindow || { start: '08:10', end: '08:30' };
    const outW = att.outWindow || { start: '17:30', end: '18:00' };
    $('inStart').value = inW.start || '08:10';
    $('inEnd').value = inW.end || '08:30';
    $('outStart').value = outW.start || '17:30';
    $('outEnd').value = outW.end || '18:00';
    $('remindIntervalMin').value = att.remindIntervalMin || 1;
    $('remindCount').value = att.remindCount || 1;
    const days = Array.isArray(att.days) && att.days.length ? att.days.map(Number) : [1, 2, 3, 4, 5, 6];
    document.querySelectorAll('#dayBoxes input').forEach((el) => {
        el.checked = days.includes(Number(el.value));
    });
    $('requireWorkday').checked = att.requireWorkday !== false;
    $('rescueEarlyLeave').checked = att.rescueEarlyLeave !== false;
    $('weekAnchorMonday').value = att.weekAnchorMonday || '';
    $('weekAnchorKind').value = att.weekAnchorKind || 'single';
    $('holidays').value = (att.holidays || []).join('\n');
    $('makeupWorkdays').value = (att.makeupWorkdays || []).join('\n');

    $('overtimeUrl').value = (cfg.overtime && cfg.overtime.formUrl) || '';
    $('overtimeMap').value = JSON.stringify((cfg.overtime && cfg.overtime.fieldMap) || {}, null, 2);
    $('designUrl').value = (cfg.designChange && cfg.designChange.formUrl) || '';
    $('designMap').value = JSON.stringify((cfg.designChange && cfg.designChange.fieldMap) || {}, null, 2);

    $('btnImageCollapsed').value = cfg.btnImageCollapsed || '';
    $('btnImageExpanded').value = cfg.btnImageExpanded || '';
    $('autoCollapseTimeout').value = cfg.autoCollapseTimeout;
    loadLog();
}

async function save() {
    const overtimeMap = safeJson($('overtimeMap').value, {});
    if (overtimeMap === null) return showMsg('加班申请预填字段不是合法 JSON', false);
    const designMap = safeJson($('designMap').value, {});
    if (designMap === null) return showMsg('设计变更预填字段不是合法 JSON', false);

    const cfg = await ConfigManager.getConfig();
    const next = {
        ...cfg,
        oaBaseUrl: $('oaBaseUrl').value.trim(),
        attendUrl: $('attendUrl').value.trim(),
        btnImageCollapsed: $('btnImageCollapsed').value.trim(),
        btnImageExpanded: $('btnImageExpanded').value.trim(),
        autoCollapseTimeout: parseInt($('autoCollapseTimeout').value, 10) || 0,
        attendance: {
            ...cfg.attendance,
            enabled: $('attEnabled').checked,
            days: Array.from(document.querySelectorAll('#dayBoxes input')).filter((el) => el.checked).map((el) => Number(el.value)),
            inWindow: { start: $('inStart').value || '08:10', end: $('inEnd').value || '08:30' },
            outWindow: { start: $('outStart').value || '17:30', end: $('outEnd').value || '18:00' },
            remindIntervalMin: Math.min(30, Math.max(1, parseInt($('remindIntervalMin').value, 10) || 1)),
            remindCount: Math.min(10, Math.max(1, parseInt($('remindCount').value, 10) || 1)),
            rescueEarlyLeave: $('rescueEarlyLeave').checked,
            requireWorkday: $('requireWorkday').checked,
            weekAnchorMonday: $('weekAnchorMonday').value.trim(),
            weekAnchorKind: $('weekAnchorKind').value,
            holidays: linesToArray($('holidays').value),
            makeupWorkdays: linesToArray($('makeupWorkdays').value)
        },
        overtime: {
            ...cfg.overtime,
            formUrl: $('overtimeUrl').value.trim(),
            fieldMap: overtimeMap
        },
        designChange: {
            ...cfg.designChange,
            formUrl: $('designUrl').value.trim(),
            fieldMap: designMap
        }
    };
    await ConfigManager.setConfig(next);
    showMsg('已保存', true);
}

async function loadLog() {
    const list = await OaLog.list();
    const box = $('logList');
    if (!list.length) { box.textContent = '暂无记录'; return; }
    box.innerHTML = list.map((it) => `
        <div class="log-item">
            <span class="log-time">${it.time || ''}</span>
            <b>${it.action || ''}</b>
            <span class="${it.ok ? 'log-ok' : 'log-fail'}">${it.ok ? '成功' : (it.skipped ? '跳过' : '失败')}</span>
            <div>${it.msg || ''}${it.before ? ` <span style="color:#999">(${it.before} → ${it.after || '-'})</span>` : ''}</div>
        </div>
    `).join('');
}

document.addEventListener('DOMContentLoaded', () => {
    load();
    $('save').addEventListener('click', save);
    $('refreshLog').addEventListener('click', loadLog);
    $('clearLog').addEventListener('click', async () => {
        await OaLog.clear();
        loadLog();
    });
    $('reset').addEventListener('click', async () => {
        if (!confirm('恢复默认会清空全部设置，确定？')) return;
        await ConfigManager.resetConfig();
        await load();
        showMsg('已恢复默认', true);
    });
});
