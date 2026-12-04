# -*- coding: utf-8 -*-
"""
数据加载模块 —— 以 watchlist_concept.json 为唯一数据源
职责：从脚本目录下的 watchlist_concept.json 读取，生成概念总排名、详细个股排名、板块明细
扩展接口：继承 DataLoaderBase 可接入新数据源（数据库、API 等）
"""
import os
import json
import pandas as pd
from abc import ABC, abstractmethod
from typing import Dict, Optional

# 板块合并（2026-09-21 owner 需求）：把细分板块并入父板块，原板块名降为「子概念」。
#   中药 / 创新药 → 医药，在「医药」下以「创新药」「中药」两个子概念呈现；
#   个股行保留原有细标签（种植/百年老字号/GLP…）在「所属板块」列作解释。
# 可用 config.json 的 "category_merge": {"子": "父"} 覆盖或扩展；缺省用下面这份。
DEFAULT_CATEGORY_MERGE = {"创新药": "医药", "中药": "医药",
                          # 2026-10-24 改名/合并的兼容别名（老备份、外部拷贝仍可能带旧名）
                          "锂电池": "电池", "算力金属": "有色金属",
                          # 2026-11-08 owner：「煤化工合入到化工板块」——89 只票仍保留
                          # 「煤化工」标签，加载时归到「化工」，原分类=煤化工 作子概念。
                          "煤化工": "化工",
                          # 2026-12-03 owner：「有机硅作为独立概念太单薄」——15 只、且
                          # 全部是硅化工/硅橡胶/硅烷，归入化工，原分类=有机硅作子概念。
                          "有机硅": "化工",
                          # 2026-12-03 owner：「冰雪产业合入大消费板块」——26 只，主营业
                          # 多为景区/酒店/零售/食品，归入大消费，原分类=冰雪经济作子概念。
                          "冰雪经济": "大消费",
                          # 2026-12-04：机构/市场标签不是题材板块 ⇒ 不生成板块行
                          "北交所": "", "央企": ""}


def category_concept_map(df) -> dict:
    """DataFrame → ``{概念分类: {代码: [概念板块...]}}``。

    WatchlistLoader 已把编号槽位拆成精确的 category/concept 行并应用板块合并；
    这里只按当前行收集概念，绝不取该股在其他板块的标签。供今日与历史猎手
    共同构造 sector_stocks，避免跨板块分组污染。输入与返回值均不做原地修改。
    """
    out = {}
    if df is None or getattr(df, "empty", True):
        return out
    for _, row in df.iterrows():
        category = str(row.get("概念分类", "") or "").strip()
        code = str(row.get("代码", "") or "").strip()
        if not category or not code:
            continue
        raw = row.get("概念板块", "")
        concepts = raw if isinstance(raw, (list, tuple)) else str(raw or "").split("|")
        slot = out.setdefault(category, {}).setdefault(code, [])
        for concept in concepts:
            if concept is None:
                continue
            concept = str(concept).strip()
            if concept and concept.lower() not in ("nan", "none", "nat") and concept not in slot:
                slot.append(concept)
    return out


class DataLoaderBase(ABC):
    """数据加载器基类"""

    @abstractmethod
    def load(self, source: str) -> pd.DataFrame:
        pass


class WatchlistLoader(DataLoaderBase):
    """watchlist_concept.json 专用加载器
    支持多 category/concept 对：category1/concept1, category2/concept2, ...
    每个 category/concept 对生成一行，确保统计时精确对应

    category_merge：{子板块: 父板块} 映射。命中的板块名会被改写为父板块，
    原板块名写入「原分类」列，供 load_all_sectors/load_concept_summary 当作子概念用。
    """

    def __init__(self, category_merge: dict = None):
        self.merge = dict(DEFAULT_CATEGORY_MERGE)
        self.merge.update(category_merge or {})

    def load(self, source: str) -> pd.DataFrame:
        if not os.path.exists(source):
            raise FileNotFoundError(f"watchlist 文件不存在: {source}")

        with open(source, "r", encoding="utf-8") as f:
            raw = json.load(f)

        records = []
        for code, info in raw.items():
            if not isinstance(info, dict):
                continue
            # 安全提取字段，确保所有值都是字符串
            def _safe_str(val):
                if val is None:
                    return ""
                if isinstance(val, list):
                    return ",".join(str(v) for v in val)
                return str(val)

            # 概念字段规范化为 "|" 连接串（2026-10-19：医药板块整合后 concept
            # 允许 list 多标签；直接 str(list) 会把 Python repr（"['临床CRO', …]"）
            # 漏进猎手池「概念板块」列和 GUI 面板，显示成乱串）。
            def _concept_str(val):
                if val is None:
                    return ""
                if isinstance(val, (list, tuple)):
                    return "|".join(str(v).strip() for v in val if str(v).strip())
                return str(val).strip()

            # 基础信息
            base_record = {
                "代码": code,
                "名称": _safe_str(info.get("name", "")),
                "板块": _safe_str(info.get("sector", "")),
                "主营业务": _safe_str(info.get("business_summary", "")),
                "行业板块": _safe_str(info.get("industry_boards", [])),
                "来源": _safe_str(info.get("primary_source", "")),
                "更新时间": _safe_str(info.get("updated_at", "")),
            }

            def _slot_pairs(cat, concept):
                """单板块保留全部概念；复合槽位按位置配对，禁止笛卡尔积。"""
                cats = [c.strip() for c in str(cat).split("|") if c.strip()]
                cons = [c.strip() for c in _concept_str(concept).split("|") if c.strip()]
                if not cats:
                    return []
                if len(cats) == 1:
                    # 2026-11-29：原实现只取 concept[0]，造成 180 只股票共 258 个
                    # 真实概念被今日/历史猎手截断。单 category 的多概念必须完整保留。
                    return [(cats[0], "|".join(cons))]
                if len(cons) == 1:
                    return [(c, cons[0]) for c in cats]
                return [(c, cons[i] if i < len(cons) else "") for i, c in enumerate(cats)]

            # 收集所有 category/concept 对（精确对应）
            pairs = []
            for i in range(1, 10):  # 最多支持 9 个 category
                cat = info.get(f"category{i}", "")
                concept = info.get(f"concept{i}", "")
                if cat and str(cat).strip():
                    pairs.extend(_slot_pairs(cat, concept))

            if not pairs:
                # 仅在没有编号槽位时回退 legacy，且与编号槽位使用同一配对规则。
                pairs.extend(_slot_pairs(info.get("category", ""), info.get("concept", "")))

            # 同一原始板块的多个槽位聚合成“一行、多概念”，避免重复计数；
            # 中药/创新药等不同原始板块仍分别保留，供合并后的「原分类」展示。
            grouped = {}
            for cat, concept in pairs:
                slot = grouped.setdefault(cat, [])
                for value in _concept_str(concept).split("|"):
                    value = value.strip()
                    if value and value not in slot:
                        slot.append(value)

            if grouped:
                for cat, concepts in grouped.items():
                    record = base_record.copy()
                    record["概念分类"], record["原分类"] = self._apply_merge(cat)
                    record["概念板块"] = "|".join(concepts)
                    records.append(record)
            else:
                # 无概念板块，保留一行（空值）
                record = base_record.copy()
                record["概念分类"] = ""
                record["原分类"] = ""
                record["概念板块"] = ""
                records.append(record)

        return pd.DataFrame(records)

    def _apply_merge(self, cat) -> tuple:
        """板块合并映射。返回 (板块名, 原分类)：

        命中映射（如 中药/创新药）→ ("医药", "中药"/"创新药")：板块名归父，
        原板块名留给下游当「子概念」；未命中 → (原名, "")。
        """
        c = str(cat).strip()
        if c in self.merge:
            return (self.merge[c], c)      # 允许映射到 ""（机构标签不生成板块）
        return (c, "")


def load_config() -> dict:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    config_path = os.path.join(base_dir, "config.json")
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


class DataLoader:
    """
    统一数据加载入口 —— 以 watchlist_concept.json 为唯一数据源
    """

    def __init__(self, data_dir: str = None, config: dict = None):
        if config is None:
            config = load_config()
        self.config = config
        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # = stock_hunter/
        self.data_dir = data_dir or config.get("base_dir", ".") + "/" + config.get("data_dir", "data")
        self._watchlist_path = os.path.join(self.base_dir, "watchlist_concept.json")
        self._watchlist_df: Optional[pd.DataFrame] = None

    def _load_watchlist(self) -> pd.DataFrame:
        """内部缓存：只加载一次 watchlist"""
        if self._watchlist_df is not None:
            return self._watchlist_df

        if not os.path.exists(self._watchlist_path):
            raise FileNotFoundError(
                f"watchlist_concept.json 未在脚本目录找到: {self._watchlist_path}\n"
                f"请确保文件已拷贝到脚本同级目录。"
            )

        loader = WatchlistLoader(category_merge=self.config.get("category_merge"))
        self._watchlist_df = loader.load(self._watchlist_path)
        print(f"  [OK] watchlist_concept.json 加载完成: {len(self._watchlist_df)} 只标的")
        # 统计有概念板块的标的数量
        has_concept = self._watchlist_df["概念板块"].str.strip().ne("").sum()
        print(f"     含概念板块标签: {has_concept} 只（进入打分池）")
        return self._watchlist_df

    def set_watchlist(self, df: pd.DataFrame):
        """外部注入：允许主流程将合并行情后的 watchlist 传回"""
        self._watchlist_df = df

    def load_watchlist(self) -> Optional[pd.DataFrame]:
        """对外接口：加载完整 watchlist"""
        try:
            print(f"[HUNTER] Attempting to load watchlist from: {self._watchlist_path}")
            result = self._load_watchlist()
            print(f"[HUNTER] Watchlist loaded successfully")
            return result
        except FileNotFoundError as e:
            print(f"  [ERROR] {e}")
            print(f"[HUNTER] Watchlist file not found at: {self._watchlist_path}")
            import os
            print(f"[HUNTER] Directory contents: {os.listdir(os.path.dirname(self._watchlist_path))}")
            return None
        except Exception as e:
            print(f"  [ERROR] Unexpected error loading watchlist: {e}")
            import traceback
            traceback.print_exc()
            return None

    def load_concept_summary(self) -> pd.DataFrame:
        """
        生成 Sheet 1: 概念总排名
        按 category 分组统计，使用总得分计算平均分
        注意：WatchlistLoader 已将多 category 股票拆分为多行，每行对应一个精确的 category/concept 对
        """
        df = self._load_watchlist()
        df_pool = df[df["概念板块"].str.strip().ne("")].copy()

        if df_pool.empty:
            return pd.DataFrame()

        summary_rows = []
        # 2026-11-08：二级细分拆解（星轨图「板块贡献度」用）。口径与 sub_concepts 一致：
        # 合并板块用「原分类」当细分子概念，其余按概念板块 | 拆分；一只票可同时计入多个细分
        #（所以各细分之和 ≥ 板块股票数）。落在 `summary_df.attrs["sub_details"]`，
        # 不新增列 ⇒ 不影响 Excel/前端现有表结构。
        sub_details = {}
        # 直接按概念分类分组（已精确拆分，无需 explode）
        for category in sorted(df_pool["概念分类"].unique()):
            if not category:
                continue
            cat_df = df_pool[df_pool["概念分类"] == category].copy()
            # 收集该分类下的细分概念（去重）。
            # 合并板块（医药）用「原分类」当子概念（创新药/中药）；其余沿用概念板块细标签。
            sub_concepts = set()
            for _, _r in cat_df.iterrows():
                _orig = str(_r.get("原分类", "") or "").strip()
                if _orig:
                    sub_concepts.add(_orig)
                    continue
                for c in str(_r.get("概念板块", "") or "").split("|"):
                    c = c.strip()
                    if c:
                        sub_concepts.add(c)
            sub_concepts = sorted(sub_concepts)

            # 每个细分的 股票数 / 得分和 / 涨停数 / 平均分
            _sub_acc = {}
            _has_score = "总得分" in cat_df.columns and cat_df["总得分"].notna().any()
            _has_lu = "涨停" in cat_df.columns
            for _, _r in cat_df.iterrows():
                _orig = str(_r.get("原分类", "") or "").strip()
                _names = ([_orig] if _orig else
                          [c.strip() for c in str(_r.get("概念板块", "") or "").split("|") if c.strip()])
                try:
                    _tot = float(_r.get("总得分", 0) or 0) if _has_score else 0.0
                except Exception:
                    _tot = 0.0
                if _tot != _tot:          # NaN
                    _tot = 0.0
                try:
                    _lu = int(float(_r.get("涨停", 0) or 0)) if _has_lu else 0
                except Exception:
                    _lu = 0
                _code = str(_r.get("代码", "") or "").strip()
                _nm_zh = str(_r.get("名称", "") or "").strip()
                for _nm in dict.fromkeys(_names):
                    _d = _sub_acc.setdefault(_nm, {"细分": _nm, "股票数": 0,
                                                   "得分和": 0.0, "涨停数": 0,
                                                   "_members": []})
                    _d["股票数"] += 1
                    _d["得分和"] += _tot
                    _d["涨停数"] += _lu
                    # 2026-11-08 owner：二级板块下再列**贡献最大的个股**（每细分 ≤10 只）
                    _d["_members"].append((_tot, _lu, _code, _nm_zh))
            _lst = sorted(_sub_acc.values(),
                          key=lambda x: (-x["得分和"], -x["股票数"], x["细分"]))[:12]
            for _d in _lst:
                _d["得分和"] = round(_d["得分和"], 1)
                _d["平均分"] = round(_d["得分和"] / _d["股票数"], 2) if _d["股票数"] else 0.0
                _mem = sorted(_d.pop("_members", []), key=lambda x: (-x[0], -x[1], x[3]))[:10]
                _d["个股"] = [{"代码": m[2], "名称": m[3], "得分": round(m[0], 1), "涨停": m[1]}
                              for m in _mem if m[2] or m[3]]
            sub_details[category] = _lst

            # 使用总得分（D1-D8评分规则）计算平均分
            if "总得分" in cat_df.columns and cat_df["总得分"].notna().any():
                avg_score = round(cat_df["总得分"].fillna(0).mean(), 2)
                limit_up_count = int(cat_df["涨停"].fillna(0).sum()) if "涨停" in cat_df.columns else 0
            elif "涨跌幅" in cat_df.columns and cat_df["涨跌幅"].notna().any():
                # 回退：无总得分时使用涨跌幅*10（兼容旧数据）
                avg_score = round(cat_df["涨跌幅"].fillna(0).mean() * 10, 2)
                limit_up_count = int(cat_df["涨停"].fillna(0).sum()) if "涨停" in cat_df.columns else 0
            else:
                # 无行情数据时回退到基础分
                avg_score = 10.0
                limit_up_count = 0

            # 找到最强细分（按总得分）
            if "总得分" in cat_df.columns and cat_df["总得分"].notna().any():
                cat_df_sorted = cat_df.sort_values("总得分", ascending=False).reset_index(drop=True)
                best_stock = cat_df_sorted.iloc[0]
                best_score = int(best_stock.get("总得分", 0))
            elif "涨跌幅" in cat_df.columns and cat_df["涨跌幅"].notna().any():
                cat_df_sorted = cat_df.sort_values("涨跌幅", ascending=False).reset_index(drop=True)
                best_stock = cat_df_sorted.iloc[0]
                _change = best_stock.get("涨跌幅", 0)
                best_score = int(0 if pd.isna(_change) else float(_change) * 10)
            else:
                cat_df_sorted = cat_df.sort_values("名称", ascending=True).reset_index(drop=True)
                best_stock = cat_df.iloc[0]
                best_score = 10

            summary_rows.append({
                "排名": 0,
                "板块": category,
                "细分数量": len(sub_concepts),
                "平均分": avg_score,
                "涨停数": limit_up_count,
                "最强细分": sub_concepts[0] if len(sub_concepts) > 0 else "",
                "最强细分得分": best_score,
                "前三强": " | ".join([
                    f"{i+1}.{row['名称']}({row['代码']})-{int(row.get('总得分', 0) if '总得分' in row and pd.notna(row.get('总得分')) else 0)}分"
                    for i, (_, row) in enumerate(cat_df_sorted.head(3).iterrows())
                ]),
            })

        summary_df = pd.DataFrame(summary_rows)
        summary_df = summary_df.sort_values("平均分", ascending=False).reset_index(drop=True)
        summary_df["排名"] = range(1, len(summary_df) + 1)
        summary_df.attrs["sub_details"] = sub_details      # 2026-11-08：二级细分拆解
        return summary_df

    def load_detail_ranking(self) -> pd.DataFrame:
        """
        生成 Sheet 2: 概念排名
        按拆分后的概念板块值分组（concept 按 | 拆分，再按 - 拆分取前半部分），按平均分排序
        列：排名 | 概念 | 股票数量 | 平均分 | 最高分 | 涨停数
        """
        df = self._load_watchlist()
        df_pool = df[df["概念板块"].str.strip().ne("")].copy()

        if df_pool.empty:
            return pd.DataFrame()

        rows = []
        for _, row in df_pool.iterrows():
            concept_concept_raw = str(row.get("概念板块", "")).strip()
            if not concept_concept_raw:
                continue
            # 按 | 拆分为子概念
            sub_concepts = [c.strip() for c in concept_concept_raw.split("|") if c.strip()]
            # 对每个子概念按 - 拆分，取前半部分作为分类概念（如"算力芯片-GPU"→"算力芯片"）
            category_concepts = []
            for c in sub_concepts:
                if "-" in c:
                    category_concepts.append(c.split("-")[0].strip())
                else:
                    category_concepts.append(c)
            # 去重
            category_concepts = list(dict.fromkeys(category_concepts))

            score = int(row.get("总得分", 0)) if pd.notna(row.get("总得分", 0)) else 10
            limit_up = int(row.get("涨停", 0)) if pd.notna(row.get("涨停", 0)) else 0
            amount = row.get("成交额", 0) if pd.notna(row.get("成交额", 0)) else 0

            for concept in category_concepts:
                rows.append({
                    "概念": concept,
                    "代码": row.get("代码", ""),
                    "总得分": score,
                    "涨停": limit_up,
                    "成交额": amount,
                })

        df_detail = pd.DataFrame(rows)

        # 按分类概念汇总
        concept_stats = df_detail.groupby("概念").agg({
            "总得分": ["count", "mean", "max", "sum"],
            "涨停": "sum",
            "成交额": "mean",
        }).reset_index()
        concept_stats.columns = ["概念", "股票数量", "平均分", "最高分", "总得分", "涨停数", "平均成交额"]
        concept_stats = concept_stats.sort_values("平均分", ascending=False).reset_index(drop=True)
        concept_stats["排名"] = range(1, len(concept_stats) + 1)
        return concept_stats[["排名", "概念", "股票数量", "平均分", "最高分", "涨停数"]]

    def load_all_sectors(self) -> Dict[str, pd.DataFrame]:
        """
        生成各板块明细 Sheet
        按 category 分组，使用精确的 concept 作为所属板块
        注意：WatchlistLoader 已将多 category 股票拆分为多行，每行对应一个精确的 category/concept 对
        """
        df = self._load_watchlist()
        df_pool = df[df["概念板块"].str.strip().ne("")].copy()

        if df_pool.empty:
            return {}

        sectors = {}
        # 直接按概念分类分组（已精确拆分，无需 explode）
        for category in sorted(df_pool["概念分类"].unique()):
            if not category:
                continue
            cat_df = df_pool[df_pool["概念分类"] == category].copy()

            # 如果有总得分数据，按总得分降序
            if "总得分" in cat_df.columns and cat_df["总得分"].notna().any():
                cat_df = cat_df.sort_values("总得分", ascending=False).reset_index(drop=True)
            else:
                cat_df = cat_df.sort_values("代码").reset_index(drop=True)

            rows = []
            for idx, row in cat_df.iterrows():
                if "涨跌幅" in row and pd.notna(row.get("涨跌幅")):
                    _change = row.get("涨跌幅", 0)
                    score = int(0 if pd.isna(_change) else float(_change) * 10)
                    amount = row.get("成交额", 0) if pd.notna(row.get("成交额")) else 0
                else:
                    score = 10
                    amount = 0

                # 使用拆分后的 concept 前半部分作为子概念分类（如"算力芯片-GPU"→"算力芯片"）
                # 但个股明细中保留完整概念作为解释
                concept_concept_raw = str(row.get("概念板块", "")).strip()
                if not concept_concept_raw:
                    continue
                # 合并板块（医药）：子概念直接用「原分类」（创新药/中药），不再细分到原细标签
                _orig = str(row.get("原分类", "") or "").strip()
                if _orig:
                    category_concepts = [_orig]
                else:
                    sub_concepts = [c.strip() for c in concept_concept_raw.split("|") if c.strip()]
                    category_concepts = []
                    for c in sub_concepts:
                        if "-" in c:
                            category_concepts.append(c.split("-")[0].strip())
                        else:
                            category_concepts.append(c)
                    category_concepts = list(dict.fromkeys(category_concepts))

                for concept in category_concepts:
                    rows.append({
                        "排名": idx + 1,
                        "代码": row.get("代码", ""),
                        "名称": row.get("名称", ""),
                        "所属板块": concept_concept_raw,
                        "子概念": concept,
                        "总得分": int(row.get("总得分", score)),
                        "涨跌幅": row.get("涨跌幅", 0) if pd.notna(row.get("涨跌幅")) else 0,
                        "涨停": int(row.get("涨停", 0)) if pd.notna(row.get("涨停")) else 0,
                        "成交额": row.get("成交额", amount),
                        "D1强势形态且新高": int(row.get("D1强势形态且新高", 0)),
                        "D2强势形态": int(row.get("D2强势形态", 0)),
                        "D4首板资金池": int(row.get("D4首板资金池", 0)),
                        "D5潜在突破10日": int(row.get("D5潜在突破10日", 0)),
                        "D6潜在突破5日": int(row.get("D6潜在突破5日", 0)),
                        "D7持续性": int(row.get("D7持续性", 0)),
                        "D8情绪分数": int(row.get("D8情绪分数", 0)),
                        "D9活跃程度": int(row.get("D9活跃程度", 0)),
                        "D11刚站上5日线": int(row.get("D11刚站上5日线", 0)),
                        "D12趋势性": int(row.get("D12趋势性", 0)),
                        "大成交额额外加分": int(row.get("大成交额额外加分", 0)),
                    })
            sectors[category] = pd.DataFrame(rows)

        return sectors

    def load_six_dim_scores(self) -> Optional[pd.DataFrame]:
        """
        六维评分 —— 当前 watchlist 无此数据，返回 None
        后续可从外部数据源接入
        """
        return None


# --------------- 扩展接口示例（注释） ---------------
# class DatabaseLoader(DataLoaderBase):
#     """数据库数据源示例"""
#     def __init__(self, conn_str: str):
#         self.conn_str = conn_str
#     def load(self, source: str) -> pd.DataFrame:
#         import sqlalchemy
#         engine = sqlalchemy.create_engine(self.conn_str)
#         return pd.read_sql(source, engine)
#
# 使用方式：
# loader = DataLoader()
# loader._loaders[".sql"] = DatabaseLoader("mysql://user:pwd@host/db")
