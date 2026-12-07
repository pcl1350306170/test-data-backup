# -*- coding: utf-8 -*-
"""任务运行层：单活动任务，后台线程执行，前端轮询 status。

工作线程只写状态字典，不碰 HTTP；前端 GET /api/task/status 拉 logs / results / 进度。
"""
import shutil
import threading
import time
import traceback
from pathlib import Path

from . import config as cfg_mod
from . import decode, images, textproc, usage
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
        return {"state": "idle", "idx": 0, "total": 0, "percent": 0,
                "current": "", "logs": [], "results": [],
                "done": 0, "failed": 0, "removed": 0, "elapsed": 0.0, "message": ""}

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, target, *args):
        with self._lock:
            if self.is_running():
                raise RuntimeError("已有任务正在运行，请等待完成或先停止。")
            self.status = self._idle()
            self.status["state"] = "running"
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
            "state": st["state"], "idx": st["idx"], "total": st["total"],
            "percent": st["percent"], "current": st["current"],
            "logs": list(st["logs"]), "results": list(st["results"]),
            "done": st["done"], "failed": st["failed"], "removed": st.get("removed", 0),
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
        tm.log("封面     : %s" % (
            ("手选 %d 张按顺序轮换" % len(cover_pick)) if cover_pick
            else ("竖向随机（候选 %d 张）" % len(covers) if covers else "无（不写封面）")))
        tm.log("插图     : 每本 %d 张，来自%s（%d 张）%s" % (
            per_book, "手选池" if illu_pick else "全库",
            len(illu_pick) if illu_pick else len(pool_str),
            "，逐本避开已用" if avoid_in_task else ""))
        if not covers and not cover_pick:
            tm.log("[警告] 没有符合条件的封面图，将不写封面")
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
