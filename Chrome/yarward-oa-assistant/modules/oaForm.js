/**
 * 通用表单工具：扫描字段 + 写入值
 * 泛微 OA 的流程表单大量使用 input/textarea/select，少数日期、人员选择器是自定义组件，
 * 这里对标准控件做原生 setter + input/change 事件，保证 Vue 能收到变更。
 */
window.OAModules = window.OAModules || {};

window.OAModules.oaForm = (function () {
    const FIELD_SEL = 'input, textarea, select';

    function visible(el) {
        return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length) && !el.disabled;
    }

    /** 尽力找出控件对应的标签文字 */
    function labelOf(el) {
        // 1) 同一表单项容器内的 label / 标题
        const box = el.closest('.ui-form-item, .wea-form-item, .form-item, tr, .ui-form-row');
        if (box) {
            const lab = box.querySelector('label, .ui-form-label, .wea-form-label, .form-label, th');
            if (lab && (lab.textContent || '').trim()) return (lab.textContent || '').trim().replace(/[:：\s]+$/, '');
        }
        // 2) 自带 label for
        if (el.id) {
            const l = document.querySelector(`label[for="${el.id}"]`);
            if (l && (l.textContent || '').trim()) return (l.textContent || '').trim().replace(/[:：\s]+$/, '');
        }
        // 3) 相邻前置文本
        const prev = el.previousElementSibling;
        if (prev && (prev.textContent || '').trim().length <= 20) return (prev.textContent || '').trim();
        return el.getAttribute('placeholder') || el.getAttribute('name') || el.id || '';
    }

    /** 扫描当前页面所有可填字段 */
    function scan(root) {
        const scope = root || document;
        const list = [];
        scope.querySelectorAll(FIELD_SEL).forEach((el, i) => {
            if (!visible(el)) return;
            if (['hidden', 'file', 'submit', 'button', 'reset'].includes(el.type)) return;
            if (/search/i.test(el.id || '') || /搜索/.test(el.getAttribute('placeholder') || '')) return;
            list.push({
                idx: i,
                tag: el.tagName.toLowerCase(),
                type: el.type || '',
                label: labelOf(el),
                name: el.getAttribute('name') || '',
                placeholder: el.getAttribute('placeholder') || '',
                value: el.value || '',
                readonly: el.readOnly === true,
                options: el.tagName === 'SELECT'
                    ? Array.from(el.options).slice(0, 12).map((o) => o.text.trim())
                    : undefined
            });
        });
        return list;
    }

    /** 原生写法赋值，保证框架能感知 */
    function setValue(el, value) {
        if (!el) return false;
        if (el.tagName === 'SELECT') {
            const hit = Array.from(el.options).find(
                (o) => o.text.trim() === value || o.value === value
            );
            if (!hit) return false;
            el.value = hit.value;
            el.dispatchEvent(new Event('change', { bubbles: true }));
            return true;
        }
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
        el.focus();
        setter.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.blur();
        return true;
    }

    /**
     * 按映射填充
     * @param {Object} map  { 字段名: 值 }，字段名匹配 label / name / placeholder
     * @returns {{filled:Array, missed:Array}}
     */
    function fillByMap(map) {
        const filled = [];
        const missed = [];
        const fields = scan();
        Object.entries(map || {}).forEach(([key, value]) => {
            const target = fields.find(
                (f) => f.label === key || f.name === key || f.placeholder === key || f.label.indexOf(key) >= 0
            );
            if (!target) { missed.push(key); return; }
            const el = Array.from(document.querySelectorAll(FIELD_SEL))[target.idx];
            const ok = setValue(el, String(value));
            (ok ? filled : missed).push(key);
        });
        return { filled, missed };
    }

    return { scan, setValue, fillByMap, labelOf };
})();
