# -*- coding: utf-8 -*-
"""操作系统级跨进程文件锁（fail-closed 专用，2026-12-22 返修）。

- Windows：`msvcrt.locking(fd, LK_NBLCK, 1)`（与 QuoteBus 同思路，但这里不回退 fail-open）。
- 其他平台：`fcntl.flock(fd, LOCK_EX | LOCK_NB)`。
- 锁文件本身常驻不删除（避免 unlink/重建 inode 竞态）；进程崩溃由操作系统自动释放内核锁。
- 同一进程内再按路径加 threading.Lock，串行同类线程；超时拿不到即返回 False。

调用方必须 fail-closed：`if not lock.acquire(): 拒绝执行`。
"""
from __future__ import annotations

import os
import threading
import time

try:  # pragma: no cover - 平台相关
    import msvcrt  # type: ignore
except Exception:  # pragma: no cover
    msvcrt = None
try:  # pragma: no cover - 平台相关
    import fcntl  # type: ignore
except Exception:  # pragma: no cover
    fcntl = None

_THREAD_LOCKS: dict = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(path: str) -> threading.Lock:
    key = os.path.abspath(path)
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.Lock())


class OSFileLock:
    """非阻塞/限时获取 OS 级排他锁；release 幂等。"""

    def __init__(self, path, timeout: float = 0.0, poll: float = 0.02):
        self.path = os.path.abspath(str(path))
        self.timeout = float(timeout)
        self.poll = float(poll)
        self._fh = None
        self._tlock = None
        self._locked = False

    def acquire(self, timeout: float | None = None) -> bool:
        if self._locked:
            return True
        tmo = self.timeout if timeout is None else float(timeout)
        deadline = time.time() + max(0.0, tmo)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tlock = _thread_lock_for(self.path)
        rem = max(0.0, deadline - time.time())
        if not tlock.acquire(timeout=rem):
            return False
        fh = None
        try:
            fh = open(self.path, "a+b")
            try:
                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"\0")
                    fh.flush()
            except Exception:
                pass
            while True:
                try:
                    fh.seek(0)
                    if msvcrt is not None:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    elif fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    else:
                        raise OSError("no OS file lock primitive available")
                    self._fh = fh
                    self._tlock = tlock
                    self._locked = True
                    return True
                except (OSError, BlockingIOError):
                    if time.time() >= deadline:
                        try:
                            fh.close()
                        except Exception:
                            pass
                        tlock.release()
                        return False
                    time.sleep(self.poll)
        except Exception:
            try:
                if fh is not None:
                    fh.close()
            except Exception:
                pass
            try:
                tlock.release()
            except Exception:
                pass
            return False

    def release(self) -> None:
        if not self._locked:
            return
        try:
            if self._fh is not None:
                try:
                    self._fh.seek(0)
                    if msvcrt is not None:
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                    elif fcntl is not None:
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
                try:
                    self._fh.close()
                except Exception:
                    pass
        finally:
            self._fh = None
            if self._tlock is not None:
                try:
                    self._tlock.release()
                except Exception:
                    pass
                self._tlock = None
            self._locked = False

    def __enter__(self):
        if not self.acquire():
            raise TimeoutError(f"os_file_lock_timeout:{self.path}")
        return self

    def __exit__(self, *exc):
        self.release()
