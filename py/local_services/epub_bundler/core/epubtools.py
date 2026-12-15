# -*- coding: utf-8 -*-
"""EPUB 工具集——移植自 py/book 下的四个脚本：

  · epub拆分.pyw：按大小 / HTML 数量拆分 EPUB（输出 原名_序号.epub）
  · epub插入图片.pyw：逐章合并未以标点结尾的段落并随机插图（输出 原名_插图.epub）
  · epub替换封面关键字.pyw：替换封面 + JSON/DB 词表替换 EPUB 内文本（输出 原名_modified.epub）
  · 图片整合epub.py：图片子目录（一章一目录）→ EPUB / PDF，超 300MB 自动按章拆分

相对参考脚本的修正：
  · 拆分时同步裁剪 OPF manifest/spine/guide、toc.ncx 与目录页死链，并给分册换新 UUID
    （原脚本只拷 HTML 与图片，OPF/NCX 仍指向所有章节）；
  · 插入的插图会登记到 OPF manifest，且只复制实际用到的图片；
  · 新增封面时补 manifest 与 <meta name="cover">；
  · 所有输出统一先写 .part 再原子替换，避免留下半成品。
"""
import contextlib
import os
import posixpath
import random
import re
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup
from lxml import etree

from . import decode, textreplace
from .epub import EpubBuilder

_OPF_NS = "http://www.idpf.org/2007/opf"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"

_IMG_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
_BOOK_IMG_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif"}
_MIME_BY_EXT = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}
_HTML_SUFFIXES = (".xhtml", ".html")
_TEXT_SUFFIXES = (".xhtml", ".html", ".xml", ".opf", ".ncx")
_RESOURCE_SUFFIXES = (".css", ".svg", ".ttf", ".otf", ".woff", ".woff2")

_XML_PARSER = etree.XMLParser(remove_blank_text=False, recover=False, huge_tree=True)
_IMG_RE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""", re.I)
_SVG_IMG_RE = re.compile(r"""<image\b[^>]*?\b(?:xlink:)?href\s*=\s*["']([^"']+)["']""", re.I)

MAX_BOOK_BYTES = 300 * 1024 * 1024          # 「图片转 EPUB/PDF」单文件上限


# ── 通用小工具 ──

def _local(el):
    try:
        return etree.QName(el).localname
    except Exception:
        return ""


def _mime(name):
    return _MIME_BY_EXT.get(Path(name).suffix.lower(), "image/jpeg")


def _natural_key(s):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", str(s))]


def _clean_ref(ref):
    s = unquote(str(ref or "")).strip()
    if not s:
        return ""
    if s.lower().startswith(("http://", "https://", "data:", "mailto:")):
        return ""
    s = s.split("#", 1)[0].split("?", 1)[0].replace("\\", "/")
    return s.strip()


def _resolve_rel(base_dir, ref):
    """把引用解析为相对 OPF 内容根目录的 POSIX 相对路径；越界返回空串。"""
    ref = _clean_ref(ref)
    if not ref:
        return ""
    if ref.startswith("/"):
        rel = posixpath.normpath(ref.lstrip("/"))
    elif base_dir:
        rel = posixpath.normpath(posixpath.join(base_dir, ref))
    else:
        rel = posixpath.normpath(ref)
    if rel in ("", ".") or rel == ".." or rel.startswith("../"):
        return ""
    return rel


def _relpath_to(from_dir, target):
    if not from_dir:
        return target
    return posixpath.relpath(target, from_dir)


def collect_epubs(raw):
    """把「EPUB 文件或目录」解析为路径列表（目录只取单层 .epub，按文件名排序）。"""
    p = Path(str(raw).strip())
    if p.is_file():
        if p.suffix.lower() != ".epub":
            raise ValueError("不是 .epub 文件：%s" % p)
        return [p]
    if p.is_dir():
        files = sorted((f for f in p.iterdir()
                        if f.is_file() and f.suffix.lower() == ".epub"), key=lambda x: x.name)
        if not files:
            raise ValueError("目录下没有 .epub 文件：%s" % p)
        return files
    raise ValueError("路径不存在：%s" % p)


# ── EPUB 解包 / 重打包 ──

def _find_opf_rel(extract_dir):
    container = extract_dir / "META-INF" / "container.xml"
    if container.is_file():
        try:
            tree = etree.parse(str(container), _XML_PARSER)
            for el in tree.getroot().iter():
                if _local(el) == "rootfile":
                    full = (el.get("full-path") or "").strip()
                    if full:
                        rel = full.replace("\\", "/").lstrip("/")
                        if (extract_dir / rel).is_file():
                            return rel
        except Exception:
            pass
    for p in sorted(extract_dir.rglob("*.opf")):
        if p.is_file():
            return p.relative_to(extract_dir).as_posix()
    return ""


@contextlib.contextmanager
def open_epub(epub_path, work_root):
    """解压 EPUB 到工作目录，yield (extract_root, opf_rel)。"""
    work_root = Path(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory(prefix="epub_tool_", dir=str(work_root))
    try:
        root = Path(tmp.name)
        with zipfile.ZipFile(str(epub_path), "r") as zf:
            zf.extractall(root)
        opf_rel = _find_opf_rel(root)
        if not opf_rel:
            raise ValueError("不是有效的 EPUB（找不到 OPF）：%s" % Path(epub_path).name)
        yield root, opf_rel
    finally:
        try:
            tmp.cleanup()
        except Exception:
            pass


def pack_epub(src_dir, out_path):
    """把目录打成 EPUB（mimetype 首位不压缩），先写 .part 再原子替换。"""
    src_dir = Path(src_dir)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    part = out_path.with_name(out_path.name + ".part")
    try:
        with zipfile.ZipFile(str(part), "w") as zf:
            mime = src_dir / "mimetype"
            if mime.is_file():
                zf.write(str(mime), "mimetype", compress_type=zipfile.ZIP_STORED)
            for p in sorted(src_dir.rglob("*")):
                if not p.is_file():
                    continue
                arc = p.relative_to(src_dir).as_posix()
                if arc == "mimetype":
                    continue
                zf.write(str(p), arc, compress_type=zipfile.ZIP_DEFLATED)
        os.replace(str(part), str(out_path))
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass


def _load_opf(opf_file):
    return etree.parse(str(opf_file), _XML_PARSER)


def _write_tree(tree, path):
    tree.write(str(path), xml_declaration=True, encoding="utf-8")


# ── 1. EPUB 拆分 ──

def _html_info(content_root, html_path):
    rel = html_path.relative_to(content_root).as_posix()
    base_dir = posixpath.dirname(rel)
    try:
        text = html_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        text = ""
    refs = _IMG_RE.findall(text)
    svg_refs = _SVG_IMG_RE.findall(text)
    img_rels, seen = [], set()
    for r in refs + svg_refs:
        rr = _resolve_rel(base_dir, r)
        if rr and rr not in seen and (content_root / rr).is_file():
            seen.add(rr)
            img_rels.append(rr)
    size = html_path.stat().st_size + sum((content_root / rr).stat().st_size for rr in img_rels)
    return {"rel": rel, "abs": html_path, "dir": base_dir,
            "size": size, "img_tags": len(refs), "imgs": img_rels}


def _collect_split_htmls(content_root, opf_root):
    """按 spine 顺序列出全部 HTML（再补 manifest / 文件系统里未出现的）。"""
    manifest = {}
    mel = opf_root.find("{%s}manifest" % _OPF_NS)
    if mel is not None:
        for it in mel.findall("{%s}item" % _OPF_NS):
            manifest[it.get("id") or ""] = (_resolve_rel("", it.get("href") or ""),
                                            (it.get("media-type") or "").lower())
    order = []
    sel = opf_root.find("{%s}spine" % _OPF_NS)
    if sel is not None:
        for ref in sel.findall("{%s}itemref" % _OPF_NS):
            rel, _mt = manifest.get(ref.get("idref") or "", ("", ""))
            if (rel and rel not in order and rel.lower().endswith(_HTML_SUFFIXES)
                    and (content_root / rel).is_file()):
                order.append(rel)
    for rel, _mt in manifest.values():
        if (rel and rel not in order and rel.lower().endswith(_HTML_SUFFIXES)
                and (content_root / rel).is_file()):
            order.append(rel)
    for p in sorted(content_root.rglob("*")):
        if p.is_file() and p.suffix.lower() in _HTML_SUFFIXES:
            rel = p.relative_to(content_root).as_posix()
            if rel not in order:
                order.append(rel)
    return [_html_info(content_root, content_root / rel) for rel in order]


def _group_by_size(entries, max_bytes):
    groups, cur, cur_size = [], [], 0
    for e in entries:
        if cur and cur_size + e["size"] > max_bytes:
            groups.append(cur)
            cur, cur_size = [e], e["size"]
        else:
            cur.append(e)
            cur_size += e["size"]
    if cur:
        groups.append(cur)
    return groups


def _group_by_count(entries, count):
    total = len(entries)
    if total <= count:
        return [[e] for e in entries]
    base, rem = divmod(total, count)
    groups, start = [], 0
    for i in range(count):
        n = base + (1 if i < rem else 0)
        groups.append(entries[start:start + n])
        start += n
    return [g for g in groups if g]


def _copy_if_missing(src, dst):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copy2(str(src), str(dst))


def _filter_toc_html(path, rel, valid_rels):
    """删除目录页里指向本分册之外章节的 <dt> 项（解析失败保持原样）。"""
    try:
        parser = etree.XMLParser(recover=True, remove_blank_text=False, huge_tree=True)
        tree = etree.parse(str(path), parser)
        base_dir = posixpath.dirname(rel)
        changed = False
        for el in list(tree.getroot().iter()):
            if _local(el) != "dt":
                continue
            anchor = None
            for a in el.iter():
                if _local(a) == "a" and a.get("href"):
                    anchor = a
                    break
            if anchor is None:
                continue
            target = _resolve_rel(base_dir, anchor.get("href"))
            if target and target not in valid_rels:
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
                    changed = True
        if changed:
            _write_tree(tree, path)
    except Exception:
        pass


def _update_ncx(ncx_path, ncx_rel, content_root, new_uid):
    """裁剪 NCX 目录：去掉指向本分册外文件的 navPoint，重排 playOrder，换 uid。"""
    try:
        parser = etree.XMLParser(remove_blank_text=False, recover=True, huge_tree=True)
        tree = etree.parse(str(ncx_path), parser)
    except Exception:
        return
    root = tree.getroot()
    ncx_dir = posixpath.dirname(ncx_rel)

    def filter_np(np):
        content = None
        children = []
        for ch in list(np):
            ln = _local(ch)
            if ln == "content":
                content = ch
            elif ln == "navPoint":
                children.append(ch)
        kept_children = []
        for ch in children:
            kept = filter_np(ch)
            if kept is not None:
                kept_children.append(kept)
        ok = True
        if content is not None:
            target = _resolve_rel(ncx_dir, content.get("src") or "")
            ok = bool(target) and (content_root / target).is_file()
        if not ok and not kept_children:
            return None
        if kept_children:
            for ch in children:
                np.remove(ch)
            for ch in kept_children:
                np.append(ch)
        if not ok and kept_children and content is not None:
            first_src = None
            for el in kept_children[0].iter():
                if _local(el) == "content" and el.get("src"):
                    first_src = el.get("src")
                    break
            if first_src:
                content.set("src", first_src)
        return np

    nav_map = None
    for el in root.iter():
        if _local(el) == "navMap":
            nav_map = el
            break
    if nav_map is not None:
        originals = [ch for ch in list(nav_map) if _local(ch) == "navPoint"]
        kept = [x for x in (filter_np(np) for np in originals) if x is not None]
        for np in originals:
            nav_map.remove(np)
        order = 1
        for np in kept:
            for el in np.iter():
                if _local(el) == "navPoint":
                    el.set("playOrder", str(order))
                    order += 1
            nav_map.append(np)
    for meta in root.iter():
        if _local(meta) == "meta" and (meta.get("name") or "") == "dtb:uid":
            meta.set("content", new_uid)
    try:
        _write_tree(tree, ncx_path)
    except Exception:
        pass


def _build_split_part(extract_root, opf_rel, content_root, group, out_dir, stem,
                      index, work_root, log):
    with tempfile.TemporaryDirectory(prefix="epub_split_", dir=str(work_root)) as tmp_name:
        new_root = Path(tmp_name)
        mime = extract_root / "mimetype"
        if mime.is_file():
            shutil.copy2(str(mime), str(new_root / "mimetype"))
        else:
            (new_root / "mimetype").write_text("application/epub+zip", encoding="ascii")
        meta_inf = extract_root / "META-INF"
        if meta_inf.is_dir():
            shutil.copytree(str(meta_inf), str(new_root / "META-INF"), dirs_exist_ok=True)

        opf_dir_rel = posixpath.dirname(opf_rel)
        new_content = (new_root / opf_dir_rel) if opf_dir_rel else new_root
        new_content.mkdir(parents=True, exist_ok=True)
        group_rels = {e["rel"] for e in group}

        # 本组 HTML + 引用图片
        for e in group:
            dst = new_content / e["rel"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(e["abs"]), str(dst))
        for e in group:
            for rel in e["imgs"]:
                _copy_if_missing(content_root / rel, new_content / rel)

        # 公共资源（CSS / SVG / 字体）
        for p in content_root.rglob("*"):
            if p.is_file() and p.suffix.lower() in _RESOURCE_SUFFIXES:
                rel = p.relative_to(content_root).as_posix()
                _copy_if_missing(p, new_content / rel)

        # NCX 文件
        opf_tree = _load_opf(extract_root / opf_rel)
        opf_root = opf_tree.getroot()
        manifest = opf_root.find("{%s}manifest" % _OPF_NS)
        ncx_rels = []
        if manifest is not None:
            for it in manifest.findall("{%s}item" % _OPF_NS):
                if (it.get("media-type") or "").lower() == "application/x-dtbncx+xml":
                    rel = _resolve_rel("", it.get("href") or "")
                    if rel and (content_root / rel).is_file() and rel not in ncx_rels:
                        ncx_rels.append(rel)
        if (content_root / "toc.ncx").is_file() and "toc.ncx" not in ncx_rels:
            ncx_rels.append("toc.ncx")
        for rel in ncx_rels:
            _copy_if_missing(content_root / rel, new_content / rel)

        new_uid = str(uuid.uuid4())

        # 裁剪 manifest
        kept_ids = set()
        if manifest is not None:
            for it in list(manifest.findall("{%s}item" % _OPF_NS)):
                rel = _resolve_rel("", it.get("href") or "")
                if rel and (new_content / rel).is_file():
                    kept_ids.add(it.get("id") or "")
                else:
                    manifest.remove(it)

        # 裁剪 spine
        spine = opf_root.find("{%s}spine" % _OPF_NS)
        if spine is not None:
            for ref in list(spine.findall("{%s}itemref" % _OPF_NS)):
                if (ref.get("idref") or "") not in kept_ids:
                    spine.remove(ref)

        # 裁剪 guide / meta cover
        for guide in opf_root.findall("{%s}guide" % _OPF_NS):
            for ref in list(guide.findall("{%s}reference" % _OPF_NS)):
                rel = _resolve_rel("", ref.get("href") or "")
                if not rel or not (new_content / rel).is_file():
                    guide.remove(ref)
        for meta in list(opf_root.findall("{%s}meta" % _OPF_NS)):
            if (meta.get("name") or "") == "cover" and (meta.get("content") or "") not in kept_ids:
                parent = meta.getparent()
                if parent is not None:
                    parent.remove(meta)

        # 换新 UUID
        for el in opf_root.iter():
            if _local(el) == "identifier":
                el.text = new_uid
                break
        _write_tree(opf_tree, new_content / posixpath.basename(opf_rel))

        for rel in ncx_rels:
            _update_ncx(new_content / rel, rel, new_content, new_uid)

        # 目录页死链清理
        for e in group:
            if "toc" in posixpath.basename(e["rel"]).lower():
                _filter_toc_html(new_content / e["rel"], e["rel"], group_rels)

        out_path = Path(out_dir) / ("%s_%d.epub" % (stem, index))
        pack_epub(new_root, out_path)
        size = out_path.stat().st_size

    img_count = sum(e["img_tags"] for e in group)
    log("  第 %d 部分：%s（%d 个 HTML，%d 张插图，%.1f MB）"
        % (index, out_path.name, len(group), img_count, size / 1024 ** 2))
    return {"book": out_path.name, "chapters": len(group), "images": img_count,
            "size": size, "state": "ok"}


def split_epub(src, out_dir, mode="size", target_mb=50, split_count=3,
               work_root=None, log=print, stopped=None):
    """拆分单个 EPUB，返回每个分册的结果项列表。"""
    src = Path(src)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    log("=" * 64)
    log("开始拆分：%s" % src.name)
    if str(mode).lower() == "count":
        log("拆分模式：按 HTML 数量（%d 部分）" % int(split_count))
    else:
        log("拆分模式：按文件大小（%d MB/部分）" % int(target_mb))
    log("输出目录：%s" % out_dir)
    log("=" * 64)

    results = []
    with open_epub(src, work_root) as (extract_root, opf_rel):
        opf_dir = posixpath.dirname(opf_rel)
        content_root = (extract_root / opf_dir) if opf_dir else extract_root
        opf_tree = _load_opf(extract_root / opf_rel)
        entries = _collect_split_htmls(content_root, opf_tree.getroot())
        if not entries:
            raise ValueError("EPUB 内没有可拆分的 XHTML/HTML 章节：%s" % src.name)
        total_size = sum(e["size"] for e in entries)
        total_imgs = sum(e["img_tags"] for e in entries)
        log("共 %d 个 HTML，总大小 %.1f MB，共 %d 张图片"
            % (len(entries), total_size / 1024 ** 2, total_imgs))
        if str(mode).lower() == "count":
            groups = _group_by_count(entries, max(2, int(split_count)))
        else:
            groups = _group_by_size(entries, max(10, int(target_mb)) * 1024 * 1024)
        log("将拆分为 %d 个文件" % len(groups))
        stem = src.stem
        for i, group in enumerate(groups, 1):
            if stopped and stopped():
                log("[停止] 已请求停止，剩余部分不再生成")
                break
            try:
                results.append(_build_split_part(extract_root, opf_rel, content_root,
                                                 group, out_dir, stem, i, work_root, log))
            except Exception as e:
                log("[错误] 第 %d 部分生成失败：%s" % (i, e))
        if not results:
            raise ValueError("所有部分均生成失败：%s" % src.name)
    return results


# ── 2. EPUB 插入图片 ──

def _is_chinese_punctuation(ch):
    return ch in "。！？；：”“’》】）」"


def _merge_paragraphs(soup):
    """合并未以中文标点结尾的段落（与 epub插入图片.pyw 一致）。"""
    paragraphs = soup.find_all("p")
    merged = 0
    i = 0
    while i < len(paragraphs) - 1:
        text = paragraphs[i].get_text().strip()
        if text and not _is_chinese_punctuation(text[-1]):
            next_text = paragraphs[i + 1].get_text().strip()
            paragraphs[i].string = text + " " + next_text
            paragraphs[i + 1].decompose()
            paragraphs = soup.find_all("p")
            merged += 1
            continue
        i += 1
    return merged


def _make_soup(text):
    for parser in ("lxml-xml", "lxml", "html.parser"):
        try:
            soup = BeautifulSoup(text, parser)
            if soup.find() is not None:
                return soup
        except Exception:
            continue
    return None


def _add_manifest_items(opf_tree, items):
    """往 OPF manifest 追加 <item>（items = [(href, media_type)]）。"""
    if not items:
        return
    opf = opf_tree.getroot()
    manifest = opf.find("{%s}manifest" % _OPF_NS)
    if manifest is None:
        return
    existing_hrefs, ids = set(), set()
    for it in manifest.findall("{%s}item" % _OPF_NS):
        existing_hrefs.add(_resolve_rel("", it.get("href") or ""))
        ids.add(it.get("id") or "")
    for href, mt in items:
        rel = _resolve_rel("", href)
        if not rel or rel in existing_hrefs:
            continue
        n = 1
        while ("ins-img-%d" % n) in ids:
            n += 1
        el = etree.SubElement(manifest, "{%s}item" % _OPF_NS)
        el.set("id", "ins-img-%d" % n)
        el.set("href", rel)
        el.set("media-type", mt)
        existing_hrefs.add(rel)
        ids.add(el.get("id"))


def _ensure_copy(img_path, content_root, copied):
    key = str(img_path)
    hit = copied.get(key)
    if hit:
        return hit
    ext = img_path.suffix.lower() or ".jpg"
    name = img_path.name
    n = 1
    while (content_root / name).exists():
        name = "%s_copy%d%s" % (img_path.stem, n, ext)
        n += 1
    shutil.copyfile(str(img_path), str(content_root / name))
    hit = (name, _mime(name))
    copied[key] = hit
    return hit


def list_images(img_dir):
    """列出目录下（单层）可作插图的图片，按文件名排序。"""
    d = Path(img_dir)
    if not d.is_dir():
        return []
    return sorted((p for p in d.iterdir()
                   if p.is_file() and p.suffix.lower() in _IMG_EXTS), key=lambda p: p.name)


def insert_images_into_epub(src, img_dir, out_path, work_root, log=print):
    """给已有 EPUB 逐章合并段落 + 随机插图，输出新 EPUB。"""
    src = Path(src)
    img_files = list_images(img_dir)
    if not img_files:
        raise ValueError("插图目录没有可用图片：%s" % img_dir)
    per_html = max(1, len(img_files) // 15)
    log("=" * 64)
    log("开始插图：%s" % src.name)
    log("插图目录：%s（%d 张，每章随机插 %d 个位置）" % (img_dir, len(img_files), per_html))
    log("输出文件：%s" % out_path)
    log("=" * 64)

    copied = {}
    total_inserted = total_html = merged_total = 0
    with open_epub(src, work_root) as (extract_root, opf_rel):
        opf_dir = posixpath.dirname(opf_rel)
        content_root = (extract_root / opf_dir) if opf_dir else extract_root
        html_files = sorted(
            (p for p in content_root.rglob("*")
             if p.is_file() and p.suffix.lower() in _HTML_SUFFIXES),
            key=lambda p: p.relative_to(content_root).as_posix())

        for html in html_files:
            rel = html.relative_to(content_root).as_posix()
            try:
                raw = html.read_bytes()
                if raw.startswith(b"\xef\xbb\xbf"):
                    text = raw.decode("utf-8-sig", errors="replace")
                else:
                    try:
                        text = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        text = decode.read_text(html)[0]
            except Exception as e:
                log("  [警告] 读取失败 %s：%s" % (rel, e))
                continue
            soup = _make_soup(text)
            if soup is None:
                log("  [警告] 解析失败，跳过 %s" % rel)
                continue
            try:
                merged = _merge_paragraphs(soup)
            except Exception as e:
                log("  [警告] 段落合并失败，跳过 %s：%s" % (rel, e))
                continue
            merged_total += merged
            paragraphs = soup.find_all("p")
            inserted = 0
            if paragraphs:
                k = min(per_html, len(paragraphs))
                indices = sorted(random.sample(range(len(paragraphs)), k))
                for idx in indices:
                    img = random.choice(img_files)
                    name, _mt = _ensure_copy(img, content_root, copied)
                    src_rel = _relpath_to(posixpath.dirname(rel), name)
                    div = soup.new_tag("div")
                    div["style"] = "text-align:center;margin:1em 0;"
                    img_tag = soup.new_tag("img", alt="插图")
                    img_tag["src"] = src_rel
                    img_tag["style"] = "max-width:100%;height:auto;"
                    div.append(img_tag)
                    paragraphs[idx].insert_after(div)
                    inserted += 1
            if inserted or merged:
                with open(html, "w", encoding="utf-8", newline="\n") as f:
                    f.write(str(soup))
            total_inserted += inserted
            total_html += 1
            log("  %s：合并 %d 段，插入 %d 张" % (rel, merged, inserted))

        if copied:
            opf_file = extract_root / opf_rel
            tree = _load_opf(opf_file)
            _add_manifest_items(tree, list(copied.values()))
            _write_tree(tree, opf_file)
        pack_epub(extract_root, out_path)

    size = Path(out_path).stat().st_size
    log("插图完成：处理 %d 个 HTML，共插入 %d 张（用到 %d 张不同图片），合并 %d 段，输出 %.1f MB"
        % (total_html, total_inserted, len(copied), merged_total, size / 1024 ** 2))
    return {"html_files": total_html, "inserted": total_inserted,
            "images_used": len(copied), "merged": merged_total, "size": size}


# ── 3. EPUB 替换封面 + 关键字 ──

def _save_cover_like(src, dest, log):
    """把新封面写到 dest（保留 dest 后缀；扩展名不同时用 Pillow 转换）。"""
    src, dest = Path(src), Path(dest)
    src_ext, dst_ext = src.suffix.lower(), dest.suffix.lower()
    same = (src_ext == dst_ext) or ({src_ext, dst_ext} <= {".jpg", ".jpeg"})
    if same:
        shutil.copyfile(str(src), str(dest))
        return
    try:
        from PIL import Image
        fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG",
               ".gif": "GIF", ".webp": "WEBP", ".bmp": "BMP"}.get(dst_ext)
        if not fmt:
            shutil.copyfile(str(src), str(dest))
            return
        with Image.open(src) as im:
            out = im.convert("RGB") if (fmt == "JPEG" and im.mode not in ("RGB", "L")) else im
            out.save(str(dest), fmt)
            if out is not im:
                out.close()
    except Exception as e:
        log("[警告] 封面格式转换失败，按原字节写入：%s" % e)
        shutil.copyfile(str(src), str(dest))


def _ensure_cover_manifest(opf_tree, href, mt):
    """确保 manifest 有该封面图片，并把 <meta name="cover"> 指向它。"""
    opf = opf_tree.getroot()
    manifest = opf.find("{%s}manifest" % _OPF_NS)
    if manifest is None:
        return ""
    ids, href_id = set(), ""
    for it in manifest.findall("{%s}item" % _OPF_NS):
        ids.add(it.get("id") or "")
        if (it.get("href") or "") == href:
            href_id = it.get("id") or ""
    if not href_id:
        href_id = "cover-img"
        n = 2
        while href_id in ids:
            href_id = "cover-img-%d" % n
            n += 1
        el = etree.SubElement(manifest, "{%s}item" % _OPF_NS)
        el.set("id", href_id)
        el.set("href", href)
        el.set("media-type", mt)
    metadata = opf.find("{%s}metadata" % _OPF_NS)
    if metadata is not None:
        metas = [m for m in metadata.findall("{%s}meta" % _OPF_NS)
                 if (m.get("name") or "") == "cover"]
        if metas:
            metas[0].set("content", href_id)
        else:
            m = etree.SubElement(metadata, "{%s}meta" % _OPF_NS)
            m.set("name", "cover")
            m.set("content", href_id)
    return href_id


def replace_epub(src, out_path, cover_path, compiled, work_root, log=print):
    """替换 EPUB 封面 + 用已编译规则替换内部文本（xhtml/html/xml/opf/ncx）。"""
    src = Path(src)
    log("=" * 64)
    log("处理 EPUB：%s" % src.name)
    log("输出文件：%s" % out_path)
    log("=" * 64)

    total_replaced = files_changed = 0
    cover_done = False
    with open_epub(src, work_root) as (extract_root, opf_rel):
        opf_dir = posixpath.dirname(opf_rel)
        content_root = (extract_root / opf_dir) if opf_dir else extract_root

        if cover_path:
            cover_src = Path(cover_path)
            if not cover_src.is_file():
                raise ValueError("新封面图片不存在：%s" % cover_path)
            covers = sorted(
                (p for p in content_root.rglob("*")
                 if p.is_file() and "cover" in p.name.lower()
                 and p.suffix.lower() in _IMG_EXTS),
                key=lambda p: p.as_posix())
            if covers:
                dest = covers[0]
                _save_cover_like(cover_src, dest, log)
                cover_done = True
                log("封面：已替换 %s" % dest.relative_to(content_root).as_posix())
            else:
                ext = cover_src.suffix.lower()
                if ext not in _IMG_EXTS:
                    ext = ".jpg"
                dest = content_root / ("cover" + ext)
                _save_cover_like(cover_src, dest, log)
                tree = _load_opf(extract_root / opf_rel)
                _ensure_cover_manifest(tree, dest.name, _mime(dest.name))
                _write_tree(tree, extract_root / opf_rel)
                cover_done = True
                log("封面：未找到原封面，已新增 %s 并登记 manifest / meta cover" % dest.name)

        if compiled:
            for p in sorted(content_root.rglob("*")):
                if not p.is_file() or p.suffix.lower() not in _TEXT_SUFFIXES:
                    continue
                try:
                    raw = p.read_bytes()
                except Exception as e:
                    log("  [警告] 读取失败 %s：%s" % (p.name, e))
                    continue
                if raw.startswith(b"\xef\xbb\xbf"):
                    text = raw.decode("utf-8-sig", errors="replace")
                else:
                    try:
                        text = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        text = decode.read_text(p)[0]
                new_text, n = textreplace.replace_text(text, compiled)
                if n:
                    with open(p, "w", encoding="utf-8", newline="\n") as f:
                        f.write(new_text)
                    total_replaced += n
                    files_changed += 1
                    log("  %s：替换 %d 处" % (p.relative_to(content_root).as_posix(), n))
        pack_epub(extract_root, out_path)

    size = Path(out_path).stat().st_size
    log("替换完成：%s，共替换 %d 处（%d 个文件）%s，输出 %.1f MB"
        % (src.name, total_replaced, files_changed,
           "，封面已替换" if cover_done else "", size / 1024 ** 2))
    return {"replaced": total_replaced, "files_changed": files_changed,
            "cover": cover_done, "size": size}


# ── 4. 图片目录 → EPUB / PDF ──

def scan_img2book(root_dir):
    """扫描图片根目录：每个子目录一章，图片自然排序。"""
    p = Path(root_dir)
    if not p.is_dir():
        raise ValueError("图片目录不存在：%s" % root_dir)
    dirs = sorted((d for d in p.iterdir() if d.is_dir()), key=lambda x: _natural_key(x.name))
    chapters = []
    for d in dirs:
        imgs = sorted((f for f in d.iterdir()
                       if f.is_file() and f.suffix.lower() in _BOOK_IMG_EXTS),
                      key=lambda x: _natural_key(x.name))
        if not imgs:
            continue
        chapters.append({"name": d.name, "images": imgs,
                         "size": sum(f.stat().st_size for f in imgs)})
    return chapters


def group_chapters(chapters, max_bytes=MAX_BOOK_BYTES):
    """贪心分组：每组不超过 max_bytes，单章超限则独占一组。"""
    total = sum(c["size"] for c in chapters)
    if total <= max_bytes:
        return [list(chapters)]
    groups, cur, cur_size = [], [], 0
    for c in chapters:
        if c["size"] > max_bytes:
            if cur:
                groups.append(cur)
                cur, cur_size = [], 0
            groups.append([c])
            continue
        if cur and cur_size + c["size"] > max_bytes:
            groups.append(cur)
            cur, cur_size = [], 0
        cur.append(c)
        cur_size += c["size"]
    if cur:
        groups.append(cur)
    return groups


def _build_pdf_group(chapters, out_path, work_root, log):
    """把一组章节的图片按顺序写成 PDF；先归一化成临时 JPEG 再写入，控制内存。"""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    out_path = Path(out_path)
    pages = []
    pages_count = 0
    with tempfile.TemporaryDirectory(prefix="img2book_pdf_", dir=str(work_root)) as tmp:
        tmp_dir = Path(tmp)
        try:
            n = 0
            for c in chapters:
                for img_path in c["images"]:
                    try:
                        with Image.open(str(img_path)) as im:
                            if im.mode == "L":
                                rgb = im.convert("RGB")
                            elif im.mode == "RGB":
                                rgb = im.copy()
                            else:
                                rgb = im.convert("RGB")
                            tmp_jpg = tmp_dir / ("p%05d.jpg" % n)
                            rgb.save(str(tmp_jpg), "JPEG", quality=85)
                            rgb.close()
                        page = Image.open(str(tmp_jpg))
                        pages.append(page)
                        n += 1
                    except Exception as e:
                        log("  [警告] 跳过无法读取的图片 %s：%s" % (Path(img_path).name, e))
            if not pages:
                raise ValueError("没有可用的图片，未能生成 PDF")
            part = out_path.with_name(out_path.name + ".part")
            try:
                first, rest = pages[0], pages[1:]
                first.save(str(part), "PDF", save_all=True,
                           append_images=rest, resolution=100.0)
                os.replace(str(part), str(out_path))
            finally:
                if part.exists():
                    try:
                        part.unlink()
                    except OSError:
                        pass
            pages_count = len(pages)
        finally:
            for im in pages:
                try:
                    im.close()
                except Exception:
                    pass
    return pages_count


def build_img2book_group(chapters, out_dir, base_name, pnum, ptotal, fmt,
                         work_root, log=print):
    """生成单个 EPUB/PDF 文件（chapters 为一组章节）。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".pdf" if fmt == "pdf" else ".epub"
    fname = ("%s_part%d%s" % (base_name, pnum, suffix)) if ptotal > 1 \
        else ("%s%s" % (base_name, suffix))
    out_path = out_dir / fname
    n_ch = len(chapters)
    n_imgs = sum(len(c["images"]) for c in chapters)

    if fmt == "pdf":
        log("  [%d/%d] PDF：%s（%d 章 / %d 张图）" % (pnum, ptotal, fname, n_ch, n_imgs))
        pages = _build_pdf_group(chapters, out_path, work_root, log)
        size = out_path.stat().st_size
        rows = pages
    else:
        title = base_name if ptotal == 1 else ("%s 第%d部分" % (base_name, pnum))
        log("  [%d/%d] EPUB：%s（%d 章 / %d 张图）" % (pnum, ptotal, fname, n_ch, n_imgs))
        builder = EpubBuilder(title, work_root=work_root)
        try:
            builder.set_cover(str(chapters[0]["images"][0]))
            for c in chapters:
                builder.add_chapter(c["name"], [], [str(x) for x in c["images"]])
            info = builder.finish(out_path)
        finally:
            builder.close()
        size = info["size"]
        rows = n_imgs

    log("  [%d/%d] 完成：%s，%.1f MB" % (pnum, ptotal, fname, size / 1024 ** 2))
    return {"book": fname, "chapters": n_ch, "images": rows, "size": size, "state": "ok"}
