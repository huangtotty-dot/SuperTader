# -*- coding: utf-8 -*-
"""进程级腾讯快照总线 QuoteBus（P2-13, 2026-10-23）。

## 为什么要有它（审计实锤）

腾讯快照曾有 **5 个独立轮询者**各自建 TencentProvider、各自打 qt.gtimg.cn：
`gui._load_quotes_build`（10s）、`main.py` 交易主循环（15s + VWAP 60s 节流）、
`hunter_ma5_alert` 实时 watcher（20s，~172 只）、`stock_hunter hunter_poll`（30min）、
`gui.load_quotes_for`（按需 ≤400 只）。同一只持仓票一分钟被拉 6+ 次，
全仓库无令牌桶/熔断 —— "腾讯限流整日断供"有前科。

GUI 与 main.py 是**不同进程** ⇒ 共享必须走文件层，不是进程内缓存。

## 语义（API 契约，GUI 侧照此接入，不许偏离）

`get_quotes(codes, max_age_sec=8.0)` → `{code: quote_dict}`：

1. 读共享档 `t_io/state/quote_bus.json`（`{code: {"ts": epoch, "q": quote_dict}}`）；
   新鲜（age < max_age_sec）直接命中；
2. 过期/缺失的码：拿跨进程文件锁（`t_io/state/quote_bus.lock`，msvcrt.locking，
   非 Windows 退 O_EXCL）后**再读一次**（别的进程可能刚刷新过），仍缺的才经
   `TencentProvider.snapshot_auction_many`（内部已分块）补齐，merge 写回共享档
   （tmp + os.replace 原子写）；
3. **永不抛异常**：取数失败时过期数据照样返回（stale 兜底），实在没有就缺该 code。

`quote_dict` 口径 = `TencentProvider.snapshot_auction_many` 的每只返回值，
key 为裸 6 位数字码（输入的 `sh600001` / `600001_SH` 等会先归一）。

决策消费者使用 `get_quotes_with_quality`：返回统一 `DataBatch`，逐票区分新鲜、
陈旧兜底与缺失；旧 `get_quotes` 字典接口保留给展示和兼容调用方，两者共用同一取数实现。

## 其它硬约束

- 共享档容量上限 `_MAX_ENTRIES=2000`，超出按 ts 最旧淘汰；文件损坏丢弃重建（fail-open）；
- 进程内 1s memo（`_MEMO`）防同一进程高频连打文件层；
- 本轮**不实现令牌桶**（下次迭代）；`_STATS` + `bus_stats()` 先留观测口。
- ⚠️ 模块顶层**不许** import tencent_provider / facade（它们拖 pandas 链，
  见 `core/market_data/__init__.py` 的冷启动教训）——取数路径函数内惰性 import。
"""
import json
import logging
import math
import os
import threading
import time as _time

log = logging.getLogger("quote_bus")

from core.paths import QUOTE_BUS_FILE, QUOTE_BUS_LOCK_FILE, STATE_DIR as _STATE_DIR

_BUS_FP = QUOTE_BUS_FILE
_LOCK_FP = QUOTE_BUS_LOCK_FILE

# 共享档容量上限；超出按 ts 最旧淘汰。
# 2026-12-07：2000 → 6000。风向标一次要 5394 只（全板块成分），2000 的容量导致
# 刚写进去就被淘汰 ⇒ 下一拍又整批 cache miss + 重新打腾讯，还和别的轮询抢锁。
# 6000 覆盖全 A 常用池；文件约 2.4MB，读取有 1s 进程内 memo，代价可接受。
_MAX_ENTRIES = 6000
_MEMO_TTL_SEC = 1.0          # 进程内 memo：1s 内不重读共享档
_SAVE_MIN_INTERVAL = 2.0     # 共享档写盘节流：最快 2s 一次（py-spy：JSON 编码占 ~6.6% CPU）
_LAST_SAVE = {"ts": 0.0}
_LOCK_TIMEOUT_SEC = 8.0      # 拿锁超时上限；超时 fail-open（宁可重复取数，不许卡死轮询）

_STATS = {"hit": 0, "miss": 0, "fetch": 0}
_MEMO = {"ts": 0.0, "store": None, "sig": None}   # 进程内 1s memo（共享档整份快照 + 文件指纹）
_READ_LOCK = threading.RLock()        # 同进程读盘单飞（memo 过期瞬间多线程不重复 loads 2.4MB）
_SAVE_LOCK = threading.Lock()         # 同进程写盘串行（避免多线程同时 json.dump）

def _file_sig():
    """共享档 (mtime_ns, size) 指纹；不存在/错误 → None。"""
    try:
        st = os.stat(_BUS_FP)
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None

try:
    import msvcrt                       # Windows 跨进程文件锁
except ImportError:                     # pragma: no cover - 非 Windows
    msvcrt = None


def bus_stats() -> dict:
    """观测口（本轮不接令牌桶，先留计数）：{"hit","miss","fetch"} 的拷贝。"""
    return dict(_STATS)


def _norm(code) -> str:
    """归一到裸码（'sh600001' / '600001_SH' / '600001.SH' → '600001'）。"""
    from core.market_data.codec import normalize_code
    return normalize_code(code)


def _load_store_ex():
    """读共享档 → (dict, status)。status ∈ {"ok","missing","corrupt","ioerr"}。

    2026-12-16：
    - 先 `read()` 拿完字节就**关句柄**，再 `json.loads` 解析 —— Windows 上读者句柄会挡住
      写手的 `os.replace`；原写法 `with open() as f: json.load(f)` 在整个解析（2.2MB，
      CPU 争用时几百 ms）期间一直占着句柄，多进程高频读时写手几乎永远换不进去。
    - 区分"读错误(ioerr)"与"文件真的坏了(corrupt)"：ioerr 时调用方**不能**把 {} 当空档
      写回共享档（实测 14:40 共享档被一次读失败从 5401 条覆盖成 6 条）。
    """
    for _i in range(3):
        try:
            with open(_BUS_FP, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            return {}, "missing"
        except Exception:
            _time.sleep(0.02)
            continue
        try:
            d = json.loads(data.decode("utf-8"))
        except Exception:
            return {}, "corrupt"
        return (d if isinstance(d, dict) else {}), ("ok" if isinstance(d, dict) else "corrupt")
    return {}, "ioerr"


def _load_store() -> dict:
    """读共享档；缺失/损坏 ⇒ {}（fail-open，损坏档在下一次 merge 写回时被重建）。"""
    return _load_store_ex()[0]


def _save_store(store: dict) -> None:
    """原子写回（tmp + os.replace，按 pid 分 tmp 名避免并发互踩）；超容量按 ts 最旧淘汰。

    2026-12-16：Windows 下**读者 open() 句柄会挡住 os.replace（PermissionError）**——
    多进程（GUI/main/watcher）高频读共享档时几乎每次替换都撞上：实测 quote_bus.json
    mtime 停在 14:28:11 不动，而 GUI/main 的 `.tmp.<pid>` 一直在更新 ⇒ 共享档恒定陈旧 ⇒
    每个 get_quotes 都 miss ⇒ 每秒 2.2MB json.dump + 腾讯重取 + 抢跨进程锁 ⇒ GIL 雪崩、
    GUI 卡死。对策：读者缩短持柄（见 `_load_store`）+ 这里对 PermissionError 重试至多 3s。
    """
    try:
        if len(store) > _MAX_ENTRIES:
            victims = sorted(store, key=lambda c: float((store.get(c) or {}).get("ts") or 0))
            for c in victims[: len(store) - _MAX_ENTRIES]:
                store.pop(c, None)
        os.makedirs(_STATE_DIR, exist_ok=True)
        tmp = _BUS_FP + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False, separators=(",", ":"))
        deadline = _time.time() + 3.0
        while True:
            try:
                os.replace(tmp, _BUS_FP)
                break
            except PermissionError:
                if _time.time() >= deadline:
                    raise
                _time.sleep(0.02)
    except Exception as e:
        log.debug(f"[QuoteBus] 共享档写回失败（本轮丢弃，下轮重试）: {type(e).__name__}: {str(e)[:100]}")


class _bus_lock:
    """跨进程文件锁（with 用）。Windows=msvcrt.locking 锁 1 字节；非 Windows=O_EXCL 创建。

    **fail-open**：超时/异常拿不到锁也放行 —— 后果顶多是一次重复取数，
    而拿不到锁就卡死 20s 轮询才是不可接受的。
    """

    def __init__(self):
        self._fh = None
        self._excl_fd = None

    def __enter__(self):
        try:
            os.makedirs(_STATE_DIR, exist_ok=True)
            deadline = _time.time() + _LOCK_TIMEOUT_SEC
            if msvcrt is not None:
                self._fh = open(_LOCK_FP, "a+b")
                while True:
                    try:
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if _time.time() >= deadline:
                            log.debug("[QuoteBus] 拿锁超时（fail-open 放行）")
                            break
                        _time.sleep(0.05)
            else:                                   # pragma: no cover - 非 Windows
                excl = _LOCK_FP + ".excl"
                while True:
                    try:
                        self._excl_fd = os.open(excl, os.O_CREAT | os.O_EXCL | os.O_RDWR)
                        break
                    except FileExistsError:
                        if _time.time() >= deadline:
                            break
                        _time.sleep(0.05)
        except Exception as e:
            log.debug(f"[QuoteBus] 锁初始化异常（fail-open 放行）: {type(e).__name__}: {str(e)[:80]}")
        return self

    def __exit__(self, *exc):
        try:
            if self._fh is not None:
                try:
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception:
                    pass
                try:
                    self._fh.close()
                except Exception:
                    pass
            if self._excl_fd is not None:           # pragma: no cover - 非 Windows
                try:
                    os.close(self._excl_fd)
                except Exception:
                    pass
                try:
                    os.remove(_LOCK_FP + ".excl")
                except Exception:
                    pass
        except Exception:
            pass
        return False


def _read_store() -> dict:
    """共享档 + 进程内 memo + 文件指纹复用（2026-12-17 卡顿优化）。

    原实现 memo 只保 1s，过期后**每个线程各自** json.loads 2.4MB 共享档（GUI 日志现场：
    多线程同时卡在 `quote_bus._load_store_ex`），CPU/GIL 雪崩。现在：
      · 过期先 stat 文件指纹；文件没变（mtime_ns+size 相同）⇒ 直接续期复用已解析 dict，
        零 JSON 解析；
      · 真的变了才重读，且同进程单飞（`_READ_LOCK`），只解析一次。
    """
    now = _time.time()
    if _MEMO["store"] is not None and now - float(_MEMO["ts"] or 0) < _MEMO_TTL_SEC:
        return _MEMO["store"]
    sig = _file_sig()
    if _MEMO["store"] is not None and sig is not None and _MEMO.get("sig") == sig:
        _MEMO["ts"] = now
        return _MEMO["store"]
    with _READ_LOCK:
        now = _time.time()
        if _MEMO["store"] is not None and now - float(_MEMO["ts"] or 0) < _MEMO_TTL_SEC:
            return _MEMO["store"]
        sig2 = _file_sig()
        if _MEMO["store"] is not None and sig2 is not None and _MEMO.get("sig") == sig2:
            _MEMO["ts"] = now
            return _MEMO["store"]
        store = _load_store()
        _MEMO.update({"ts": _time.time(), "store": store, "sig": _file_sig()})
        return store


def peek_quotes(codes, max_age_sec: float = None) -> dict:
    """**只读共享档**的 `{code: quote}`；与 `get_quotes` 的唯一差别：**永不触发网络**。

    给"顺手算个派生值"的展示层用（2026-11-13：`gui._ma5_streak` 拿实时价当当日那根）——
    宁可这个码拿不到，也不许为了一列徽标去打腾讯。`max_age_sec=None` ⇒ 不限新鲜度。
    """
    try:
        want = []
        for c in (codes or []):
            b = _norm(c)
            if b and b not in want:
                want.append(b)
        if not want:
            return {}
        store = _read_store()
        now = _time.time()
        out = {}
        for c in want:
            ent = store.get(c) or {}
            q = ent.get("q")
            if not isinstance(q, dict) or not q:
                continue
            if max_age_sec is not None and (now - float(ent.get("ts") or 0)) > float(max_age_sec):
                continue
            out[c] = q
        return out
    except Exception:
        return {}


def _fetch(codes: list) -> dict:
    """经 TencentProvider.snapshot_auction_many 补齐（其内部已分块）。异常 ⇒ {}（不抛）。

    惰性 import：模块顶层拉 tencent_provider 会连带 pandas 链（见 __init__.py 教训）。
    """
    _STATS["fetch"] += len(codes)                   # 记**网络请求企图**（无论成败）
    try:
        from core.market_data.tencent_provider import TencentProvider
        return TencentProvider().snapshot_auction_many(list(codes)) or {}
    except Exception as e:
        log.warning(f"[QuoteBus] 腾讯取数失败（stale 兜底）: {type(e).__name__}: {str(e)[:120]}")
        return {}


def get_market_snapshot(codes, chunk_size: int = 600) -> dict:
    """**全市场统计专用**：分块直取腾讯快照，**不读写共享档**。

    用途：多日分时的「A股平均股价」要按分钟统计 5000+ 只的均价/总成交额。
    走 `get_quotes` 会把 5000 条塞进共享档（上限 2000）⇒ 挤掉 GUI/建仓表的热缓存、
    每拍整份写盘放大。这里只取数不落档；行情源仍在 bus 本体（铁律③合法位置）。
    异常 ⇒ {}（不抛）。
    """
    try:
        from core.market_data.tencent_provider import TencentProvider
        return TencentProvider().snapshot_auction_many(list(codes), chunk_size=int(chunk_size)) or {}
    except Exception as e:
        log.warning(f"[QuoteBus] 全市场快照取数失败: {type(e).__name__}: {str(e)[:120]}")
        return {}


def _get_quotes_impl(codes, max_age_sec: float = 8.0):
    """旧字典接口与质量接口共用的唯一取数实现，避免两套缓存／网络语义。"""
    try:
        max_age = float(max_age_sec if max_age_sec is not None else 8.0)
    except Exception:
        max_age = 8.0
    want, observed_ts, fetch_attempted = [], {}, set()
    store_status, degraded = "shared_or_memo", False
    try:
        for c in (codes or []):
            b = _norm(c)
            if b and b not in want:
                want.append(b)
        if not want:
            return {}, want, observed_ts, fetch_attempted, {
                "max_age_sec": max_age, "store_status": store_status, "degraded": degraded}
        now = _time.time()
        store = _read_store()
        out, todo = {}, []
        for c in want:
            ent = store.get(c) or {}
            q = ent.get("q")
            if isinstance(q, dict) and q and now - float(ent.get("ts") or 0) < max_age:
                out[c] = q
                observed_ts[c] = ent.get("ts")
                _STATS["hit"] += 1
            else:
                todo.append(c)
                _STATS["miss"] += 1
        if todo:
            with _bus_lock():
                # 拿锁后**再读一次**共享档（绕过 memo）：别的进程可能刚刷新过
                store2, _st2 = _load_store_ex()
                store_status = _st2
                # 2026-12-16：读错误不能当空档写回！实测 14:40 共享档被某次读失败从 5401 条
                # 覆盖成 6 条（随后全市场恒 miss）。ioerr ⇒ 多试几次；仍 ioerr 则本次**不写回**
                # （只返回 fetched 结果），宁可不落盘也不覆盖大档。corrupt/missing 允许重建。
                for _k in range(5):
                    if _st2 != "ioerr":
                        break
                    _time.sleep(0.03)
                    store2, _st2 = _load_store_ex()
                store_status = _st2
                _can_save = (_st2 != "ioerr")
                still = []
                for c in todo:
                    ent = store2.get(c) or {}
                    q = ent.get("q")
                    if isinstance(q, dict) and q and now - float(ent.get("ts") or 0) < max_age:
                        out[c] = q
                        observed_ts[c] = ent.get("ts")
                    else:
                        still.append(c)
                if still:
                    fetch_attempted.update(still)
                    fetched = _fetch(still)
                    ts_now = _time.time()
                    for c, q in (fetched or {}).items():
                        b = _norm(c)
                        if b and isinstance(q, dict) and q:
                            store2[b] = {"ts": ts_now, "q": q}
                            out.setdefault(b, q)
                            observed_ts[b] = ts_now
                    # 2026-12-02：写盘节流。每次 get_quotes 命中 miss 都会整份 json.dump
                    # （几千条快照），py-spy 里 `_iterencode` 占 6.6% CPU；2s 内只落一次，
                    # 进程内 memo 仍立即更新（同进程读到的就是最新值），跨进程最多晚 2s。
                    # 只对**大档**节流：小档编码很便宜，且单测/跨进程用例依赖"立即落盘"；
                    # 生产全池几千条时编码才是热点（py-spy `_iterencode` 6.6%）。
                    _saved = False
                    _now_save = _time.time()
                    if _can_save:
                        with _SAVE_LOCK:
                            _now_save = _time.time()
                            if (len(store2) <= 500 or len(store2) > _MAX_ENTRIES
                                    or _now_save - float(_LAST_SAVE.get("ts") or 0.0) >= _SAVE_MIN_INTERVAL):
                                _LAST_SAVE["ts"] = _now_save
                                _save_store(store2)
                                _saved = True
                        _MEMO["ts"], _MEMO["store"] = _now_save, store2
                        _MEMO["sig"] = _file_sig() if _saved else None
                # stale 兜底：取数失败/部分失败时，过期数据照样返回
                for c in todo:
                    if c not in out:
                        ent = store2.get(c) or {}
                        q = ent.get("q")
                        if isinstance(q, dict) and q:
                            out[c] = q
                            observed_ts[c] = ent.get("ts")
        return out, want, observed_ts, fetch_attempted, {
            "max_age_sec": max_age, "store_status": store_status, "degraded": degraded}
    except Exception as e:
        degraded = True
        log.warning(f"[QuoteBus] get_quotes 异常（不抛，尽力 stale 兜底）: {type(e).__name__}: {str(e)[:120]}")
        try:                                        # 最后兜底：共享档里有什么给什么（含过期）
            store = _load_store()
            out = {}
            for c in (codes or []):
                b = _norm(c)
                ent = store.get(b) or {}
                q = ent.get("q")
                if isinstance(q, dict) and q:
                    out[b] = q
                    observed_ts[b] = ent.get("ts")
                    if b and b not in want:
                        want.append(b)
            return out, want, observed_ts, fetch_attempted, {
                "max_age_sec": max_age, "store_status": "fallback", "degraded": degraded}
        except Exception:
            return {}, want, observed_ts, fetch_attempted, {
                "max_age_sec": max_age, "store_status": "fallback_failed", "degraded": True}


def get_quotes(codes, max_age_sec: float = 8.0) -> dict:
    """旧字典接口（展示与兼容调用方）；决策消费应改用质量接口。"""
    try:
        return _get_quotes_impl(codes, max_age_sec)[0]
    except Exception:
        return {}


def get_quotes_with_quality(codes, max_age_sec: float = 8.0):
    """返回 ``DataBatch``：新鲜值、陈旧兜底、缺失和取数失败逐票可辨。

    与旧接口共用同一次读取，绝不额外打网络。``values`` 为保持兜底语义可包含陈旧值，
    但这些分区带 ``stale`` 异常，不会进入生产健康分区；调用方须用统一隔离裁决器。
    """
    from core.data_kernel.batch import BATCH_PARTITION, DataBatch
    from core.data_kernel.contracts import NAReason, PartitionIssue

    out, want, observed, attempted, meta = _get_quotes_impl(codes, max_age_sec)
    now = _time.time()
    max_age = float(meta.get("max_age_sec", 8.0))
    issues, partition_quality = [], {}
    unexpected = sorted(set(out) - set(want))
    if unexpected:
        issues.append(PartitionIssue(
            partition=BATCH_PARTITION, reason=NAReason.INVALID_SCHEMA,
            detail="unexpected_quote_partitions:" + ",".join(unexpected), source="tencent"))
    if meta.get("degraded"):
        issues.append(PartitionIssue(
            partition=BATCH_PARTITION, reason=NAReason.INTERNAL_ERROR,
            detail="quote_bus_internal_fallback", source="tencent", retryable=True))
    values = {c: out[c] for c in want if c in out}
    for c in want:
        if c not in values:
            attempted_fetch = c in attempted
            issues.append(PartitionIssue(
                partition=c,
                reason=NAReason.SOURCE_UNAVAILABLE if attempted_fetch else NAReason.MISSING_PARTITION,
                detail="fetch_returned_no_quote" if attempted_fetch else "no_cached_quote",
                source="tencent", retryable=True))
            partition_quality[c] = {"state": "missing", "age_sec": None, "observed_ts": None}
            continue
        try:
            ts = float(observed.get(c))
            raw_age = now - ts
            if not math.isfinite(ts) or not math.isfinite(raw_age):
                raise ValueError("non_finite_quote_timestamp")
        except (TypeError, ValueError, OverflowError):
            issues.append(PartitionIssue(
                partition=c, reason=NAReason.INVALID_SCHEMA,
                detail="quote_timestamp_invalid", source="tencent"))
            partition_quality[c] = {"state": "invalid", "age_sec": None, "observed_ts": None}
            continue
        age = max(0.0, raw_age)
        fresh = raw_age < max_age
        if not fresh:
            issues.append(PartitionIssue(
                partition=c, reason=NAReason.STALE,
                detail=f"quote_age_sec={age:.3f};max_age_sec={max_age}",
                source="tencent", retryable=True))
        partition_quality[c] = {
            "state": "fresh" if fresh else "stale",
            "age_sec": round(age, 3), "observed_ts": ts,
        }
    metadata = dict(meta)
    if not math.isfinite(max_age):
        metadata["max_age_sec"] = str(max_age)
    metadata["partitions"] = partition_quality
    return DataBatch(dataset_id="market.quote.realtime", requested=tuple(want),
                     values=values, source="tencent", issues=tuple(issues),
                     metadata=metadata)
