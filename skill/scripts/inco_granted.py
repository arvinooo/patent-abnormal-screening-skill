#!/usr/bin/env python3
"""T23 授权发明专利：API 优先（统计接口分组计数，0 件记录），浏览器回退。

用法:
    python3 scripts/inco_granted.py --json apps.json        # [{"applicant":"…","base_date":"2025-08-14"}, …]
    python3 scripts/inco_granted.py --apps "A公司,B公司" --base-date 2025-08-14

输出: 一行 JSON，results 逐申请人给出 granted_invention / mode / source。
缓存: 命名空间 granted，键 = 申请人|基准日，90 天；命中不重复取数。
API 口径（~/.incopat/api_credential 存在时启用）：
  AP=(申请人) AND AD=[19850101 TO 基准日] AND PNC=(CN)，单字段统计按 pat 分组，
  pat=4（发明授权）即授权数；恰好 1 件时检索 pat=(4) 取公开号核对 AP-OR=PATENTEE。
无 API 凭据时回退浏览器版 inco_client.granted_invention_batch（翻页数尾码 B）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cache

try:
    import inco_api as API
    API_ready = os.path.exists(API.CRED_FILE)
except Exception:
    API = None
    API_ready = False

import inco_client as INCO

NS = "granted"
MAX_AGE = 90


def _get(applicant: str, base: str) -> dict | None:
    rec = cache._load(NS).get(f"{applicant}|{base}")
    if not rec or not cache._schema_ok(NS, rec) or cache._age_days(rec) > MAX_AGE:
        return None
    return rec


def _set(applicant: str, base: str, payload: dict) -> None:
    store = cache._load(NS)
    rec = dict(payload)
    rec.setdefault("_schema", cache.SCHEMA.get(NS, 1))
    rec["_fetched"] = payload.get("_fetched") or __import__("time").strftime("%Y-%m-%d")
    store[f"{applicant}|{base}"] = rec
    cache._save(NS, store)


def _api_path() -> bool:
    return API_ready


def _check_single_party(results: list[dict]) -> None:
    """授权数恰好 1 的申请人：核对唯一一件的申请人(原始)与当前权利人是否一致。

    不一致 → 这件属于受让/转出，不能算作该申请人的研发积累（T23 视为 0）。
    核对结果写回缓存字段：single_pub / same_party / party_error。
    """
    for rec in results:
        if rec.get("granted_invention") != 1:
            continue
        if rec.get("same_party") is not None:
            continue
        ap = rec.get("applicant") or ""
        pub = rec.get("single_pub") or ""
        if not pub:
            rows = rec.get("rows")
            if isinstance(rows, list) and rows:
                pub = rows[0].get("pub") or ""
        if not pub and ap and rec.get("base_date"):
            # 单件公开号补取：API 取 pat=(4) 的那件；浏览器取首页行
            if _api_path():
                g = API.granted_invention(ap, rec["base_date"])
                pub = (g.get("single_pubs") or [""])[0]
            else:
                g = INCO.granted_invention(ap, rec["base_date"])
                rows = g.get("rows") or []
                pub = (rows[0].get("pub") or "") if rows else ""
        if not pub:
            rec["party_error"] = "唯一授权发明的公开号没取到"
            continue
        if _api_path():
            p = API.patent_party(pub, ap)
        else:
            p = INCO.patent_party(pub, ap)
        rec["single_pub"] = pub
        rec["same_party"] = p.get("same")
        if p.get("error"):
            rec["party_error"] = p["error"]
        if rec.get("same_party") is not None:
            _set(ap, rec.get("base_date") or "", rec)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="批量查授权发明专利（T23）")
    ap.add_argument("--json", help="JSON 文件：[{applicant, base_date}, …]")
    ap.add_argument("--apps", help="逗号分隔的申请人")
    ap.add_argument("--base-date", help="统一基准日 YYYY-MM-DD（与 --apps 搭配）")
    ap.add_argument("--chunk", type=int, default=10, help="每批申请人数量，默认 10")
    ap.add_argument("--no-cache", action="store_true", help="不吃缓存，强制重查")
    ap.add_argument("--cache-only", action="store_true", help="只读缓存，未命中记 null 不查")
    a = ap.parse_args(argv)

    items: list[dict] = []
    if a.json:
        items = json.load(open(a.json, encoding="utf-8"))
    elif a.apps:
        items = [{"applicant": x.strip(), "base_date": a.base_date or ""}
                 for x in a.apps.split(",") if x.strip()]
    if not items:
        print(json.dumps({"error": "需要 --json 或 --apps"}, ensure_ascii=False))
        return 2

    results: list[dict] = []
    todo: list[tuple[str, str]] = []
    seen = set()
    for it in items:
        ap_name = it.get("applicant") or ""
        base = (it.get("base_date") or "").replace("-", "")[:8]
        key = (ap_name, base)
        if not ap_name or key in seen:
            continue
        seen.add(key)
        hit = None if a.no_cache else _get(ap_name, base)
        if hit:
            rec = dict(hit)
            rec.setdefault("applicant", ap_name)
            rec.setdefault("base_date", base)
            rec["source"] = "cache"
            results.append(rec)
        else:
            todo.append(key)

    if todo and a.cache_only:
        for key in todo:
            results.append({"applicant": key[0], "base_date": key[1],
                            "granted_invention": None, "source": "cache-miss"})
        todo = []
    if todo:
        for key in todo:
            rec = None
            if _api_path():
                try:
                    rec = API.granted_invention(key[0], key[1])
                    rec["mode"] = "api-stat"
                except Exception as e:
                    rec = {"applicant": key[0], "base_date": key[1],
                           "granted_invention": None, "mode": "api", "error": str(e)[:160]}
            if rec is None or rec.get("granted_invention") is None:
                batch = INCO.granted_invention_batch([key], chunk=1)
                rec = batch.get(key[0]) or {"applicant": key[0], "base_date": key[1],
                                            "granted_invention": None,
                                            "error": "批量结果缺失"}
                rec.setdefault("mode", "browser-fallback")
            rec["source"] = "live"
            _set(key[0], key[1], rec)
            results.append(rec)

    _check_single_party(results)

    print(json.dumps({"results": results,
                      "summary": {"total": len(results),
                                  "live": sum(1 for r in results if r.get("source") == "live"),
                                  "cache": sum(1 for r in results if r.get("source") == "cache")}},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
