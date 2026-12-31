/**
 * 考勤模块：读取打卡状态、执行签到/签退
 *
 * 关键结论（2026-12-31 实测，务必按此理解）：
 *   1) getAttendStatus 返回的 signStatus 是「当前可执行的打卡动作」，不是「今天是否已签退」。
 *      签到后变 CHECKOUT（= 可以签退），签退之后**依然是 CHECKOUT**（泛微允许再次签退来更新时间），
 *      所以不能靠它判断"今天有没有签退"。
 *   2) 判断当天真实打卡记录要查 /api/attend/web/attendInfoV2/getCalendarDetailByDate：
 *      data.signInfo[0] = 上班打卡（含时间/IP/地址），data.signInfo[1] = 下班打卡。
 *   3) 当天考勤结果查 /api/attend/web/attendInfoV2/getCalendarList 的 statusExtra：
 *      NORMAL / OVERTIME / LATE / SERIOUSLY_LATE / EARLY / SERIOUSLY_EARLY / ABSENT ...
 */
window.OAModules = window.OAModules || {};

window.OAModules.attendance = (function () {
    const STATUS_API = '/api/app/attend/card/sign/getAttendStatus';
    const BUTTON_API = '/api/attend/card/attendinfo/getAttendCheckButtonStatus';
    const DAY_DETAIL_API = '/api/attend/web/attendInfoV2/getCalendarDetailByDate';
    const DAY_LIST_API = '/api/attend/web/attendInfoV2/getCalendarList';

    const BTN_SEL = '.ui-title-right-container button.ui-btn-primary';
    const CONFIRM_TEXTS = ['签到', '签退', '确定', '确认打卡', '打卡', '确认', '提交'];
    const DIALOG_SEL = '.ui-dialog, .ui-modal, [role="dialog"], .ui-dialog-content';

    /** 考勤结果码 → 中文 */
    const RESULT_MAP = {
        NORMAL: { text: '正常', type: 'ok' },
        OVERTIME: { text: '加班', type: 'ok' },
        LATE: { text: '迟到', type: 'warn' },
        SERIOUSLY_LATE: { text: '严重迟到', type: 'warn' },
        EARLY: { text: '早退', type: 'warn' },
        SERIOUSLY_EARLY: { text: '严重早退', type: 'bad' },
        ABSENT: { text: '旷工', type: 'bad' },
        NO_SIGN: { text: '未打卡', type: 'bad' },
        REST: { text: '休息', type: 'plain' }
    };

    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    function isLoginPage() {
        return location.pathname.indexOf('/login') === 0;
    }

    /** 打卡按钮只存在于出勤模块（/attend → /attend/info） */
    function isAttendPage() {
        return location.pathname.indexOf('/attend') === 0;
    }

    function dateKey(d) {
        const x = d || new Date();
        const p = (n) => String(n).padStart(2, '0');
        return `${x.getFullYear()}-${p(x.getMonth() + 1)}-${p(x.getDate())}`;
    }

    async function postJson(url, body) {
        try {
            const resp = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
                credentials: 'include',
                body: JSON.stringify(body || {}),
                signal: AbortSignal.timeout(8000)
            });
            const json = await resp.json();
            if (json.code !== 200) return { ok: false, msg: json.msg || '接口返回异常', raw: json };
            return { ok: true, data: json.data };
        } catch (e) {
            return { ok: false, msg: '请求失败: ' + e.message };
        }
    }

    async function getJson(url) {
        try {
            const resp = await fetch(url, {
                headers: { Accept: 'application/json' },
                credentials: 'include',
                signal: AbortSignal.timeout(8000)
            });
            const json = await resp.json();
            if (json.code !== 200) return { ok: false, msg: json.msg || '接口返回异常', raw: json };
            return { ok: true, data: json.data };
        } catch (e) {
            return { ok: false, msg: '请求失败: ' + e.message };
        }
    }

    /** 打卡能力（能否签到/签退、考勤点等） */
    async function getStatus() {
        const res = await getJson(STATUS_API);
        if (!res.ok) return res;
        return { ok: true, data: res.data, signStatus: res.data.signStatus };
    }

    /** 某天的真实打卡记录 */
    async function getDayInfo(day) {
        const key = typeof day === 'string' ? day : dateKey(day);
        const [detail, list] = await Promise.all([
            postJson(DAY_DETAIL_API, { date: key }),
            postJson(DAY_LIST_API, { startDate: key, endDate: key })
        ]);

        const out = { date: key, signIn: null, signOut: null, shift: '', shiftStart: '', shiftEnd: '', result: null, resultText: '', resultType: 'plain' };

        if (detail.ok && detail.data) {
            out.shift = (detail.data.shift && detail.data.shift.name) || '';
            // 班次名形如「班次：班次A(08:30-17:30)」，解析出上下班时间点
            const mm = /\((\d{1,2}:\d{2})-(\d{1,2}:\d{2})\)/.exec(out.shift);
            if (mm) { out.shiftStart = mm[1]; out.shiftEnd = mm[2]; }
            (detail.data.signInfo || []).forEach((item) => {
                const title = (item.signTime && item.signTime.title) || '';
                const value = (item.signTime && item.signTime.value) || '';
                if (title.indexOf('上班') >= 0) out.signIn = { time: value, ip: (item.ip && item.ip.value) || '', address: (item.address && item.address.value) || '' };
                if (title.indexOf('下班') >= 0) out.signOut = { time: value, ip: (item.ip && item.ip.value) || '', address: (item.address && item.address.value) || '' };
            });
        }
        if (!detail.ok) out.detailError = detail.msg;

        if (list.ok && list.data) {
            const codes = (list.data.statusExtra || {})[key] || [];
            if (codes.length) {
                out.result = codes[0];
                const meta = RESULT_MAP[codes[0]] || { text: codes[0], type: 'plain' };
                out.resultText = meta.text;
                out.resultType = meta.type;
            }
        }
        return out;
    }

    /** 汇总：动作能力 + 当天记录 + 考勤结果 */
    async function snapshot() {
        const [status, day] = await Promise.all([getStatus(), getDayInfo(new Date())]);
        if (!status.ok) return { ok: false, msg: status.msg };
        return { ok: true, status, day };
    }

    /** 把 snapshot 变成界面可直接用的文案 */
    function summarize(snap) {
        if (!snap || !snap.ok) return { main: '状态未知', sub: snap ? snap.msg : '', rows: [] };
        const { status, day } = snap;
        const ss = status.signStatus;

        let main = '今日未签到';
        if (day.signIn && !day.signOut) main = '已签到，未签退';
        if (day.signIn && day.signOut) main = '今日已签退';
        // 非工作日 / 休息日且没有任何打卡：不要显示成"未签到"
        const restByResult = day.result === 'REST';
        const restByWeek = !!(window.Workday && typeof window.Workday.isWorkday === 'function' && !window.Workday.isWorkday(new Date()));
        const isRest = restByResult || restByWeek;
        if (!day.signIn && !day.signOut && isRest) main = '今日休息（非工作日）';

        const subBits = [];
        if (day.signIn) subBits.push('签到 ' + shortTime(day.signIn.time));
        if (day.signOut) subBits.push('签退 ' + shortTime(day.signOut.time));
        if (day.resultText) subBits.push(day.resultText);

        const rows = [
            { k: '上班打卡', v: day.signIn ? day.signIn.time : '未签到' },
            { k: '下班打卡', v: day.signOut ? day.signOut.time : '未签退' },
            { k: '考勤结果', v: day.resultText || '暂无' },
            { k: '班次', v: day.shift || '—' },
            { k: '可执行动作', v: ss === 'CHECKOUT' ? '签退（可重复签退以更新时间）' : '签到' },
            { k: 'PC 打卡', v: (status.data && status.data.pcAttend) ? '允许' : '禁止' }
        ];

        return {
            main,
            sub: subBits.join(' · '),
            rows,
            resultType: day.resultType,
            actionLabel: ss === 'CHECKOUT' ? (day.signOut ? '再次签退' : '立即签退') : '立即签到',
            addresses: ((status.data && status.data.signAddress) || []).map((a) => (a.address || '').trim()).filter(Boolean)
        };
    }

    function shortTime(v) {
        const m = /(\d{2}:\d{2}:\d{2})/.exec(v || '');
        return m ? m[1] : (v || '');
    }

    /** 等待打卡按钮出现 */
    async function findButton(timeoutMs) {
        const deadline = Date.now() + (timeoutMs || 30000);
        while (Date.now() < deadline) {
            let el = document.querySelector(BTN_SEL);
            if (!el) {
                el = Array.from(document.querySelectorAll('button'))
                    .find((b) => ['签到', '签退'].includes((b.textContent || '').trim()));
            }
            if (el) {
                const text = (el.textContent || '').trim();
                if (text === '签到' || text === '签退') return { el, text };
            }
            await sleep(400);
        }
        return { el: null, text: null };
    }

    /** 点击后处理确认弹窗 */
    async function confirmDialog(timeoutMs) {
        const deadline = Date.now() + (timeoutMs || 10000);
        while (Date.now() < deadline) {
            const boxes = Array.from(document.querySelectorAll(DIALOG_SEL))
                .filter((b) => b.offsetWidth || b.offsetHeight);
            for (const box of boxes.reverse()) {
                const btns = Array.from(box.querySelectorAll('button'))
                    .filter((b) => (b.offsetWidth || b.offsetHeight) && !b.disabled);
                for (const t of CONFIRM_TEXTS) {
                    const hit = btns.find((b) => (b.textContent || '').trim() === t);
                    if (hit) { hit.click(); return t; }
                }
            }
            await sleep(400);
        }
        return null;
    }

    /**
     * 执行打卡；校验依据是「当天打卡记录」是否变化，而不是 signStatus
     * （signStatus 在签退后仍然是 CHECKOUT，用它校验会误判失败）
     */
    async function punch(direction) {
        const steps = [];
        if (isLoginPage()) return { ok: false, msg: 'OA 未登录，请先登录后再打卡', steps };

        const before = await getDayInfo(new Date());
        steps.push('打卡前: 上班=' + (before.signIn ? before.signIn.time : '未签到') + ' 下班=' + (before.signOut ? before.signOut.time : '未签退'));

        const { el, text } = await findButton(30000);
        if (!el) return { ok: false, msg: '没找到打卡按钮，页面可能未加载完或结构变化', steps };
        steps.push('按钮文字: ' + text);

        if (direction === 'in' && text === '签退') {
            return { ok: true, skipped: true, msg: '当前已是签到后状态，无需签到', steps };
        }
        if (direction === 'out') {
            if (text === '签到') return { ok: false, msg: '当前未签到，无法签退', steps };
            if (before.signOut) steps.push('今日已签退过（' + before.signOut.time + '），本次将更新时间');
        }

        el.click();
        steps.push('已点击「' + text + '」');
        const confirmed = await confirmDialog(10000);
        steps.push(confirmed ? '弹窗确认: ' + confirmed : '无确认弹窗（直接提交）');

        await sleep(3500);
        const after = await getDayInfo(new Date());
        steps.push('打卡后: 上班=' + (after.signIn ? after.signIn.time : '未签到') + ' 下班=' + (after.signOut ? after.signOut.time : '未签退'));

        const changedIn = !!after.signIn && (!before.signIn || after.signIn.time !== before.signIn.time);
        const changedOut = !!after.signOut && (!before.signOut || after.signOut.time !== before.signOut.time);

        if (direction === 'in') {
            return changedIn
                ? { ok: true, msg: '签到成功 ' + shortTime(after.signIn.time), steps, after }
                : { ok: false, msg: '签到未生效（可能被定位或校验拦截）', steps, after };
        }
        const okOut = direction === 'auto' ? (changedIn || changedOut) : changedOut;
        if (okOut) {
            const note = after.resultText ? '（当日结果: ' + after.resultText + '）' : '';
            return { ok: true, msg: '签退成功 ' + shortTime(after.signOut.time) + note, steps, after };
        }
        return { ok: false, msg: '签退未生效（可能被定位或校验拦截）', steps, after };
    }

    return { getStatus, getDayInfo, snapshot, summarize, punch, findButton, isLoginPage, isAttendPage, dateKey, RESULT_MAP };
})();
