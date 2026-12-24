# -*- coding: utf-8 -*-
"""大文件内容哈希的磁盘索引；不是数据真源，也不降低变化检测能力。

只有显式标记为 bulk 的静态缓存可使用本索引。每个条目以规范化方式、路径、
size、mtime_ns 定位；控制文件、策略输入和未知规范化函数始终全量读取。
命中索引不省略 stat；索引不可读时自动全量重算，绝不把索引当作可用性门禁。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import uuid

from .contracts import canonical_json

SCHEMA = 1
_BULK_PREFIXES = (
    "t_io/cache/daily_kline/",
    "t_io/cache/tushare_mins/",
    "t_io/cache/fundamental/eastmoney_yjbb/",
    "t_io/tdx/",
)


def is_bulk_cache_path(rel: str, normalization=None) -> bool:
    """仅原始大文件可复用；带语义归一化的输入必须每次完整读取。"""
    rel = str(rel).replace("\\", "/")
    return normalization is None and any(rel.startswith(p) for p in _BULK_PREFIXES)


def _stat_signature(fp: Path) -> dict:
    st = fp.stat()
    return {"size_bytes": int(st.st_size), "mtime_ns": int(st.st_mtime_ns),
            "ctime_ns": int(st.st_ctime_ns)}


class FileHashIndex:
    """按 stat 复用已完成的内容哈希；任何不确定情况都重新读取文件。"""

    def __init__(self, root: Path, cache_path: Path | None = None):
        self.root = Path(root).resolve()
        self.cache_path = Path(cache_path) if cache_path else (
            self.root / "t_io" / "data_control" / "fingerprint_cache" / "eod_inputs.json")
        self._lock = threading.Lock()
        self._entries: dict[str, dict] = {}
        self._dirty = False
        self.cache_status = "empty"
        self.stats = {"files": 0, "hits": 0, "rehashed": 0,
                      "unstable": 0, "write_error": None}
        self._load()

    def _load(self) -> None:
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            entries = payload.get("entries") if isinstance(payload, dict) else None
            if payload.get("schema") != SCHEMA or not isinstance(entries, dict):
                self.cache_status = "rebuilt"
                return
            # 单条损坏只影响自己；绝不让整个 EOD 因性能索引损坏而不可运行。
            self._entries = {str(k): dict(v) for k, v in entries.items()
                             if isinstance(k, str) and isinstance(v, dict)}
            self.cache_status = "loaded" if self._entries else "empty"
        except FileNotFoundError:
            self.cache_status = "empty"
        except (OSError, ValueError, TypeError):
            self.cache_status = "rebuilt"
            self._entries = {}

    def hash_file(self, fp: Path, rel: str) -> tuple[str, dict]:
        from .contracts import sha256_file
        self.stats["files"] += 1
        before = _stat_signature(fp)
        cached = self._entries.get(rel, {})
        if all(cached.get(k) == v for k, v in before.items()) and \
                isinstance(cached.get("sha256"), str) and len(cached["sha256"]) == 64:
            self.stats["hits"] += 1
            return cached["sha256"], dict(before)
        digest = sha256_file(fp)
        after = _stat_signature(fp)
        self.stats["rehashed"] += 1
        if before != after:
            # 读写之间文件变化：本版本不能使用这个摘要，更不能缓存它。
            self._entries.pop(rel, None)
            self.stats["unstable"] += 1
            self._dirty = True
            raise RuntimeError(f"fingerprint_input_changed_during_hash:{rel}")
        self._entries[rel] = {**after, "sha256": digest}
        self._dirty = True
        return digest, dict(after)

    def flush(self, valid_paths=()) -> None:
        """原子落盘并回收已删除文件；索引写失败不阻断真实输入指纹。"""
        with self._lock:
            if not self._dirty:
                return
            valid = set(valid_paths)
            self._entries = {k: v for k, v in self._entries.items() if k in valid}
            payload = {"schema": SCHEMA, "entries": self._entries}
            tmp = self.cache_path.with_name(
                f".{self.cache_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                with tmp.open("w", encoding="utf-8", newline="\n") as f:
                    f.write(canonical_json(payload))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.cache_path)
                self._dirty = False
            except OSError as exc:
                # 审计里必须看到性能索引不可用；输入内容仍然来自真实文件。
                self.stats["write_error"] = f"{type(exc).__name__}:{str(exc)[:160]}"
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
