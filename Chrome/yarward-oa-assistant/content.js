/**
 * 亚华 OA 助手 · 页面浮窗
 * 功能入口：
 *   · 打卡状态 / 一键打卡（签到或签退，自动按按钮文字判断）
 *   · 出勤情况（跳转）
 *   · 加班申请（打开表单 / 扫描表单 / 预填）
 *   · 设计变更（同上）
 *   · 设置
 */
(function () {
    const ATT = window.OAModules && window.OAModules.attendance;
    const PENDING_KEY = 'oa_pending_punch';   // 非出勤页点打卡时，跳转后继续执行的标记

    let cfg = null;
    let floatCreate = false;

    // ================= 基础 UI =================
    function showToast(message, type) {
        let toast = document.getElementById('tple-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'tple-toast';
            document.body.appendChild(toast);
        }
        toast.textContent = message;
        toast.className = 'show' + (type ? ' ' + type : '');
        clearTimeout(toast._timer);
        toast._timer = setTimeout(() => { toast.className = ''; }, 2800);
    }

    function makeDialog(title, bodyHtml) {
        const old = document.getElementById('ward-dialog-overlay');
        if (old) old.remove();

        const overlay = document.createElement('div');
        overlay.id = 'ward-dialog-overlay';
        const dialog = document.createElement('div');
        dialog.className = 'ward-dialog';
        dialog.innerHTML = `
            <div class="ward-dialog-header">
                <span>${title}</span>
                <span class="ward-dialog-close">&times;</span>
            </div>
            <div class="ward-dialog-body">${bodyHtml}</div>
        `;
        overlay.appendChild(dialog);
        document.body.appendChild(overlay);
        dialog.addEventListener('click', (e) => e.stopPropagation());
        overlay.addEventListener('click', () => overlay.remove());
        dialog.querySelector('.ward-dialog-close').addEventListener('click', () => overlay.remove());
        return { overlay, dialog };
    }

    // ================= 打卡状态 =================
    async function showStatus() {
        if (ATT && ATT.isLoginPage && ATT.isLoginPage()) {
            showToast('OA 未登录，请先登录', 'error');
            return;
        }
        const { dialog } = makeDialog('打卡状态', `<div class="oa-status-box">读取中…</div>`);
        const box = dialog.querySelector('.oa-status-box');

        const snap = await ATT.snapshot();
        if (!snap.ok) {
            box.innerHTML = `<div class="ward-result ward-result-error">${snap.msg}</div>`;
            return;
        }
        const s = ATT.summarize(snap);
        const rowsHtml = (s.rows || []).map((r) => {
            const isResult = r.k === '考勤结果';
            const cls = isResult && r.v ? 'oa-badge ' + s.resultType : '';
            return `<div class="oa-status-row"><span>${r.k}</span><b class="${cls}">${r.v}</b></div>`;
        }).join('');

        box.innerHTML = `
            <div class="oa-status-main">${s.main}</div>
            <div class="oa-status-sub">${s.sub || ''}</div>
            ${rowsHtml}
            <div class="oa-status-row"><span>考勤点</span></div>
            <div class="oa-status-addr">${(s.addresses || []).join('<br>') || '—'}</div>
            <button class="ward-submit-btn" id="oa-punch-now">${s.actionLabel || '立即打卡'}</button>
        `;
        dialog.querySelector('#oa-punch-now').addEventListener('click', async (e) => {
            e.target.disabled = true;
            e.target.textContent = '执行中…';
            const overlay = document.getElementById('ward-dialog-overlay');
            if (ATT.isAttendPage()) {
                const res = await ATT.punch('auto');
                showToast((res.ok ? '✅ ' : '❌ ') + res.msg, res.ok ? 'success' : 'error');
                await logResult('手动打卡(auto)', res);
                if (overlay) overlay.remove();
                showStatus();
            } else {
                if (overlay) overlay.remove();
                await punchFlow('auto');
            }
        });
    }

    async function quickPunch(direction) {
        if (!ATT) return;
        showToast('打卡中…', 'info');
        const res = await ATT.punch(direction);
        showToast((res.ok ? '✅ ' : '❌ ') + res.msg + (res.skipped ? '（已跳过）' : ''), res.ok ? 'success' : 'error');
        await logResult('手动打卡(' + direction + ')', res);
    }

    /**
     * 打卡入口统一走这里：
     * 打卡按钮只存在于 /attend/info（出勤情况页），不在该页时先记标记并跳转，页面加载后自动继续打卡
     */
    async function punchFlow(direction) {
        if (!ATT) {
            showToast('考勤模块未加载', 'error');
            return;
        }
        if (!ATT.isAttendPage()) {
            sessionStorage.setItem(PENDING_KEY, JSON.stringify({ direction: direction || 'auto', ts: Date.now() }));
            showToast('正在打开出勤页并在页面就绪后自动打卡…', 'info');
            location.href = (cfg && cfg.attendUrl) || 'https://oa.yarward.com:35877/attend';
            return;
        }
        await quickPunch(direction);
    }

    async function logResult(action, res) {
        try {
            if (window.OaLog) {
                await OaLog.add({ action, ok: !!res.ok, skipped: !!res.skipped, msg: res.msg, before: res.before, after: res.after });
            }
        } catch (e) { /* ignore */ }
    }

    // ================= 设计更改（专用） =================
    const DC_PENDING = 'oa_pending_design_change';

    function showDesignChangePanel() {
        const mod = window.OAModules.designChange;
        const { dialog } = makeDialog('设计更改申请', `
            <div class="ward-form-group">
                <label>更改单名称</label>
                <input type="text" id="dc-name" placeholder="如 2026-2478山东省肿瘤医院">
            </div>
            <div class="ward-form-group">
                <label>更改内容</label>
                <textarea id="dc-content" rows="4" placeholder="这里是正文，会自动写进表单的「更改内容」富文本"></textarea>
            </div>
            <div class="ward-form-group">
                <label>业务线（决定默认型号）</label>
                <select id="dc-biz">
                    <option value="门诊">门诊（智慧门诊 / 801s）</option>
                    <option value="病房">病房（智慧病房 / A10系列产品）</option>
                </select>
            </div>
            <div class="ward-form-group">
                <label>更改适用产品型号</label>
                <input type="text" id="dc-model" value="801s">
            </div>
            <div class="ward-form-group">
                <label>特殊订单号（自动从名称提取，可改）</label>
                <input type="text" id="dc-order" placeholder="2026-2478">
            </div>
            <div class="oa-btn-row">
                <button class="ward-submit-btn" id="dc-go">打开表单并自动填写</button>
            </div>
            <div class="oa-tip">固定会自动带上的：更改类别「计算机软件更改」、文档类型「特殊订单」、下发预期「今天」、是否外贸「否」、更改原因「用户特殊订单」。<br>
            明细表、影响范围、各部门意见都不填；提交/保存按钮我不会点，最后你自己核对后提交。</div>
        `);

        const nameEl = dialog.querySelector('#dc-name');
        const bizEl = dialog.querySelector('#dc-biz');
        const modelEl = dialog.querySelector('#dc-model');
        const orderEl = dialog.querySelector('#dc-order');

        const syncModel = () => {
            const biz = (mod && mod.BIZ && mod.BIZ[bizEl.value]) || null;
            if (biz) modelEl.value = biz.model;
        };
        bizEl.addEventListener('change', syncModel);

        nameEl.addEventListener('input', () => {
            const guess = mod && mod.guessOrderNo ? mod.guessOrderNo(nameEl.value) : '';
            if (guess) orderEl.value = guess;
        });

        dialog.querySelector('#dc-go').addEventListener('click', async (e) => {
            const name = nameEl.value.trim();
            if (!name) {
                showToast('先填更改单名称', 'error');
                return;
            }
            const payload = {
                name,
                content: dialog.querySelector('#dc-content').value,
                biz: bizEl.value,
                model: modelEl.value.trim(),
                orderNo: orderEl.value.trim()
            };
            e.target.disabled = true;
            e.target.textContent = '正在打开表单…';
            try {
                await new Promise((resolve) => {
                    chrome.storage.local.set({ [DC_PENDING]: { payload, ts: Date.now() } }, resolve);
                });
            } catch (err) { /* ignore */ }

            const url = (cfg && cfg.designChange && cfg.designChange.formUrl) || (mod && mod.DEFAULT_URL);
            window.open(url, '_blank');
            const overlay = document.getElementById('ward-dialog-overlay');
            if (overlay) overlay.remove();
            showToast('已打开表单页，正在自动填写…', 'info');
        });
    }

    /** 设计更改表单页：发现待填任务就自动填 */
    async function consumeDesignChangePending() {
        const mod = window.OAModules && window.OAModules.designChange;
        if (!mod || !mod.isFlowPage()) return;

        const raw = await new Promise((resolve) => {
            chrome.storage.local.get({ [DC_PENDING]: null }, (res) => resolve(res[DC_PENDING]));
        });
        if (!raw || !raw.payload) return;
        if (Date.now() - (raw.ts || 0) > 5 * 60 * 1000) {
            chrome.storage.local.remove(DC_PENDING);
            return;
        }
        // 先清标记，避免刷新重复填
        chrome.storage.local.remove(DC_PENDING);

        showToast('收到填单任务，开始自动填写…', 'info');
        const res = await mod.autofill(raw.payload);
        showToast((res.ok ? '✅ ' : '❌ ') + res.msg, res.ok ? 'success' : 'error');
        await logResult('设计更改自动填写', res);
        if (res.steps && res.steps.length) {
            console.log('[OA 助手] 设计更改填写步骤:\n' + res.steps.join('\n'));
        }
    }

    // ================= 表单类模块 =================
    function showFormPanel(key) {
        const mod = key === 'overtime' ? window.OAModules.overtime : window.OAModules.designChange;
        const title = key === 'overtime' ? '加班申请' : '设计变更申请';
        const preset = (cfg && cfg[key] && cfg[key].fieldMap) || {};
        const url = (cfg && cfg[key] && cfg[key].formUrl) || '';
        const { dialog } = makeDialog(title, `
            <div class="ward-form-group">
                <label>流程表单地址</label>
                <input type="text" id="oa-form-url" value="${url}" placeholder="粘贴新建流程页 URL，保存到本地配置">
            </div>
            <div class="oa-btn-row">
                <button class="ward-submit-btn" id="oa-open">打开表单</button>
                <button class="ward-submit-btn" id="oa-scan">扫描表单字段</button>
                <button class="ward-submit-btn" id="oa-fill">按配置预填</button>
            </div>
            <div class="ward-result" id="oa-form-result" style="display:none"></div>
            <div class="oa-tip">首次使用建议先「扫描表单字段」，把字段名发给我，我再把预填映射配好，之后即可一键填写（提交按钮仍需你手动确认）。</div>
        `);

        const result = dialog.querySelector('#oa-form-result');
        const show = (html, type) => {
            result.className = 'ward-result ward-result-' + (type || 'info');
            result.style.display = 'block';
            result.innerHTML = html;
        };

        dialog.querySelector('#oa-open').addEventListener('click', async () => {
            const u = dialog.querySelector('#oa-form-url').value.trim();
            if (u && cfg) {
                cfg[key] = { ...(cfg[key] || {}), formUrl: u };
                await ConfigManager.setConfig({ [key]: cfg[key] });
            }
            const res = mod.openForm(u);
            show(res.msg, res.ok ? 'success' : 'error');
        });

        dialog.querySelector('#oa-scan').addEventListener('click', () => {
            const res = mod.scan();
            if (!res.ok) return show(res.msg, 'error');
            if (!res.fields.length) return show('没扫到可填字段，请确认当前页面是流程表单页', 'error');
            const rows = res.fields.map((f) =>
                `<div class="oa-field-row"><b>${f.label || '(无标签)'}</b><span>${f.tag}${f.type ? '/' + f.type : ''}</span>
                 <em>${f.placeholder || f.name || ''}</em>${f.options ? '<i>' + f.options.join('|') + '</i>' : ''}</div>`
            ).join('');
            show(`共 ${res.fields.length} 个字段：${rows}`, 'info');
        });

        dialog.querySelector('#oa-fill').addEventListener('click', () => {
            const res = mod.autofill(preset);
            show(res.msg, res.ok ? 'success' : 'error');
        });
    }

    // ================= 浮窗菜单 =================
    function applyButtonImages(btn) {
        const url = cfg && cfg.btnImageCollapsed;
        if (url) {
            btn.style.backgroundImage = `url("${url}")`;
            btn.classList.add('has-custom-image');
            btn.textContent = '';
        } else {
            btn.textContent = 'OA';
        }
    }

    function createFloatingMenu(config) {
        if (floatCreate) return;
        floatCreate = true;

        const container = document.createElement('div');
        container.id = 'tple-float-menu';

        const toggleBtn = document.createElement('div');
        toggleBtn.id = 'tple-toggle-btn';
        toggleBtn.title = '亚华 OA 助手';
        applyButtonImages(toggleBtn);

        const menuItems = [
            { text: '📍 打卡状态', action: showStatus },
            { text: '✅ 一键打卡', action: () => punchFlow('auto') },
            { text: '📅 出勤页', action: () => window.open(config.attendUrl, '_blank') },
            { text: '⏰ 加班申请', action: () => showFormPanel('overtime') },
            { text: '🔧 设计变更', action: showDesignChangePanel },
            { text: '⚙️ 设置', action: () => chrome.runtime.sendMessage({ type: 'OA_OPEN_OPTIONS' }) }
        ];

        const itemEls = [];
        menuItems.forEach((item) => {
            const el = document.createElement('div');
            el.className = 'tple-menu-item';
            el.textContent = item.text;
            el.addEventListener('click', (e) => {
                e.stopPropagation();
                if (hasMoved) return;
                try { item.action(); } catch (err) { console.error('[OA] 菜单动作失败:', err); }
                closeMenu();
            });
            container.appendChild(el);
            itemEls.push(el);
        });

        container.appendChild(toggleBtn);
        document.body.appendChild(container);

        let menuOpen = false;
        let autoCollapseTimer = null;
        let hasMoved = false;

        function closeMenu() {
            menuOpen = false;
            toggleBtn.classList.remove('expanded');
            itemEls.forEach((ie) => ie.classList.remove('visible'));
            if (autoCollapseTimer) { clearTimeout(autoCollapseTimer); autoCollapseTimer = null; }
        }

        function startAutoCollapse() {
            if (autoCollapseTimer) clearTimeout(autoCollapseTimer);
            const timeout = parseInt(config.autoCollapseTimeout, 10) || 0;
            if (timeout > 0) {
                autoCollapseTimer = setTimeout(() => { if (menuOpen) closeMenu(); }, timeout * 1000);
            }
        }

        toggleBtn.addEventListener('click', () => {
            if (hasMoved) return;
            menuOpen = !menuOpen;
            toggleBtn.classList.toggle('expanded', menuOpen);
            itemEls.forEach((el, i) => {
                if (menuOpen) setTimeout(() => el.classList.add('visible'), i * 45);
                else el.classList.remove('visible');
            });
            if (menuOpen) startAutoCollapse();
        });

        // 拖拽
        let dragging = false, startX = 0, startY = 0, startRight = 20, startBottom = 20;
        toggleBtn.addEventListener('mousedown', (e) => {
            dragging = true;
            hasMoved = false;
            startX = e.clientX;
            startY = e.clientY;
            const rect = container.getBoundingClientRect();
            startRight = window.innerWidth - rect.right;
            startBottom = window.innerHeight - rect.bottom;
            toggleBtn.classList.add('dragging');
        });
        document.addEventListener('mousemove', (e) => {
            if (!dragging) return;
            const dx = startX - e.clientX;
            const dy = startY - e.clientY;
            if (Math.abs(dx) > 3 || Math.abs(dy) > 3) hasMoved = true;
            container.style.right = Math.max(4, startRight + dx) + 'px';
            container.style.bottom = Math.max(4, startBottom + dy) + 'px';
        });
        document.addEventListener('mouseup', () => {
            if (!dragging) return;
            dragging = false;
            toggleBtn.classList.remove('dragging');
            setTimeout(() => { hasMoved = false; }, 120);
        });
    }

    // ================= 后台消息 =================
    chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
        if (!msg) return;

        // 后台每分钟来问一次「今天到底打没打卡」
        if (msg.type === 'OA_STATUS') {
            (async () => {
                try {
                    const snap = await ATT.snapshot();
                    if (!snap.ok) return sendResponse({ ok: false, msg: snap.msg });
                    const s = ATT.summarize(snap);
                    sendResponse({
                        ok: true,
                        signIn: snap.day.signIn ? snap.day.signIn.time : '',
                        signOut: snap.day.signOut ? snap.day.signOut.time : '',
                        shiftStart: snap.day.shiftStart || '',
                        shiftEnd: snap.day.shiftEnd || '',
                        result: snap.day.resultText || '',
                        main: s.main,
                        sub: s.sub
                    });
                } catch (e) {
                    sendResponse({ ok: false, msg: '读取状态失败: ' + e.message });
                }
            })();
            return true;
        }

        if (msg.type !== 'OA_PUNCH') return;
        (async () => {
            const res = await ATT.punch(msg.direction || 'auto');
            await logResult('定时打卡(' + (msg.direction || 'auto') + ')', res);
            showToast((res.ok ? '✅ ' : '❌ ') + res.msg, res.ok ? 'success' : 'error');
            sendResponse(res);
        })();
        return true; // 异步响应
    });

    // ================= 启动 =================
    (async function init() {
        cfg = await ConfigManager.getConfig();
        createFloatingMenu(cfg);

        if (ATT && ATT.isAttendPage()) {
            ATT.snapshot().then((snap) => {
                if (!snap.ok) return;
                const s = ATT.summarize(snap);
                console.log('[OA 助手] 今日状态:', s.main, '|', s.sub);
            });

            // 从别的页面点「一键打卡」跳转过来的，落地后自动继续打卡
            const raw = sessionStorage.getItem(PENDING_KEY);
            if (raw) {
                sessionStorage.removeItem(PENDING_KEY);
                let pending = null;
                try { pending = JSON.parse(raw); } catch (e) { pending = null; }
                // 超过 2 分钟的标记视为失效，避免下次进页面莫名其妙打卡
                if (pending && pending.direction && Date.now() - (pending.ts || 0) < 120000) {
                    const waitButton = setInterval(async () => {
                        const found = await ATT.findButton(1000);
                        if (found.el) {
                            clearInterval(waitButton);
                            await quickPunch(pending.direction);
                        }
                    }, 800);
                    setTimeout(() => clearInterval(waitButton), 30000);
                }
            }
        }

        // 设计更改表单页：有等待中的填单任务就自动填
        consumeDesignChangePending().catch((e) => console.error('[OA] 设计更改自动填写失败:', e));
    })();
})();
