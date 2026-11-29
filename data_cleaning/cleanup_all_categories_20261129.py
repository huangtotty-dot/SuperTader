# -*- coding: utf-8 -*-
"""37 个板块逐一审计与标签清理（2026-11-29）。

默认仅 dry-run；--apply 校验源文件指纹、备份后原子写入。
只应用 category_cleanup_lib_20261129 中的显式逐股决策，不做行业关键词猜测。
"""
import copy
import hashlib
import json
import os
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(r"E:\superTrader")
sys.path.insert(0, str(ROOT / "data_cleaning"))
from curate_semiconductor_hierarchy_20261129 import active_pairs  # noqa: E402
from category_cleanup_lib_20261129 import (  # noqa: E402
    CATEGORY_OVERRIDES, CATEGORY_REASONS, apply_category_overrides,
    group_pairs, rebuild_record_pairs, synchronize_concept_metadata,
)

SRC = ROOT / "stock_hunter" / "watchlist_concept.json"
PREVIEW = ROOT / "data_cleaning" / "watchlist_concept_all_categories_cleaned_20261129.json"
AUDIT = ROOT / "data_cleaning" / "all_category_cleanup_audit_20261129.json"
REPORT = ROOT / "data_cleaning" / "全板块逐一清理报告_20261129.md"
STATE = ROOT / "data_cleaning" / "all_category_cleanup_apply_state_20261129.json"
AUXILIARY_EMPTY_OK = {"北交所", "央企"}


def build_dry_run():
    original = json.loads(SRC.read_text(encoding="utf-8"))
    data = copy.deepcopy(original)
    mark = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    changes = []
    normalized_codes = set()
    for code, rec in data.items():
        if not isinstance(rec, dict):
            continue
        before = active_pairs(rec)
        after = apply_category_overrides(code, before)
        numbered = any(str(rec.get(f"category{i}") or "").strip() for i in range(1, 10))
        slots = range(1, 10) if numbered else (0,)
        raw_categories = []
        for i in slots:
            key = f"category{i}" if i else "category"
            raw_categories.extend(x.strip() for x in str(rec.get(key) or "").split("|") if x.strip())
        duplicate_categories = {cat for cat in raw_categories if raw_categories.count(cat) > 1}
        if before == after and not duplicate_categories and code not in CATEGORY_OVERRIDES:
            continue
        # 全板块脚本不修改任何半导体概念；半导体仍由独立分层审计负责。
        assert [(c, x) for c, x in before if c == "半导体"] == [
            (c, x) for c, x in after if c == "半导体"], code
        before_groups = group_pairs(before)
        after_groups = group_pairs(after)
        for category in list(dict.fromkeys(list(before_groups) + list(after_groups))):
            old = before_groups.get(category, [])
            new = after_groups.get(category, [])
            if (old == new and category not in duplicate_categories
                    and category not in CATEGORY_OVERRIDES.get(code, {})):
                continue
            action = ("合并重复槽位" if old == new and category in duplicate_categories else
                      "移出板块" if not new else
                      "补齐归属理由" if old == new else
                      "补齐空概念" if not old and category in before_groups else
                      "新增/恢复板块" if not old else "规范概念")
            changes.append({
                "code": code, "name": rec.get("name", ""), "category": category,
                "before": old, "after": new, "action": action,
                "reason": ("同一原始板块的重复槽位合并为一行多概念，不改变业务归属。"
                           if action == "合并重复槽位" else
                           CATEGORY_REASONS.get((code, category), "清除同板块重复或空占位，保留具体概念。")),
            })
        synchronize_concept_metadata(rec, code, before, after)
        rebuild_record_pairs(rec, after)
        rec["updated_at"] = mark
        if duplicate_categories:
            normalized_codes.add(code)
        assert active_pairs(rec) == after, (code, before, after, active_pairs(rec))

    # 未登记决策且无需结构规范化的股票必须逐字段不变。
    for code in original:
        if code not in CATEGORY_OVERRIDES and code not in normalized_codes:
            assert data[code] == original[code], f"非目标股票被修改：{code}"

    uncategorized = "未分类（非板块）"
    merge = {"创新药": "医药", "中药": "医药", "锂电池": "电池",
             "算力金属": "有色金属", "煤化工": "化工"}
    display = lambda cat: merge.get(cat, cat)
    display_changes = [dict(row, category=display(row["category"])) for row in changes]
    categories = sorted({display(cat) for rec in data.values() if isinstance(rec, dict)
                         for cat, _ in active_pairs(rec) if cat}) + [uncategorized]
    board_rows = []
    unresolved = []
    for category in categories:
        before_members = set()
        after_members = set()
        empty_after = []
        for code, rec in original.items():
            if not isinstance(rec, dict):
                continue
            pairs = active_pairs(rec)
            if ((category == uncategorized and not pairs)
                    or any(display(cat) == category for cat, _ in pairs)):
                before_members.add(code)
        for code, rec in data.items():
            if not isinstance(rec, dict):
                continue
            pairs = active_pairs(rec)
            if category == uncategorized:
                if not pairs:
                    after_members.add(code)
                continue
            concepts = [con for cat, con in pairs if display(cat) == category]
            if concepts:
                after_members.add(code)
                if not any(concepts) and category not in AUXILIARY_EMPTY_OK:
                    empty_after.append(code)
        changed = [x for x in display_changes if x["category"] == category]
        status = "非板块" if category == uncategorized else "已修复" if changed else "通过"
        if empty_after:
            status = "待复核"
            unresolved.append((category, empty_after))
        board_rows.append({
            "category": category, "before": len(before_members), "after": len(after_members),
            "changes": len(changed), "empty_after": len(empty_after), "status": status,
        })
    assert not unresolved, f"仍有空概念板块：{unresolved}"

    preview_bytes = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    PREVIEW.write_bytes(preview_bytes)
    AUDIT.write_text(json.dumps({"boards": board_rows, "changes": display_changes},
                                ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [
        "# 全板块逐一清理报告（2026-11-29）", "",
        "口径：按股票、按板块显式审计；移出板块不删除股票，也不影响其他有效标签。", "",
        f"## {len(board_rows) - 1} 个命名板块 + 未分类逐项结论", "",
        "| 板块 | 修复前股票 | 修复后股票 | 修复条数 | 空概念 | 结论 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for row in board_rows:
        lines.append(f"| {row['category']} | {row['before']} | {row['after']} | "
                     f"{row['changes']} | {row['empty_after']} | {row['status']} |")
    lines += ["", "## 代码级修复明细", "",
              "| 代码 | 名称 | 板块 | 动作 | 修复前 | 修复后 | 理由 |",
              "|---|---|---|---|---|---|---|"]
    for row in display_changes:
        lines.append(f"| {row['code']} | {row['name']} | {row['category']} | {row['action']} | "
                     f"{'、'.join(row['before']) or '—'} | {'、'.join(row['after']) or '—'} | {row['reason']} |")
    lines += ["", f"共 {len(board_rows) - 1} 个命名板块及未分类、{len(display_changes)} 条代码级修复。",
              "dry-run 产物未写正式文件；apply 前会再次校验源文件 SHA256。"]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    source_sha = hashlib.sha256(SRC.read_bytes()).hexdigest()
    preview_sha = hashlib.sha256(preview_bytes).hexdigest()
    STATE.write_text(json.dumps({"source_sha256": source_sha, "preview_sha256": preview_sha,
                                 "created_at": mark}, indent=1), encoding="utf-8")
    summary = {"boards": len(board_rows), "changes": len(changes),
               "actions": dict(Counter(x["action"] for x in changes)),
               "source_sha256": source_sha, "preview_sha256": preview_sha}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("逐板块报告：", REPORT)
    print("dry-run 全部断言通过，正式文件尚未修改。")
    return summary


def finalize_report():
    """合并第二次半导体写入结果；只更新报告，不重建或改写正式数据。"""
    first_backup = SRC.with_name(SRC.name + ".bak_20261130_000846_all_category_cleanup")
    second_backup = SRC.with_name(SRC.name + ".bak_20261130_001014_semiconductor_hierarchy")
    for path in (SRC, first_backup, second_backup, AUDIT, REPORT):
        assert path.is_file(), f"收尾核验缺少文件：{path}"

    original = json.loads(first_backup.read_text(encoding="utf-8"))
    data = json.loads(SRC.read_text(encoding="utf-8"))
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    assert sum(isinstance(rec, dict) for rec in data.values()) == 5408

    def members(source):
        return {code for code, rec in source.items() if isinstance(rec, dict)
                and any(cat == "半导体" for cat, _ in active_pairs(rec))}

    before_members = members(original)
    after_members = members(data)
    restored = after_members - before_members
    expected = {"300285", "688141", "688286", "688582"}
    assert len(before_members) == 266 and len(after_members) == 270
    assert restored == expected, f"半导体恢复名单不符：{sorted(restored)}"
    assert not before_members - after_members, "第二次写入围外移出了半导体股票"

    # 首阶段报告不含半导体动作；重跑时先移除本函数生成的四条，保证幂等。
    changes = [row for row in audit["changes"] if row["category"] != "半导体"]
    assert len(changes) == 183, f"首阶段处理记录数量异常：{len(changes)}"
    for code in sorted(expected):
        rec = data[code]
        before = [con for cat, con in active_pairs(original[code]) if cat == "半导体"]
        after = [con for cat, con in active_pairs(rec) if cat == "半导体"]
        assert not before and len(after) == 1 and after[0], (code, before, after)
        reason = str((rec.get("concept_reason") or {}).get(after[0]) or "").strip()
        assert reason, f"{code} 缺少半导体归属理由"
        changes.append({
            "code": code, "name": rec.get("name", ""), "category": "半导体",
            "before": before, "after": after, "action": "新增/恢复板块",
            "reason": reason,
        })

    board_rows = audit["boards"]
    assert len(board_rows) == 37
    semiconductor_rows = [row for row in board_rows if row["category"] == "半导体"]
    assert len(semiconductor_rows) == 1
    empty_after = sum(
        any(cat == "半导体" for cat, _ in active_pairs(rec))
        and not any(cat == "半导体" and con for cat, con in active_pairs(rec))
        for rec in data.values() if isinstance(rec, dict))
    semiconductor_rows[0].update({
        "before": len(before_members), "after": len(after_members),
        "changes": len(expected), "empty_after": empty_after, "status": "已修复",
    })
    assert empty_after == 0
    audit["boards"] = board_rows
    audit["changes"] = changes
    audit["finalization"] = {
        "official_file": SRC.relative_to(ROOT).as_posix(),
        "all_category_before_backup": first_backup.relative_to(ROOT).as_posix(),
        "semiconductor_before_backup": second_backup.relative_to(ROOT).as_posix(),
        "semiconductor_restored": sorted(expected),
        "stock_count": 5408,
        "change_count": len(changes),
    }

    lines = [
        "# 全板块逐一清理报告（2026-11-29）", "",
        "口径：按股票、按板块显式审计；移出板块不删除股票，也不影响其他有效标签。", "",
        f"## {len(board_rows) - 1} 个命名板块 + 未分类逐项结论", "",
        "| 板块 | 修复前股票 | 修复后股票 | 修复条数 | 空概念 | 结论 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for row in board_rows:
        lines.append(f"| {row['category']} | {row['before']} | {row['after']} | "
                     f"{row['changes']} | {row['empty_after']} | {row['status']} |")
    lines += ["", "## 代码级修复明细", "",
              "| 代码 | 名称 | 板块 | 动作 | 修复前 | 修复后 | 理由 |",
              "|---|---|---|---|---|---|---|"]
    for row in changes:
        lines.append(f"| {row['code']} | {row['name']} | {row['category']} | {row['action']} | "
                     f"{'、'.join(row['before']) or '—'} | {'、'.join(row['after']) or '—'} | {row['reason']} |")
    lines += [
        "", f"共 {len(board_rows) - 1} 个命名板块及未分类、{len(changes)} 条代码级处理记录。",
        "两次安全写入均已完成：正式文件保留 5408 只股票，仅调整板块归属。",
        f"全板块清理前备份：`{first_backup.relative_to(ROOT).as_posix()}`",
        f"半导体分层写入前备份：`{second_backup.relative_to(ROOT).as_posix()}`",
        "说明：本轮完成全板块结构检查、重点异常逐股终审和显式污染修复；"
        "存量正常标签沿用既有审计，不等同于全部重新进行外部基本面核验。",
    ]
    audit_bytes = (json.dumps(audit, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    report_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    for path, payload in ((AUDIT, audit_bytes), (REPORT, report_bytes)):
        tmp = path.with_name(path.name + ".tmp_finalize")
        tmp.write_bytes(payload)
        os.replace(tmp, path)
        assert path.read_bytes() == payload
    summary = {"boards": len(board_rows), "changes": len(changes),
               "semiconductor_before": len(before_members),
               "semiconductor_after": len(after_members),
               "semiconductor_restored": sorted(expected)}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("最终报告已合并两次写入；正式数据未被本次收尾修改。")
    return summary


def apply_preview():
    state = json.loads(STATE.read_text(encoding="utf-8"))
    source_sha = hashlib.sha256(SRC.read_bytes()).hexdigest()
    assert source_sha == state["source_sha256"], "源文件在 dry-run 后已变化；禁止覆盖并行改动"
    preview_bytes = PREVIEW.read_bytes()
    assert hashlib.sha256(preview_bytes).hexdigest() == state["preview_sha256"], "预览指纹不一致"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = SRC.with_name(SRC.name + f".bak_{stamp}_all_category_cleanup")
    shutil.copy2(SRC, backup)
    tmp = SRC.with_name(SRC.name + f".tmp_{stamp}")
    tmp.write_bytes(preview_bytes)
    os.replace(tmp, SRC)
    assert SRC.read_bytes() == preview_bytes
    assert hashlib.sha256(backup.read_bytes()).hexdigest() == source_sha
    print("已原子写入：", SRC)
    print("写入前备份：", backup)


if __name__ == "__main__":
    if "--finalize-report" in sys.argv:
        finalize_report()
    elif "--apply" in sys.argv:
        apply_preview()
    else:
        build_dry_run()
