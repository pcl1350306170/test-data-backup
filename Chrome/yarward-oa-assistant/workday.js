/**
 * 单双周轮休工作日判断
 * 规则来源：OA「我的考勤规则」= 单双周轮休制度
 *   单周：周一 ~ 周六 上班（周日休）
 *   双周：周一 ~ 周五 上班（六、日休）
 * 锚点：attendance.weekAnchorMonday 指定某周的周一，weekAnchorKind 指定该周是单周还是双周
 */
const Workday = {
    /** 返回 'single' 或 'double' */
    weekKind(date, att) {
        const d = new Date(date.getFullYear(), date.getMonth(), date.getDate());
        const anchorStr = att.weekAnchorMonday || '2026-12-14';
        const [y, m, day] = anchorStr.split('-').map(Number);
        const anchor = new Date(y, m - 1, day);
        const monday = new Date(d);
        monday.setDate(d.getDate() - ((d.getDay() + 6) % 7)); // 归一化到本周一
        const weeks = Math.round((monday - anchor) / (7 * 86400000));
        const sameSide = weeks % 2 === 0;
        const anchorIsSingle = (att.weekAnchorKind || 'single') === 'single';
        return sameSide === anchorIsSingle ? 'single' : 'double';
    },

    isHoliday(date, att) {
        const key = this.dateKey(date);
        return (att.holidays || []).includes(key);
    },

    isMakeupWorkday(date, att) {
        const key = this.dateKey(date);
        return (att.makeupWorkdays || []).includes(key);
    },

    isWorkday(date, att) {
        if (this.isHoliday(date, att)) return false;
        if (this.isMakeupWorkday(date, att)) return true;
        const wd = (date.getDay() + 6) % 7; // 0=周一
        return this.weekKind(date, att) === 'single' ? wd <= 5 : wd <= 4;
    },

    dateKey(date) {
        const p = (n) => String(n).padStart(2, '0');
        return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}`;
    },

    /** 这一天是否在用户勾选的周几里（days 为空或缺省视为全选） */
    isSelectedDay(date, att) {
        const days = att && att.days;
        if (!Array.isArray(days) || !days.length) return true;
        return days.map(Number).includes(date.getDay());
    }
};
