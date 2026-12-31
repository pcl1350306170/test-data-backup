# -*- coding: utf-8 -*-
"""
笔记图片自动同步
把笔记正文中的在线图片下载到本地 image-cdn 仓库 → git 提交并推送 → 把 md 中的 URL 改写为 jsDelivr 地址。
由 main.py 在新增笔记成功后调用；路径/仓库可通过 config.json 的 image_cdn 段覆盖。
"""
import hashlib
import io
import os
import posixpath
import re
import subprocess
import threading
import urllib.parse
import urllib.request

import db

GIT_LOCK = threading.Lock()

URL_RE = re.compile(r'https?://[^\s\)\]"<>]+')
IMG_EXT_RE = re.compile(r'\.(png|jpe?g|gif|webp|bmp|svg|avif)(\?[^#]*)?(#.*)?$', re.I)
IMG_HOST_RE = re.compile(r'^(https?:)?//(images\.openai\.com|www\.google\.com/s2/favicons|'
                         r'[^/?#]+\.googleusercontent\.com|[^/?#]+\.githubusercontent\.com|'
                         r'i\.imgur\.com)(/|$|\?)', re.I)
GOOGLE_FAVICON_RE = re.compile(r'^https?://www\.google\.com/s2/favicons\?(?:[^#]*&)?domain=([^&]+)', re.I)
LINK_ICON_RE = re.compile(r'<link\b[^>]*\brel=["\'][^"\']*icon[^"\']*["\'][^>]*>', re.I)
HREF_RE = re.compile(r'\bhref=["\']([^"\']+)["\']', re.I)

UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'}
TIMEOUT = 25
MAX_BYTES = 30 * 1024 * 1024
EXT_BY_CT = {'image/jpeg': '.jpg', 'image/jpg': '.jpg', 'image/png': '.png', 'image/webp': '.webp',
             'image/gif': '.gif', 'image/svg+xml': '.svg', 'image/avif': '.avif', 'image/bmp': '.bmp'}


def _cfg(overrides=None):
    cfg = (db.load_config().get("image_cdn") or {}) if overrides is None else overrides
    return {
        "repo_dir": cfg.get("repo_dir") or r"D:\CODE\image-cdn",
        "upload_dir": cfg.get("upload_dir") or "Upload",
        "remote": cfg.get("remote") or "origin",
        "branch": cfg.get("branch") or "main",
        "cdn_prefix": cfg.get("cdn_prefix") or
                      "https://cdn.jsdelivr.net/gh/pcl1350306170/image-cdn@refs/heads/main/Upload/",
    }


# ------------------------------------------------------------------ 下载
def _unescape_url(u):
    return re.sub(r'\\([&?#=+])', r'\1', u)


def _is_img_url(u, cdn_prefix=""):
    if cdn_prefix and u.startswith(cdn_prefix):
        return False  # 已经是本图床地址，不重复处理
    return bool(IMG_EXT_RE.search(u) or IMG_HOST_RE.match(u))


def _fetch(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("图片超过 %d MB 限制" % (MAX_BYTES // (1024 * 1024)))
    return data, ct


def _looks_image(data):
    return (data[:2] == b'\xff\xd8' or data[:8] == b'\x89PNG\r\n\x1a\n' or data[:3] == b'GIF'
            or (data[:4] == b'RIFF' and data[8:12] == b'WEBP')
            or data[:4] == b'\x00\x00\x01\x00' or data[:5] == b'<?xml'
            or b'<svg' in data[:500])


def _favicon_fallback(url):
    """Google favicon 取不到时，从目标站点首页声明的 <link rel="...icon..."> 找图标地址。"""
    m = GOOGLE_FAVICON_RE.match(url)
    if not m:
        return None
    domain = urllib.parse.unquote(m.group(1))
    if "://" not in domain:
        domain = "https://" + domain
    parsed = urllib.parse.urlparse(domain)
    if not parsed.hostname:
        return None
    base = "%s://%s/" % (parsed.scheme or "https", parsed.hostname)
    try:
        data, _ct = _fetch(base)
        html = data.decode("utf-8", "ignore")
    except Exception:
        return None
    for tag in LINK_ICON_RE.findall(html):
        hm = HREF_RE.search(tag)
        if hm:
            return urllib.parse.urljoin(base, hm.group(1).strip())
    return None


def _download(url):
    """下载图片，返回 (bytes, 扩展名)。ICO 自动转 PNG。"""
    try:
        data, ct = _fetch(url)
    except Exception:
        fb = _favicon_fallback(url)
        if not fb:
            raise
        data, ct = _fetch(fb)
    ext = EXT_BY_CT.get(ct)
    if not ext:
        if ct in ("image/x-icon", "image/vnd.microsoft.icon") or url.lower().endswith(".ico"):
            from PIL import Image
            buf = io.BytesIO()
            Image.open(io.BytesIO(data)).convert("RGBA").save(buf, "PNG")
            data, ext = buf.getvalue(), ".png"
        elif _looks_image(data):
            m = re.search(r'\.(png|jpe?g|gif|webp|bmp|svg|avif)$', url, re.I)
            if m:
                ext = "." + ("jpg" if m.group(1).lower() == "jpeg" else m.group(1).lower())
            elif data[:5] == b'<?xml' or b'<svg' in data[:500]:
                ext = ".svg"
            else:
                ext = ".png"
        else:
            raise ValueError("不是图片（Content-Type: %s）" % (ct or "未知"))
    if not _looks_image(data) and ext != ".svg":
        raise ValueError("下载内容不是有效图片")
    return data, ext


def _save_image(url, cfg):
    data, ext = _download(url)
    name = hashlib.md5(url.encode("utf-8")).hexdigest() + ext
    upload_path = os.path.join(cfg["repo_dir"], cfg["upload_dir"])
    os.makedirs(upload_path, exist_ok=True)
    dst = os.path.join(upload_path, name)
    if not os.path.exists(dst):
        with open(dst, "wb") as f:
            f.write(data)
    return name


# ------------------------------------------------------------------ git
# Windows 下隐藏子进程控制台窗口（服务以后台/无窗口方式运行时，避免每次 git 调用闪黑窗）
GIT_CREATE_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _git(args, cwd, timeout=120):
    r = subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout,
                       creationflags=GIT_CREATE_FLAGS)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def _commit_and_push(filenames, cfg):
    """把图片文件加入 image-cdn 仓库并提交推送（只操作指定文件，不碰仓库里的其他改动）。"""
    filenames = list(dict.fromkeys(filenames))
    if not filenames:
        return
    repo = cfg["repo_dir"]
    remote, branch = cfg["remote"], cfg["branch"]
    upload_rel = posixpath.join((cfg["upload_dir"] or "Upload").replace("\\", "/"), "")
    rels = [upload_rel + f for f in filenames]
    with GIT_LOCK:
        rc, out = _git(["add", "--"] + rels, repo)
        if rc != 0:
            raise RuntimeError("git add 失败：%s" % out[:300])
        rc, out = _git(["diff", "--cached", "--name-only", "--"] + rels, repo)
        if rc != 0:
            raise RuntimeError("git diff 失败：%s" % out[:300])
        staged = [x for x in out.splitlines() if x.strip()]
        committed = False
        if staged:
            msg = "上传笔记图片（%d 张）" % len(staged)
            rc, out = _git(["commit", "-m", msg, "--"] + rels, repo)
            if rc != 0:
                raise RuntimeError("git commit 失败：%s" % out[:300])
            committed = True
        rc_ahead, ahead = _git(["rev-list", "--count", "%s/%s..HEAD" % (remote, branch)], repo)
        ahead = int(ahead) if rc_ahead == 0 and ahead.isdigit() else 0
        if committed or ahead > 0:
            rc, out = _git(["push", remote, branch], repo, timeout=180)
            if rc != 0:
                raise RuntimeError("git push 失败：%s" % out[:300])


# ------------------------------------------------------------------ 对外入口
def find_image_urls(content, prefix=""):
    """返回正文中需要同步的在线图片 [(原始串, 还原转义后的URL)]；已在图床上的地址会被跳过。"""
    out = []
    for raw in dict.fromkeys(URL_RE.findall(content or "")):
        u = _unescape_url(raw)
        if _is_img_url(u, prefix):
            out.append((raw, u))
    return out


def has_pending_images(content, cfg=None):
    """正文是否含有尚未同步到图床的在线图片（前端「下载图片」按钮显示依据）。"""
    cfg = _cfg(cfg)
    return bool(find_image_urls(content, cfg["cdn_prefix"]))


def sync_content(content, cfg=None):
    """扫描正文中的在线图片：下载到 image-cdn → 提交推送 → 返回改写后的正文与处理报告。
    任何一步失败都不改对应 URL；报告字段：images/synced/failed/rewritten/error。"""
    content = content or ""
    report = {"images": 0, "synced": 0, "failed": 0, "rewritten": 0, "error": ""}
    if "http" not in content:
        return content, report
    cfg = _cfg(cfg)
    prefix = cfg["cdn_prefix"]
    img_raws = find_image_urls(content, prefix)
    if not img_raws:
        return content, report

    unique_urls = list(dict.fromkeys(u for _raw, u in img_raws))
    report["images"] = len(unique_urls)
    url_to_name = {}
    for u in unique_urls:
        try:
            url_to_name[u] = _save_image(u, cfg)
        except Exception as e:
            report["failed"] += 1
            print("[image-sync] 下载失败 %s：%s" % (u[:120], e))
    report["synced"] = len(url_to_name)
    if not url_to_name:
        return content, report
    try:
        _commit_and_push(list(url_to_name.values()), cfg)
    except Exception as e:
        report["error"] = str(e)
        print("[image-sync] 提交推送失败：%s" % e)
        return content, report

    new_content = content
    for raw, u in img_raws:
        name = url_to_name.get(u)
        if name and raw in new_content:
            report["rewritten"] += new_content.count(raw)
            new_content = new_content.replace(raw, prefix + name)
    if new_content != content:
        print("[image-sync] 图片 %d 张已同步，改写 %d 处 URL" % (len(url_to_name), report["rewritten"]))
    return new_content, report


def process_note(note, cfg=None):
    """处理新增笔记：同步图片并更新数据库里的 md 原文（不改 updated_at）。
    返回报告 dict（含 error 字段）；任何异常都不外抛。"""
    content = (note or {}).get("content") or ""
    try:
        new_content, report = sync_content(content, cfg)
    except Exception as e:
        print("[image-sync] 处理笔记失败：%s" % e)
        return {"images": 1, "synced": 0, "failed": 0, "rewritten": 0, "error": str(e)}
    if new_content != content and note.get("id"):
        try:
            updated = db.update_note(note["id"], content=new_content, touch=False)
        except Exception as e:
            updated = None
            report["error"] = "写入数据库失败：%s" % e
        if not updated and not report["error"]:
            report["error"] = "写入数据库失败"
    return report
