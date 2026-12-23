# -*- coding: utf-8 -*-
"""OSC 卖侧 A/B/C 影子日检 · 构建器（只读账本/行情，只写 validation 目录）。

预注册：`doc/review/复盘清单.md` §10.6（V3.9，2026-12-07 起）。
本模块被两处调用：
  * `execution/auto/oversold_gap_confirm/hooks.py` —— 策略进程内 14:59 每日自动刷新；
  * `scripts/shadow_osc_exit.py` —— 手工 CLI / 复盘补算。

三臂：
  A = 现行真实结局（pop_sell / sl5_deep / horizon_expired / open）
  B = D+1 09:31 挂目标价限价、14:50 撤单；目标价 = layered_exit_params(持仓 temp)；
      09:30–10:00 用 S0 探测 60s 最高价，10:00 后用本地 5 分钟缓存，取不到标 `pending_5min`
  C = D+1 10:00 无条件全部卖出（反事实），价格用探测 `px_10am_ref`；缺失记 `px_na`

安全边界：只读 `t_io/state/weak_strong_book/*`、`t_io/cache/daily_kline`、
`t_io/cache/tushare_mins`、`t_io/index_regime/composite_temp.json`；
只写 `t_io/validation/osc_exit_high/shadow/`；不调用 gateway、不下单、不改账本。
"""
from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOW_START = "2026-12-07"
COST = 0.0006908
TICK = 0.01
POP_TARGET = {"cold": 0.02, "mid": 0.03, "hot": 0.05}

# ── 2026-12-23 工作包 C：卖侧研究版本冻结／分版 ──────────────────────────────
# 旧 shadow/ 历史（2026-12-07~12-23）是 legacy Tcombo 分层目标 +2%/+3%/+5%；
# 旧 preplace_probe 是固定 +3% S0 探测；当前生产自 2026-12-21 起三档 pop 统一 -0.5%。
# 严禁把 legacy/current/unknown 混入同一 arms；所有新产物必须带版本与参数快照。
SCHEMA_VERSION = 2
LEGACY_VERSION = "legacy_tcombo_pop_v1"
PREPLACE_VERSION = "preplace_s0_fixed_3pct_v1"
CURRENT_VERSION = "prod_tcombo_pop_minus_0p5_20261220"
CURRENT_START = "2026-12-21"
CURRENT_POP_TARGET_PCT = -0.005
KNOWN_VERSIONS = (LEGACY_VERSION, CURRENT_VERSION)

CURRENT_RULE_PARAMS = {
    "tcombo": True,
    "pop_target_weak": -0.005,
    "pop_target_mid": -0.005,
    "pop_target_hot": -0.005,
    "pop_target_pct_fallback": 0.03,
    "hold_days_weak": 3,
    "hold_days_mid": 5,
    "hold_days_hot": 5,
    "stop_pct_weak": 0.03,
    "stop_pct_mid": 0.05,
    "stop_pct_hot": 0.05,
    "stop_deep_dev20": -0.07,
    "stop_universal_weak": True,
    "stop_universal_mid": False,
    "stop_universal_hot": False,
    "morning_sell_time_hhmm": 1000,
    "exit_cost": COST,
}
LEGACY_RULE_PARAMS = {
    "tcombo": True,
    "pop_target_weak": 0.02,
    "pop_target_mid": 0.03,
    "pop_target_hot": 0.05,
    "pop_target_pct_fallback": 0.03,
    "hold_days_weak": 3,
    "hold_days_mid": 5,
    "hold_days_hot": 5,
    "stop_pct_weak": 0.03,
    "stop_pct_mid": 0.05,
    "stop_pct_hot": 0.05,
    "stop_deep_dev20": -0.07,
    "stop_universal_weak": True,
    "stop_universal_mid": False,
    "stop_universal_hot": False,
    "morning_sell_time_hhmm": 1000,
    "exit_cost": COST,
}
RULE_PARAMS_BY_VERSION = {
    LEGACY_VERSION: LEGACY_RULE_PARAMS,
    CURRENT_VERSION: CURRENT_RULE_PARAMS,
}
ARM_RULE_VERSIONS = {
    LEGACY_VERSION: {"a": "actual_production_outcome_by_sell_record",
                     "b": LEGACY_VERSION,
                     "c": "fixed_d1_1000_unconditional_v1"},
    CURRENT_VERSION: {"a": "actual_production_outcome_by_sell_record",
                      "b": CURRENT_VERSION,
                      "c": "fixed_d1_1000_unconditional_v1"},
}


def _book_dir(root):
    return os.path.join(root, "t_io", "state", "weak_strong_book")


def _daily_dir(root):
    return os.path.join(root, "t_io", "cache", "daily_kline")


def _mins_dir(root):
    return os.path.join(root, "t_io", "cache", "tushare_mins")


def _comp_path(root):
    return os.path.join(root, "t_io", "index_regime", "composite_temp.json")


def _shadow_dir(root):
    return os.path.join(root, "t_io", "validation", "osc_exit_high", "shadow")


def layered(temp):
    """与生产 `executor.layered_exit_params` 同档：≤40 +2% / >60 +5% / 其余 +3%。"""
    if temp is not None:
        try:
            t = float(temp)
        except (TypeError, ValueError):
            t = None
        if t is not None:
            if t <= 40:
                return POP_TARGET["cold"]
            if t > 60:
                return POP_TARGET["hot"]
    return POP_TARGET["mid"]


def _sha256_file(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def _osc_exit_base(root):
    return os.path.join(root, "t_io", "validation", "osc_exit_high")


def _version_shadow_dir(root, version):
    if version == CURRENT_VERSION:
        return os.path.join(_osc_exit_base(root), "shadow_prod_minus0p5")
    return _shadow_dir(root)


def default_version_for(date):
    """历史日走 legacy 目录/口径；2026-12-21 起生产 −0.5% 生效，走 current 分版。"""
    return CURRENT_VERSION if str(date or "")[:10] >= CURRENT_START else LEGACY_VERSION


def default_out_dir(root, trigger="natural_bar", date=None, research_version=None):
    """按版本 + trigger 返回独立输出目录（自然/补算/盘后审计互不混写）。"""
    ver = research_version or default_version_for(date)
    base = _osc_exit_base(root)
    if ver == CURRENT_VERSION:
        name = {"natural_bar": "shadow_prod_minus0p5",
                "eod_audit": "eod_audit_prod_minus0p5",
                "init_backfill": "init_backfill_prod_minus0p5"}.get(
                    str(trigger), "init_backfill_prod_minus0p5")
    else:
        name = {"natural_bar": "shadow",
                "eod_audit": "eod_audit",
                "init_backfill": "init_backfill"}.get(str(trigger), "init_backfill")
    return os.path.join(base, name)


def _prod_config_hashes(root):
    """生产口径真源文件哈希（只读；输入/配置留痕用）。"""
    rels = ["execution/auto/oversold_gap_confirm/executor.py",
            "execution/auto/_gm/config/params.py",
            "core/osc_exit_shadow.py"]
    files = {}
    for rel in rels:
        fp = os.path.join(str(root), rel)
        files[rel] = _sha256_file(fp) if os.path.isfile(fp) else None
    h = hashlib.sha256()
    for rel in rels:
        h.update(("%s:%s\n" % (rel, files[rel])).encode("utf-8"))
    return {"files": files, "combined": h.hexdigest()}


def _input_hashes(root, date):
    probe = os.path.join(_book_dir(root), "preplace_probe_%s.json" % str(date))
    pos = os.path.join(_book_dir(root), "positions.json")
    comp = _comp_path(root)
    return {
        "probe": _sha256_file(probe) if os.path.isfile(probe) else None,
        "positions": _sha256_file(pos) if os.path.isfile(pos) else None,
        "composite_temp": _sha256_file(comp) if os.path.isfile(comp) else None,
    }


def _manifest_candidates(root, out_dir):
    base = _osc_exit_base(root)
    out = []
    if out_dir:
        out.append(os.path.join(out_dir, "version_manifest.json"))
        out.append(os.path.join(os.path.dirname(os.path.abspath(out_dir)), "version_manifest.json"))
    out.append(os.path.join(base, "version_manifest.json"))
    seen, res = set(), []
    for fp in out:
        a = os.path.abspath(fp)
        if a not in seen:
            seen.add(a)
            res.append(fp)
    return res


def _manifest_lookup(root, out_dir=None):
    """→ {abs_file_path: {"version":..., "sha256":...}}（先到先得）。"""
    roots = [os.path.abspath(str(root)), os.path.abspath(_osc_exit_base(root))]
    if out_dir:
        od = os.path.abspath(str(out_dir))
        roots.extend([od, os.path.dirname(od)])
    lookup = {}
    for mp in _manifest_candidates(root, out_dir):
        man = _load_json(mp)
        if not isinstance(man, dict):
            continue
        for ver, meta in (man.get("versions") or {}).items():
            if not isinstance(meta, dict):
                continue
            for ent in (meta.get("files") or []):
                if not isinstance(ent, dict) or not ent.get("path"):
                    continue
                rel = str(ent["path"]).replace("\\", "/")
                for base in roots:
                    cand = os.path.abspath(os.path.join(base, rel))
                    lookup.setdefault(cand, {"version": str(ver),
                                             "sha256": ent.get("sha256")})
                # 也登记 manifest 所在目录相对路径（测试临时目录友好）
                cand2 = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(mp)), rel))
                lookup.setdefault(cand2, {"version": str(ver),
                                          "sha256": ent.get("sha256")})
        break
    return lookup


def _classify_shadow_file(fp, payload, lookup):
    """返回 (version, reason)。版本字段优先；历史无字段文件只认 manifest 哈希。"""
    ver = payload.get("research_version")
    if ver:
        if ver not in KNOWN_VERSIONS:
            return "unknown_version", "unknown_research_version:%s" % ver
        if payload.get("rule_params") != RULE_PARAMS_BY_VERSION.get(ver):
            return "unknown_version", "params_snapshot_missing_or_mismatch"
        if ver == CURRENT_VERSION:
            if payload.get("schema_version") != SCHEMA_VERSION:
                return "unknown_version", "schema_version_missing"
            for k in ("arm_rule_versions", "prod_config_hash", "input_hashes", "generated_at"):
                if not payload.get(k):
                    return "unknown_version", "metadata_missing:%s" % k
        return ver, ""
    ent = lookup.get(os.path.abspath(str(fp)))
    if not ent:
        return "unknown_version", "not_in_version_manifest"
    if ent.get("sha256") and ent["sha256"] != _sha256_file(fp):
        return "unknown_version", "manifest_hash_mismatch"
    return ent.get("version") or "unknown_version", ""


def write_version_manifest(root=ROOT):
    """登记历史 legacy 文件（含 preplace probe）的版本、证据与 SHA-256；不改旧文件。"""
    base = _osc_exit_base(root)
    ver_files = {LEGACY_VERSION: [], PREPLACE_VERSION: []}
    for sub in ("shadow", "eod_audit", "init_backfill"):
        d = os.path.join(base, sub)
        for fp in sorted(glob.glob(os.path.join(d, "2026-*.json")) +
                         glob.glob(os.path.join(d, "shadow_summary.json"))):
            if not os.path.isfile(fp):
                continue
            rel = os.path.relpath(fp, str(root)).replace("\\", "/")
            ver_files[LEGACY_VERSION].append({
                "path": rel, "sha256": _sha256_file(fp), "size": os.path.getsize(fp),
                "date": os.path.basename(fp)[:10] if os.path.basename(fp).startswith("2026-") else None})
    for fp in sorted(glob.glob(os.path.join(_book_dir(root), "preplace_probe_2026-*.json"))):
        if not os.path.isfile(fp):
            continue
        rel = os.path.relpath(fp, str(root)).replace("\\", "/")
        ver_files[PREPLACE_VERSION].append({
            "path": rel, "sha256": _sha256_file(fp), "size": os.path.getsize(fp),
            "date": os.path.basename(fp)[len("preplace_probe_"):-5]})
    manifest = {
        "schema_version": 1,
        "generated_at": _now(),
        "task": "2026-12-23_osc_exit_shadow_version_freeze",
        "versions": {
            LEGACY_VERSION: {
                "description": "旧 Tcombo 分层 pop 目标 +2%/+3%/+5%（历史 shadow/eod_audit/init_backfill）",
                "evidence": "各日期 payload target_pct∈{0.02,0.03,0.05}；与 2026-12-20 生产变更记录中的旧口径一致",
                "rule_params": LEGACY_RULE_PARAMS,
                "files": ver_files[LEGACY_VERSION],
            },
            PREPLACE_VERSION: {
                "description": "预挂目标限价 S0 固定 +3% 旧实验探测（preplace_probe_*.json）",
                "evidence": "payload target_pct=0.03（hooks 使用 osc_pop_target_pct 旧回退值）",
                "rule_params": {"target_pct": 0.03},
                "files": ver_files[PREPLACE_VERSION],
            },
            CURRENT_VERSION: {
                "description": "当前生产 Tcombo 三档 pop 目标统一 -0.5%（2026-12-21 起生效）",
                "evidence": "doc/solutions/2026-12-20_OSC早盘pop目标下调_生产变更.md；executor.py DEFAULTS pop_target_weak/mid/hot=-0.005",
                "effective_from": CURRENT_START,
                "rule_params": CURRENT_RULE_PARAMS,
                "files": [],
            },
        },
    }
    fp = os.path.join(base, "version_manifest.json")
    _write_atomic(fp, manifest)
    return manifest, fp


def _load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_atomic(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1, allow_nan=False)
    os.replace(tmp, path)


def _now():
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_book_meta(root):
    meta = {}
    b = _load_json(os.path.join(_book_dir(root), "positions.json"), {}) or {}
    for bucket in ("closed", "open"):
        for code, rec in (b.get(bucket) or {}).items():
            ed = rec.get("entry_date")
            if ed:
                meta[(str(code), str(ed))] = dict(rec)
    return meta


def _load_sells(root):
    out = {}
    for f in sorted(glob.glob(os.path.join(_book_dir(root), "sells_*.json"))):
        d = _load_json(f, {}) or {}
        for s in d.get("sells", []):
            if not (s.get("filled_qty") and s.get("filled_price") and s.get("entry_date")):
                continue
            key = (str(s["code"]), str(s["entry_date"]))
            cur = out.get(key)
            if cur is None or str(d.get("date")) < cur["sell_date"]:
                out[key] = {"price": float(s["filled_price"]), "qty": int(s["filled_qty"]),
                            "reason": s.get("reason"), "sell_date": str(d.get("date")),
                            "fee": s.get("fee_actual"), "pop_target": s.get("pop_target")}
    return out


def _load_composite(root):
    comp = _load_json(_comp_path(root), {}) or {}
    cal = sorted(comp)
    idx = {d: i for i, d in enumerate(cal)}

    def bucket(entry_date):
        s = (comp.get(entry_date) or {}).get("sent_ma")
        i = idx.get(entry_date)
        slope = None
        if i is not None and i >= 5 and s is not None:
            prev = (comp.get(cal[i - 5]) or {}).get("sent_ma")
            if prev is not None:
                slope = s - prev
        if s is not None and slope is not None and s <= 40 and slope < 0:
            return "cold+down"
        if s is None or slope is None:
            return "na"
        return "rest"

    return bucket


def _suffix(code):
    if code.startswith(("6", "9")):
        return ".SH"
    if code.startswith(("4", "8")):
        return ".BJ"
    return ".SZ"


def _minutes_bars(root, code, date):
    fp = os.path.join(_mins_dir(root), code + _suffix(code) + "_5min.json")
    d = _load_json(fp)
    if not d:
        return None
    rows = [r for r in (d.get("rows") or []) if str(r.get("time", "")).startswith(date)]
    if not rows:
        return None
    out = []
    for r in rows:
        hhmm = str(r["time"])[11:16]
        if "09:35" <= hhmm <= "14:50":
            out.append(r)
    return out or None


def _b_arm(root, target_px, probe_row, code, date):
    hi10 = probe_row.get("bar_high_to_10")
    if hi10 is not None and float(hi10) >= target_px + TICK:
        return "filled_pre10", target_px, "probe_60s"
    bars = _minutes_bars(root, code, date)
    if bars is None:
        return "pending_5min", None, "no_local_5min"
    for r in bars:
        try:
            if float(r["high"]) >= target_px + TICK:
                return "filled_intraday", max(target_px, float(r["open"])), "tushare_5min"
        except (TypeError, ValueError):
            continue
    return "no_fill", None, "tushare_5min"


def _latest_close(root, code):
    rows = (_load_json(os.path.join(_daily_dir(root), code + ".json"), {}) or {}).get("rows") or []
    if not rows:
        return None, None
    return float(rows[-1]["close"]), str(rows[-1].get("date"))


def _a_rule_version(sell, sell_date):
    """A 臂真实结局的版本：只按卖出时实际记录标注，不用新参数重算。"""
    if not sell:
        return None
    pt = sell.get("pop_target")
    try:
        pt = float(pt) if pt is not None else None
    except (TypeError, ValueError):
        pt = None
    day = str(sell_date or "")
    if day >= CURRENT_START:
        if pt is None or abs(pt - CURRENT_POP_TARGET_PCT) < 1e-9:
            return CURRENT_VERSION
        if any(abs(pt - float(v)) < 1e-9 for v in POP_TARGET.values()):
            return LEGACY_VERSION
        return "unknown_version"
    if pt is None:
        return LEGACY_VERSION
    if any(abs(pt - float(v)) < 1e-9 for v in POP_TARGET.values()):
        return LEGACY_VERSION
    return "unknown_version"


def build_date(date, root=ROOT, out_dir=None, research_version=None):
    """构建单个交易日的影子记录；返回 (payload, status)。

    版本语义（2026-12-23 工作包 C）：
      · legacy_tcombo_pop_v1：旧分层 +2%/+3%/+5% 目标（历史冻结口径）；
      · prod_tcombo_pop_minus_0p5_20261220：当前生产三档统一 −0.5%（B 臂目标
        必须按新版规则从 entry_price 重算，禁止沿用旧 probe.limit_px/target_pct）。
    A 臂真实结局只按卖出记录 pop_target/日期标版本，不为任何版本重算成交价。
    """
    version = research_version or default_version_for(date)
    if version not in KNOWN_VERSIONS:
        return None, "unknown_research_version"
    probe = _load_json(os.path.join(_book_dir(root), "preplace_probe_%s.json" % date))
    if not probe:
        return None, "probe_missing"
    if probe.get("phase") != "final":
        return None, "probe_not_final"
    out_dir = out_dir or _version_shadow_dir(root, version)
    meta = {
        "schema_version": SCHEMA_VERSION,
        "research_version": version,
        "arm_rule_versions": ARM_RULE_VERSIONS[version],
        "rule_params": dict(RULE_PARAMS_BY_VERSION[version]),
        "prod_config_hash": _prod_config_hashes(root),
        "input_hashes": _input_hashes(root, date),
    }
    now = _now()
    rows = probe.get("rows") or []
    if not rows:
        payload = {"date": date, "generated_at": now, **meta,
                   "positions": [], "note": "no_positions",
                   "build_status": "no_positions"}
        _write_atomic(os.path.join(out_dir, "%s.json" % date), payload)
        return payload, "ok"

    for row in rows:
        try:
            entry = float(row.get("entry_price"))
        except (TypeError, ValueError, OverflowError):
            return None, "price_missing"
        if not (entry > 0 and abs(entry) != float("inf")):
            return None, "price_missing"

    book_meta = _load_book_meta(root)
    sells = _load_sells(root)
    bucket_of = _load_composite(root)

    positions = []
    for r in rows:
        code = str(r.get("code"))
        ed = str(r.get("entry_date"))
        entry = float(r.get("entry_price"))
        rec = book_meta.get((code, ed), {})
        temp = rec.get("temp")
        # 新版三档统一 −0.5%；旧版保持 Tcombo 分层目标。不复用 probe.limit_px。
        tp = CURRENT_POP_TARGET_PCT if version == CURRENT_VERSION else layered(temp)
        target_px = round(entry * (1.0 + tp), 2)

        sell = sells.get((code, ed))
        if sell:
            a_reason, a_price, a_date, a_settled = (sell["reason"], sell["price"],
                                                    sell["sell_date"], True)
        else:
            cl, cl_date = _latest_close(root, code)
            a_reason, a_price, a_date, a_settled = "open", cl, cl_date, False
        a_rule_version = _a_rule_version(sell, a_date if sell else None)

        c_px = r.get("px_10am_ref")
        c_px_src = "probe_60s" if c_px is not None else "px_na"
        c_px = float(c_px) if c_px is not None else None

        b_status, b_price, b_src = _b_arm(root, target_px, r, code, date)

        a_net = (a_price / entry - 1.0) - COST if a_price else None
        b_fallback = None
        if b_status == "no_fill":
            b_price, b_fallback = a_price, "a"
        b_net = (b_price / entry - 1.0) - COST if b_price else None
        c_net = (c_px / entry - 1.0) - COST if c_px else None

        positions.append({
            "code": code, "entry_date": ed, "entry_price": entry,
            "qty": int(r.get("qty") or 0), "temp": temp, "target_pct": tp,
            "target_px": target_px,
            "research_version": version,
            "a_reason": a_reason, "a_price": a_price, "a_date": a_date,
            "a_settled": a_settled, "a_net": a_net,
            "a_rule_version": a_rule_version,
            "b_status": b_status, "b_price": b_price, "b_src": b_src, "b_net": b_net,
            "b_fallback": b_fallback, "b_rule_version": version,
            "c_px": c_px, "c_px_src": c_px_src, "c_net": c_net,
            "c_rule_version": ARM_RULE_VERSIONS[version]["c"],
            "bucket": bucket_of(ed),
            "pop": (a_reason == "pop_sell") if a_settled else None,
        })

    payload = {"date": date, "generated_at": now, **meta, "positions": positions,
               "sources": {"probe": os.path.relpath(os.path.join(_book_dir(root), "preplace_probe_%s.json" % date), root),
                           "book": os.path.relpath(os.path.join(_book_dir(root), "positions.json"), root)}}
    _write_atomic(os.path.join(out_dir, "%s.json" % date), payload)
    return payload, "ok"

def _stats(vals):
    if not vals:
        return {"n": 0}
    v = sorted(vals)
    n = len(v)
    mean = sum(v) / n
    med = v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0
    return {"n": n, "mean": mean, "median": med, "win": sum(1 for x in v if x > 0) / n}


def _paired(xs, ys):
    diffs = [x - y for x, y in zip(xs, ys) if x is not None and y is not None]
    if not diffs:
        return {"n": 0}
    m = sum(diffs) / len(diffs)
    if len(diffs) > 2:
        sd = (sum((d - m) ** 2 for d in diffs) / (len(diffs) - 1)) ** 0.5
        t = m / (sd / len(diffs) ** 0.5) if sd > 0 else None
    else:
        t = None
    return {"n": len(diffs), "mean": m, "t": t, "improve": sum(1 for d in diffs if d > 0)}


def _summary_path_for(root, out_dir, research_version, blocked=False):
    """历史冻结目录禁止覆盖旧 shadow_summary.json；冲突时写版本化文件名。"""
    if blocked:
        return os.path.join(out_dir, "shadow_summary_not_comparable.json")
    default = os.path.join(out_dir, "shadow_summary.json")
    ent = _manifest_lookup(root, out_dir).get(os.path.abspath(default))
    if ent and ent.get("sha256") and ent["sha256"] == _sha256_file(default):
        return os.path.join(out_dir, "shadow_summary_%s.json" % (
            research_version or ent.get("version") or "versioned"))
    return default


def _blocked_summary(root, out_dir, grouped, unknown, reason, write=True):
    versions = sorted(grouped.keys())
    counts = {v: len(grouped[v]) for v in versions}
    summary = {
        "updated_at": _now(), "schema_version": SCHEMA_VERSION,
        "research_version": None, "window_start": WINDOW_START,
        "dates": [], "n_dates": 0, "dates_no_positions": 0,
        "positions": {"total": 0, "settled": 0, "open": 0, "c_px_ok": 0,
                      "px_na": 0, "b_pending_5min": 0, "b_no_fill": 0},
        "b_by_src": {},
        "arms": {"a": {"n": 0}, "b": {"n": 0}, "c": {"n": 0}},
        "paired": {"a_minus_b": {"n": 0}, "a_minus_c": {"n": 0}},
        "progress": {"pop": 0, "non_pop": 0, "c_all": 0},
        "by_bucket": {}, "by_reason": {},
        "comparable": False, "within_version_comparable": False,
        "cross_version_comparable": False,
        "not_comparable": True,
        "comparison_status": "not_comparable/version_mixed",
        "status": "not_comparable/version_mixed",
        "not_comparable_reason": reason,
        "versions_present": versions,
        "files_by_version": counts,
        "unknown_files": unknown,
    }
    if write:
        _write_atomic(_summary_path_for(root, out_dir, None, blocked=True), summary)
    return summary


def _single_summary(root, out_dir, version, files):
    dates = [os.path.basename(f)[:-5] for f, _ in files]
    allp = []
    prod_hashes = []
    for f, d in files:
        if isinstance(d.get("prod_config_hash"), dict):
            prod_hashes.append(d.get("prod_config_hash"))
        for p in d.get("positions") or []:
            p = dict(p)
            p["_date"] = d.get("date")
            allp.append(p)

    settled = [p for p in allp if p.get("a_settled")]
    c_ok = [p for p in settled if p.get("c_net") is not None]
    b_ok = [p for p in settled if p.get("b_net") is not None]

    def arm(ps, key):
        return _stats([p[key] for p in ps if p.get(key) is not None])

    no_pos_dates = len([f for f, d in files if not (d.get("positions") or [])])
    summary = {
        "updated_at": _now(), "schema_version": SCHEMA_VERSION,
        "research_version": version, "window_start": WINDOW_START,
        "dates": dates, "n_dates": len(dates),
        "dates_no_positions": no_pos_dates,
        "positions": {
            "total": len(allp),
            "settled": len(settled),
            "open": len(allp) - len(settled),
            "c_px_ok": len([p for p in allp if p.get("c_net") is not None]),
            "px_na": len([p for p in allp if p.get("c_px") is None]),
            "b_pending_5min": len([p for p in allp if p.get("b_status") == "pending_5min"]),
            "b_no_fill": len([p for p in allp if p.get("b_status") == "no_fill"]),
        },
        "b_by_src": {src: len([p for p in allp if p.get("b_src") == src])
                     for src in sorted({p.get("b_src") or "unknown" for p in allp})},
        "arms": {"a": arm(settled, "a_net"), "b": arm(b_ok, "b_net"), "c": arm(c_ok, "c_net")},
        "paired": {
            "a_minus_b": _paired([p["a_net"] for p in b_ok], [p["b_net"] for p in b_ok]),
            "a_minus_c": _paired([p["a_net"] for p in c_ok], [p["c_net"] for p in c_ok]),
        },
        "progress": {
            "pop": len([p for p in settled if p.get("pop")]),
            "non_pop": len([p for p in settled if p.get("pop") is False]),
            "c_all": len(c_ok),
        },
        "by_bucket": {}, "by_reason": {},
        # 顶层可比性永远 false：任何跨版本比较/晋级裁决都禁止；
        # 仅表示本汇总内部是单版本完整样本（within_version_comparable）。
        "comparable": False, "within_version_comparable": True,
        "cross_version_comparable": False,
        "not_comparable": False, "comparison_status": "single_version",
        "status": "ok" if files else "no_samples",
        "arm_rule_versions": ARM_RULE_VERSIONS[version],
        "rule_params": RULE_PARAMS_BY_VERSION[version],
        "old_rule_counterfactual": (
            "open_until_old_rule_exit_is_observed" if version == LEGACY_VERSION
            else "not_applicable_current_version"),
        "prod_config_hashes": prod_hashes,
        "version_files": len(files),
    }
    for b in ("cold+down", "rest", "na"):
        sub = [p for p in settled if p.get("bucket") == b]
        summary["by_bucket"][b] = {
            "n": len(sub),
            "a": arm(sub, "a_net"),
            "c": arm([p for p in sub if p.get("c_net") is not None], "c_net"),
            "a_minus_c": _paired([p["a_net"] for p in sub], [p["c_net"] for p in sub]),
        }
    for reason in ("pop_sell", "sl5_deep", "horizon_expired"):
        sub = [p for p in settled if p.get("a_reason") == reason]
        summary["by_reason"][reason] = {
            "n": len(sub), "a": arm(sub, "a_net"), "c": arm(sub, "c_net"),
        }
    return summary


def build_summary(root=ROOT, out_dir=None, research_version=None, write=True):
    """按研究版本生成汇总；混合/未知版本/meta缺失 → not_comparable/version_mixed。

    `research_version` 显式给出版本时只统计该版本文件；不给出版本时目录内必须
    只有单一已知版本，否则顶层不输出任何绩效均值/t 值（跨版禁比）。
    """
    if out_dir is None:
        out_dir = (_version_shadow_dir(root, research_version)
                   if research_version in KNOWN_VERSIONS else _shadow_dir(root))
    out_dir = str(out_dir)
    manifest_lookup = _manifest_lookup(root, out_dir)
    grouped = {v: [] for v in KNOWN_VERSIONS}
    unknown = []
    files = sorted(glob.glob(os.path.join(out_dir, "2026-*.json")))
    for fp in files:
        if os.path.basename(fp) == "shadow_summary.json":
            continue
        d = _load_json(fp, {}) or {}
        ver, why = _classify_shadow_file(fp, d, manifest_lookup)
        if ver in KNOWN_VERSIONS:
            grouped[ver].append((fp, d))
        else:
            unknown.append({"file": os.path.basename(fp), "reason": why})

    if research_version is not None and research_version not in KNOWN_VERSIONS:
        return _blocked_summary(root, out_dir, grouped, unknown,
                                "unknown_requested_version:%s" % research_version, write=write)
    if unknown:
        summary = _blocked_summary(
            root, out_dir, grouped, unknown,
            "unknown_version:%s" % (unknown[0].get("reason") or "unknown"), write=write)
        return summary
    if research_version is None:
        present = [v for v in KNOWN_VERSIONS if grouped[v]]
        if len(present) > 1:
            return _blocked_summary(root, out_dir, grouped, unknown,
                                    "mixed_versions:%s" % ",".join(present), write=write)
        if not present:
            # 空目录：按 legacy 空样本处理（保持旧调用不抛错），显式版本请传 research_version
            version = LEGACY_VERSION
        else:
            version = present[0]
    else:
        version = research_version
        present = [v for v in KNOWN_VERSIONS if grouped[v]]
        if present and version not in present:
            # 请求版本在目录内不存在：返回该版本 0 样本，不借用其他版本
            pass
    summary = _single_summary(root, out_dir, version, grouped.get(version, []))
    if write:
        _write_atomic(_summary_path_for(root, out_dir, version), summary)
    return summary

def _probe_for_date(date, root):
    return _load_json(os.path.join(_book_dir(root), "preplace_probe_%s.json" % date))


def _verify_built_shadow(date, payload, root, out_dir):
    """构建后必须读回正式文件；返回值只描述本次构建，不接受陈旧文件冒充。"""
    path = os.path.join(out_dir or _shadow_dir(root), "%s.json" % date)
    saved = _load_json(path)
    if not isinstance(saved, dict):
        return "osc_exit_shadow_missing"
    if saved.get("date") != str(date) or saved.get("generated_at") != (payload or {}).get("generated_at"):
        return "osc_exit_shadow_missing"
    expected = (payload or {}).get("positions") or []
    actual = saved.get("positions")
    if not isinstance(actual, list) or len(actual) != len(expected):
        return "osc_exit_shadow_missing"
    if not expected and (payload or {}).get("note") == "no_positions":
        return "no_positions"
    return "ok"


def refresh_window(today, root=ROOT, out_dir=None, start=WINDOW_START, research_version=None):
    """重算窗口内已有 probe，并逐日返回 ok/missing/skipped 与具体状态。

    不为没有 probe 的历史日期造样本；任何异常只影响对应日期，不再静默吞掉。
    """
    today = str(today)
    version = research_version or default_version_for(today)
    if version not in KNOWN_VERSIONS:
        raise ValueError("unknown_research_version:%s" % version)
    out_dir = out_dir or _version_shadow_dir(root, version)
    dates = sorted({os.path.basename(f)[len("preplace_probe_"):-5]
                    for f in glob.glob(os.path.join(_book_dir(root), "preplace_probe_2026-*.json"))})
    done, date_status = [], {}
    eff_start = max(str(start), CURRENT_START) if version == CURRENT_VERSION else str(start)
    for d in dates:
        if d < eff_start or d > today:
            continue
        try:
            payload, st = build_date(d, root=root, out_dir=out_dir, research_version=version)
            if st == "ok":
                st = _verify_built_shadow(d, payload, root, out_dir)
            error = ""
        except Exception as exc:
            payload, st = None, "refresh_error"
            error = "%s:%s" % (type(exc).__name__, str(exc)[:240])
        state = "ok" if st in ("ok", "no_positions") else (
            "missing" if st in ("osc_exit_shadow_missing", "refresh_error") else "skipped")
        date_status[d] = {"date": d, "state": state, "status": st, "error": error}
        if state == "ok":
            done.append(d)
    summary = build_summary(root=root, out_dir=out_dir, research_version=version)
    return {"dates": len(done), "selected_dates": done, "date_status": date_status,
            "positions": summary.get("positions", {}).get("total", 0),
            "research_version": version, "summary": summary}


def safe_refresh_window(today, root=ROOT, out_dir=None, audit_dir=None,
                        trigger="init_backfill", risk=None, start=WINDOW_START,
                        research_version=None):
    """统一安全刷新入口：构建、读回核验、结构化状态和可选风险告警。

    `trigger` 是验收证据的一部分。init_backfill/eod_audit 的完成绝不能被调用方
    记成 natural_bar；目标日只有 ok/no_positions 才返回 completed=True。
    """
    today = str(today)
    if trigger not in ("natural_bar", "init_backfill", "eod_audit"):
        raise ValueError("unknown_shadow_trigger:%s" % trigger)
    version = research_version or default_version_for(today)
    if version not in KNOWN_VERSIONS:
        raise ValueError("unknown_research_version:%s" % version)
    # 只有盘中自然 bar 可以默认写正式自然样本；盘后补算必须留在各自旁路，
    # 防止 init/EOD 重算覆盖自然 14:57/14:59 的原始观测。
    # 2026-12-23：按版本进入独立目录（current=shadow_prod_minus0p5 等），旧版不动。
    if out_dir is None:
        out_dir = default_out_dir(root, trigger=trigger, date=today,
                                  research_version=version)
    try:
        refreshed = refresh_window(today, root=root, out_dir=out_dir, start=start,
                                   research_version=version)
        error = ""
    except Exception as exc:
        refreshed = {"dates": 0, "selected_dates": [], "date_status": {},
                     "positions": 0, "summary": {}}
        error = "%s:%s" % (type(exc).__name__, str(exc)[:240])
    statuses = dict(refreshed.get("date_status") or {})
    if today not in statuses:
        probe = _probe_for_date(today, root)
        if not probe:
            st = "probe_missing"
        elif probe.get("phase") != "final":
            st = "probe_not_final"
        elif error:
            st = "refresh_error"
        else:
            # final probe 存在、构建阶段却没有给出已核验文件：这是标准缺失告警。
            st = "osc_exit_shadow_missing"
        statuses[today] = {
            "date": today,
            "state": "skipped" if st in ("probe_missing", "probe_not_final") else "missing",
            "status": st, "error": error}
    target = dict(statuses[today])
    completed = target.get("status") in ("ok", "no_positions")
    ok = completed and not any(v.get("state") == "missing" for v in statuses.values())
    report = {"schema_version": SCHEMA_VERSION, "date": today, "trigger": trigger,
              "research_version": version,
              "generated_at": _now(), "ok": ok, "completed": completed,
              "out_dir": out_dir, "target": target, "date_status": statuses,
              "dates": refreshed.get("dates", 0),
              "positions": refreshed.get("positions", 0),
              "incident": "osc_exit_shadow:%s:%s" % (today, target.get("status")),
              "error": error}
    audit_dir = audit_dir or os.path.join(
        root, "t_io", "validation", "osc_exit_high",
        "audit_prod_minus0p5" if version == CURRENT_VERSION else "audit")
    report["audit_path"] = os.path.join(audit_dir, "osc_exit_shadow_%s_%s.json" % (trigger, today))
    _write_atomic(report["audit_path"], report)
    if not completed and callable(risk):
        detail = json.dumps({"incident": report["incident"], "date": today,
                             "trigger": trigger, "status": target.get("status"),
                             "error": target.get("error") or error,
                             "audit_path": report["audit_path"]},
                            ensure_ascii=False, sort_keys=True)
        risk(str(target.get("status") or "osc_exit_shadow_missing"), detail)
    return report


def eod_audit(today, root=ROOT, out_dir=None, audit_dir=None, risk=None,
              research_version=None):
    """盘后独立兜底；没有自然 bar 也能补算/告警，来源固定为 eod_audit。"""
    return safe_refresh_window(today, root=root, out_dir=out_dir, audit_dir=audit_dir,
                               trigger="eod_audit", risk=risk,
                               research_version=research_version)
