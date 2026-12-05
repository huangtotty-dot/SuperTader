# -*- coding: utf-8 -*-
"""网络安全板块整合（2026-12-05，owner：一级分类太零散，做一次整合）。

两件事：
1) **一级整合**：把「主营就是网安」但主板块挂在别处的 7 只，主板块改为 网络安全
   （原主板块保留为后续槽，不丢标签）：
     002439 启明星辰（华为产业链）、300352 北信源（华为产业链）、300369 绿盟科技（华为产业链）、
     688561 奇安信-U（华为产业链）、688023 安恒信息（数据要素）、300579 数字认证（金融）、
     300454 深信服（云计算）。
   媒体/平台类（人民网、新华网、华数传媒）与 OS 类（麒麟信安）不搬，保留原主板块。
2) **二级整合**：把 网络安全 槽内 45 个零散细分归并为 7 组：
   密码与身份认证 / 数据安全 / 边界与云安全 / 安全运营与服务 / 终端与移动安全 /
   网络可视化与流量安全 / 内容与AI安全。
   只改 网络安全 槽的 concept 串；其它槽（量子科技、数据要素、商业航天等）原样保留。

用法：python stock_hunter/tag_cybersec_reagg_20261205.py [--apply]
备份：tmp/cybersec_reagg_backup_YYYYmmdd_HHMMSS.json
"""
import argparse
import json
import os
import shutil
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WL = os.path.join(ROOT, "stock_hunter", "watchlist_concept.json")
BACKUP_DIR = os.path.join(ROOT, "tmp")
CAT = "网络安全"

ORDER = ["密码与身份认证", "数据安全", "边界与云安全", "安全运营与服务",
         "终端与移动安全", "网络可视化与流量安全", "内容与AI安全"]

DESCS = {
    "密码与身份认证": "PKI/CA、电子签名、商用密码与身份管理（含抗量子密码）。",
    "数据安全": "数据分类分级、防泄漏、电子取证、隐私计算与保密存储。",
    "边界与云安全": "防火墙、VPN/零信任、SASE、WAF、漏洞与攻击面、云安全与策略可视化。",
    "安全运营与服务": "SOC/MSS/MDR 托管、应急响应、集成运维、靶场与安全测试。",
    "终端与移动安全": "终端/主机安全、移动办公与移动应用、专用安全终端、操作系统安全。",
    "网络可视化与流量安全": "DPI、流量分析、网络可视化、内容与行为审计。",
    "内容与AI安全": "内容审核、舆情治理、数字水印/鉴伪、AI 安全与大模型安全。",
}

MAP = {
    "移动应用安全": ["终端与移动安全"],
    "内容安全与智能审核": ["内容与AI安全"],
    "内容安全与审核服务": ["内容与AI安全"],
    "防火墙与零信任": ["边界与云安全"],
    "数据安全": ["数据安全"],
    "安全运营与托管服务": ["安全运营与服务"],
    "密码与身份认证": ["密码与身份认证"],
    "网络安全运营": ["安全运营与服务"],
    "抗量子密码": ["密码与身份认证"],
    "网络可视化": ["网络可视化与流量安全"],
    "网络内容安全": ["内容与AI安全"],
    "云安全与SaaS安全服务": ["边界与云安全"],
    "云安全与CDN": ["边界与云安全"],
    "零信任与SASE": ["边界与云安全"],
    "内容安全与AI鉴伪": ["内容与AI安全"],
    "数字版权保护与数字水印": ["内容与AI安全"],
    "电子数据取证": ["数据安全"],
    "网络空间安全": ["安全运营与服务"],
    "安全隔离与数据交换": ["边界与云安全"],
    "网络内容与行为审计": ["网络可视化与流量安全"],
    "网络安全综合平台": ["安全运营与服务"],
    "AI安全": ["内容与AI安全"],
    "数字水印与内容溯源": ["内容与AI安全"],
    "身份认证与电子签名": ["密码与身份认证"],
    "保密安全": ["数据安全"],
    "网络设备与安全": ["边界与云安全"],
    "安全运营与应急响应": ["安全运营与服务"],
    "云安全与SASE": ["边界与云安全"],
    "安全托管与MDR": ["安全运营与服务"],
    "网络安全集成与运维": ["安全运营与服务"],
    "内容安全与舆情治理": ["内容与AI安全"],
    "内容安全与模型安全": ["内容与AI安全"],
    "数据安全与云安全": ["数据安全", "边界与云安全"],
    "边界安全与防火墙": ["边界与云安全"],
    "云安全": ["边界与云安全"],
    "操作系统与云计算安全": ["终端与移动安全"],
    "安全策略可视化": ["边界与云安全"],
    "网络靶场与安全测试": ["安全运营与服务"],
    "DPI与流量智能": ["网络可视化与流量安全"],
    "内容安全与深度合成鉴伪": ["内容与AI安全"],
    "商用密码": ["密码与身份认证"],
    "终端安全与威胁检测": ["终端与移动安全"],
    "漏洞与攻击面管理": ["边界与云安全"],
    "Web应用安全": ["边界与云安全"],
    "安全通信与移动办公": ["终端与移动安全"],
    "专用安全终端与测控安全": ["终端与移动安全"],
    "商用密码与安全传输": ["密码与身份认证"],
    "身份与终端安全": ["终端与移动安全"],
}

MOVE_PRIMARY = ["002439", "300352", "300369", "688561", "688023", "300579", "300454"]


def slots(r):
    out = []
    for i in range(1, 10):
        cat = str(r.get(f"category{i}", "") or "")
        con = str(r.get(f"concept{i}", "") or "")
        if cat or con:
            out.append((i, cat, con))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.load(open(WL, encoding="utf-8"))
    changed_con = changed_primary = 0
    for code, r in data.items():
        if not isinstance(r, dict):
            continue
        ss = slots(r)
        if not any(cat == CAT for _, cat, _ in ss):
            continue
        # 二级归并
        new_ss = []
        for i, cat, con in ss:
            if cat == CAT:
                groups = []
                for lab in str(con).split("|"):
                    lab = lab.strip()
                    if not lab:
                        continue
                    for g in MAP.get(lab, []):
                        if g not in groups:
                            groups.append(g)
                groups.sort(key=lambda g: ORDER.index(g) if g in ORDER else 99)
                new_con = "|".join(groups)
                if new_con != con:
                    changed_con += 1
                    print(f"[二级] {code} {r.get('name')}: {con} -> {new_con}")
                con = new_con
            new_ss.append((i, cat, con))
        # 一级整合（只对纯网安名单）
        if code in MOVE_PRIMARY:
            idx = next(k for k, (_, cat, _) in enumerate(new_ss) if cat == CAT)
            if idx != 0:
                new_ss.insert(0, new_ss.pop(idx))
                changed_primary += 1
                print(f"[一级] {code} {r.get('name')}: 主板块 -> {CAT}")
            r["cybersec_primary_move_20261205"] = "主营网安，置为一级网络安全；原主板块保留为后续槽"
        # 回写槽位（清空后按新顺序写）
        for i in range(1, 10):
            r.pop(f"category{i}", None)
            r.pop(f"concept{i}", None)
        for pos, (_, cat, con) in enumerate(new_ss, 1):
            r[f"category{pos}"] = cat
            r[f"concept{pos}"] = con
        r.setdefault("concept_desc", {})
        for g in ORDER:
            r["concept_desc"].setdefault(g, DESCS[g])
        r["cybersec_reagg_20261205"] = "2026-12-05 网络安全二级归并（7 组）"
        r["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"二级改写 {changed_con} 处；一级搬移 {changed_primary} 只")
    if not args.apply:
        print("（dry-run，未写盘）")
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    bak = os.path.join(BACKUP_DIR, time.strftime("cybersec_reagg_backup_%Y%m%d_%H%M%S.json"))
    shutil.copy2(WL, bak)
    with open(WL, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("已写盘；备份", bak)


if __name__ == "__main__":
    main()
