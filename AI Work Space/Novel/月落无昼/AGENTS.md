# 《月落无昼》工作区说明

这是一个百万字长篇小说创作项目。

开始任何任务前：

1. 遵循 `.qoder/skills/novel-architect/SKILL.md` 的工作规则（可用 `/novel-architect` 显式调用）。
2. 阅读 `PROJECT.md` 了解项目定位与当前阶段。
3. 阅读 `管理/PROGRESS.md` 确认进度与下一步任务。
4. 按任务读取对应档案（世界观／人物／势力／剧情／管理）。

权威顺序：资料库文件 > 对话记忆。上下文不是小说的数据库。

落盘授权（详见 SKILL.md「落盘授权分级」）：台账、进度、时间线、人物当前状态、伏笔状态、正文文件可直接写入；世界观、修行体系、人物生死、结局、分卷结构、文风规则必须先给方案，等用户确认。

写完章节后的固定动作：

```bash
node .qoder/skills/novel-architect/scripts/gen_index.mjs
node .qoder/skills/novel-architect/scripts/check_continuity.mjs
```

再按 `.qoder/skills/novel-architect/references/reviewer-agent.md` 派审校子代理检查（装配上下文时必须剔除 `【隐藏真相】` 条目）。

约束：本项目按网文连载规格写作（单章 2500～3500 字，章末落钩子，见 `references/net-spec.md`）；未确认的建议不得写入正式设定；不得擅改 `管理/DECISIONS.md` 中已确认的决定；写正文前必须读 `STYLE_GUIDE.md` 与 `管理/INFO_SPLIT.md`；筹备期不要开始写正文。
