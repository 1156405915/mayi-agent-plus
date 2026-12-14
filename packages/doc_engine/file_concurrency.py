"""跨线程/跨进程文件并发安全原语：提供路径级可重入互斥锁、原子文本替换写入及标准化 full.md 页槽无损合并。"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Iterator

_META_LOCK = threading.Lock()
_INPROC_LOCKS: dict[str, threading.RLock] = {}


def _canonical_key(path: Path) -> str:
    """将目标路径标准化为大小写不敏感（Windows）的唯一锁键。"""
    resolved = str(path.resolve())
    return resolved.lower() if sys.platform == "win32" else resolved


def _get_inproc_lock(path: Path) -> threading.RLock:
    """获取进程内针对同一目标路径的可重入线程锁，保证常驻守护进程多线程并发先在进程内有序排队。"""
    key = _canonical_key(path)
    with _META_LOCK:
        lock = _INPROC_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _INPROC_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def exclusive_file_lock(target_path: Path, timeout_sec: float = 30.0) -> Iterator[None]:
    """
    跨线程 + 跨进程独占文件锁（基于同目录旁路 `.lock` 锁文件）：
    1. 先获取进程内 `threading.RLock`，避免同一进程多线程争抢操作系统文件句柄锁；
    2. 再通过 Windows `msvcrt.locking`（或 POSIX `fcntl.flock`）锁定旁路锁文件首字节，
       确保常驻守护进程子代理线程与外部 `run_python` 子进程同时写同一文件时严格互斥。
    """
    target_path = Path(target_path).resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(_canonical_key(target_path).encode("utf-8")).hexdigest()[:10]
    lock_file = target_path.parent / f".{target_path.name}.{digest}.lock"

    inproc_lock = _get_inproc_lock(target_path)
    with inproc_lock:
        fh = open(lock_file, "a+b")
        locked_os = False
        try:
            deadline = time.monotonic() + max(0.5, timeout_sec)
            if sys.platform == "win32":
                import msvcrt

                # 确保锁文件至少有 1 个字节可供字节区间加锁
                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"0")
                    fh.flush()
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked_os = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"等待文件跨进程排他锁超时 ({timeout_sec}s): {target_path}")
                        time.sleep(0.02)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked_os = True
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"等待文件跨进程排他锁超时 ({timeout_sec}s): {target_path}")
                        time.sleep(0.02)

            yield
        finally:
            if locked_os:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass


def atomic_write_text(target_path: Path, content: str, encoding: str = "utf-8") -> None:
    """
    通过“同目录唯一临时文件 + `os.replace` 原子替换”写入文本文件：
    杜绝并发读取方读到写了一半的残缺 JSON/Markdown，并内置 Windows 杀毒扫描短暂占用重试。
    """
    target_path = Path(target_path).resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
    tmp_path = target_path.parent / tmp_name

    try:
        tmp_path.write_text(content, encoding=encoding)
        last_err: OSError | None = None
        for attempt in range(5):
            try:
                os.replace(tmp_path, target_path)
                return
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.02 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def patch_parsed_markdown_pages(md_path: Path, page_replacements: dict[int, str]) -> bool:
    """
    在排他文件锁保护下，重新读取最新的 `full.md` 并合并更新指定的物理页槽位（`<!-- page: N -->`），最后原子落盘。
    将耗时的 OCR 或多模态 VLM 推理留在锁外并行执行，锁内仅做毫秒级内存合并，彻底根除并发子代理回写互相覆盖（Lost Update）。
    """
    if not page_replacements:
        return False
    md_path = Path(md_path).resolve()
    with exclusive_file_lock(md_path):
        if not md_path.is_file():
            return False
        md_text = md_path.read_text(encoding="utf-8", errors="replace")
        changed = False
        for pno, replacement_block in sorted(page_replacements.items()):
            pattern = re.compile(
                rf"(<!-- page: {int(pno)} -->\n).*?(?=\n\n<!-- page: \d+ -->|\Z)",
                flags=re.DOTALL,
            )
            if pattern.search(md_text):
                md_text = pattern.sub(lambda _m, rep=replacement_block: rep, md_text, count=1)
                changed = True
        if changed:
            atomic_write_text(md_path, md_text, encoding="utf-8")
        return changed
