# -*- coding: utf-8 -*-
import ctypes
import html as html_mod
import os
import re
import json
import time
import subprocess

from flowlauncher import FlowLauncher

import shuangpin

PLUGIN_DIR = os.path.abspath(os.path.dirname(__file__))
ICON_PATH = os.path.join("Images", "icon.png")
CONFIG_PATH = os.path.join(PLUGIN_DIR, "config.json")
# 双拼码串磁盘缓存放 %TEMP%（插件目录内新增文件会触发 Flow 重载）
SP_CACHE = os.path.join(
    os.environ.get("TEMP", os.environ.get("TMP", ".")),
    "chrome_bookmarks_sp.json",
)

# Chrome 原始 JSON 书签路径（作为备选）
CHROME_JSON_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA", ""),
    r"Google\Chrome\User Data\Default\Bookmarks"
)


class ChromeBookmarks(FlowLauncher):
    """Flow Launcher 插件：快速搜索和打开 Chrome 浏览器书签
    支持从 HTML 导出文件读取（解决 Chrome 同步导致本地 Bookmarks 文件丢失的问题）
    """

    def __init__(self):
        self.bookmarks = []       # [{name, url, folder}, ...]
        self.last_load_time = 0
        self.last_file_mtime = 0
        self.cache_seconds = 300  # 5 分钟缓存
        self.max_results = 30
        self.bookmark_file = ""   # 实际使用的书签文件路径
        self.startup_pages = []   # 启动组 [{name, url}, ...]
        self.chrome_path = ""     # 浏览器可执行文件，留空自动查找
        self._load_config()
        super().__init__()

    # ── 配置 ──────────────────────────────────────────────

    def _load_config(self):
        """从 config.json 加载配置"""
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self.bookmark_file = cfg.get("bookmark_html_path", "")
            self.max_results = cfg.get("max_results", 30)
            self.cache_seconds = cfg.get("cache_seconds", 300)
            self.startup_pages = [
                p for p in cfg.get("startup_pages", [])
                if isinstance(p, dict) and p.get("url")
            ]
            self.chrome_path = cfg.get("chrome_path", "")
        except Exception:
            pass

        # 如果未配置路径，回退到 Chrome JSON 文件
        if not self.bookmark_file:
            self.bookmark_file = CHROME_JSON_PATH
        # 相对路径 → 基于插件目录解析为绝对路径
        elif not os.path.isabs(self.bookmark_file):
            self.bookmark_file = os.path.join(PLUGIN_DIR, self.bookmark_file)

    # ── HTML 书签解析 ─────────────────────────────────────

    def _parse_html_bookmarks(self, html_content):
        """解析 Chrome 导出的 HTML 书签文件（Netscape Bookmark File Format）"""
        bookmarks = []
        folder_stack = []

        for line in html_content.splitlines():
            line = line.strip()

            # 检测文件夹开始 <DT><H3 ...>名称</H3>
            folder_match = re.match(
                r'<DT><H3[^>]*>(.+?)</H3>', line, re.IGNORECASE
            )
            if folder_match:
                folder_stack.append(html_mod.unescape(folder_match.group(1)))
                continue

            # 检测文件夹结束
            if re.match(r'</DL>', line, re.IGNORECASE):
                if folder_stack:
                    folder_stack.pop()
                continue

            # 检测书签 <A HREF="url">名称</A>
            # Chrome 导出会对 & 等字符做实体转义（&amp;），必须解码回原值
            link_match = re.match(
                r'<DT><A\s+HREF="([^"]*)"[^>]*>(.+?)</A>',
                line, re.IGNORECASE
            )
            if link_match:
                url = html_mod.unescape(link_match.group(1))
                name = html_mod.unescape(link_match.group(2))
                folder = "/".join(folder_stack) if folder_stack else ""
                bookmarks.append({
                    "name": name,
                    "url": url,
                    "folder": folder,
                })

        return bookmarks

    # ── JSON 书签解析（Chrome 原始格式） ──────────────────

    def _parse_json_node(self, node, folder_path=""):
        """递归解析 Chrome JSON 书签节点"""
        results = []
        node_type = node.get("type", "")

        if node_type == "url":
            results.append({
                "name": node.get("name", ""),
                "url": node.get("url", ""),
                "folder": folder_path,
            })
        elif node_type == "folder":
            current_path = (
                os.path.join(folder_path, node.get("name", ""))
                if folder_path
                else node.get("name", "")
            )
            for child in node.get("children", []):
                results.extend(self._parse_json_node(child, current_path))

        return results

    # ── 统一加载入口 ──────────────────────────────────────

    def _load_bookmarks(self):
        """根据文件类型自动选择解析方式加载书签"""
        self.bookmarks = []
        if not os.path.isfile(self.bookmark_file):
            return

        try:
            with open(self.bookmark_file, "r", encoding="utf-8") as f:
                content = f.read()

            if content.lstrip().startswith("<!DOCTYPE") or content.lstrip().startswith("<"):
                # HTML 格式
                self.bookmarks = self._parse_html_bookmarks(content)
            else:
                # JSON 格式（Chrome 原始格式）
                data = json.loads(content)
                roots = data.get("roots", {})
                for root_key in ("bookmark_bar", "other", "synced"):
                    root = roots.get(root_key)
                    if root:
                        self.bookmarks.extend(
                            self._parse_json_node(root)
                        )

            self.last_load_time = time.time()
            self.last_file_mtime = os.path.getmtime(self.bookmark_file)
            self._attach_shuangpin()
        except Exception:
            pass

    def _attach_shuangpin(self):
        """为每条书签预生成小鹤双拼码串（磁盘缓存，按文件 mtime+size 失效）"""
        for bm in self.bookmarks:
            bm["sp"] = ""
        if not self.bookmarks or not shuangpin.has_shuangpin():
            return
        try:
            st = os.stat(self.bookmark_file)
            sig = "%s_%s_%s" % (st.st_mtime, st.st_size, len(self.bookmarks))
            cached = {}
            if os.path.isfile(SP_CACHE):
                try:
                    with open(SP_CACHE, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if data.get("sig") == sig:
                        cached = data.get("codes", {})
                except Exception:
                    cached = {}
            if not cached:
                cached = {bm["url"]: shuangpin.text_to_code(bm["name"])
                          for bm in self.bookmarks}
                try:
                    with open(SP_CACHE, "w", encoding="utf-8") as f:
                        json.dump({"sig": sig, "codes": cached}, f, ensure_ascii=False)
                except Exception:
                    pass
            for bm in self.bookmarks:
                bm["sp"] = cached.get(bm["url"], "")
        except Exception:
            pass

    def _ensure_bookmarks(self):
        """确保书签缓存有效（文件变化或过期则重新加载）"""
        need_reload = (
            not self.bookmarks
            or time.time() - self.last_load_time > self.cache_seconds
        )
        # 检查文件是否被更新
        if not need_reload and os.path.isfile(self.bookmark_file):
            try:
                current_mtime = os.path.getmtime(self.bookmark_file)
                if current_mtime > self.last_file_mtime:
                    need_reload = True
            except OSError:
                pass

        if need_reload:
            self._load_bookmarks()

    # ── 匹配 ──────────────────────────────────────────────

    @staticmethod
    def _fuzzy_match(query, target):
        """模糊匹配：query 的每个字符按顺序出现在 target 中"""
        qi = 0
        for ch in target:
            if ch == query[qi]:
                qi += 1
                if qi == len(query):
                    return True
        return False

    # ── 查询 ──────────────────────────────────────────────

    def query(self, query):
        query = query.strip()
        self._ensure_bookmarks()

        # 无输入 → 启动行 + 用法提示
        if not query:
            rows = []
            row = self._startup_row()
            if row:
                rows.append(row)
            sub = f"已加载 {len(self.bookmarks)} 个书签"
            if rows:
                sub += " | 输入「启动」可一键打开工作页"
            rows.append({
                "Title": "输入关键字搜索 Chrome 书签",
                "SubTitle": sub,
                "IcoPath": ICON_PATH,
            })
            return rows

        # 书签文件不存在（启动组仍可用）
        if not os.path.isfile(self.bookmark_file):
            rows = []
            row = self._startup_row()
            if row:
                rows.append(row)
            rows.append({
                "Title": "书签文件不存在",
                "SubTitle": f"请在 config.json 中配置 bookmark_html_path",
                "IcoPath": ICON_PATH,
            })
            return rows

        q_lower = query.lower()
        # 纯字母查询才启用双拼码匹配（小鹤：如 ybdkyp → 有道云笔记）
        use_sp = shuangpin.is_ascii_word(q_lower)
        results = []

        for bm in self.bookmarks:
            name_lower = bm["name"].lower()
            url_lower = bm["url"].lower()
            sp = bm.get("sp", "") if use_sp else ""

            # 名称子串匹配（最高优先级）
            if q_lower in name_lower:
                score = 0
            # URL 子串匹配 / 双拼码串开头
            elif q_lower in url_lower or (sp and sp.startswith(q_lower)):
                score = 1
            # 名称模糊匹配 / 双拼码串包含
            elif self._fuzzy_match(q_lower, name_lower) or (sp and q_lower in sp):
                score = 2
            else:
                continue

            results.append({
                "Title": bm["name"],
                "SubTitle": bm["url"]
                            + (f"  |  {bm['folder']}" if bm["folder"] else ""),
                "IcoPath": ICON_PATH,
                "JsonRPCAction": {
                    "method": "open_url",
                    "parameters": [bm["url"]],
                },
                "ContextData": bm["url"],
                "_score": score,
                "_name": name_lower,
            })

        # 排序：子串匹配 > URL匹配 > 模糊匹配，同级别按名称字母序
        results.sort(key=lambda x: (x.pop("_score"), x.pop("_name")))

        # 启动子命令：置顶启动行（即使书签无匹配也要返回）
        if q_lower in ("go", "启动", "工作页", "qidong"):
            row = self._startup_row()
            if row:
                results.insert(0, row)
            return results[:self.max_results]

        if not results:
            return [{
                "Title": f"未找到匹配「{query}」的书签",
                "SubTitle": f"共 {len(self.bookmarks)} 个书签",
                "IcoPath": ICON_PATH,
            }]

        return results[:self.max_results]

    # ── 右键菜单 ──────────────────────────────────────────

    def context_menu(self, data):
        url = data or ""
        return [{
            "Title": "复制链接地址",
            "SubTitle": url,
            "IcoPath": ICON_PATH,
            "JsonRPCAction": {
                "method": "copy_url",
                "parameters": [url],
            },
        }]

    # ── 启动组 ──────────────────────────────────

    def _startup_row(self):
        """置顶的「一键启动工作页」行；未配置启动组时返回 None"""
        if not self.startup_pages:
            return None
        names = " · ".join(p.get("name", "") for p in self.startup_pages)
        return {
            "Title": f"🚀 启动工作页（{len(self.startup_pages)}）",
            "SubTitle": names,
            "IcoPath": ICON_PATH,
            "JsonRPCAction": {"method": "open_startup_pages", "parameters": []},
        }

    def _find_browser(self):
        """优先 config 指定，其次查找 Chrome，再退 Edge"""
        if self.chrome_path and os.path.isfile(self.chrome_path):
            return self.chrome_path
        for env_name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_name, "")
            if not base:
                continue
            for sub in (r"Google\Chrome\Application\chrome.exe",
                        r"Microsoft\Edge\Application\msedge.exe"):
                exe = os.path.join(base, sub)
                if os.path.isfile(exe):
                    return exe
        return ""

    def open_startup_pages(self):
        """一个新窗口批量打开启动组全部页面"""
        urls = [p["url"] for p in self.startup_pages]
        browser = self._find_browser()
        if browser:
            try:
                # --new-window：新窗口一次拉起全部标签页
                subprocess.Popen(
                    [browser, "--new-window"] + urls,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                return
            except Exception:
                pass
        for u in urls:
            try:
                os.startfile(u)
            except Exception:
                pass

    # ── 动作 ──────────────────────────────────────────────

    def open_url(self, url):
        """在默认浏览器中打开 URL

        不用 cmd /c start：URL 里的 & 会被 cmd 当成命令分隔符，
        导致带查询参数的链接被截断。
        """
        if not url:
            return
        try:
            os.startfile(url)
        except Exception:
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception:
                pass

    def copy_url(self, url):
        """复制 URL 到剪贴板

        不用 clip + utf-16-le：clip 按系统代码页读 stdin，会写出乱码。
        改用 ctypes（显式声明句柄为 c_void_p，避免 x64 截断），
        失败回退 PowerShell Set-Clipboard。
        """
        if not url:
            return
        try:
            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002
            kernel32 = ctypes.windll.kernel32
            user32 = ctypes.windll.user32
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            user32.OpenClipboard.argtypes = [ctypes.c_void_p]
            user32.SetClipboardData.restype = ctypes.c_void_p
            user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

            if not user32.OpenClipboard(None):
                raise OSError("OpenClipboard failed")
            try:
                user32.EmptyClipboard()
                data = (url + "\0").encode("utf-16-le")
                h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                if not h:
                    raise OSError("GlobalAlloc failed")
                p = kernel32.GlobalLock(h)
                ctypes.memmove(p, data, len(data))
                kernel32.GlobalUnlock(h)
                # 所有权移交系统，切勿 GlobalFree
                if not user32.SetClipboardData(CF_UNICODETEXT, h):
                    raise OSError("SetClipboardData failed")
                return
            finally:
                user32.CloseClipboard()
        except Exception:
            try:
                proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-Command", "Set-Clipboard"],
                    stdin=subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                proc.communicate(url.encode("utf-8"), timeout=5)
            except Exception:
                pass


if __name__ == "__main__":
    ChromeBookmarks()
