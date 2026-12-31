/**
 * 后台：定时打卡调度
 *
 * 规则（用户设定）：
 *   1. 签到：在 08:10–08:30 里随机取一个时刻作为"触发点"（每天随机一次，写入本地记录）
 *   2. 签退：在 17:30–18:00 里随机取一个时刻
 *   3. 到触发点后检查真实打卡记录：
 *        · 已经打过卡 → 结束，什么都不做
 *        · 没打卡 → 弹 1 条通知提醒（remindCount 默认 1，可调大）
 *        · 下个检查点仍未打卡 → 自动帮她打卡
 *   4. "响应"= 点通知本身 或 点通知上的按钮；点「今天不再提醒」就当天不再打扰
 *
 * 说明：
 *   MV3 的 service worker 会休眠，用 chrome.alarms 每分钟唤醒一次做时间比对。
 *   需要读状态/打卡时，找（或后台新建）出勤页面标签页，把指令发给 content script。
 *   浏览器必须处于运行状态；Chrome 完全退出时不会打卡。
 */
importScripts('storage.js', 'workday.js');

const TICK_ALARM = 'oa-tick';
const RUN_KEY = 'oa_run_record';
const GRACE_MINUTES = 10;   // 时段结束后最多再补 10 分钟，超出当天放弃
const MAX_PUNCH_ATTEMPTS = 3;// 自动打卡最多重试 3 次
const MAX_ACKS = 3;         // 回应了但一直不打，最多再拖 3 轮，之后照样兜底

const pad = (n) => String(n).padStart(2, '0');

chrome.runtime.onInstalled.addListener(ensureAlarm);
chrome.runtime.onStartup.addListener(ensureAlarm);

function ensureAlarm() {
    chrome.alarms.create(TICK_ALARM, { periodInMinutes: 1 });
}

chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === TICK_ALARM) tick();
});

// 点工具栏图标 = 打开设置（没有 popup）
chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());

// ---------------- 通知点击 ----------------
chrome.notifications.onButtonClicked.addListener((id, idx) => {
    handleNotifyAction(id, idx === 1 ? 'skip' : 'ack');
});
chrome.notifications.onClicked.addListener((id) => handleNotifyAction(id, 'ack'));

async function handleNotifyAction(id, action) {
    const m = /^oa-remind-(\d{4}-\d{2}-\d{2})-(in|out)(?:-\d+)?$/.exec(id || '');
    if (!m) return;
    const [, dateKey, kind] = m;
    const record = await getRunRecord();
    const key = `${dateKey}:${kind}`;
    const rec = record[key];
    if (!rec || ['ok', 'done', 'skipped', 'timeout'].includes(rec.status)) {
        try { chrome.notifications.clear(id); } catch (e) { /* ignore */ }
        return;
    }
    if (action === 'skip') {
        rec.status = 'skipped';
        rec.msg = '用户选择今天不再提醒';
        rec.time = new Date().toLocaleString('zh-CN');
    } else {
        rec.notified = 0;           // 有响应 → 提醒计数归零，继续观察
        rec.acks = (rec.acks || 0) + 1;
        rec.lastAck = Date.now();
    }
    record[key] = rec;
    await setRunRecord(record);
    try { chrome.notifications.clear(id); } catch (e) { /* ignore */ }
    if (action === 'skip') await OaLog.add({ action: '定时打卡(' + kind + ')', ok: true, skipped: true, msg: '用户选择今天不再提醒' });
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (msg && msg.type === 'OA_OPEN_OPTIONS') {
        chrome.runtime.openOptionsPage();
        sendResponse({ ok: true });
    }
    if (msg && msg.type === 'OA_GET_LOG') {
        OaLog.list().then((list) => sendResponse({ ok: true, list }));
        return true;
    }
    if (msg && msg.type === 'OA_RUN_NOW') {
        (async () => {
            const cfg = await ConfigManager.getConfig();
            const res = await runPunch(msg.kind || 'auto', cfg);
            sendResponse(res);
        })();
        return true;
    }
});

// ---------------- 运行记录 ----------------
async function getRunRecord() {
    return new Promise((resolve) => {
        chrome.storage.local.get({ [RUN_KEY]: {} }, (res) => resolve(res[RUN_KEY] || {}));
    });
}

async function setRunRecord(record) {
    return new Promise((resolve) => chrome.storage.local.set({ [RUN_KEY]: record }, resolve));
}

// ---------------- 工具 ----------------
function toMin(hhmm) {
    if (!hhmm || !/^\d{1,2}:\d{2}$/.test(hhmm)) return null;
    const [h, m] = hhmm.split(':').map(Number);
    return h * 60 + m;
}

function windowOf(att, kind) {
    const w = kind === 'in' ? att.inWindow : att.outWindow;
    if (!w) return null;
    const s = toMin(w.start);
    const e = toMin(w.end);
    if (s === null || e === null || e <= s) return null;
    return { start: s, end: e };
}

/** 在时间段内随机取一个时刻（毫秒时间戳），只生成一次 */
function pickMoment(now, win) {
    const spanMin = win.end - win.start;              // 至少 1 分钟
    const offsetMin = Math.floor(Math.random() * spanMin);
    const sec = Math.floor(Math.random() * 60);
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0, 0);
    d.setMinutes(win.start + offsetMin, sec, 0);
    return d.getTime();
}

function fmt(ms) {
    const d = new Date(ms);
    return pad(d.getHours()) + ':' + pad(d.getMinutes());
}

function minToHHMM(min) {
    return pad(Math.floor(min / 60)) + ':' + pad(min % 60);
}

/** 从 "2026-12-31 15:48:44" 这类时间串里取 时:分 → 分钟数 */
function hhmmOf(value) {
    const m = /(\d{1,2}):(\d{2})/.exec(value || '');
    if (!m) return null;
    return (+m[1]) * 60 + (+m[2]);
}

/** 已经签退但签退时间早于班次签退时间（班次A 是 17:30）→ 视为早退，需要补签 */
function isEarlyOut(st) {
    const end = toMin(st && st.shiftEnd);
    const out = hhmmOf(st && st.signOut);
    if (end === null || out === null) return false;
    return out < end;
}

// ---------------- 主循环 ----------------
async function tick() {
    const cfg = await ConfigManager.getConfig();
    const att = cfg.attendance || {};
    if (!att.enabled) return;

    const now = new Date();
    if (att.requireWorkday && !Workday.isWorkday(now, att)) return;
    if (!Workday.isSelectedDay(now, att)) return;

    const dateKey = Workday.dateKey(now);
    const nowMin = now.getHours() * 60 + now.getMinutes() + now.getSeconds() / 60;
    const record = await getRunRecord();

    for (const kind of ['in', 'out']) {
        const win = windowOf(att, kind);
        if (!win) continue;

        const key = `${dateKey}:${kind}`;
        const isNew = !record[key];
        const rec = record[key] || { notified: 0, attempts: 0, acks: 0, status: 'pending' };

        // 已终结的不再处理
        if (['ok', 'done', 'skipped', 'timeout'].includes(rec.status)) continue;
        if (rec.status === 'failed' && rec.attempts >= MAX_PUNCH_ATTEMPTS) continue;

        // 每天只随机一次触发点
        if (!rec.at) {
            rec.at = pickMoment(now, win);
            record[key] = rec;
            await setRunRecord(record);
        }

        if (now.getTime() < rec.at) continue;                 // 还没到随机触发点

        if (nowMin > win.end + GRACE_MINUTES) {               // 整个时段 + 宽限都过了
            if (rec.status === 'pending') {
                rec.status = 'timeout';
                rec.msg = '错过了 ' + minToHHMM(win.start) + '–' + minToHHMM(win.end + GRACE_MINUTES) + ' 的处理时段，未执行';
                rec.time = new Date().toLocaleString('zh-CN');
                record[key] = rec;
                await setRunRecord(record);
                if (isNew) {
                    // 首次进来时段就已经过完（比如白天 Chrome 没开）→ 只记账不弹通知，免得晚上被吵
                    await OaLog.add({ action: '定时打卡(' + kind + ')', ok: false, skipped: true, msg: rec.msg });
                } else {
                    notify('已跳过本次' + (kind === 'in' ? '签到' : '签退'), '错过了设定时段，需要的话请手动打卡');
                }
            }
            continue;
        }

        // 1) 先看真实打卡记录
        const st = await readStatus(cfg);
        if (st.ok) {
            const punched = kind === 'in' ? !!st.signIn : !!st.signOut;
            if (punched) {
                // 签退：如果是"提前签退"（早于班次签退时间），并且开了补救，就再签退一次把时间刷新
                const early = kind === 'out' && att.rescueEarlyLeave !== false && isEarlyOut(st);
                if (!early) {
                    rec.status = 'done';
                    rec.msg = '已自行完成' + (kind === 'in' ? '签到 ' + st.signIn : '签退 ' + st.signOut) + '，无需操作';
                    rec.time = new Date().toLocaleString('zh-CN');
                    record[key] = rec;
                    await setRunRecord(record);
                    clearRemind(dateKey, kind);
                    continue;
                }
                if (!rec.rescueLogged) {
                    rec.rescue = true;
                    rec.rescueLogged = true;
                    record[key] = rec;
                    await setRunRecord(record);
                    await OaLog.add({
                        action: '早退补签退',
                        ok: true,
                        msg: '检测到 ' + hhmmOf(st.signOut) + ' 已签退，早于班次签退 ' + st.shiftEnd + '，将在 ' +
                             minToHHMM(win.start) + '–' + minToHHMM(win.end) + ' 内再签退一次刷新时间'
                    });
                }
            }
        }

        const label = kind === 'in' ? '签到' : (rec.rescue ? '补签退' : '签退');

        // 2) 没打卡：先提醒，连续 remindCount 次无人响应才自动打
        const remindCount = Math.max(1, parseInt(att.remindCount, 10) || 3);
        const shouldPunch = (rec.notified || 0) >= remindCount || (rec.acks || 0) >= MAX_ACKS;

        if (!shouldPunch) {
            const intervalMs = Math.max(1, parseInt(att.remindIntervalMin, 10) || 1) * 60000;
            if (rec.lastNotify && Date.now() - rec.lastNotify < intervalMs - 1000) continue; // 间隔未到
            const nth = (rec.notified || 0) + 1;
            rec.notified = nth;
            rec.lastNotify = Date.now();
            record[key] = rec;
            await setRunRecord(record);

            notifyRemind(kind, nth, remindCount, rec, st, label);
            continue;
        }

        // 3) 兜底自动打卡
        const res = await runPunch(kind, cfg);
        rec.attempts = (rec.attempts || 0) + 1;
        rec.status = res.ok ? (res.skipped ? 'skipped' : 'ok') : (rec.attempts >= MAX_PUNCH_ATTEMPTS ? 'failed' : 'pending');
        rec.msg = res.msg;
        rec.time = new Date().toLocaleString('zh-CN');
        record[key] = rec;
        await setRunRecord(record);
        clearRemind(dateKey, kind);

        await OaLog.add({
            action: (rec.rescue ? '自动补签退' : '自动打卡(' + (kind === 'in' ? '签到' : '签退') + ')'),
            ok: !!res.ok,
            skipped: !!res.skipped,
            msg: res.msg + '（提醒 ' + (rec.notified || 0) + ' 次无响应）',
            before: res.before,
            after: res.after
        });

        notify(
            res.ok ? '已自动' + label : '自动' + label + '失败',
            res.msg || ''
        );
        // 一次 tick 里 in/out 互不影响，继续处理下一个时段
    }
}

/** 读出勤页的真实打卡记录（找不到出勤页就后台开一个） */
async function readStatus(cfg) {
    const tab = await ensureAttendTab(cfg.attendUrl);
    if (!tab || !tab.id) return { ok: false, msg: '无法打开出勤页' };
    for (let i = 0; i < 12; i++) {
        try {
            const res = await chrome.tabs.sendMessage(tab.id, { type: 'OA_STATUS' });
            if (res && res.ok) return res;
        } catch (e) { /* content script 还没就绪 */ }
        await new Promise((r) => setTimeout(r, 1200));
    }
    return { ok: false, msg: '出勤页未响应（可能未登录）' };
}

/** 找到出勤模块标签（/attend 会自动跳到 /attend/info），没有就后台新建一个 */
async function ensureAttendTab(attendUrl) {
    const tabs = await chrome.tabs.query({});
    const hit = tabs.find((t) => t.url && t.url.indexOf('/attend') >= 0);
    if (hit) return hit;
    const created = await chrome.tabs.create({ url: attendUrl || 'https://oa.yarward.com:35877/attend', active: false });
    await new Promise((r) => setTimeout(r, 4000)); // 等 /attend → /attend/info 重定向与 SPA 起来
    return created;
}

/** 把打卡命令发给页面，失败重试（页面可能还在加载） */
async function sendPunch(tabId, direction) {
    for (let i = 0; i < 20; i++) {
        try {
            const res = await chrome.tabs.sendMessage(tabId, { type: 'OA_PUNCH', direction });
            if (res) return res;
        } catch (e) {
            // content script 还没注入，等一会儿再试
        }
        await new Promise((r) => setTimeout(r, 1500));
    }
    return { ok: false, msg: '页面未响应，可能未登录或加载超时' };
}

async function runPunch(kind, cfg) {
    try {
        const tab = await ensureAttendTab(cfg.attendUrl);
        if (!tab || !tab.id) return { ok: false, msg: '无法打开出勤页面' };
        return await sendPunch(tab.id, kind);
    } catch (e) {
        return { ok: false, msg: '执行异常: ' + e.message };
    }
}

// ---------------- 通知 ----------------
function remindId(dateKey, kind, nth) {
    return `oa-remind-${dateKey}-${kind}${nth ? '-' + nth : ''}`;
}

/** 清掉当天该方向的所有提醒气泡 */
function clearRemind(dateKey, kind) {
    try {
        const prefix = `oa-remind-${dateKey}-${kind}`;
        chrome.notifications.getAll((all) => {
            Object.keys(all || {}).forEach((id) => {
                if (id.indexOf(prefix) === 0) {
                    try { chrome.notifications.clear(id); } catch (e) { /* ignore */ }
                }
            });
        });
    } catch (e) { /* ignore */ }
}

function notifyRemind(kind, nth, total, rec, st, label) {
    const name = label || (kind === 'in' ? '签到' : '签退');
    const limit = kind === 'in' ? '08:30' : '18:00';
    const now = new Date();
    const stamp = pad(now.getHours()) + ':' + pad(now.getMinutes());
    let msg;
    if (rec && rec.rescue) {
        const when = st && st.signOut ? hhmmOf(st.signOut) : '';
        msg = `第 ${nth}/${total} 次提醒 ${stamp}：你 ${when ? minToHHMM(when) : ''} 就签退了，` +
              `早于班次签退 ${st && st.shiftEnd ? st.shiftEnd : '17:30'}，${total - nth + 1} 分钟后会自动再签退一次把时间刷新到现在。`;
    } else {
        let extra = '';
        if (st && st.ok) {
            extra = kind === 'in'
                ? (st.signIn ? '（记录里已有签到 ' + st.signIn + '）' : '')
                : (st.signOut ? '（记录里已有签退 ' + st.signOut + '）' : '');
        }
        msg = `第 ${nth}/${total} 次提醒 ${stamp}：今天还没${name}，${total - nth + 1} 分钟后仍无响应将自动${name}。${extra}`;
    }

    try {
        chrome.notifications.create(remindId(Workday.dateKey(now), kind, nth), {
            type: 'basic',
            iconUrl: 'icons/icon128.png',
            title: rec && rec.rescue ? `亚华 OA 助手 · 补签退（${limit} 前）` : `亚华 OA 助手 · 该${name}了（限 ${limit} 前）`,
            message: msg,
            requireInteraction: true,
            priority: 2,
            buttons: [{ title: '我已打卡，别再提醒' }, { title: '今天不再提醒' }]
        });
    } catch (e) { /* ignore */ }
}

function notify(title, message) {
    try {
        chrome.notifications.create('', {
            type: 'basic',
            iconUrl: 'icons/icon128.png',
            title: '亚华 OA 助手 · ' + title,
            message: message || ''
        });
    } catch (e) { /* ignore */ }
}

// service worker 每次唤醒都确保闹钟存在
ensureAlarm();
