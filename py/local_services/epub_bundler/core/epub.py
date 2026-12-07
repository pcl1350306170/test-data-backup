# -*- coding: utf-8 -*-
"""EPUB 组装：边写章节边落盘，最后统一生成 OPF / NCX / 目录页并打包。

与参考脚本（txt 转 epub 带插图.pyw）的差异：
  · 不再用 BeautifulSoup 逐段建树再回读 <p> 定位插图（40MB 级的书会极慢，
    且空行被跳过后插图位置会错位），改为字符串直出 + html.escape；
  · 已生成的章节不驻留内存，逐章写临时目录，单本峰值只有一章的段落；
  · 修掉 NCX 里封面指向 cover.html（实际文件是 cover.xhtml）的断链；
  · 补 <meta name="cover"> 与 guide，阅读器书库能正确显示封面缩略图；
  · 书名/标题一律转义，避免 & < > 破坏 XHTML 结构。
"""
import html
import os
import shutil
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

_MIME_BY_EXT = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
}

_XHTML_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
    '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN">\n'
    '<head>\n'
    '<meta http-equiv="Content-Type" content="application/xhtml+xml; charset=utf-8"/>\n'
    '<title>{title}</title>\n'
    '<link rel="stylesheet" type="text/css" href="style.css"/>\n'
    '</head>\n<body>\n'
)

_STYLE_CSS = """body { margin: 0 0.6em; line-height: 1.6; }
h2 { font-size: 1.15em; margin: 1.2em 0 0.8em; text-align: center; }
p { margin: 0 0 0.55em; text-indent: 2em; }
div.pic { text-align: center; margin: 1em 0; }
div.pic img { max-width: 100%; height: auto; }
h2.titletoc { text-align: center; }
div.toc dl dt { margin: 0.3em 0; text-indent: 0; }
"""


# XML 1.0 不允许的控制字符（\t \n \r 除外）：盗版 txt 里常见 \x0b \x0c 与 \x01 等，
# 不删会在阅读器里报 "not well-formed"，因此统一在出口处过滤。
_ILLEGAL_XML = {c: None for c in
                list(range(0x00, 0x09)) + [0x0B, 0x0C] +
                list(range(0x0E, 0x20)) + [0xFFFE, 0xFFFF]}


def esc(text):
    return html.escape(str(text).translate(_ILLEGAL_XML), quote=False)


def media_type(name):
    return _MIME_BY_EXT.get(Path(name).suffix.lower(), "image/jpeg")


def _image_positions(n_paras, n_images):
    """计算插图插入位置：{段落序号(0=正文前, n=正文后): [图片序号...]}

    均匀铺开且避开首末段；段落太少（<4）时统一放章末，避免一屏全是图。
    """
    slots = {}
    if n_images <= 0:
        return slots
    if n_paras < 4:
        slots[n_paras] = list(range(n_images))
        return slots
    for j in range(n_images):
        pos = int(round((j + 1) * n_paras / (n_images + 1)))
        pos = min(max(pos, 1), n_paras - 1)
        slots.setdefault(pos, []).append(j)
    return slots


class EpubBuilder:
    """流式构建单本 EPUB。

    work_root：临时目录的基地。默认用服务自身的 data/work（在工作区内），
    避免系统 temp 不可写或 C 盘空间不够时直接失败。
    """

    def __init__(self, book_title, author="", uid=None, work_root=None):
        self.book_title = book_title
        self.author = author or ""
        self.uid = uid or str(uuid.uuid4())
        if work_root:
            Path(work_root).mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="epub_bundler_",
                                                dir=str(work_root) if work_root else None)
        self.tmp_dir = Path(self._tmp.name)
        self.oebps = self.tmp_dir / "OEBPS"
        self.oebps.mkdir(parents=True, exist_ok=True)
        self.chapters = []          # [(title, filename)]
        self.image_files = []       # manifest 用
        self._img_map = {}          # 源路径 -> OEBPS 内文件名
        self._cover_file = None
        self.cover_source = None    # 实际写进去的封面源路径（供使用记录）
        self._chars = 0

    # ---------- 章节 ----------

    def add_chapter(self, title, paragraphs, image_paths=None):
        seq = len(self.chapters) + 1
        fname = "chapter_%04d.xhtml" % seq
        image_paths = [p for p in (image_paths or []) if p]
        names = [self._register_image(p) for p in image_paths]
        slots = _image_positions(len(paragraphs), len(names))

        out = [_XHTML_HEAD.format(title=esc(title)),
               '<h2>%s</h2>\n' % esc(title)]
        if 0 in slots:
            out.append(self._images_html([names[i] for i in slots[0]]))
        for idx, para in enumerate(paragraphs, 1):
            out.append("<p>%s</p>\n" % esc(para))
            if idx in slots:
                out.append(self._images_html([names[i] for i in slots[idx]]))
        out.append("</body>\n</html>\n")

        with open(self.oebps / fname, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(out))

        self.chapters.append((title, fname))
        self._chars += sum(len(p) for p in paragraphs)

    @staticmethod
    def _images_html(names):
        return "".join(
            '<div class="pic"><img src="%s" alt="插图"/></div>\n' % n for n in names
        )

    def _register_image(self, src):
        key = str(src)
        name = self._img_map.get(key)
        if name:
            return name
        suf = Path(key).suffix.lower()
        if suf not in _MIME_BY_EXT:
            suf = ".jpg"
        name = "img_%04d%s" % (len(self._img_map) + 1, suf)
        shutil.copyfile(key, self.oebps / name)
        self._img_map[key] = name
        self.image_files.append(name)
        return name

    def set_cover(self, cover_path):
        if not cover_path or not Path(cover_path).is_file():
            return False
        suf = Path(cover_path).suffix.lower()
        if suf not in _MIME_BY_EXT:
            suf = ".jpg"
        self._cover_file = "cover" + suf
        self.cover_source = str(cover_path)
        shutil.copyfile(cover_path, self.oebps / self._cover_file)
        body = (
            _XHTML_HEAD.format(title="封面")
            + '<div style="text-align:center; margin:0; padding:0;">'
            + '<img src="%s" alt="封面" style="max-width:100%%; max-height:100%%;"/></div>\n'
            % self._cover_file
            + "</body>\n</html>\n"
        )
        with open(self.oebps / "cover.xhtml", "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
        return True

    # ---------- 收尾 ----------

    def finish(self, out_path):
        if not self.chapters:
            raise ValueError("没有任何章节，无法生成 EPUB")

        (self.oebps / "style.css").write_text(_STYLE_CSS, encoding="utf-8")
        self._write_html_toc()
        self._write_ncx()
        self._write_opf()

        meta_inf = self.tmp_dir / "META-INF"
        meta_inf.mkdir(exist_ok=True)
        (meta_inf / "container.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
            '  <rootfiles>\n'
            '    <rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/>\n'
            '  </rootfiles>\n</container>\n',
            encoding="utf-8")
        (self.tmp_dir / "mimetype").write_text("application/epub+zip", encoding="utf-8")

        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = out_path.with_suffix(".epub.part")
        with zipfile.ZipFile(tmp_out, "w") as zf:
            zf.write(self.tmp_dir / "mimetype", "mimetype", compress_type=zipfile.ZIP_STORED)
            for path in sorted(self.tmp_dir.rglob("*")):
                if not path.is_file() or path == (self.tmp_dir / "mimetype"):
                    continue
                arc = str(path.relative_to(self.tmp_dir)).replace(os.sep, "/")
                zf.write(path, arc, compress_type=zipfile.ZIP_DEFLATED)
        os.replace(tmp_out, out_path)
        return {"path": str(out_path), "size": out_path.stat().st_size,
                "chapters": len(self.chapters), "images": len(self.image_files),
                "chars": self._chars,
                "cover_used": self.cover_source or "",
                "images_used": list(self._img_map.keys())}

    def close(self):
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    # ---------- 元数据文件 ----------

    def _write_html_toc(self):
        parts = [_XHTML_HEAD.format(title="目录"), '<h2 class="titletoc">目录</h2>\n<div class="toc">\n<dl>\n']
        for title, fname in self.chapters:
            parts.append('<dt><a href="%s">%s</a></dt>\n' % (fname, esc(title)))
        parts.append("</dl>\n</div>\n</body>\n</html>\n")
        with open(self.oebps / "book-toc.xhtml", "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(parts))

    def _write_ncx(self):
        head = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1" xml:lang="zh-CN">\n'
            '<head>\n'
            '  <meta name="dtb:uid" content="%s"/>\n'
            '  <meta name="dtb:depth" content="1"/>\n'
            '  <meta name="dtb:totalPageCount" content="0"/>\n'
            '  <meta name="dtb:maxPageNumber" content="0"/>\n'
            '</head>\n'
            '<docTitle><text>%s</text></docTitle>\n' % (self.uid, esc(self.book_title))
        )
        if self.author:
            head += '<docAuthor><text>%s</text></docAuthor>\n' % esc(self.author)
        body = ['<navMap>\n']
        order = 1
        if self._cover_file:
            body.append(
                '<navPoint id="nav-cover" playOrder="%d"><navLabel><text>封面</text></navLabel>'
                '<content src="cover.xhtml"/></navPoint>\n' % order)
            order += 1
        body.append(
            '<navPoint id="nav-toc" playOrder="%d"><navLabel><text>目录</text></navLabel>'
            '<content src="book-toc.xhtml"/></navPoint>\n' % order)
        for i, (title, fname) in enumerate(self.chapters, 1):
            order += 1
            body.append(
                '<navPoint id="nav-%d" playOrder="%d"><navLabel><text>%s</text></navLabel>'
                '<content src="%s"/></navPoint>\n' % (i, order, esc(title), fname))
        body.append("</navMap>\n</ncx>\n")
        (self.oebps / "toc.ncx").write_text(head + "".join(body), encoding="utf-8")

    def _write_opf(self):
        manifest = ['<item id="css" href="style.css" media-type="text/css"/>\n',
                    '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>\n',
                    '<item id="htmltoc" href="book-toc.xhtml" media-type="application/xhtml+xml"/>\n']
        spine = []
        if self._cover_file:
            manifest.append('<item id="cover-xhtml" href="cover.xhtml" '
                            'media-type="application/xhtml+xml"/>\n')
            manifest.append('<item id="cover-img" href="%s" media-type="%s"/>\n'
                            % (self._cover_file, media_type(self._cover_file)))
            spine.append('<itemref idref="cover-xhtml" linear="yes"/>\n')
        spine.append('<itemref idref="htmltoc" linear="yes"/>\n')
        for i, (_, fname) in enumerate(self.chapters, 1):
            manifest.append('<item id="c%d" href="%s" media-type="application/xhtml+xml"/>\n'
                            % (i, fname))
            spine.append('<itemref idref="c%d"/>\n' % i)
        for i, name in enumerate(self.image_files, 1):
            manifest.append('<item id="i%d" href="%s" media-type="%s"/>\n'
                            % (i, name, media_type(name)))

        meta = [
            "<dc:title>%s</dc:title>\n" % esc(self.book_title),
            "<dc:language>zh-CN</dc:language>\n",
            '<dc:identifier id="bookid">%s</dc:identifier>\n' % self.uid,
            "<dc:date>%s</dc:date>\n" % datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        ]
        if self.author:
            meta.append("<dc:creator>%s</dc:creator>\n" % esc(self.author))
        if self._cover_file:
            meta.append('<meta name="cover" content="cover-img"/>\n')

        guide = ('<guide>\n<reference type="cover" title="封面" href="cover.xhtml"/>\n'
                 '</guide>\n') if self._cover_file else ""

        opf = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="bookid">\n'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:opf="http://www.idpf.org/2007/opf">\n'
            + "".join(meta) +
            '</metadata>\n<manifest>\n' + "".join(manifest) +
            '</manifest>\n<spine toc="ncx">\n' + "".join(spine) +
            '</spine>\n' + guide + '</package>\n'
        )
        (self.oebps / "content.opf").write_text(opf, encoding="utf-8")
