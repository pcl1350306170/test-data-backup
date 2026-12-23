#!/usr/bin/env node
// 连续性检查：伏笔状态、章节台账完整性、字数、未登记人物、揭露前禁用词泄露
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const rootIdx = process.argv.indexOf('--root');
const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(rootIdx > -1 ? process.argv[rootIdx + 1] : path.join(scriptDir, '..', '..', '..', '..'));
const P = (...s) => path.join(ROOT, ...s);
const read = f => { try { return fs.readFileSync(f, 'utf8'); } catch { return ''; } };
const out = [];
const say = s => out.push(s);
const issues = { fatal: [], major: [], minor: [] };

if (!fs.existsSync(ROOT)) { console.log(`ERROR 项目根不存在: ${ROOT}`); process.exit(0); }
say(`# 连续性检查报告\n根目录: ${ROOT}\n`);

// --- 1. 伏笔表 ---
const fsh = read(P('剧情', 'FORESHADOWING.md'));
const fsRows = fsh.split('\n')
  .filter(l => /^\|\s*FS-\d+/.test(l))
  .map(l => l.split('|').slice(1, -1).map(c => c.trim()));
const VALID = ['待埋设', '已埋设', '部分揭晓', '已回收'];
const fsIds = new Set(fsRows.map(r => r[0]));
const stat = {};
for (const r of fsRows) {
  const s = r[6] || '';
  stat[s] = (stat[s] || 0) + 1;
  if (!VALID.includes(s)) issues.major.push(`${r[0]} 状态非法: "${s}"（应为 ${VALID.join('/')}）`);
  if (!r[1] || r[1].includes('待确认') || r[1].includes('待探索')) issues.minor.push(`${r[0]} 尚未确定埋设章节`);
}
say(`## 伏笔\n登记 ${fsRows.length} 条: ${Object.entries(stat).map(([k, v]) => `${k || '空'}=${v}`).join(' / ') || '无'}`);
if (fsRows.length === 0) issues.major.push('伏笔表无有效条目');

// --- 2. 章节台账 ---
const ch = read(P('剧情', 'CHAPTERS.md'));
const chapters = [];
let cur = null;
for (const line of ch.split('\n')) {
  const m = line.match(/^##\s*第(\d+)章\s*(.*)$/);
  if (m) { cur = { no: +m[1], title: m[2].trim(), fields: {}, raw: '' }; chapters.push(cur); continue; }
  if (cur) {
    cur.raw += line + '\n';
    const f = line.match(/^-\s*([^：:]+)[：:]\s*(.*)$/);
    if (f) cur.fields[f[1].trim()] = f[2].trim();
  }
}
say(`\n## 章节台账\n登记 ${chapters.length} 章` + (chapters.length ? `（编号 ${Math.min(...chapters.map(c => c.no))}–${Math.max(...chapters.map(c => c.no))}）` : ''));

const needFields = ['核心事件', '出场人物', '新增设定', '埋设伏笔', '回收伏笔', '人物状态变化', '下一章衔接点'];
for (const c of chapters) {
  for (const f of needFields) {
    const v = c.fields[f];
    if (!v || v.includes('待填写')) issues.major.push(`第${c.no}章 缺少「${f}」`);
  }
  for (const id of (c.raw.match(/FS-\d+/g) || [])) {
    if (!fsIds.has(id)) issues.fatal.push(`第${c.no}章 引用未登记伏笔 ${id}`);
  }
}
const nos = chapters.map(c => c.no).sort((a, b) => a - b);
for (let i = 1; i < nos.length; i++) if (nos[i] - nos[i - 1] > 1) issues.minor.push(`章节编号跳号: ${nos[i - 1]} → ${nos[i]}`);

// --- 3. 人物档案 vs 台账出场人物 ---
const chars = read(P('人物', 'CHARACTERS.md'));
const names = new Set((chars.match(/^##\s+(.+)$/gm) || [])
  .map(l => l.replace(/^##\s+/, '').replace(/（.*?）|\(.*?\)/g, '').trim())
  .filter(n => n && !n.includes('待设计') && !/^[A-Z]-\d/.test(n) && n.length <= 8));
let unknown = 0;
for (const c of chapters) {
  for (const nm of (c.fields['出场人物'] || '').split(/[、,，\/]/).map(s => s.trim()).filter(Boolean)) {
    if (!names.has(nm) && !nm.includes('待')) { issues.minor.push(`第${c.no}章 出场人物「${nm}」在人物档案中无独立条目`); unknown++; }
  }
}
if (unknown > 12) say(`（未登记人物提示过多，仅显示前 12 条）`);

// --- 4. 正文字数（网文连载向 2500–3500） ---
const LO = 2500, HI = 3500;
const cjk = t => (t.match(/[\u3400-\u9fff]/g) || []).length;
function walk(d) {
  if (!fs.existsSync(d)) return [];
  const acc = [];
  for (const e of fs.readdirSync(d, { withFileTypes: true })) {
    const full = path.join(d, e.name);
    if (e.isDirectory()) { if (e.name === '章纲') continue; acc.push(...walk(full)); }
    else if (/^(第\d+章|习作)/.test(e.name) && e.name.endsWith('.md')) acc.push(full);
  }
  return acc;
}
const files = walk(P('正文'));
const chapterFiles = files.filter(f => /^第\d+章/.test(path.basename(f)));
say(`\n## 正文文件\n${chapterFiles.length} 个章节文件${files.length - chapterFiles.length ? `（另有 ${files.length - chapterFiles.length} 篇习作，只做泄露检查）` : ''}`);
for (const f of chapterFiles) {
  const n = cjk(read(f));
  const rel = path.relative(ROOT, f).replace(/\\/g, '/');
  if (n < LO * 0.6) issues.major.push(`${rel} 仅 ${n} 字，远低于 ${LO} 字下限`);
  else if (n < LO) issues.minor.push(`${rel} ${n} 字，低于 ${LO}`);
  else if (n > HI) issues.minor.push(`${rel} ${n} 字，超出 ${HI}`);
}

// --- 5. 揭露前禁用词泄露 ---
const split = read(P('管理', 'INFO_SPLIT.md'));
const lines0 = split.split('\n');
const i0 = lines0.findIndex(l => /揭露前禁用词/.test(l));
const banned = new Set();
if (i0 > -1) {
  for (let i = i0 + 1; i < lines0.length; i++) {
    const l = lines0[i].trim();
    if (/^#/.test(l) || (banned.size && l === '')) break;
    if (!l || /^[`|>\-*]/.test(l) || /[。！？；]|`/.test(l)) continue;
    for (const w of l.split(/[、,，]+/)) if (w.trim().length >= 2) banned.add(w.trim());
  }
}
say(`\n## 泄露检查\n禁用词 ${banned.size} 个（来源: 管理/INFO_SPLIT.md 揭露前禁用词）`);
let leaks = 0;
if (banned.size) for (const f of files) {
  const lines = read(f).split('\n');
  lines.forEach((ln, i) => {
    if (/^>|^#/.test(ln.trim())) return;
    for (const w of banned) if (ln.includes(w)) { issues.fatal.push(`${path.relative(ROOT, f).replace(/\\/g, '/')}:${i + 1} 早期正文出现禁用概念「${w}」`); leaks++; }
  });
}
if (leaks > 15) say('（泄露提示过多已截断）');

// --- 输出 ---
const sec = (t, arr, mark) => { say(`\n## ${t} (${arr.length})`); if (!arr.length) say('  无'); else arr.slice(0, t.includes('致命') ? 30 : 15).forEach(x => say(`  ${mark} ${x}`)); };
say('\n---');
sec('致命问题：破坏故事逻辑', issues.fatal, 'x');
sec('重大问题：影响可信度', issues.major, '!');
sec('一般问题：建议修正', issues.minor, '-');
const total = issues.fatal.length + issues.major.length + issues.minor.length;
say(`\n结论: ${total === 0 ? 'PASS 未发现连续性问题' : `发现 ${total} 处需处理（致命 ${issues.fatal.length} / 重大 ${issues.major.length} / 一般 ${issues.minor.length}）`}`);
console.log(out.join('\n'));
