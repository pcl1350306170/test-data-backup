# -*- coding: utf-8 -*-
"""任务运行层：单活动任务（批量/精修），后台线程执行，状态供前端轮询。

迁移自旧 GUI 的 queue + 线程模型：工作线程只写状态字典，不碰任何界面；
前端通过 GET /api/task 轮询 logs/progress/state。
"""
import shutil
import threading
import time
from pathlib import Path

from . import engine
from .config import logger


class TaskManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self.status = self._idle()

    @staticmethod
    def _idle():
        return {"state": "idle", "mode": None, "idx": 0, "total": 0,
                "logs": [], "done": 0, "failed": 0, "elapsed": 0.0,
                "dir": "", "message": ""}

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, target, mode, *args):
        """启动任务；已有任务在跑则抛 RuntimeError。target(tm, *args)"""
        with self._lock:
            if self.is_running():
                raise RuntimeError("已有任务正在运行，请等待完成或先停止。")
            self.status = self._idle()
            self.status["state"] = "running"
            self.status["mode"] = mode
            self._stop.clear()
            self._thread = threading.Thread(
                target=target, args=(self, *args), daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self.log("[停止] 已请求停止，当前文件处理完成后结束...")

    def stopped(self):
        return self._stop.is_set()

    # ---- 工作线程调用 ----
    def log(self, s):
        self.status["logs"].append(s)

    def progress(self, idx, total):
        self.status["idx"] = idx
        self.status["total"] = total

    def finish(self, state, **fields):
        self.status.update(fields)
        self.status["state"] = state


def _parse_start(raw):
    """起始序号解析：前导零决定补零宽度（与音频合并工具一致）"""
    raw = raw or "1"
    try:
        start = int(raw)
        if start < 0:
            start, raw = 1, "1"
    except ValueError:
        start, raw = 1, "1"
    width = max(1, len(raw))
    return start, width, raw


def run_batch(tm, cfg):
    """批量主流程：扫描 -> 逐项写标签（备份+原子替换） -> 汇总失败清单"""
    try:
        d = Path(cfg["input_dir"])
        files = engine.list_audio_files(d)
        total = len(files)
        if total == 0:
            tm.finish("empty", message="目录下没有受支持的音频文件:\n%s" % d)
            return

        start, width, raw = _parse_start(cfg["batch_start_num"])
        prefix = cfg["batch_title_prefix"]
        base_meta = engine.build_common_meta(cfg)
        cover_pool, bg_pool, cover_op, bg_op = engine.prepare_image_ops(cfg)

        tm.log("=" * 60)
        tm.log("批量目录: %s（%d 个音频）" % (d, total))
        tm.log("标题前缀: %s | 起始序号: %s | 作者: %s | 专辑: %s | 日期: %s | 备注: %s" % (
            prefix or "（不改）", raw, cfg["batch_artist"] or "（不改）",
            cfg["batch_album"] or "（不改）", cfg["batch_date"] or "（不改）",
            cfg["batch_comment"] or "（不改）"))
        tm.log("封面: %s | 背景图: %s | 同步重命名: %s" % (
            ("随机（头像 %d 张）" % len(cover_pool)) if cover_pool else (cfg["batch_cover_path"] or "（不改）"),
            ("随机（头像 %d 张）" % len(bg_pool)) if bg_pool else (cfg["batch_bg_image_path"] or "（不改）"),
            "开" if cfg["sync_rename"] else "关"))
        tm.log("=" * 60)

        done = failed = 0
        failed_list = []
        start_ts = time.time()
        for idx, path in enumerate(files, start=1):
            if tm.stopped():
                tm.finish("stopped", message="已在第 %d/%d 个文件后停止" % (idx - 1, total),
                          done=done, failed=failed, dir=str(d))
                return
            tm.progress(idx, total)
            meta = dict(base_meta)
            new_title = engine.batch_title_for(prefix, start, width, idx)
            if new_title:
                meta["title"] = new_title
            meta["track"] = "%d/%d" % (idx, total)
            try:
                final, notes = engine.apply_edits(
                    path, meta,
                    engine.random_image_op(cover_pool, cover_op),
                    engine.random_image_op(bg_pool, bg_op),
                    rename_title=new_title if cfg["sync_rename"] else None)
                done += 1
                tm.log("[%d/%d] 完成: %s%s" % (
                    idx, total, final.name,
                    ("  (%s)" % "；".join(notes)) if notes else ""))
                logger.info("批量编辑完成: %s", final)
            except Exception as e:
                failed += 1
                brief = engine._short_err(e)
                failed_list.append((path.name, brief))
                tm.log("      [警告] 失败已跳过: %s\n             原因: %s" % (path.name, brief))
                logger.error("批量编辑失败 %s: %s", path.name, brief)

        elapsed = time.time() - start_ts
        for note in engine.write_fail_list(d, failed_list):
            tm.log(note)
        tm.finish("done", done=done, failed=failed, elapsed=elapsed, dir=str(d))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e)
        logger.exception("批量标签编辑异常")


def run_fine(tm, cfg, items):
    """多文件精修主流程：逐行标题 + 通用字段 -> 写标签（备份+原子替换）"""
    try:
        d = Path(cfg["input_dir"])
        total = len(items)
        base_meta = engine.build_common_meta(cfg, "fine")
        cover_pool, bg_pool, cover_op, bg_op = engine.prepare_image_ops(cfg, "fine")

        tm.log("=" * 60)
        tm.log("多文件精修: %s（%d 个文件）" % (d, total))
        tm.log("作者: %s | 专辑: %s | 日期: %s | 备注: %s" % (
            cfg["fine_artist"] or "（不改）", cfg["fine_album"] or "（不改）",
            cfg["fine_date"] or "（不改）", cfg["fine_comment"] or "（不改）"))
        tm.log("封面: %s | 背景图: %s | 按标题重命名: %s" % (
            ("随机（头像 %d 张）" % len(cover_pool)) if cover_pool else "（不改）",
            ("随机（头像 %d 张）" % len(bg_pool)) if bg_pool else "（不改）",
            "开" if cfg["fine_rename"] else "关"))
        tm.log("=" * 60)

        done = failed = 0
        failed_list = []
        start_ts = time.time()
        for idx, (path, title) in enumerate(items, start=1):
            if tm.stopped():
                tm.finish("stopped", message="已在第 %d/%d 个文件后停止" % (idx - 1, total),
                          done=done, failed=failed, dir=str(d))
                return
            tm.progress(idx, total)
            meta = dict(base_meta)
            meta["title"] = title
            meta["track"] = "%d/%d" % (idx, total)
            try:
                final, notes = engine.apply_edits(
                    Path(path), meta,
                    engine.random_image_op(cover_pool, cover_op),
                    engine.random_image_op(bg_pool, bg_op),
                    rename_title=title if cfg["fine_rename"] else None)
                done += 1
                tm.log("[%d/%d] 完成: %s%s" % (
                    idx, total, final.name,
                    ("  (%s)" % "；".join(notes)) if notes else ""))
                logger.info("精修编辑完成: %s", final)
            except Exception as e:
                failed += 1
                brief = engine._short_err(e)
                failed_list.append((Path(path).name, brief))
                tm.log("      [警告] 失败已跳过: %s\n             原因: %s" % (Path(path).name, brief))
                logger.error("精修编辑失败 %s: %s", Path(path).name, brief)

        elapsed = time.time() - start_ts
        for note in engine.write_fail_list(d, failed_list):
            tm.log(note)
        tm.finish("done", done=done, failed=failed, elapsed=elapsed, dir=str(d))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e)
        logger.exception("多文件精修异常")


def run_manifest(tm, cfg, pairs, rename):
    """JSON 清单套用：逐条按匹配到的条目写标题/作者/专辑等；封面默认不动，
    勾选 manifest_random_cover 后每首从图片库随机一张"""
    try:
        d = Path(cfg["input_dir"])
        total = len(pairs)
        pool = engine.list_avatar_images(cfg["avatar_dir"]) if cfg.get("manifest_random_cover") else []
        tm.log("=" * 60)
        tm.log("JSON 清单套用: %s（%d 个匹配文件）" % (d, total))
        tm.log("按标题重命名: %s | 封面: %s | 背景图: 保持原样" % (
            "开" if rename else "关",
            ("随机（图片库 %d 张）" % len(pool)) if pool else "保持原样"))
        tm.log("=" * 60)

        done = failed = 0
        failed_list = []
        start_ts = time.time()
        for idx, (path, entry, weak) in enumerate(pairs, start=1):
            if tm.stopped():
                tm.finish("stopped", message="已在第 %d/%d 个文件后停止" % (idx - 1, total),
                          done=done, failed=failed, dir=str(d))
                return
            tm.progress(idx, total)
            meta = engine.manifest_meta(entry)
            meta["track"] = "%d/%d" % (idx, total)
            title = meta.get("title", "")
            try:
                final, notes = engine.apply_edits(
                    Path(path), meta, engine.random_image_op(pool), None,
                    rename_title=title if rename else None)
                done += 1
                tag = "（清洗回退匹配）" if weak else ""
                tm.log("[%d/%d] 完成: %s%s%s" % (
                    idx, total, final.name, tag,
                    ("  (%s)" % "；".join(notes)) if notes else ""))
                logger.info("清单套用完成: %s", final)
            except Exception as e:
                failed += 1
                brief = engine._short_err(e)
                failed_list.append((Path(path).name, brief))
                tm.log("      [警告] 失败已跳过: %s\n             原因: %s" % (Path(path).name, brief))
                logger.error("清单套用失败 %s: %s", Path(path).name, brief)

        elapsed = time.time() - start_ts
        for note in engine.write_fail_list(d, failed_list):
            tm.log(note)
        tm.finish("done", done=done, failed=failed, elapsed=elapsed, dir=str(d))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e)
        logger.exception("JSON 清单套用异常")


def _free_path(dst):
    """目标已存在时追加 (1)(2) 序号，避免覆盖暂存文件"""
    if not dst.exists():
        return dst
    i = 1
    while True:
        cand = dst.parent / ("%s(%d)%s" % (dst.stem, i, dst.suffix))
        if not cand.exists():
            return cand
        i += 1


def run_convert(tm, dir_str, files, quality="v0"):
    """WAV 批量转 MP3：逐个转码成功后删除原 wav，失败的保留原件不中断"""
    try:
        d = Path(dir_str)
        total = len(files)
        if total == 0:
            tm.finish("empty", message="目录下没有 .wav 文件:\n%s" % d)
            return
        label = (engine.CONVERT_QUALITY.get(quality) or engine.CONVERT_QUALITY["v0"])[1]
        tm.log("=" * 60)
        tm.log("WAV 转 MP3: %s（%d 个文件）" % (d, total))
        tm.log("码率: %s | 原 wav: 转码成功后删除" % label)
        tm.log("=" * 60)

        done = failed = 0
        failed_list = []
        start_ts = time.time()
        for idx, path in enumerate(files, start=1):
            src = Path(path)
            if tm.stopped():
                tm.finish("stopped", message="已在第 %d/%d 个后停止" % (idx - 1, total),
                          done=done, failed=failed, dir=str(d))
                return
            tm.progress(idx, total)
            try:
                dst, notes = engine.convert_wav_to_mp3(src, quality)
                done += 1
                tm.log("[%d/%d] 完成: %s  (%s)" % (idx, total, dst.name, "；".join(notes)))
                logger.info("WAV 转码完成: %s", dst)
            except Exception as e:
                failed += 1
                brief = engine._short_err(e)
                failed_list.append((src.name, brief))
                tm.log("      [警告] 已跳过（原 wav 保留）: %s\n             原因: %s" % (src.name, brief))
                logger.error("WAV 转码失败 %s: %s", src.name, brief)

        elapsed = time.time() - start_ts
        for note in engine.write_fail_list(d, failed_list):
            tm.log(note)
        tm.finish("done", done=done, failed=failed, elapsed=elapsed, dir=str(d))
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e)
        logger.exception("WAV 转码异常")


def run_restore(tm, plan):
    """从备份还原：先把上次改名产生的文件移入暂存子目录，再把备份原件按原名写回"""
    try:
        d = Path(plan["dir"])
        bak_files = sorted(p for p in Path(plan["backup_dir"]).iterdir() if p.is_file())
        trash = Path(plan["trash_dir"])
        orphans = plan["orphan_names"]
        total = len(bak_files) + len(orphans)
        tm.log("=" * 60)
        tm.log("从备份还原: %s" % d)
        tm.log("备份原件: %d 个 | 待移走的改名文件: %d 个（移入 %s，不删除）" % (
            len(bak_files), len(orphans), trash.name))
        tm.log("=" * 60)

        done = failed = moved = 0
        start_ts = time.time()
        if orphans:
            trash.mkdir(parents=True, exist_ok=True)
        for i, name in enumerate(orphans, start=1):
            if tm.stopped():
                tm.finish("stopped", message="已在处理第 %d/%d 项后停止，尚未写回备份" % (i, total),
                          done=done, failed=failed, dir=str(d))
                return
            tm.progress(i, total)
            src = d / name
            try:
                if src.is_file():
                    shutil.move(str(src), str(_free_path(trash / name)))
                    moved += 1
                    tm.log("[%d/%d] 移入暂存: %s" % (i, total, name))
            except Exception as e:
                failed += 1
                tm.log("      [警告] 移走失败: %s  原因: %s" % (name, engine._short_err(e)))

        for j, bp in enumerate(bak_files, start=1):
            if tm.stopped():
                tm.finish("stopped", message="已在还原第 %d/%d 个后停止" % (j - 1, len(bak_files)),
                          done=done, failed=failed, dir=str(d))
                return
            k = len(orphans) + j
            tm.progress(k, total)
            try:
                shutil.copy2(str(bp), str(d / bp.name))
                done += 1
                tm.log("[%d/%d] 已还原: %s" % (k, total, bp.name))
            except Exception as e:
                failed += 1
                tm.log("      [警告] 还原失败: %s  原因: %s" % (bp.name, engine._short_err(e)))

        elapsed = time.time() - start_ts
        tm.finish("done", done=done, failed=failed, elapsed=elapsed, dir=str(d),
                  message="还原 %d 个，移走改名文件 %d 个" % (done, moved))
        logger.info("从备份还原完成: %s（%d 个）", d, done)
    except Exception as e:
        tm.finish("error", message="任务异常：%s" % e)
        logger.exception("从备份还原异常")