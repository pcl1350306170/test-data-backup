#!/usr/bin/env node
// 章节台账与卷内索引生成（只追加缺失条目，不删除已有内容）
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const argv = process.argv;
const arg = k => { const i = argv.indexOf(k); return i > -1 ? argv[i + 1] : null; };
const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(arg('--root') || path.join(scriptDir, '..', '..', '..', '..'));
const VOL = arg('--volume');
const DRY = argv.includes('--dry-run');
const P = (...s) => path.join(ROOT, ...s);
const log = [];

const cjk = t => (t.match(/[一-鿿]/g) || []).length;
const vols = fs.existsSync(P('正文'))
  ? fs.readdirSync(P('正文'), { withFileTypes: true }).filter(e => e.isDirectory() && /^第.+卷$/.test(e.name) && (!VOL || e.name === VOL)).map(e => e.name)
  : [];
if (!vols.length) { console.log(`未找到正文章节目录（正文/${VOL || ''}）。无需生成。`); process.exit(0); }

const parse = name => { const m = name.match(/^第(\d+)章[_\-\s]?(.*)\.md$/); return m ? { no: +m[1], title: m[2].replace(/\.md$/, '') || '未命名' } : null; };

let ledger = fs.existsSync(P('剧情', 'CHAPTERS.md')) ? fs.readFileSync(P('剧情', 'CHAPTERS.md'), 'utf8') : '# 章节台账\n';
const existing = new Set((ledger.match(/^##\s*第(\d+)章/gm) || []).map(l => +l.replace(/\D+/g, '')));
const rows = [];

for (const v of vols) {
  const files = fs.readdirSync(P('正文', v)).filter(f => /^第\d+章/.test(f) && f.endsWith('.md'))
    .map(f => ({ f, ...parse(f) })).filter(x => x.no).sort((a, b) => a.no - b.no);
  let added = 0;
  let block = '';
  for (const { f, no, title } of files) {
    rows.push({ vol: v, no, title, words: cjk(fs.readFileSync(P('正文', v, f), 'utf8')) });
    if (!existing.has(no)) {
      block += `\n## 第${no}章 ${title}\n- 核心事件：【待填写】\n- 出场人物：【待填写】\n- 新增设定：无\n- 埋设伏笔：无\n- 回收伏笔：无\n- 人物状态变化：【待填写】\n- 下一章衔接点：【待填写】\n- 字数／日期：${cjk(fs.readFileSync(P('正文', v, f), 'utf8'))} 字 / ${new Date().toISOString().slice(0, 10)}（正文文件: 正文/${v}/${f}）\n`;
      existing.add(no); added++;
    }
  }
  if (block) {
    if (DRY) log.push(`[dry-run] ${v}: 将追加 ${added} 条台账到 剧情/CHAPTERS.md`);
    else { if (!ledger.endsWith('\n')) ledger += '\n'; fs.writeFileSync(P('剧情', 'CHAPTERS.md'), ledger + block); log.push(`${v}: 已追加 ${added} 条台账`); }
  } else log.push(`${v}: 台账已完整（${files.length} 章）`);

  const idx = `# ${v} 章节索引\n\n<!-- GENERATED:START 本区块由 gen_index.mjs 生成，请勿手工编辑 -->\n\n| 章 | 标题 | 字数 |\n|---|---|---|\n`
    + rows.filter(r => r.vol === v).map(r => `| 第${r.no}章 | ${r.title} | ${r.words} |`).join('\n')
    + `\n\n合计 ${rows.filter(r => r.vol === v).length} 章 / ${rows.filter(r => r.vol === v).reduce((a, b) => a + b.words, 0)} 字\n<!-- GENERATED:END -->\n`;
  const ip = P('正文', v, '_index.md');
  const keep = fs.existsSync(ip) ? fs.readFileSync(ip, 'utf8').split('<!-- GENERATED:END -->')[1]?.trim() : '';
  if (DRY) log.push(`[dry-run] ${v}: 将写入 _index.md`);
  else { fs.writeFileSync(ip, idx + (keep ? `\n${keep}\n` : '')); log.push(`${v}: 已更新 _index.md`); }
}

log.push(`\n总计: ${rows.length} 章 / ${rows.reduce((a, b) => a + b.words, 0)} 字`);
console.log(log.join('\n'));
