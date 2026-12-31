/**
 * 设计更改申请模块
 *
 * 实测自 OA「设计更改」流程（workflowId 1173581319698104322）的 Excel 风格表单：
 *   - 普通文本/数字/多行：原生 setter + input/change 事件即可
 *   - 下拉（ui-select）：必须模拟点击 → 在弹出层里按文本点选项，写 value 无效
 *   - 特殊订单号（EBuilder 联想搜索）：点输入框 → 输入订单号 → 等候选 → 点候选
 *   - 更改内容（CKEditor4 iframe）：用 iframe 内 execCommand 插入
 *   - 提交按钮始终留给人点，本模块绝不点「提交/保存」
 */
window.OAModules = window.OAModules || {};

window.OAModules.designChange = (function () {
    const WORKFLOW_ID = '1173581319698104322';
    const DEFAULT_URL = 'https://oa.yarward.com:35877/sp/workflow/flowpage/create/' +
        WORKFLOW_ID + '?workflowId=' + WORKFLOW_ID + '&isCreate=1';

    // 实测 fieldid
    const F = {
        name: '1176208873256894476',      // 更改单名称  Text  必填
        category: '1170654733156401159',  // 更改类别    Select
        docType: '1170654733156401160',   // 文档类型    Select
        orderNo: '1261097407336398875',   // 特殊订单号  EBuilder（选「特殊订单」后才出现）
        dateExpect: '1173161808738639884',// 更改下发预期 Date 必填
        bizLine: '1173511384636571707',   // 所属业务线  Select
        isTrade: '1191413624403836932',   // 是否外贸    Select
        model: '1170654733156401157',     // 更改适用产品型号 Text 必填
        reason: '1173162714892853264',    // 更改原因    TextArea
        content: '1173162714892853265'    // 更改内容    RichText（CKEditor iframe）
    };

    // 业务线 → OA 下拉文本 + 默认型号
    const BIZ = {
        '门诊': { label: '智慧门诊', model: '801s' },
        '病房': { label: '智慧病房', model: 'A10系列产品' }
    };

    const DEFAULT_REASON = '用户特殊订单';
    const DEFAULT_CATEGORY = '计算机软件更改';
    const DEFAULT_DOCTYPE = '特殊订单';

    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    function isFlowPage() {
        return location.href.indexOf('/sp/workflow/flowpage/create/' + WORKFLOW_ID) >= 0;
    }

    function openForm(url) {
        const target = url || DEFAULT_URL;
        window.open(target, '_blank');
        return { ok: true, msg: '已打开设计更改表单' };
    }

    // ---------- 基础操作 ----------
    function widget(id) {
        return document.getElementById('widget_' + id);
    }

    function setNativeValue(el, value) {
        const proto = el.tagName === 'TEXTAREA'
            ? window.HTMLTextAreaElement.prototype
            : window.HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
        setter.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function setText(id, value) {
        const w = widget(id);
        if (!w) return false;
        const el = w.querySelector('input:not([type=file]),textarea');
        if (!el) return false;
        el.focus();
        setNativeValue(el, value);
        el.blur();
        return true;
    }

    function cellLabel(w) {
        const td = w.closest('td'), tr = w.closest('tr');
        let label = '';
        if (td && tr) {
            Array.from(tr.children).forEach((c) => {
                if (c !== td && !c.querySelector('.weapp-form-widget') && !label) {
                    const t = (c.textContent || '').replace(/\s+/g, ' ').trim();
                    if (t) label = t;
                }
            });
        }
        return label;
    }

    /** 点开 ui-select，在弹出层里按文本选一项（先精确，再包含） */
    async function pickSelect(id, text) {
        const w = widget(id);
        if (!w) return { ok: false, msg: '找不到字段 ' + id };
        w.scrollIntoView({ block: 'center' });
        await sleep(250);
        const trigger = w.querySelector('.ui-select-input-wrap') || w.querySelector('.weapp-form-select');
        if (!trigger) return { ok: false, msg: '找不到下拉控件 ' + id };
        trigger.click();
        await sleep(550);

        const dropdowns = Array.from(document.querySelectorAll('.ui-select-dropdown'))
            .filter((n) => n.offsetWidth || n.offsetHeight);
        const box = dropdowns[dropdowns.length - 1];
        if (!box) return { ok: false, msg: '下拉没有展开：' + id };

        const items = Array.from(box.querySelectorAll('li'));
        let hit = items.find((li) => (li.textContent || '').trim() === text);
        if (!hit) hit = items.find((li) => (li.textContent || '').trim().indexOf(text) >= 0);
        if (!hit) {
            const all = items.map((li) => (li.textContent || '').trim()).filter(Boolean);
            document.body.click();
            return { ok: false, msg: '选项里没有「' + text + '」，可选：' + Array.from(new Set(all)).slice(0, 12).join('/') };
        }
        hit.click();
        await sleep(500);
        return { ok: true, msg: text };
    }

    /** 特殊订单号：联想搜索 → 点候选（需要完整鼠标事件序列，光 click 不生效） */
    async function pickOrderNo(value) {
        const w = widget(F.orderNo);
        if (!w) return { ok: false, msg: '特殊订单号字段还没出现' };
        w.scrollIntoView({ block: 'center' });
        await sleep(300);
        const input = w.querySelector('input.ui-input');
        if (!input) return { ok: false, msg: '特殊订单号没有输入框' };

        input.focus();
        input.click();
        await sleep(300);

        // 用 execCommand 输入，能触发真实的 input 事件（setter 有时不触发联想）
        if (input.value) {
            input.select();
            try { document.execCommand('delete', false, null); } catch (e) { setNativeValue(input, ''); }
        }
        let typed = false;
        try { typed = document.execCommand('insertText', false, value); } catch (e) { typed = false; }
        if (!typed || input.value.indexOf(value) < 0) setNativeValue(input, value);

        await sleep(1600);   // 等后端联想
        let items = Array.from(document.querySelectorAll('.ui-browser-associative-dropdown-list-item'))
            .filter((n) => n.offsetWidth || n.offsetHeight);
        if (!items.length) {
            await sleep(1300);
            items = Array.from(document.querySelectorAll('.ui-browser-associative-dropdown-list-item'))
                .filter((n) => n.offsetWidth || n.offsetHeight);
        }

        if (!items.length) {
            input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, which: 13, bubbles: true }));
            await sleep(900);
            const txt = (w.textContent || '').replace(/\s+/g, ' ').trim();
            return txt.indexOf(value) >= 0
                ? { ok: true, msg: '已回车确认 ' + value }
                : { ok: false, msg: '没搜到「' + value + '」，请手动选' };
        }

        const hit = items.find((li) => (li.textContent || '').trim().indexOf(value) >= 0) || items[0];
        // 只 dispatch click 有些组件不认，补全 pointer/mouse 事件序列
        ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach((t) => {
            const Ev = t.indexOf('pointer') === 0 ? PointerEvent : MouseEvent;
            try {
                hit.dispatchEvent(new Ev(t, { bubbles: true, cancelable: true, view: window, button: 0 }));
            } catch (e) { /* ignore */ }
        });
        await sleep(1200);

        const box = w.querySelector('.ui-browser-associative-selected-box');
        const picked = ((box && box.textContent) || '') + (w.textContent || '');
        return picked.indexOf(value) >= 0
            ? { ok: true, msg: '已选定 ' + value }
            : { ok: false, msg: '点了候选但没选上，请手动确认' };
    }

    /** 富文本（CKEditor4 iframe） */
    async function setRichText(id, text) {
        const w = widget(id);
        if (!w) return { ok: false, msg: '找不到更改内容字段' };
        const frame = w.querySelector('iframe.cke_wysiwyg_frame');
        if (!frame) return { ok: false, msg: '更改内容编辑器没加载' };
        const doc = frame.contentDocument;
        if (!doc || !doc.body) return { ok: false, msg: '编辑器 iframe 不可访问' };

        w.scrollIntoView({ block: 'center' });
        await sleep(250);
        doc.body.focus();
        const html = String(text || '')
            .split(/\r?\n/)
            .filter((line) => line.trim() !== '')
            .map((line) => '<p>' + line.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;') + '</p>')
            .join('');

        let ok = false;
        try {
            ok = doc.execCommand('selectAll', false, null);
            doc.execCommand('insertHTML', false, html);
        } catch (e) { /* 走下面的兜底 */ }
        if (!doc.body.innerText || !doc.body.innerText.trim()) {
            doc.body.innerHTML = html;
            doc.body.dispatchEvent(new Event('input', { bubbles: true }));
            doc.body.dispatchEvent(new Event('keyup', { bubbles: true }));
        }
        await sleep(400);
        const got = (doc.body.innerText || '').trim();
        return got
            ? { ok: true, msg: '更改内容已写入（' + got.length + ' 字）' }
            : { ok: false, msg: '更改内容写入失败，请手动输入' };
    }

    async function waitWidget(id, timeoutMs) {
        const deadline = Date.now() + (timeoutMs || 15000);
        while (Date.now() < deadline) {
            if (widget(id) && widget(id).offsetWidth) return true;
            await sleep(300);
        }
        return false;
    }

    /** 关掉可能残留的日期面板/下拉，免得盖住表单 */
    function closePickers() {
        try {
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, which: 27, bubbles: true }));
            document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
            document.body.click();
        } catch (e) { /* ignore */ }
    }

    function today() {
        const d = new Date();
        const p = (n) => String(n).padStart(2, '0');
        return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
    }

    /** 从更改单名称里提取特殊订单号，如「2026-2478山东省肿瘤医院」→「2026-2478」 */
    function guessOrderNo(name) {
        const m = /(\d{4})\s*[-—]\s*(\d{3,6})/.exec(name || '');
        return m ? m[1] + '-' + m[2] : '';
    }

    /**
     * 一键填写：只填下面这些，其余字段一律不动，不点提交
     * payload: { name, content, biz: '门诊'|'病房', model, orderNo }
     */
    async function autofill(payload) {
        const steps = [];
        const p = payload || {};
        const biz = BIZ[p.biz] || BIZ['门诊'];
        const name = (p.name || '').trim();
        if (!name) return { ok: false, msg: '更改单名称不能为空', steps };
        const orderNo = (p.orderNo || guessOrderNo(name) || '').trim();

        if (!(await waitWidget(F.name, 20000))) {
            return { ok: false, msg: '表单没加载出来（可能未登录或页面结构变了）', steps };
        }

        // 1 更改单名称
        steps.push(setText(F.name, name) ? '更改单名称：' + name : '更改单名称：失败');

        // 2 更改类别
        let r = await pickSelect(F.category, DEFAULT_CATEGORY);
        steps.push('更改类别：' + (r.ok ? DEFAULT_CATEGORY : r.msg));

        // 3 文档类型（选特殊订单后才会出现「特殊订单号」）
        r = await pickSelect(F.docType, DEFAULT_DOCTYPE);
        steps.push('文档类型：' + (r.ok ? DEFAULT_DOCTYPE : r.msg));

        // 4 特殊订单号（联动字段，等它出来）
        if (r.ok) {
            if (orderNo) {
                const appeared = await waitWidget(F.orderNo, 8000);
                if (appeared) {
                    r = await pickOrderNo(orderNo);
                    steps.push('特殊订单号：' + (r.ok ? orderNo : r.msg));
                } else {
                    steps.push('特殊订单号：字段没出现，跳过');
                }
            } else {
                steps.push('特殊订单号：名称里没解析出编号，已跳过（请手动选）');
            }
        }

        // 5 更改下发预期 = 今天
        const d = today();
        steps.push(setText(F.dateExpect, d) ? '更改下发预期：' + d : '更改下发预期：失败');
        await sleep(400);
        closePickers();

        // 6 所属业务线（门诊→智慧门诊 / 病房→智慧病房）
        r = await pickSelect(F.bizLine, biz.label);
        steps.push('所属业务线：' + (r.ok ? biz.label : r.msg));

        // 7 是否外贸 = 否
        r = await pickSelect(F.isTrade, '否');
        steps.push('是否外贸：' + (r.ok ? '否' : r.msg));

        // 8 更改适用产品型号
        const model = (p.model || biz.model || '').trim();
        steps.push(setText(F.model, model) ? '更改适用产品型号：' + model : '更改适用产品型号：失败');

        // 9 更改原因
        steps.push(setText(F.reason, DEFAULT_REASON) ? '更改原因：' + DEFAULT_REASON : '更改原因：失败');

        // 10 更改内容（富文本）
        if ((p.content || '').trim()) {
            r = await setRichText(F.content, p.content);
            steps.push('更改内容：' + r.msg);
        } else {
            steps.push('更改内容：没填，跳过');
        }

        steps.push('以上填完请自己核对，提交按钮我没动');
        closePickers();
        return { ok: true, msg: '已自动填写（未提交）', steps };
    }

    function scan() {
        if (!window.OAModules.oaForm) return { ok: false, msg: '表单工具未加载' };
        return { ok: true, fields: window.OAModules.oaForm.scan() };
    }

    return {
        openForm, autofill, scan, isFlowPage,
        guessOrderNo, today, DEFAULT_URL, WORKFLOW_ID, BIZ,
        FIELD_IDS: F, cellLabel
    };
})();
