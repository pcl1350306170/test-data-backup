# -*- coding: utf-8 -*-
"""任务运行层：单活动任务，后台线程执行，前端轮询 status。

工作线程只写状态字典，不碰 HTTP；前端 GET /api/task/status 拉 logs / results / 进度。
"""
import os
import shutil
import threading
import time
import traceback
from pathlib import Path

from . import config as cfg_mod
from . import decode, epubtools, images, textproc, textreplace, usage
from .epub import EpubBuilder

_BAD_NAME_CHARS = '\\/:*?"<>|'
_LOG_CAP = 800
WORK_DIR = cfg_mod.DATA_DIR / "work"          # 章节临时文件区（服务目录内，不依赖系统 temp）


def sweep_work(max_age_sec=6 * 3600):
    """清掉进程被强杀留下的过期临时目录（超过 6 小时的）。"""
    try:
        now = time.time()
        for d in WORK_DIR.iterdir():
            if d.is_dir() and now - d.stat().st_mtime > max_age_sec:
                shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass


class TaskManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self.status = self._idle()

    @staticmethod
    def _idle():
        return {"state": "idle", "kind": "", "idx": 0, "total": 0, "percent": 0,
                "current": "", "logs": [], "results": [],
                "done": 0, "failed": 0, "removed": 0, "replaced": 0,
                "elapsed": 0.0, "message": ""}

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, target, *args, kind="bundle"):
        with self._lock:
            if self.is_running():
                raise RuntimeError("已有任务正在运行，请等待完成或先停止。")
            self.status = self._idle()
            self.status["state"] = "running"
            self.status["kind"] = kind
            self._stop.clear()
            self._thread = threading.Thread(target=target, args=(self, *args), daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self.log("[停止] 已请求停止，当前这本完成后结束…")

    def stopped(self):
        return self._stop.is_set()

    # ---- 工作线程调用 ----
    def log(self, s):
        logs = self.status["logs"]
        logs.append(s)
        if len(logs) > _LOG_CAP:
            del logs[:len(logs) - _LOG_CAP]

    def progress(self, idx, total, current=""):
        self.status["idx"] = idx
        self.status["total"] = total
        self.status["percent"] = int(idx * 100 / total) if total else 0
        if current:
            self.status["current"] = current

    def add_result(self, item):
        self.status["results"].append(item)

    def finish(self, state, **fields):
        self.status.update(fields)
        self.status["state"] = state
        if state == "done":
            self.status["percent"] = 100

    def snapshot(self):
        st = self.status
        return {
            "state": st["state"], "kind": st.get("kind", ""),
            "idx": st["idx"], "total": st["total"],
            "percent": st["percent"], "current": st["current"],
            "logs": list(st["logs"]), "results": list(st["results"]),
            "done": st["done"], "failed": st["failed"],
            "removed": st.get("removed", 0), "replaced": st.get("replaced", 0),
            "elapsed": round(st["elapsed"], 1), "message": st["message"],
        }


TASKS = TaskManager()


def safe_stem(name, limit=180):
    """输出文件名安全化：去非法字符、压缩空白、超长截断。"""
    cleaned = "".join("_" if ch in _BAD_NAME_CHARS or ord(ch) < 32 else ch for ch in name)
    cleaned = " ".join(cleaned.split()).strip(" .")
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip(" .") + "…"
    return cleaned or "未命名"


def _allocate_by_length(chapters, picks):
    """把一本 txt 分到的插图按其章节字数比例铺开。"""
    if not picks:
        return [[] for _ in chapters]
    lens = [max(1, sum(len(p) for p in ch["paras"])) for ch in chapters]
    counts = images.distribute(len(picks), lens)
    out, idx = [], 0
    for c in counts:
        out.append(picks[idx:idx + c])
        idx += c
    return out


def _pick_illu(pool_str, share, avoid_used):
    """给一本 txt 抽插图。

    avoid_used=True 时按使用记录（逐本累进）先避开已用过的图，不够再用已用过的补齐；
    否则保持旧行为：全库纯随机，允许重复。
    """
    if share <= 0:
        return []
    if not avoid_used:
        return images.pick_many(pool_str, share)
    used = usage.used_counts()
    fresh = [p for p in pool_str if not used.get(Path(p).name)]
    picked, _ = images.random_pick(fresh, share, avoid_used=False)
    if len(picked) < share:
        more, _ = images.random_pick(
            [p for p in pool_str if p not in picked], share - len(picked), avoid_used=False)
        picked += more[:share - len(picked)]
    return picked or images.pick_many(pool_str, share)


def resolve_txts(txt_files, selected):
    """按页面勾选顺序解析 txt：先按文件名命中目录内文件，
    再接受绝对路径（方便从其他目录挑几个一起合为一本）。

    返回 (选中路径列表, 未能解析的名字列表)，均保持用户勾选顺序。
    """
    by_name = {p.name: p for p in txt_files}
    out, missing = [], []
    for raw in selected or []:
        name = str(raw).strip()
        if not name:
            continue
        p = by_name.get(Path(name).name)
        if p is None:
            alt = Path(name)
            p = alt if alt.is_file() else None
        if p is None:
            missing.append(name)
            continue
        out.append(p)
    return out, missing


def run_bundle(tm, cfg, params):
    """主流程：自动按 group_size 分本，或手动把勾选的 txt 合为一本。

    内存策略：一次只读一本 txt（最大 39MB），章节写盘后即释放，
    避免参考脚本「全部 txt 同时驻留」的峰值。
    """
    started = time.time()
    try:
        txt_dir = Path(params["txt_dir"])
        img_dir = Path(params["image_dir"])
        out_dir = Path(params["out_dir"])
        group_size = max(1, int(params.get("group_size", 10)))
        per_book = max(0, int(params.get("images_per_book", 100)))
        sep = params.get("sep") or "·"
        overwrite = bool(params.get("overwrite", False))
        mode = (params.get("select_mode") or "auto").lower()
        avoid_in_task = bool(params.get("avoid_used_in_task", False))
        delete_source = bool(params.get("delete_source", False))
        clean_on = bool(params.get("text_clean_enabled", False))
        custom_raw = str(params.get("epub_filename") or "").strip()
        if custom_raw.lower().endswith(".epub"):
            custom_raw = custom_raw[:-5].strip()
        custom_name = safe_stem(custom_raw) if custom_raw else ""

        if not txt_dir.is_dir():
            tm.finish("error", message="TXT 目录不存在：%s" % txt_dir, elapsed=time.time() - started)
            return
        txt_files = sorted((p for p in txt_dir.iterdir()
                            if p.is_file() and p.suffix.lower() == ".txt"),
                           key=lambda p: p.name)
        if not txt_files:
            tm.finish("empty", message="目录下没有 .txt 文件：%s" % txt_dir, elapsed=time.time() - started)
            return
        skipped = [p.name for p in txt_dir.iterdir()
                   if p.is_file() and p.suffix.lower() not in (".txt",)]
        if skipped:
            tm.log("跳过非 txt 文件 %d 个：%s" % (len(skipped), "、".join(skipped[:5])))

        pool = images.scan_folder(img_dir)
        if not pool:
            tm.finish("error", message="图片库目录为空或不存在：%s" % img_dir,
                      elapsed=time.time() - started)
            return
        pool_str = [str(p) for p in pool]
        index = images.build_index(img_dir, cfg_mod.CACHE_DIR / "portrait_index.json")
        covers = images.cover_pool(index, int(params.get("cover_min_short", 400)))

        # 手选：插图只在勾选的池里抽；封面多张按书的序号轮换
        illu_pick = images.resolve_names(img_dir, params.get("illustration_images"))
        cover_pick = images.resolve_names(img_dir, params.get("cover_images"))
        illu_pool = illu_pick or pool_str

        if mode == "manual":
            chosen, missing = resolve_txts(txt_files, params.get("selected_txts"))
            if missing:
                tm.log("[警告] 目录里已找不到 %d 个勾选文件：%s" % (
                    len(missing), "、".join(missing[:5])))
            if not chosen:
                tm.finish("empty", message="没有可用的勾选 txt（模式：手动合为一本）",
                          elapsed=time.time() - started)
                return
            groups = [chosen]
        else:
            groups = [txt_files[i:i + group_size]
                      for i in range(0, len(txt_files), group_size)]
        total_books = len(groups)
        out_dir.mkdir(parents=True, exist_ok=True)
        sweep_work()

        tm.log("=" * 64)
        tm.log("TXT 目录 : %s（%d 个文件 / %.2f GB）" % (
            txt_dir, len(txt_files), sum(p.stat().st_size for p in txt_files) / 1024 ** 3))
        tm.log("图片库   : %s（%d 张，竖向 %d 张，封面可用 %d 张）" % (
            img_dir, index.get("total", 0), len(index.get("portrait") or []), len(covers)))
        tm.log("输出目录 : %s" % out_dir)
        if delete_source:
            tm.log("[注意] 已开启“合并后删除原 txt”，只有写进 EPUB 的文件会被删，不可恢复")
        if mode == "manual":
            tm.log("成书方式 : 手动勾选 %d 个 txt 合为 1 本" % len(groups[0]))
        else:
            tm.log("分组方式 : 每 %d 个 txt 一本，共 %d 本" % (group_size, total_books))
        if custom_name:
            if total_books == 1:
                tm.log("文件名   : %s.epub（手动指定，同时作为书籍标题）" % custom_name)
            else:
                tm.log("[提示] 已填写 EPUB 文件名「%s」，但本次会生成 %d 本，自定义文件名不生效"
                       % (custom_name, total_books))
        tm.log("封面     : %s" % (
            ("手选 %d 张按顺序轮换" % len(cover_pick)) if cover_pick
            else ("竖向随机（候选 %d 张）" % len(covers) if covers else "无（不写封面）")))
        tm.log("插图     : 每本 %d 张，来自%s（%d 张）%s" % (
            per_book, "手选池" if illu_pick else "全库",
            len(illu_pick) if illu_pick else len(pool_str),
            "，逐本避开已用" if avoid_in_task else ""))
        if not covers and not cover_pick:
            tm.log("[警告] 没有符合条件的封面图，将不写封面")
        rules = None
        if clean_on:
            tm.log("文本处理 : 生成 EPUB 前先执行替换/清洗（%s）"
                   % textreplace.enabled_clean_summary(params))
            rules, _ = textreplace.build_rules(params, tm.log)
        tm.log("=" * 64)

        done = failed = 0
        removed = rm_failed = 0
        for book_idx, group in enumerate(groups, 1):
            if tm.stopped():
                tm.finish("stopped", done=done, failed=failed,
                          elapsed=time.time() - started,
                          message="已在第 %d/%d 本前停止" % (book_idx, total_books))
                return

            book_title = sep.join(p.stem for p in group)
            if custom_name and total_books == 1:
                book_title = custom_name
                out_path = out_dir / (custom_name + ".epub")
            else:
                out_path = out_dir / (safe_stem(book_title) + ".epub")
            tm.progress(book_idx - 1, total_books, book_title)

            if out_path.exists() and not overwrite:
                done += 1
                tm.status["done"] = done
                tm.log("[%d/%d] 已存在，跳过：%s" % (book_idx, total_books, out_path.name))
                tm.add_result({"book": out_path.name, "chapters": 0, "images": 0,
                               "size": out_path.stat().st_size, "state": "skipped"})
                tm.progress(book_idx, total_books)
                continue

            tm.log("[%d/%d] 开始：%s（%d 个 txt）" % (book_idx, total_books, book_title, len(group)))
            book_started = time.time()
            consumed = []           # 真正写进本子的 txt，只有这些才能删
            builder = EpubBuilder(book_title, author=params.get("author") or "",
                                  work_root=WORK_DIR)
            try:
                cover = images.pick_rotating(cover_pick, book_idx) if cover_pick \
                    else (images.pick_cover(covers) if covers else None)
                if cover:
                    builder.set_cover(cover)
                    tm.log("      封面：%s%s" % (
                        Path(cover).name, "（手选）" if cover_pick else ""))

                # 插图数量按 txt 体积分摊到书内的各本小说
                weights = [max(1, p.stat().st_size) for p in group]
                shares = images.distribute(per_book, weights)
                for path, share in zip(group, shares):
                    if tm.stopped():
                        break
                    try:
                        text, enc = decode.read_text(path)
                    except Exception as e:
                        tm.log("      [警告] 读取失败，已跳过 %s：%s" % (path.name, e))
                        continue
                    if clean_on:
                        text, clean_stats = textreplace.process_text(text, params, rules)
                        tm.log("      替换/清洗：%s" % textreplace.format_stats(clean_stats))
                    chapters = textproc.split_book(text, path.stem, params)
                    del text
                    if not chapters:
                        tm.log("      [警告] 没有任何正文，已跳过 %s" % path.name)
                        continue
                    picks = _pick_illu(illu_pool, share, avoid_in_task)
                    alloc = _allocate_by_length(chapters, picks)
                    for ch, ch_imgs in zip(chapters, alloc):
                        builder.add_chapter(ch["title"], ch["paras"], ch_imgs)
                    consumed.append(path)
                    tm.log("      %s [%s] %d 章 / 分配插图 %d 张" % (
                        path.name, enc, len(chapters), len(picks)))
                    del chapters

                if tm.stopped():
                    # 中途停止时不落半成品，避免书库里出现过残缺的书
                    tm.log("      已停止，丢弃未完成的本：《%s》" % book_title)
                    tm.finish("stopped", done=done, failed=failed,
                              elapsed=time.time() - started,
                              message="已在第 %d/%d 本中途停止" % (book_idx, total_books))
                    return

                info = builder.finish(out_path)

                # 删原 txt：只在 EPUB 已写成功之后，且只删确实并入进去的那些
                if delete_source and consumed:
                    for p in consumed:
                        try:
                            p.unlink()
                            removed += 1
                            tm.log("      已删除原 txt：%s" % p)
                        except Exception as e:
                            rm_failed += 1
                            tm.log("      [警告] 原 txt 删除失败 %s：%s" % (p.name, e))
            except Exception as e:
                failed += 1
                tm.status["failed"] = failed
                tm.log("      [失败] %s：%s" % (book_title, e))
                cfg_mod.logger.exception("生成 EPUB 失败: %s", book_title)
                tm.add_result({"book": out_path.name, "chapters": 0, "images": 0,
                               "size": 0, "state": "failed"})
                tm.progress(book_idx, total_books)
                continue
            finally:
                builder.close()

            done += 1
            tm.status["done"] = done          # 运行中也要能看到已完成数
            took = time.time() - book_started
            # 记账：这张封面与这些插图已经用掉了
            cover_used = Path(info.get("cover_used") or "").name
            illu_used = [Path(p).name for p in info.get("images_used") or []]
            usage.record(cover_used, illu_used, out_path.name)
            tm.log("      完成：%d 章 / %d 插图 / %d 字 / %.1f MB / %.0fs（已记录 %d 张图）" % (
                info["chapters"], info["images"], info["chars"],
                info["size"] / 1024 ** 2, took, len(illu_used) + (1 if cover_used else 0)))
            tm.add_result({"book": out_path.name, "chapters": info["chapters"],
                           "images": info["images"], "size": info["size"], "state": "ok"})
            cfg_mod.logger.info("EPUB 完成: %s（%d 章, %.1fMB）",
                                out_path.name, info["chapters"], info["size"] / 1024 ** 2)
            tm.progress(book_idx, total_books)

        stat = usage.summary()
        tail = ""
        if delete_source:
            tail = "；已删除原 txt %d 个" % removed + (
                "（失败 %d 个）" % rm_failed if rm_failed else "")
        tm.status["removed"] = removed
        tm.finish("done", done=done, failed=failed, elapsed=time.time() - started,
                  dir=str(out_dir), removed=removed,
                  message="完成 %d 本，失败 %d 本，用时 %.1f 分钟；已用图片累计 %d 张/%d 次%s" % (
                      done, failed, (time.time() - started) / 60, stat["images"], stat["uses"], tail))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e, elapsed=time.time() - started)
        cfg_mod.logger.error("批量生成异常: %s\n%s", e, traceback.format_exc())


def _atomic_write_utf8(dest, content):
    """以 UTF-8 原子写入（先写同目录 .tmp 再替换，避免中断留下半截文件）。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp, dest)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def run_replace(tm, cfg, params):
    """「仅处理 TXT」：按 txt文本替换.py 的流程清洗+替换并输出 UTF-8 文本。

    处理对象：手动模式=勾选的 txt；自动模式=TXT 目录下全部 .txt。
    输出目录留空 = 原地覆盖原文件（与脚本一致）。
    """
    started = time.time()
    try:
        txt_dir = Path(params["txt_dir"])
        if not txt_dir.is_dir():
            tm.finish("error", message="TXT 目录不存在：%s" % txt_dir,
                      elapsed=time.time() - started)
            return
        txt_files = sorted((p for p in txt_dir.iterdir()
                            if p.is_file() and p.suffix.lower() == ".txt"),
                           key=lambda p: p.name)
        if not txt_files:
            tm.finish("empty", message="目录下没有 .txt 文件：%s" % txt_dir,
                      elapsed=time.time() - started)
            return

        mode = (params.get("select_mode") or "auto").lower()
        if mode == "manual":
            files, missing = resolve_txts(txt_files, params.get("selected_txts"))
            if missing:
                tm.log("[警告] 目录里已找不到 %d 个勾选文件：%s" % (
                    len(missing), "、".join(missing[:5])))
            if not files:
                tm.finish("empty", message="没有可用的勾选 txt（仅处理 TXT 模式）",
                          elapsed=time.time() - started)
                return
        else:
            files = txt_files

        out_raw = (params.get("clean_out_dir") or "").strip()
        overwrite_original = not out_raw
        out_dir = None if overwrite_original else Path(out_raw)

        tm.log("=" * 64)
        tm.log("TXT 目录 : %s（%d 个文件）" % (txt_dir, len(files)))
        tm.log("处理方式 : %s" % ("手动勾选" if mode == "manual" else "目录全部 TXT"))
        tm.log("输出     : %s" % (
            "原地覆盖原 TXT（UTF-8，与脚本一致）" if overwrite_original else str(out_dir)))
        tm.log("清洗项   : %s" % textreplace.enabled_clean_summary(params))
        rules, rules_count = textreplace.build_rules(params, tm.log)
        if not rules_count:
            tm.log("替换规则 : 无")
        tm.log("=" * 64)
        if not rules_count and not textreplace.has_clean_steps(params):
            tm.log("[警告] 没有启用任何替换规则或清洗选项，将只把文件转码为 UTF-8")
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)

        total = len(files)
        success = failed = total_replaced = 0
        for idx, path in enumerate(files, 1):
            if tm.stopped():
                tm.finish("stopped", done=success, failed=failed, replaced=total_replaced,
                          elapsed=time.time() - started,
                          message="已在第 %d/%d 个文件前停止" % (idx, total))
                return
            tm.progress(idx - 1, total, path.name)
            tm.log("[%d/%d] 正在处理: %s" % (idx, total, path.name))
            try:
                text, _enc = decode.read_text(path)
                new_text, stats = textreplace.process_text(text, params, rules, on_log=tm.log)
                del text
                if overwrite_original:
                    dest = path
                else:
                    dest = out_dir / path.name
                    if os.path.abspath(str(path)) == os.path.abspath(str(dest)):
                        dest = out_dir / (path.stem + "_modified" + path.suffix)
                        tm.log("      原文件路径与输出路径相同，自动重命名为: %s" % dest.name)
                _atomic_write_utf8(dest, new_text)
                n_rep = stats.get("replace", 0)
                success += 1
                total_replaced += n_rep
                tm.status["done"] = success
                tm.status["replaced"] = total_replaced
                tm.log("[%d/%d] 完成: %s，替换 %d 处（%s）" % (
                    idx, total, path.name, n_rep, textreplace.format_stats(stats)))
                tm.add_result({"book": dest.name, "replaced": n_rep,
                               "size": dest.stat().st_size, "state": "ok"})
            except Exception as e:
                failed += 1
                tm.status["failed"] = failed
                tm.log("[%d/%d] 失败: %s（%s）" % (idx, total, path.name, e))
                cfg_mod.logger.exception("TXT 替换失败: %s", path)
                tm.add_result({"book": path.name, "replaced": 0, "size": 0, "state": "failed"})
            tm.progress(idx, total)

        tm.finish("done", done=success, failed=failed, replaced=total_replaced,
                  elapsed=time.time() - started,
                  message="成功处理 %d/%d 个文件，共替换 %d 处%s" % (
                      success, total, total_replaced,
                      "；已原地覆盖原 TXT" if overwrite_original else "；输出目录：%s" % out_dir))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e, elapsed=time.time() - started)
        cfg_mod.logger.error("TXT 替换任务异常: %s\n%s", e, traceback.format_exc())


def run_merge(tm, cfg, params):
    """「TXT 文档合并」：把多个 TXT 按顺序合并为一个 UTF-8 TXT。

    merge_with_chapters=True：每个文件作为一章，标题「第0001章 文件名（不含 .txt）」，
    章前章后各带 40 个 = 的分隔线（与 py/book/txt文件合并.pyw 一致）；
    False：不生成章节，按顺序直接拼接各文件内容（文件之间空一行）。
    流式写入同目录 .tmp 再原子替换，避免所有文本同时驻留内存。
    """
    started = time.time()
    tmp_path = None
    fh = None
    try:
        txt_dir = Path(params["txt_dir"])
        if not txt_dir.is_dir():
            tm.finish("error", message="TXT 目录不存在：%s" % txt_dir,
                      elapsed=time.time() - started)
            return
        txt_files = sorted((p for p in txt_dir.iterdir()
                            if p.is_file() and p.suffix.lower() == ".txt"),
                           key=lambda p: p.name)
        if not txt_files:
            tm.finish("empty", message="目录下没有 .txt 文件：%s" % txt_dir,
                      elapsed=time.time() - started)
            return

        mode = (params.get("select_mode") or "auto").lower()
        if mode == "manual":
            files, missing = resolve_txts(txt_files, params.get("selected_txts"))
            if missing:
                tm.log("[警告] 目录里已找不到 %d 个勾选文件：%s" % (
                    len(missing), "、".join(missing[:5])))
            if not files:
                tm.finish("empty", message="没有可用的勾选 txt（TXT 合并模式）",
                          elapsed=time.time() - started)
                return
        else:
            files = txt_files

        out_dir_raw = (params.get("merge_out_dir") or "").strip()
        if not out_dir_raw:
            tm.finish("error", message="请先填写合并输出目录",
                      elapsed=time.time() - started)
            return
        out_dir = Path(out_dir_raw)
        filename = (params.get("merge_filename") or "").strip()
        if not filename:
            filename = time.strftime("%Y%m%d_%H%M%S")
        if not filename.endswith(".txt"):
            filename += ".txt"
        out_path = out_dir / filename
        with_chapters = bool(params.get("merge_with_chapters", True))

        out_dir.mkdir(parents=True, exist_ok=True)
        tm.log("=" * 64)
        tm.log("TXT 目录 : %s（%d 个文件）" % (txt_dir, len(txt_files)))
        tm.log("合并方式 : %s" % (
            "手动勾选（按勾选顺序）" if mode == "manual" else "目录全部 TXT（按文件名排序）"))
        tm.log("待合并   : %d 个" % len(files))
        tm.log("输出文件 : %s" % out_path)
        tm.log("章节格式 : %s" % (
            "第0001章 文件名（上下各 40 个 = 的分隔线）" if with_chapters
            else "不生成章节：按顺序直接拼接（文件之间空一行）"))
        tm.log("=" * 64)

        total = len(files)
        success = failed = 0
        failed_names = []

        tmp_path = out_path.with_name(out_path.name + ".tmp")
        try:
            fh = open(tmp_path, "w", encoding="utf-8", newline="\n")
        except Exception as e:
            tmp_path = None
            tm.finish("error", message="无法创建输出文件：%s" % e,
                      elapsed=time.time() - started)
            return

        try:
            for idx, path in enumerate(files, 1):
                if tm.stopped():
                    fh.close()
                    fh = None
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                    tmp_path = None
                    tm.finish("stopped", done=success, failed=failed,
                              elapsed=time.time() - started,
                              message="已在第 %d/%d 个文件前停止（未生成合并文件）" % (idx, total))
                    return
                tm.progress(idx - 1, total, path.name)
                title = "第%04d章 %s" % (idx, path.stem)
                try:
                    content, enc = decode.read_text(path)
                except Exception as e:
                    failed += 1
                    failed_names.append(path.name)
                    tm.status["failed"] = failed
                    tm.log("[%d/%d] 读取失败，已跳过 %s：%s" % (idx, total, path.name, e))
                    tm.progress(idx, total)
                    continue
                lines = len(content.splitlines())
                if with_chapters:
                    fh.write("\n\n" + "=" * 40 + "\n")
                    fh.write(title + "\n")
                    fh.write("=" * 40 + "\n\n")
                elif success > 0:
                    fh.write("\n\n")
                fh.write(content)
                del content
                success += 1
                tm.status["done"] = success
                tm.log("[%d/%d] %s（%d 行，%s）" % (
                    idx, total, title if with_chapters else path.name, lines, enc))
                tm.progress(idx, total)

            fh.close()
            fh = None
            if success == 0:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
                tmp_path = None
                tm.finish("error", done=0, failed=failed,
                          elapsed=time.time() - started,
                          message="没有可读取的 TXT 文件，未生成输出文件")
                return
            os.replace(tmp_path, out_path)
            tmp_path = None
        finally:
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        size = out_path.stat().st_size
        tm.log("=" * 64)
        tm.log("合并完成：成功 %d/%d 个文件，输出 %s（%.1f MB）" % (
            success, total, out_path, size / 1024 ** 2))
        if failed_names:
            tm.log("失败文件：%s" % "、".join(failed_names[:10]))
        tm.add_result({"book": filename, "chapters": success, "images": 0,
                       "size": size, "state": "ok"})
        tm.finish("done", done=success, failed=failed, elapsed=time.time() - started,
                  dir=str(out_dir),
                  message="成功合并 %d/%d 个文件，输出 %s（%.1f MB）%s" % (
                      success, total, out_path, size / 1024 ** 2,
                      "；失败 %d 个：%s" % (failed, "、".join(failed_names[:5])) if failed else ""))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e, elapsed=time.time() - started)
        cfg_mod.logger.error("TXT 合并任务异常: %s\n%s", e, traceback.format_exc())


def run_epub_split(tm, cfg, params):
    """EPUB 拆分（移植自 py/book/epub拆分.pyw）：按大小或 HTML 数量拆成 原名_序号.epub。"""
    started = time.time()
    try:
        raw = (params.get("split_epub_path") or "").strip()
        if not raw:
            tm.finish("error", message="请先填写要拆分的 EPUB 文件或目录",
                      elapsed=time.time() - started)
            return
        try:
            sources = epubtools.collect_epubs(raw)
        except Exception as e:
            tm.finish("error", message=str(e), elapsed=time.time() - started)
            return
        mode = "count" if (params.get("split_mode") or "size").lower() == "count" else "size"
        try:
            target_mb = int(params.get("split_target_mb") or 50)
            split_count = int(params.get("split_count") or 3)
        except (TypeError, ValueError):
            tm.finish("error", message="拆分参数必须是整数", elapsed=time.time() - started)
            return
        if mode == "size" and target_mb < 10:
            tm.finish("error", message="目标大小必须大于等于 10MB", elapsed=time.time() - started)
            return
        if mode == "count" and split_count < 2:
            tm.finish("error", message="拆分数量必须大于等于 2", elapsed=time.time() - started)
            return
        out_raw = (params.get("split_out_dir") or "").strip()
        tm.log("=" * 64)
        tm.log("EPUB 拆分：%d 个源文件；模式=%s；输出=%s" % (
            len(sources),
            "按大小 %d MB/部分" % target_mb if mode == "size" else "按数量 %d 部分" % split_count,
            out_raw or "各 EPUB 所在目录"))
        tm.log("=" * 64)
        total = len(sources)
        success = failed = parts_total = 0
        last_dir = out_raw
        for idx, src in enumerate(sources, 1):
            if tm.stopped():
                tm.finish("stopped", done=success, failed=failed,
                          elapsed=time.time() - started,
                          message="已在第 %d/%d 个文件前停止，共生成 %d 个分册" % (idx, total, parts_total))
                return
            tm.progress(idx - 1, total, src.name)
            tm.log("[%d/%d] 正在拆分：%s" % (idx, total, src.name))
            out_dir = Path(out_raw) if out_raw else src.parent
            if not last_dir:
                last_dir = str(out_dir)
            try:
                parts = epubtools.split_epub(
                    src, out_dir, mode=mode, target_mb=target_mb, split_count=split_count,
                    work_root=WORK_DIR, log=tm.log, stopped=tm.stopped)
                success += 1
                tm.status["done"] = success
                for part in parts:
                    parts_total += 1
                    tm.add_result(part)
            except Exception as e:
                failed += 1
                tm.status["failed"] = failed
                tm.log("[%d/%d] 失败：%s（%s）" % (idx, total, src.name, e))
                cfg_mod.logger.exception("EPUB 拆分失败: %s", src)
                tm.add_result({"book": src.name, "chapters": 0, "images": 0,
                               "size": 0, "state": "failed"})
            tm.progress(idx, total)
        tm.finish("done", done=success, failed=failed, elapsed=time.time() - started,
                  dir=last_dir,
                  message="成功拆分 %d/%d 个 EPUB，共生成 %d 个分册%s" % (
                      success, total, parts_total,
                      "；失败 %d 个" % failed if failed else ""))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e, elapsed=time.time() - started)
        cfg_mod.logger.error("EPUB 拆分任务异常: %s\n%s", e, traceback.format_exc())


def run_epub_insert(tm, cfg, params):
    """EPUB 插图片（移植自 py/book/epub插入图片.pyw）：合并段落 + 随机插图。"""
    started = time.time()
    try:
        raw = (params.get("insert_epub_path") or "").strip()
        if not raw:
            tm.finish("error", message="请先填写要插入图片的 EPUB 文件或目录",
                      elapsed=time.time() - started)
            return
        try:
            sources = epubtools.collect_epubs(raw)
        except Exception as e:
            tm.finish("error", message=str(e), elapsed=time.time() - started)
            return
        img_raw = (params.get("insert_img_dir") or "").strip() or (params.get("image_dir") or "").strip()
        img_dir = Path(img_raw)
        if not img_dir.is_dir():
            tm.finish("error", message="插图目录不存在：%s" % (img_raw or "（未填写）"),
                      elapsed=time.time() - started)
            return
        img_files = epubtools.list_images(img_dir)
        if not img_files:
            tm.finish("error", message="插图目录没有可用图片：%s" % img_dir,
                      elapsed=time.time() - started)
            return
        out_raw = (params.get("insert_out_dir") or "").strip()
        tm.log("=" * 64)
        tm.log("EPUB 插图片：%d 个源文件；插图目录=%s（%d 张）；输出=%s" % (
            len(sources), img_dir, len(img_files),
            out_raw or "各 EPUB 所在目录（同名自动 _插图）"))
        tm.log("=" * 64)
        total = len(sources)
        success = failed = 0
        last_dir = out_raw
        for idx, src in enumerate(sources, 1):
            if tm.stopped():
                tm.finish("stopped", done=success, failed=failed,
                          elapsed=time.time() - started,
                          message="已在第 %d/%d 个文件前停止" % (idx, total))
                return
            tm.progress(idx - 1, total, src.name)
            tm.log("[%d/%d] 正在处理：%s" % (idx, total, src.name))
            out_dir = Path(out_raw) if out_raw else src.parent
            out_dir.mkdir(parents=True, exist_ok=True)
            dest = out_dir / src.name
            if os.path.abspath(str(dest)) == os.path.abspath(str(src)):
                dest = out_dir / (src.stem + "_插图" + src.suffix)
            if not last_dir:
                last_dir = str(out_dir)
            try:
                stats = epubtools.insert_images_into_epub(
                    src, img_dir, dest, WORK_DIR, log=tm.log)
                success += 1
                tm.status["done"] = success
                tm.add_result({"book": dest.name, "chapters": stats["html_files"],
                               "images": stats["inserted"], "size": stats["size"],
                               "state": "ok"})
            except Exception as e:
                failed += 1
                tm.status["failed"] = failed
                tm.log("[%d/%d] 失败：%s（%s）" % (idx, total, src.name, e))
                cfg_mod.logger.exception("EPUB 插图片失败: %s", src)
                tm.add_result({"book": src.name, "chapters": 0, "images": 0,
                               "size": 0, "state": "failed"})
            tm.progress(idx, total)
        tm.finish("done", done=success, failed=failed, elapsed=time.time() - started,
                  dir=last_dir,
                  message="成功处理 %d/%d 个 EPUB%s" % (
                      success, total, "；失败 %d 个" % failed if failed else ""))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e, elapsed=time.time() - started)
        cfg_mod.logger.error("EPUB 插图片任务异常: %s\n%s", e, traceback.format_exc())


def run_epub_replace(tm, cfg, params):
    """EPUB 替换封面/关键字（移植自 py/book/epub替换封面关键字.pyw）。"""
    started = time.time()
    try:
        raw = (params.get("epub_replace_path") or "").strip()
        if not raw:
            tm.finish("error", message="请先填写要替换的 EPUB 文件或目录",
                      elapsed=time.time() - started)
            return
        try:
            sources = epubtools.collect_epubs(raw)
        except Exception as e:
            tm.finish("error", message=str(e), elapsed=time.time() - started)
            return
        cover_raw = (params.get("epub_replace_cover") or "").strip()
        if cover_raw and not Path(cover_raw).is_file():
            tm.finish("error", message="新封面图片不存在：%s" % cover_raw,
                      elapsed=time.time() - started)
            return
        out_raw = (params.get("epub_replace_out_dir") or "").strip()
        tm.log("=" * 64)
        tm.log("EPUB 替换封面/关键字：%d 个源文件；封面=%s；输出=%s" % (
            len(sources), cover_raw or "不替换", out_raw or "源目录 _modified.epub"))
        tm.log("=" * 64)
        compiled, _rules_count = textreplace.build_rules(params, tm.log)
        if not compiled and not cover_raw:
            tm.log("[警告] 未启用任何替换规则且未指定新封面：仅重新打包生成副本")
        total = len(sources)
        success = failed = total_replaced = 0
        last_dir = out_raw
        for idx, src in enumerate(sources, 1):
            if tm.stopped():
                tm.finish("stopped", done=success, failed=failed, replaced=total_replaced,
                          elapsed=time.time() - started,
                          message="已在第 %d/%d 个文件前停止" % (idx, total))
                return
            tm.progress(idx - 1, total, src.name)
            tm.log("[%d/%d] 正在处理：%s" % (idx, total, src.name))
            if out_raw:
                out_dir = Path(out_raw)
                out_dir.mkdir(parents=True, exist_ok=True)
                dest = out_dir / src.name
                if os.path.abspath(str(dest)) == os.path.abspath(str(src)):
                    dest = out_dir / (src.stem + "_modified" + src.suffix)
            else:
                out_dir = src.parent
                dest = out_dir / (src.stem + "_modified" + src.suffix)
            if not last_dir:
                last_dir = str(out_dir)
            try:
                stats = epubtools.replace_epub(
                    src, dest, cover_raw or None, compiled, WORK_DIR, log=tm.log)
                success += 1
                total_replaced += stats["replaced"]
                tm.status["done"] = success
                tm.status["replaced"] = total_replaced
                tm.add_result({"book": dest.name, "replaced": stats["replaced"],
                               "size": stats["size"], "state": "ok"})
            except Exception as e:
                failed += 1
                tm.status["failed"] = failed
                tm.log("[%d/%d] 失败：%s（%s）" % (idx, total, src.name, e))
                cfg_mod.logger.exception("EPUB 替换失败: %s", src)
                tm.add_result({"book": src.name, "replaced": 0, "size": 0, "state": "failed"})
            tm.progress(idx, total)
        tm.finish("done", done=success, failed=failed, replaced=total_replaced,
                  elapsed=time.time() - started, dir=last_dir,
                  message="成功处理 %d/%d 个 EPUB，共替换 %d 处%s" % (
                      success, total, total_replaced,
                      "；失败 %d 个" % failed if failed else ""))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e, elapsed=time.time() - started)
        cfg_mod.logger.error("EPUB 替换任务异常: %s\n%s", e, traceback.format_exc())


def run_img2book(tm, cfg, params):
    """图片转 EPUB/PDF（移植自 py/book/图片整合epub.py）。"""
    started = time.time()
    try:
        raw = (params.get("img2book_dir") or "").strip()
        if not raw:
            tm.finish("error", message="请先填写图片根目录", elapsed=time.time() - started)
            return
        root = Path(raw)
        try:
            chapters = epubtools.scan_img2book(root)
        except Exception as e:
            tm.finish("error", message=str(e), elapsed=time.time() - started)
            return
        if not chapters:
            tm.finish("empty", message="目录下没有包含图片的子目录：%s" % root,
                      elapsed=time.time() - started)
            return
        fmt = "pdf" if (params.get("img2book_format") or "epub").lower() == "pdf" else "epub"
        out_raw = (params.get("img2book_out_dir") or "").strip()
        root_abs = root.resolve()
        out_dir = Path(out_raw) if out_raw else (root_abs.parent / (root_abs.name + "_输出"))
        base = (params.get("img2book_name") or "").strip() or root_abs.name
        if base.lower().endswith((".epub", ".pdf")):
            base = Path(base).stem
        base = safe_stem(base)
        groups = epubtools.group_chapters(chapters)
        total_imgs = sum(len(c["images"]) for c in chapters)
        total_bytes = sum(c["size"] for c in chapters)
        tm.log("=" * 64)
        tm.log("图片转 %s：共 %d 章、%d 张图片、%.1f MB" % (
            fmt.upper(), len(chapters), total_imgs, total_bytes / 1024 ** 2))
        tm.log("输出目录：%s；文件名：%s%s" % (
            out_dir, base,
            "（总大小超过 300MB，按章节拆为 %d 个文件）" % len(groups) if len(groups) > 1 else ""))
        tm.log("=" * 64)
        out_dir.mkdir(parents=True, exist_ok=True)
        total = len(groups)
        done = failed = 0
        for gi, group in enumerate(groups, 1):
            if tm.stopped():
                tm.finish("stopped", done=done, failed=failed,
                          elapsed=time.time() - started, dir=str(out_dir),
                          message="已在第 %d/%d 个文件前停止" % (gi, total))
                return
            tm.progress(gi - 1, total, group[0]["name"])
            try:
                res = epubtools.build_img2book_group(
                    group, out_dir, base, gi, total, fmt, WORK_DIR, log=tm.log)
                done += 1
                tm.status["done"] = done
                tm.add_result(res)
            except Exception as e:
                failed += 1
                tm.status["failed"] = failed
                tm.log("[%d/%d] 失败：%s" % (gi, total, e))
                cfg_mod.logger.exception("图片转 %s 失败", fmt.upper())
                tm.add_result({"book": "%s_part%d.%s" % (base, gi, fmt), "chapters": 0,
                               "images": 0, "size": 0, "state": "failed"})
            tm.progress(gi, total)
        tm.finish("done" if done else "error", done=done, failed=failed,
                  elapsed=time.time() - started, dir=str(out_dir),
                  message="生成 %d/%d 个 %s 文件%s，输出：%s" % (
                      done, total, fmt.upper(),
                      "；失败 %d 个" % failed if failed else "", out_dir))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e, elapsed=time.time() - started)
        cfg_mod.logger.error("图片转电子书任务异常: %s\n%s", e, traceback.format_exc())

