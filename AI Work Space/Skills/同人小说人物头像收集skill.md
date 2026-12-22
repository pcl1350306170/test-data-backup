---
name: 同人小说人物头像收集
description: 为同人/原创小说数据库中的角色批量收集并配置头像。触发场景：用户要求"给某 novel_id / family_id 的角色配头像/补头像/收集人物图片"，"图片入库到本地图仓目录并提交推送 GitHub"，"把头像地址回填本地数据库 avatar 字段"，或指定影视/游戏/AI 古风美女写真等来源时使用。核心流程：探查 DB 拉取待补角色清单 → 确认配图口径 → 在线检索候选图 → 下载并生成联系表核验 → 筛选去重入库 → 更新前备份 → 事务写库 → 一致性校验 → Git 提交推送 → CDN 链接抽查。覆盖 MySQL(geeker_admin)、本地图仓(D:\CODE\image-cdn)、jsdelivr CDN、GitHub main 分支。
---

# 同人小说人物头像收集 Skill

## 概述

把小说数据库里待配图的角色（默认女性角色）批量配上统一风格的头像：图片先入本地图仓并推送到 GitHub main 分支，再把对应的 jsdelivr CDN 完整地址写回数据库 `avatar` 字段。整个流程可复用：每次只需要换 `novel_id / family_id`、图片目录名、角色清单和候选图。

本 Skill 沉淀自两次真实执行：`yanyuJH` 目录（family_id=24，59 人回填）与 `xianjian4` 目录（novel_id=5，29 名女性真人古装写真）。

## 默认环境配置（已在本机验证）

| 项 | 值 |
|---|---|
| Python | `D:\dev\python\python.exe` 3.14，已装 pymysql 1.4.6 / Pillow / requests / opencv-python / rembg |
| 数据库 | `localhost:3306`，库 `geeker_admin`，用户 `dev_user`，密码 `123456`，charset `utf8mb4` |
| 数据表 | `novel_family_member` |
| 图仓根 | `D:\CODE\image-cdn`，分支 `main`，remote `https://github.com/pcl1350306170/image-cdn.git` |
| Git 全路径 | `C:\Program Files\Git\cmd\git.exe` |
| CDN 前缀模板 | `https://cdn.jsdelivr.net/gh/pcl1350306170/image-cdn@refs/heads/main/<目录名>/` |
| 工作临时目录 | 当前会话项目目录下的 `alt\` 子目录（候选原图、联系表、映射 JSON、备份 JSON） |

### 表结构关键字段

`id, family_id, novel_id, name, alias, gender('F'/'M'), generation, generation_name, title, role_type, age, personality, appearance, bio, avatar, is_head, is_core, sort, created_at, updated_at, deleted(0/1)`

- `avatar` 存**完整 URL**，后端实体/VO/DTO 透传、前端直接使用，**不要**只写文件名或相对路径。
- `deleted=0` 才算有效记录；写库前必须按 `deleted=0` 过滤。
- 凭据取自后端 `D:\CODE\Java\Geeker-Admin-Java\src\main\resources\application.yml` 的本地 dev 默认值；若后端配置改了，以配置文件为准。

## 工作流总览

1. **探查 DB** — 按 `novel_id` 或 `family_id` 拉取有效记录，按性别拆分，列出 `avatar` 为空的待补角色清单。
2. **确认口径** — 开工前先问清 4 个口径（见下节），用户拍板后再动手。
3. **检索候选图** — 按风格多轮在线检索，候选短链集中到临时候选目录。
4. **下载 + 联系表核验** — 下载原图，PIL 拼联系表（缩略图 + 角色 id/名称标签），逐张肉眼核验。
5. **筛选去重入库** — 剔除不合规候选，配色分散；按 `MD5(源URL).<魔数扩展名>` 命名写入图仓新目录，生成 `ingest_map.json`（角色 id → tag/文件/尺寸/字节）。
6. **更新前备份** — 把待改行的 `id/name/avatar/novel_id` 备份到本地 JSON，作为回滚依据。
7. **事务写库** — 按 id 事务内更新 `avatar=完整CDN URL`、`updated_at=NOW()`，显式 commit；复查填充数与空值数。
8. **一致性校验** — DB ↔ 入库映射逐条比对：0 错位、0 坏 URL、磁盘文件齐全；确认未要求改动的群体（如男性）0 被改。
9. **Git 提交推送** — add 目录 → commit → push origin main。
10. **CDN 抽查** — 等 jsdelivr 索引后 GET 抽查若干文件，比对 HTTP 200、字节数一致。

## 开工前必须确认的 4 个口径

用单选方式一次问清，不要默认：

1. **图片来源**：在线抓取混合 / AI 生图 / 本地图库。（本 Skill 默认在线抓取混合）
2. **年龄处理**：忽略年龄全配年轻美女 / 按人设年龄配。（本场景默认忽略年龄）
3. **画面风格**：真人影视古装写真（真人向，不要二次元立绘）/ 二次元立绘 / AI 古风。（本场景默认真人影视古装写真）
4. **特定角色**：是否有名为某演员（如"杨幂"）的角色需要用演员本人古装剧照。若有，单独锁定。

其他默认：只配女性（`gender='F'`），男性与其他 novel/family 一律不动；不涉及 JSON 文件，除非用户明确要求改。

## 详细规则与硬性约束

### 1. 探查清单

- 先查 `DISTINCT family_id` 分布，再按 `novel_id` 拉全量，输出性别分布、删除标记分布，避免漏掉跨 family 的记录。
- 待补条件：`deleted=0`、目标分组（`novel_id=?` 或 `family_id=?`）、`avatar IS NULL OR avatar=''`。
- 记录每个角色的 `name/alias/title/age/personality/appearance/bio`，供检索时判断风格与气质匹配。

### 2. 检索与下载

- 检索词围绕目标风格：如"古装真人 剧照 侠女 / 贵妃 凤冠 / 汉服 写真"，按角色气质（华贵、柔美、清冷、侠女）分批检索。
- 下载时必须做**魔数校验**（不要只看后缀或 Content-Type）：
  - PNG：`89 50 4E 47 0D 0A 1A 0A`
  - JPG：`FF D8 FF`
  - WEBP：`RIFF` + 偏移 8 的 `WEBP`
  - GIF：`GIF`
- 尺寸断言：最小边 ≥ 200px；过小缩略图直接剔除（除非用户接受）。
- 解码后用 `Image.verify()` 验证文件未损坏，再打开取尺寸。

### 3. 联系表核验（必做）

- 把候选缩略图按网格拼成一张白底联系表，每格标注源 tag 或角色 id，逐张核验：
  - 剔除：合成感/AI 感强、带白边框或水印、混血脸、横版构图、同人重复脸、无效/死链。
  - 去重：同一演员同一形象只保留一张；重复出现的娜扎/赵丽颖/张予曦等各留最优一张。
  - 配色分散：红/华贵、粉白/柔美、青绿/侠女三类都要有覆盖，避免整屏同色。
  - 特定角色（如本人剧照）单独锁定，不与其他候选混选。

### 4. 入库命名与映射

- 目录：图仓下新建 `<目录名>`（如 `xianjian4`），与 CDN 前缀目录名一致。
- 文件名：`md5(源URL)` + 魔数扩展名，保证跨批次唯一、无中文、无冲突。
- 映射 JSON（`ingest_map.json`）结构：`{ 角色id: {"tag": "<源短链标识>", "file": "<文件名>", "size": [w,h], "bytes": <字节>} }`。
- 入库前检查文件名在目录内唯一；已存在同名文件需比对源 URL，避免覆盖他人图片。

### 5. 备份优先于写库

- 写库前先备份待改行当前值到 `db_backup_<scope>.json`（含 `id,name,avatar,novel_id`）。
- 备份脚本同时做前置校验：行存在、`novel_id` 匹配、`gender` 匹配、`deleted=0`、`avatar` 为空；任一不符列入 `issues` 并停下，不要带问题写库。

### 6. 写库

- `autocommit=False`，事务内逐条 `UPDATE ... SET avatar=%s, updated_at=NOW() WHERE id=%s`，全部成功后 `commit`；异常 `rollback` 并抛出。
- `avatar` 写完整 CDN URL：`CDN前缀 + 文件名`。
- 写完复查：目标女性已填充数、空值数；抽样打印 3 条 URL 核对。

### 7. 一致性校验（交付前必做）

- 逐条比对 DB 实际 `avatar` 与 `CDN前缀+映射文件`：错位、坏前缀、磁盘缺文件分别计数，必须全为 0。
- 反向检查：未要求改动的群体（如男性 `gender='M'`）被填头像的数量必须为 0。
- 磁盘文件数 = 映射条数 = DB 已填充条数，三者相等。

### 8. Git 与 CDN

- 提交：`git add <目录名>` → `commit -m "..."` → `push origin main`。
- CDN 索引有延迟，提交推送后等待约 **12 秒**再抽查。
- 抽查 5 张左右：专用角色、最大文件、最小文件、随机若干；逐条比对 HTTP 状态 200、本地字节数 == CDN 字节数。
- 注意：`cdn.jsdelivr.net/gh/<owner>/<repo>@refs/heads/main/<目录>/<文件>`，分支引用写 `refs/heads/main`。

### 9. 边界与禁忌

- 只动用户点名的分组；未点名的性别、novel、family、表、JSON 不碰。
- 不删除、不重命名、不移动用户已有图片；入库只新增。
- 备份 JSON 保留在工作目录，作为回滚指针，不要随手清理。
- 脚本直接在后台运行，无风险操作无需二次确认；删除/覆盖类操作先确认范围。

## 可复用脚本模板

> 下列脚本按真实跑通版本整理。占位符 `<...>` 需按本次任务替换：`NOVEL_ID`、`DIR`（图仓目录名）、`WORK`（工作临时目录）、`MAPPING`（角色 id → tag）。Python 解释器用 `D:\dev\python\python.exe`。

### 脚本 A：探查清单 `db_probe.py`

```python
# -*- coding: utf-8 -*-
import pymysql
from collections import Counter
conn=pymysql.connect(host="localhost",port=3306,user="dev_user",password="123456",
                     database="geeker_admin",charset="utf8mb4")
cur=conn.cursor(pymysql.cursors.DictCursor)
cur.execute("SELECT DISTINCT family_id FROM novel_family_member WHERE novel_id=<NOVEL_ID>")
print("families:",[r["family_id"] for r in cur.fetchall()])
cur.execute("""SELECT id,family_id,name,alias,gender,generation,generation_name,title,
               role_type,age,personality,appearance,avatar,deleted
               FROM novel_family_member WHERE novel_id=<NOVEL_ID>
               ORDER BY family_id,sort,id""")
rows=cur.fetchall()
print("total:",len(rows),"gender:",Counter(r["gender"] for r in rows),
      "deleted:",Counter(r["deleted"] for r in rows))
for r in rows:
    print(r["id"],r["family_id"],r["gender"],r["name"],"| alias:",r["alias"],
          "| title:",r["title"],"| age:",r["age"],"| avatar:",r["avatar"],
          "| del:",r["deleted"])
conn.close()
```

### 脚本 B：下载候选 `dl_candidates.py`

```python
# -*- coding: utf-8 -*-
import urllib.request, ssl, os, io
from PIL import Image
ctx=ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
HEAD={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
WORK=r"<WORK>\alt"
os.makedirs(WORK,exist_ok=True)
cands=[ "<tag1>", "<tag2>", "<tag3>" ]  # 检索得到的短链标识
for c in cands:
    u=f"https://aka.doubaocdn.com/l/{c}"
    try:
        req=urllib.request.Request(u,headers=HEAD)
        with urllib.request.urlopen(req,context=ctx,timeout=30) as r: b=r.read()
        im=Image.open(io.BytesIO(b)); sz=im.size
        ext="jpg"
        if b[:8]==b"\x89PNG\r\n\x1a\n": ext="png"
        if b[:4]==b"RIFF" and b[8:12]==b"WEBP": ext="webp"
        open(os.path.join(WORK,f"{c}.{ext}"),"wb").write(b)
        print("OK",c,sz,ext,len(b))
    except Exception as e:
        print("ERR",c,type(e).__name__,str(e)[:50])
```

### 脚本 C：联系表 `contact_sheet.py`

```python
import os
from PIL import Image, ImageDraw
WORK=r"<WORK>\alt"
files=sorted(f for f in os.listdir(WORK) if not f.startswith("_"))
cellw, cellh = 200, 280
cols=6; rows=(len(files)+cols-1)//cols
sheet=Image.new("RGB",(cols*cellw,rows*cellh),"white")
d=ImageDraw.Draw(sheet)
for i,f in enumerate(files):
    im=Image.open(os.path.join(WORK,f)).convert("RGB")
    im.thumbnail((cellw-10,cellh-30))
    x=(i%cols)*cellw; y=(i//cols)*cellh
    sheet.paste(im,(x+(cellw-im.width)//2,y+20))
    d.text((x+5,y+5),f.split(".")[0],fill="black")
out=os.path.join(WORK,"_contact.png"); sheet.save(out); print(out,len(files))
```

### 脚本 D：入库映射 `ingest.py`

```python
# -*- coding: utf-8 -*-
import urllib.request, ssl, os, io, hashlib, json
from PIL import Image
ctx=ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
HEAD={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
WORK=r"<WORK>\alt"
DEST=r"D:\CODE\image-cdn\<DIR>"
os.makedirs(DEST,exist_ok=True)
mapping={  # 角色id -> tag
    253:"<tag>",
}
def ext_of(b):
    if b[:8]==b"\x89PNG\r\n\x1a\n": return "png"
    if b[:4]==b"RIFF" and b[8:12]==b"WEBP": return "webp"
    if b[:3]==b"GIF": return "gif"
    return "jpg"
def magic_match(b,ext):
    if ext=="jpg": return b[:3]==b"\xff\xd8\xff"
    if ext=="png": return b[:8]==b"\x89PNG\r\n\x1a\n"
    if ext=="webp": return b[:4]==b"RIFF" and b[8:12]==b"WEBP"
    return True
result={}
for rid,tag in mapping.items():
    u=f"https://aka.doubaocdn.com/l/{tag}"
    req=urllib.request.Request(u,headers=HEAD)
    with urllib.request.urlopen(req,context=ctx,timeout=30) as r: b=r.read()
    ext=ext_of(b); assert magic_match(b,ext),(tag,ext)
    im=Image.open(io.BytesIO(b)); im.verify()
    im=Image.open(io.BytesIO(b)); wh=im.size
    assert min(wh)>=200,(tag,wh)
    md5=hashlib.md5(u.encode()).hexdigest()
    fn=f"{md5}.{ext}"
    open(os.path.join(DEST,fn),"wb").write(b)
    result[rid]={"tag":tag,"file":fn,"size":wh,"bytes":len(b)}
    print("OK",rid,tag,wh,ext,len(b),"->",fn)
json.dump(result,open(os.path.join(WORK,"ingest_map.json"),"w",encoding="utf-8"),
          ensure_ascii=False,indent=2)
print("INGESTED",len(result))
```

### 脚本 E：前置校验 + 备份 `db_backup.py`

```python
# -*- coding: utf-8 -*-
import pymysql, json
WORK=r"<WORK>\alt"
ingest=json.load(open(WORK+r"\ingest_map.json",encoding="utf-8"))
rids=[int(k) for k in ingest]
conn=pymysql.connect(host="localhost",port=3306,user="dev_user",password="123456",
                     database="geeker_admin",charset="utf8mb4")
cur=conn.cursor(pymysql.cursors.DictCursor)
ph=",".join(["%s"]*len(rids))
cur.execute(f"SELECT id,novel_id,family_id,name,gender,avatar,deleted "
            f"FROM novel_family_member WHERE id IN ({ph})",rids)
rows={r["id"]:r for r in cur.fetchall()}
print("found:",len(rows),"of",len(rids))
backup=[]; issues=[]
for rid in rids:
    r=rows.get(rid)
    if not r: issues.append((rid,"missing")); continue
    if r["novel_id"]!=<NOVEL_ID>: issues.append((rid,"novel_id=%s"%r["novel_id"]))
    if r["gender"]!="F": issues.append((rid,"gender=%s"%r["gender"]))
    if r["deleted"]!=0: issues.append((rid,"deleted=%s"%r["deleted"]))
    if r["avatar"] not in (None,""): issues.append((rid,"avatar not empty"))
    backup.append({"id":rid,"name":r["name"],"avatar":r["avatar"],"novel_id":r["novel_id"]})
print("issues:",issues)
json.dump(backup,open(r"<WORK>\db_backup_<scope>.json","w",encoding="utf-8"),
          ensure_ascii=False,indent=2)
conn.close()
```

> 有 issues 必须先解决再写库；issues 为空才进入下一步。

### 脚本 F：事务写库 `db_update.py`

```python
# -*- coding: utf-8 -*-
import pymysql, json
WORK=r"<WORK>\alt"
CDN="https://cdn.jsdelivr.net/gh/pcl1350306170/image-cdn@refs/heads/main/<DIR>/"
ingest=json.load(open(WORK+r"\ingest_map.json",encoding="utf-8"))
conn=pymysql.connect(host="localhost",port=3306,user="dev_user",password="123456",
                     database="geeker_admin",charset="utf8mb4",autocommit=False)
cur=conn.cursor(pymysql.cursors.DictCursor)
updated=0
try:
    for k,info in ingest.items():
        rid=int(k); url=CDN+info["file"]
        cur.execute("UPDATE novel_family_member SET avatar=%s, updated_at=NOW() WHERE id=%s",
                    (url,rid))
        updated+=1
    conn.commit(); print("UPDATED",updated)
except Exception as e:
    conn.rollback(); print("ROLLBACK",type(e).__name__,str(e)); raise
cur.execute("SELECT COUNT(*) c FROM novel_family_member WHERE novel_id=<NOVEL_ID> "
            "AND gender='F' AND deleted=0 AND avatar IS NOT NULL AND avatar<>''")
print("female filled:",cur.fetchone()["c"])
cur.execute("SELECT COUNT(*) c FROM novel_family_member WHERE novel_id=<NOVEL_ID> "
            "AND gender='F' AND deleted=0 AND (avatar IS NULL OR avatar='')")
print("female empty:",cur.fetchone()["c"])
conn.close()
```

### 脚本 G：一致性校验 `db_verify.py`

```python
# -*- coding: utf-8 -*-
import pymysql, json, os
WORK=r"<WORK>\alt"
CDN="https://cdn.jsdelivr.net/gh/pcl1350306170/image-cdn@refs/heads/main/<DIR>/"
DEST=r"D:\CODE\image-cdn\<DIR>"
ingest=json.load(open(WORK+r"\ingest_map.json",encoding="utf-8"))
conn=pymysql.connect(host="localhost",port=3306,user="dev_user",password="123456",
                     database="geeker_admin",charset="utf8mb4")
cur=conn.cursor(pymysql.cursors.DictCursor)
rids=[int(k) for k in ingest]
ph=",".join(["%s"]*len(rids))
cur.execute(f"SELECT id,name,avatar FROM novel_family_member WHERE id IN ({ph})",rids)
rows={r["id"]:r for r in cur.fetchall()}
mis=[]; badurl=[]; missing=[]
disk={f for f in os.listdir(DEST) if os.path.isfile(os.path.join(DEST,f))}
for k,info in ingest.items():
    rid=int(k); exp=CDN+info["file"]; r=rows.get(rid)
    if not r: missing.append(rid); continue
    if r["avatar"]!=exp: mis.append((rid,r["name"],exp,r["avatar"]))
    if not r["avatar"].startswith(CDN): badurl.append(rid)
    if info["file"] not in disk: missing.append(("disk",rid))
print("rows:",len(rows),"mismatch:",len(mis),"badurl:",len(badurl),"missing:",missing)
for m in mis: print("MISMATCH",m)
cur.execute("SELECT COUNT(*) c FROM novel_family_member WHERE novel_id=<NOVEL_ID> "
            "AND gender='M' AND avatar IS NOT NULL AND avatar<>''")
print("male with avatar (should be 0):",cur.fetchone()["c"])
conn.close()
```

### 脚本 H：Git 提交推送（PowerShell）

```powershell
$g="C:\Program Files\Git\cmd\git.exe"
& $g -C "D:\CODE\image-cdn" add <DIR>
& $g -C "D:\CODE\image-cdn" commit -m "add <DIR> portraits (<N> images)"
& $g -C "D:\CODE\image-cdn" push origin main
```

### 脚本 I：CDN 抽查 `verify_cdn.py`

```python
# -*- coding: utf-8 -*-
import urllib.request, ssl, os, time, json
ctx=ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
HEAD={"User-Agent":"Mozilla/5.0"}
DEST=r"D:\CODE\image-cdn\<DIR>"
WORK=r"<WORK>\alt"
ingest=json.load(open(WORK+r"\ingest_map.json",encoding="utf-8"))
base="https://cdn.jsdelivr.net/gh/pcl1350306170/image-cdn@refs/heads/main/<DIR>/"
pick=[ list(ingest.values())[i]["file"] for i in (0,1,2,3,4) ]  # 抽查 5 张
time.sleep(12)
for fn in pick:
    local=os.path.getsize(os.path.join(DEST,fn))
    try:
        req=urllib.request.Request(base+fn,headers=HEAD)
        with urllib.request.urlopen(req,context=ctx,timeout=30) as r:
            b=r.read(); code=r.status
        print(code,"local",local,"cdn",len(b),"match",local==len(b),fn)
    except Exception as e:
        print("ERR",type(e).__name__,str(e)[:50],fn)
```

## 回滚方案

- 备份文件：`db_backup_<scope>.json`，记录更新前 `id/name/avatar/novel_id`。
- 回滚：按备份里的 `id` 将 `avatar` 置回备份值（原为空则置 `NULL`），事务执行并复查。
- 图片侧：误入库的文件在 `D:\CODE\image-cdn\<DIR>\` 删除后，重新 `commit` 并 `push`；CDN 有缓存延迟，必要时等待索引刷新。

## 已验证不可用的图源（勿重试）

`seaart.me`（连接重置）、`cubejoy.com`（超时）、`toppng.com`（403）、`lyn.9917.com`（404）。

## 用户可调选项

- 目标分组：`novel_id` 或 `family_id`（二选一或组合）。
- 性别范围：默认仅女性 `F`；可改为全部或指定 `M`。
- 风格：真人影视古装写真 / 二次元立绘 / AI 古风 / 其他。
- 年龄口径：忽略年龄全配年轻美女，或按人设年龄。
- 图仓目录名与 CDN 子目录（两者必须一致）。
- 是否有指定演员本人剧照角色。
- 图片最小尺寸阈值（默认最小边 200px）。
