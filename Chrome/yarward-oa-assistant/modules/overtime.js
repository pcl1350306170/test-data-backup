/**
 * 加班申请模块（骨架）
 * 现状：能打开加班申请表单、扫描表单结构、按配置预填字段。
 * 待补：拿到实际表单结构后，把 fieldMap 配好即可一键提交（提交动作默认不自动点，防误提）。
 */
window.OAModules = window.OAModules || {};

window.OAModules.overtime = (function () {
    const DEFAULT_URL = '';   // 加班申请流程的新建页 URL，后续填到 options 里

    function isFormPage() {
        return /\/workflow\/flowpage\/create|isCreate=1/.test(location.href);
    }

    function openForm(url) {
        const target = url || DEFAULT_URL;
        if (!target) {
            return { ok: false, msg: '还没有配置「加班申请」流程地址，请先在设置里填写' };
        }
        window.open(target, '_blank');
        return { ok: true, msg: '已打开加班申请表单' };
    }

    /** 扫描当前表单，便于后续配置字段映射 */
    function scan() {
        if (!window.OAModules.oaForm) return { ok: false, msg: '表单工具未加载' };
        const fields = window.OAModules.oaForm.scan();
        return { ok: true, fields };
    }

    /** 按配置预填 */
    function autofill(preset) {
        if (!window.OAModules.oaForm) return { ok: false, msg: '表单工具未加载' };
        const map = preset || {};
        if (!Object.keys(map).length) return { ok: false, msg: '没有配置预填内容' };
        const res = window.OAModules.oaForm.fillByMap(map);
        return {
            ok: true,
            msg: `已填 ${res.filled.length} 项${res.missed.length ? '，未匹配: ' + res.missed.join('/') : ''}`,
            ...res
        };
    }

    return { openForm, scan, autofill, isFormPage };
})();
