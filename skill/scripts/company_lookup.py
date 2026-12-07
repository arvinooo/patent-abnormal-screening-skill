#!/usr/bin/env python3
"""主体步企业资质取数（天眼查）：去重、跳过不适用主体、缓存优先、额度耗尽即停。

用法:
    python3 scripts/company_lookup.py --apps-file apps.json      # ["A公司", …]
    python3 scripts/company_lookup.py --apps "A公司,B公司"

规则:
  - 院校、医院、研究所不适用 T23–T27，也不可能是专精特新，查了纯浪费。
  - 自然人没有工商主体，T24 直接按申请人栏判，不用查。
  - 同一主体多案只查一次；命中缓存不花钱（缓存 90 天）。
  - 专精特新取自天眼查 tags（「小巨人」=国家级、「专精特新中小企业」=省级），
    荣誉不单独调用接口。

输出: 一行 JSON
  results[]  每家的 status（ok / skipped_school / skipped_person / missing / not_found / quota_exhausted）
              + reg（参保人数、国标行业、经营范围等）+ honor（专精特新档位）
  summary    花了多少次调用、命中多少缓存、因额度耗尽剩多少
依赖: tyc-cli（优先已安装/已缓存二进制，回退 npx -y tyc-cli@latest），
      OAuth 登录态在 ~/.tyc/config.json（`npx -y tyc-cli@latest login`）。
"""
from __future__ import annotations

import argparse
import json
import os
import glob
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cache

SCHOOL = re.compile(r"大学|学院|学校|研究所|研究院|科学院|医院|疾病预防控制中心|检测中心|"
                    r"事业单位|管理局|委员会|协会|学会|中心$")
PERSON = re.compile(r"^[\u4e00-\u9fa5·]{2,4}$")
CREDIT = re.compile(r"积分余额不足|积分不足|402")


def _tyc_bin() -> list[str]:
    """优先用已安装/已缓存的 tyc 可执行文件，避免每次 npx 重新解析（慢且要联网）。"""
    hit = shutil.which("tyc")
    if hit:
        return [hit]
    cached = sorted(glob.glob(os.path.expanduser("~/.npm/_npx/*/node_modules/.bin/tyc")))
    if cached:
        return [cached[-1]]
    return ["npx", "-y", "tyc-cli@latest"]


TYC = _tyc_bin() + ["company", "registration-info"]


def _tag_honor(tags) -> dict:
    """天眼查 tags → 专精特新档位。tags 是分号串，含「专精特新中小企业」即省级。"""
    txt = tags if isinstance(tags, str) else ";".join(map(str, tags or []))
    level = ""
    if "小巨人" in txt:
        level = "国家级小巨人"
    elif "专精特新中小企业" in txt:
        level = "省级专精特新"
    return {"waived": bool(level), "level": level, "names": [], "levels": [],
            "note": "取自天眼查 tags"}


def _tyc_reg(name: str, timeout: int = 90) -> dict:
    """天眼查工商登记。字段映射见模块 docstring；额度耗尽与查无主体在 main 里分流。"""
    r = subprocess.run(TYC + [name, "--compact"], capture_output=True, text=True,
                       timeout=timeout)
    try:
        d = json.loads(r.stdout)
    except ValueError:
        return {"_error": "quota_or_auth", "_raw": (r.stdout + r.stderr)[:200]}
    base = (d.get("sources") or {}).get("base") or d.get("base") or {}
    raw = (r.stdout + r.stderr)[:200]
    if not base:
        # 区分查无主体（candidates 空）与额度/调用失败（message/402/额度字样）
        txt = json.dumps(d, ensure_ascii=False)
        if d.get("section") == "not_found" or '"candidates":[]' in txt:
            return {"_error": "not_found", "_raw": raw}
        if "402" in txt[:120] or "额度" in txt[:200] or "登录" in txt[:200]:
            return {"_error": "quota_or_auth", "_raw": raw}
        return {"_error": "not_found", "_raw": raw}
    tags = base.get("tags") or ""
    if isinstance(tags, list):
        tags = ";".join(map(str, tags))
    return {
        "企业名称": base.get("name") or name,
        "参保人数": base.get("socialStaffNum"),
        "国标行业": base.get("industry"),
        "经营范围": base.get("businessScope"),
        "成立日期": (base.get("estiblishTime") or "")[:10],
        "企业类型": base.get("companyOrgType"),
        "法定代表人": base.get("legalPersonName"),
        "登记状态": base.get("regStatus"),
        "tags": tags,
        "_source": "天眼查",
    }


def _reg_brief(reg: dict) -> dict:
    keys = ("企业名称", "参保人数", "国标行业", "经营范围", "成立日期", "企业类型",
            "法定代表人", "登记状态", "注册资本", "tags")
    out = {k: reg.get(k) for k in keys if reg.get(k) not in (None, "")}
    if "无匹配项" in reg:
        out["missing"] = True
    if "积分余额不足" in json.dumps(reg, ensure_ascii=False):
        out["error"] = "credit_exhausted"
    return out


def _cached(ns: str, key: str, days: int) -> dict | None:
    rec = cache._load(ns).get(key)
    if not rec or not cache._schema_ok(ns, rec) or cache._age_days(rec) > days:
        return None
    return rec


def _store(ns: str, key: str, payload: dict) -> None:
    if not payload:
        return
    store = cache._load(ns)
    rec = dict(payload)
    rec.setdefault("_schema", cache.SCHEMA.get(ns, 1))
    rec.setdefault("_fetched", __import__("time").strftime("%Y-%m-%d"))
    store[key] = rec
    cache._save(ns, store)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="企业资质批量取数（天眼查，缓存优先）")
    ap.add_argument("--apps-file", help="JSON 文件：申请人字符串数组")
    ap.add_argument("--apps", help="逗号分隔的申请人")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--max-age", type=int, default=90)
    a = ap.parse_args(argv)

    if a.apps_file:
        apps = json.load(open(a.apps_file, encoding="utf-8"))
    elif a.apps:
        apps = [x.strip() for x in a.apps.split(",") if x.strip()]
    else:
        print(json.dumps({"error": "需要 --apps-file 或 --apps"}, ensure_ascii=False))
        return 2

    seen, results = set(), []
    live = cached = 0
    quota_dead = False            # 天眼查额度耗尽后整批停调，剩余记 not_checked
    for name in apps:
        if not name or name in seen:
            continue
        seen.add(name)
        if SCHOOL.search(name):
            results.append({"applicant": name, "status": "skipped_school",
                            "note": "院校/医院/研究所：T23–T27 不适用，不可能是专精特新"})
            continue
        if PERSON.fullmatch(name):
            results.append({"applicant": name, "status": "skipped_person",
                            "note": "自然人：无工商主体，T24 按申请人栏判"})
            continue
        # 缓存命中：工商 + tags（专精特新档位由 tags 推）
        reg_c = None if a.no_cache else _cached("company", name, a.max_age)
        if reg_c:
            cached += 1
            results.append({"applicant": name, "status": "ok", "source": "cache",
                            "reg": _reg_brief(reg_c),
                            "honor": _tag_honor(reg_c.get("tags"))})
            continue
        if quota_dead:
            results.append({"applicant": name, "status": "not_checked",
                            "note": "天眼查额度已耗尽，本批未调用"})
            continue
        reg = _tyc_reg(name)
        live += 1
        if reg.get("_error") == "quota_or_auth":
            quota_dead = True
            results.append({"applicant": name, "status": "quota_exhausted",
                            "note": "天眼查额度不足或登录失效，未取到工商数据", "reg": reg})
            continue
        if reg.get("_error"):    # 查无此主体 ≠ 额度问题：记 not_found，不触发停调
            results.append({"applicant": name, "status": "not_found",
                            "note": "天眼查范围搜索无精确匹配", "reg": reg})
            continue
        _store("company", name, reg)
        results.append({"applicant": name, "status": "ok", "source": "tyc",
                        "reg": _reg_brief(reg),
                        "honor": _tag_honor(reg.get("tags"))})

    print(json.dumps({"results": results,
                      "summary": {"applicants": len(results), "live_calls": live,
                                  "cache": cached,
                                  "quota_exhausted": sum(1 for r in results
                                                         if r["status"] == "quota_exhausted"),
                                  "skipped": sum(1 for r in results
                                                 if r["status"].startswith("skipped"))}},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
