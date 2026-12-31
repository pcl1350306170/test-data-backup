/**
 * 配置管理 + 本地日志
 * 沿用 Yarward-Ward-Web-Dev 的 ConfigManager 结构，扩展 OA 专用配置
 */
const ConfigManager = {
    DEFAULT_CONFIG: {
        // ---------- 站点 ----------
        oaBaseUrl: 'https://oa.yarward.com:35877',
        // 出勤模块入口：/attend 会自动跳到 /attend/info（出勤情况页），打卡按钮只在这一页
        attendUrl: 'https://oa.yarward.com:35877/attend',

        // ---------- 浮窗外观 ----------
        btnImageCollapsed: '',
        btnImageExpanded: '',
        autoCollapseTimeout: 10,

        // ---------- 定时打卡 ----------
        attendance: {
            enabled: false,          // 定时打卡总开关
            days: [1, 2, 3, 4, 5, 6],// 生效的周几（0=周日 … 6=周六）
            inWindow: { start: '08:10', end: '08:30' },  // 签到提醒 / 兜底打卡时间段
            outWindow: { start: '17:30', end: '18:00' }, // 签退提醒 / 兜底打卡时间段
            remindCount: 1,          // 提醒几次（1 = 只提醒一次，之后直接自动打卡）
            remindIntervalMin: 1,    // 提醒间隔（分钟）
            rescueEarlyLeave: true,  // 提前点了签退（早于班次签退时间）时，在签退时段内再签退一次刷新时间
            requireWorkday: true,    // 非考勤日不打卡（单双周轮休 + 节假日）
            weekAnchorMonday: '2026-12-14', // 某一周的周一
            weekAnchorKind: 'single',       // 该周为单周
            holidays: [],            // 法定节假日 ["2027-01-01"]
            makeupWorkdays: []       // 调休上班日
        },

        // ---------- 加班申请 ----------
        overtime: {
            formUrl: '',          // 加班申请流程新建页
            fieldMap: {},         // { "字段名": "值" }
            defaultHours: '2',
            reviewer: ''
        },

        // ---------- 设计变更 ----------
        designChange: {
            // 设计更改流程（workflowId 已实测）
            formUrl: 'https://oa.yarward.com:35877/sp/workflow/flowpage/create/1173581319698104322?workflowId=1173581319698104322&isCreate=1',
            fieldMap: {},
            defaultModule: '',
            defaultReason: '用户特殊订单'
        }
    },

    async getConfig() {
        return new Promise((resolve) => {
            chrome.storage.sync.get(this.DEFAULT_CONFIG, (result) => {
                resolve({
                    ...this.DEFAULT_CONFIG,
                    ...result,
                    attendance: { ...this.DEFAULT_CONFIG.attendance, ...(result.attendance || {}) },
                    overtime: { ...this.DEFAULT_CONFIG.overtime, ...(result.overtime || {}) },
                    designChange: { ...this.DEFAULT_CONFIG.designChange, ...(result.designChange || {}) }
                });
            });
        });
    },

    async setConfig(config) {
        return new Promise((resolve) => {
            chrome.storage.sync.set(config, resolve);
        });
    },

    async resetConfig() {
        return new Promise((resolve) => {
            chrome.storage.sync.clear(() => resolve(this.DEFAULT_CONFIG));
        });
    }
};

/**
 * 打卡 / 操作日志（chrome.storage.local，最多保留 300 条）
 */
const OaLog = {
    KEY: 'oa_operation_log',

    async add(entry) {
        const list = await this.list();
        list.unshift({ time: new Date().toLocaleString('zh-CN'), ...entry });
        const trimmed = list.slice(0, 300);
        await new Promise((r) => chrome.storage.local.set({ [this.KEY]: trimmed }, r));
        return trimmed;
    },

    async list() {
        return new Promise((resolve) => {
            chrome.storage.local.get({ [this.KEY]: [] }, (res) => resolve(res[this.KEY] || []));
        });
    },

    async clear() {
        return new Promise((r) => chrome.storage.local.remove(this.KEY, r));
    }
};
