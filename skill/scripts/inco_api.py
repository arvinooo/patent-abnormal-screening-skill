#!/usr/bin/env python3
"""incoPat 开放数据平台 API 客户端（HTTP，无浏览器）。

前置条件：
  1. 凭据文件 ~/.incopat/api credential（JSON: {"client_id","client_secret","user","password"}，
     权限 600）。可用 INCOPAT_API_CRED 覆盖路径（测试客户端默认 apitest.incopat.com）。
  2. 已开通三个接口：专利信息检索 4.1（按件）、count 5.1 与单字段统计 5.2（按次）。

成本纪律（写死在代码里）：
  - count / oned1 按次计费、返回 0 条记录：数个数一律走它们，不走检索翻页。
  - 检索按件计费：调用方必须传 rows（默认 1）；T21 机构列表默认只取 1 页 20 条。
  - 每次调用累加用量账（cache/api_usage.json）：count/stat 记次数，search 记件数，
    与开放平台后台额度对账。
  - 限速：默认 5 次/秒（手册默认 10，留一倍余量）。
  - 401 先刷新 token 重试一次；429 退避重试；「未授权接口」原样上抛。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

CACHE = os.environ.get("PATENT_CACHE_DIR", "cache")
CRED_FILE = os.environ.get(
    "INCOPAT_API_CRED",
    os.path.join(os.path.expanduser("~"), ".incopat", "api_credential"))

FIELDS = "pn,an,ad,ti-cn,ap-or,patentee,in-or,pat,status-lite"
TOKEN_TTL_MARGIN = 300          # 到期前 5 分钟主动刷新
RATE_LIMIT = float(os.environ.get("INCOPAT_API_RPS", "5"))

_TOK_FILE = os.path.join(CACHE, ".incopat_api_token")
_last_call = 0.0
_usage = None


class IncoApiError(RuntimeError):
    pass


# ---------------------------------------------------------------- 凭据与 token

def load_cred() -> dict:
    if not os.path.exists(CRED_FILE):
        raise IncoApiError(
            "API 凭据不存在：%s（格式 {\"client_id\",\"client_secret\",\"user\",\"password\"}）"
            % CRED_FILE)
    try:
        cred = json.load(open(CRED_FILE))
        for k in ("client_id", "client_secret", "user", "password"):
            if not cred.get(k):
                raise KeyError(k)
        return cred
    except Exception as e:
        raise IncoApiError("API 凭据读取失败：%s" % e)


def base_url() -> str:
    return os.environ.get("INCOPAT_API_BASE", "https://apitest.incopat.com")


def _token(refresh: bool = True) -> str:
    """读缓存 token；过期则用 password（或 refresh_token）换新。"""
    now = time.time()
    rec = {}
    if os.path.exists(_TOK_FILE):
        try:
            rec = json.load(open(_TOK_FILE)) or {}
        except Exception:
            rec = {}
    # 手动写入的 token（无过期时间）当作 30 分钟有效
    exp = rec.get("expires_at") or (now + 1800 if rec.get("access_token") else 0)
    if rec.get("access_token") and now < exp - TOKEN_TTL_MARGIN:
        return rec["access_token"]
    cred = load_cred()
    params = {"client_id": cred["client_id"], "client_secret": cred["client_secret"]}
    if refresh and rec.get("refresh_token"):
        params.update({"grant_type": "refresh_token", "refresh_token": rec["refresh_token"]})
    else:
        params.update({"grant_type": "password", "username": cred["user"],
                       "password": cred["password"]})
    j = _post_raw("/oauth/token", params)
    if not j.get("access_token"):
        # refresh_token 失效（1 天）→ 回退账号密码
        if params["grant_type"] == "refresh_token":
            return _token(refresh=False)
        raise IncoApiError("换 token 失败：%s" % json.dumps(j, ensure_ascii=False)[:180])
    os.makedirs(os.path.dirname(_TOK_FILE), exist_ok=True)
    json.dump({"access_token": j["access_token"],
               "refresh_token": j.get("refresh_token", ""),
               "expires_at": now + int(j.get("expires_in") or 7200)},
              open(_TOK_FILE, "w"))
    return j["access_token"]


# ---------------------------------------------------------------- 底层请求

def _post_raw(path: str, params: dict, timeout: int = 40) -> dict:
    """不带 token 的 POST（/oauth/token 用）；带重试。"""
    global _last_call
    data = urllib.parse.urlencode(params).encode()
    last_err = None
    for attempt in (1, 2, 3):
        try:
            _throttle()
            req = urllib.request.Request(
                base_url() + path, data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"})
            # 代理环境可能失效：直连
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            r = opener.open(req, timeout=timeout)
            return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode())
            except Exception:
                body = {"error": "HTTP %s" % e.code}
            if e.code == 429 and attempt < 3:
                time.sleep(2 * attempt)
                continue
            return body              # 计费规则：code!=200 不计费
        except Exception as e:
            last_err = e
            time.sleep(1.5 * attempt)
    raise IncoApiError("请求失败 %s：%s" % (path, last_err))


def _throttle():
    global _last_call
    wait = _last_call + 1.0 / RATE_LIMIT - time.time()
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()


def _usage_add(kind: str, n: int):
    global _usage
    if _usage is None:
        try:
            _usage = json.load(open(os.path.join(CACHE, "api_usage.json")))
        except Exception:
            _usage = {"count_calls": 0, "stat_calls": 0, "search_records": 0}
    _usage[kind] = _usage.get(kind, 0) + n
    try:
        os.makedirs(CACHE, exist_ok=True)
        json.dump(_usage, open(os.path.join(CACHE, "api_usage.json"), "w"), indent=1)
    except Exception:
        pass


def _api(path: str, params: dict, retry_auth: bool = True) -> dict:
    """带 token 的业务调用；401 时刷新 token 重试一次。"""
    p = dict(params)
    p["access_token"] = _token()
    j = _post_raw(path, p)
    if j.get("code") == 401 or (j.get("status") is False and "登录" in str(j.get("message", ""))):
        if retry_auth:
            os.remove(_TOK_FILE) if os.path.exists(_TOK_FILE) else None
            return _api(path, params, retry_auth=False)
    return j


# ---------------------------------------------------------------- 三个业务方法

def count(expr: str) -> int:
    """检索式计数（5.1）。返回命中总数；接口异常上抛 IncoApiError。"""
    j = _api("/api/search/count/%s" % load_cred()["client_id"], {"incoExp": expr})
    if j.get("status") is not True:
        raise IncoApiError("count 失败：%s | %s" % (str(j.get("message"))[:120], expr[:80]))
    _usage_add("count_calls", 1)
    return int(j["result"])


def stat_by_field(expr: str, as_field: str, rows: int = 10) -> dict:
    """单字段分组统计（5.2）。返回 {字段值: 数量}，如 {"4": 12}（pat=4 即发明授权）。

    rows 上限由账号权限决定（测试号默认 10）；超过报「返回行数超过最大数」。
    """
    j = _api("/api/analysis/oned1/%s" % load_cred()["client_id"],
             {"incoExp": expr, "asField": as_field, "rows": str(rows)})
    if j.get("status") is not True:
        raise IncoApiError("统计失败：%s | %s" % (str(j.get("message"))[:120], expr[:80]))
    _usage_add("stat_calls", 1)
    res = j.get("result") or {}
    return {str(k): int(v) for k, v in res.items()} if isinstance(res, dict) else {}


def search(expr: str, fields: str = None, rows: int = 1, frm: int = 0) -> dict:
    """检索取记录（4.1，按件计费）。返回 {total, rows:[{字段:值}]}。

    调用方约束：rows 默认 1；T21 机构列表传 20；禁止无脑大翻页。
    """
    j = _api("/api/search/incosearch/%s" % load_cred()["client_id"],
             {"incoExp": expr, "incoFields": fields or FIELDS,
              "from": str(frm), "rows": str(rows)})
    if j.get("status") is not True:
        raise IncoApiError("检索失败：%s | %s" % (str(j.get("message"))[:120], expr[:80]))
    res = j.get("result") or {}
    got = res.get("rows") or []
    _usage_add("search_records", len(got))
    return {"total": int(res.get("total") or 0), "rows": got}


# ---------------------------------------------------------------- 判定捷径

def inventor_count(name: str, start: str, end: str) -> int:
    """T20：窗口内件数（原始计数，重名名处理由调用方负责）。"""
    return count("IN=(%s) AND AD=[%s TO %s]" % (name, start, end))


def inventor_intersection(name: str, others: list[str], start: str, end: str) -> int:
    """T20 剔重名：与任一共同发明人的交集计数。others 为空时返回 -1。"""
    if not others:
        return -1
    n = 0
    for o in others[:3]:
        n += count("IN=(%s) AND IN=(%s) AND AD=[%s TO %s]" % (name, o, start, end))
    return n


def inventor_orgs(name: str, start: str, end: str, max_pages: int = 1) -> dict:
    """T21：窗口内记录的申请人列表（去重后）。

    只取 an + ap-or 字段；默认 1 页 20 条，判定阈值 ≥3 组通常一页可定；
    明细不足时调用方再传 max_pages=2。
    """
    expr = "IN=(%s) AND AD=[%s TO %s]" % (name, start, end)
    orgs: list[str] = []
    seen_an: set[str] = set()
    total = None
    for page in range(max_pages):
        r = search(expr, fields="an,ap-or", rows=20, frm=page * 20)
        total = r["total"]
        for row in r["rows"]:
            an = row.get("an")
            if not an or an in seen_an:
                continue
            seen_an.add(an)
            for o in (row.get("ap-or") or "").replace("；", ";").split(";"):
                o = o.strip()
                if o and o not in orgs:
                    orgs.append(o)
        if (page + 1) * 20 >= total or not r["rows"]:
            break
    return {"total": total, "orgs": orgs, "records": len(seen_an)}


def granted_invention(app: str, base_date: str) -> dict:
    """T23：到基准日为止的授权发明数（pat=4），按统计接口分组，0 件记录。

    PNC=(CN) 限定中国文本，与浏览器版「发明授权」统计同口径（不 含海外同族）。
    """
    base = (base_date or "").replace("-", "")[:8] or time.strftime("%Y%m%d")
    expr = "AP=(%s) AND AD=[19850101 TO %s] AND PNC=(CN)" % (app, base)
    stat = stat_by_field(expr, "pat")
    n = int(stat.get("4", 0))
    out = {"applicant": app, "base_date": base, "expr": expr,
           "granted_invention": n, "has": n >= 1, "source": "api-stat", "rows": []}
    if n == 1:
        # 唯一一件：只取 pat=(4) 的那件公开号（不带 pat 限定会混入 A 文本），再核对权利人
        r = search(expr + " AND pat=(4)", fields="pn", rows=5)
        pubs = [x.get("pn") for x in r.get("rows") or [] if x.get("pn")]
        out["single_pubs"] = pubs
    return out


def patent_party(pub: str, applicant: str) -> dict:
    """T23 权利人核对：同一主体判定，走 count（0 件记录）。"""
    expr = "PN=(%s) AND AP-OR=(%s) AND PATENTEE=(%s)" % (pub, applicant, applicant)
    try:
        n = count(expr)
        return {"pub": pub, "applicant": applicant, "same": n >= 1, "expr": expr}
    except IncoApiError as e:
        return {"pub": pub, "applicant": applicant, "same": None, "error": str(e)}


def usage() -> dict:
    global _usage
    if _usage is None:
        try:
            _usage = json.load(open(os.path.join(CACHE, "api_usage.json")))
        except Exception:
            _usage = {"count_calls": 0, "stat_calls": 0, "search_records": 0}
    return dict(_usage)


if __name__ == "__main__":
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("expr", nargs="?", help="检索式（默认跑三条已知答案自检）")
    a.add_argument("--selftest", action="store_true")
    args = a.parse_args()
    if args.expr:
        print(json.dumps({"count": count(args.expr)}, ensure_ascii=False))
    else:
        ok = (count("IN=(代怡) AND AD=[20240422 TO 20250422]") == 26
              and count("AP=(广东美的白色家电技术创新中心有限公司)") == 2801
              and count("PN=(CN113378719B) AND AP-OR=(北京清维如风科技有限公司)"
                        " AND PATENTEE=(北京清维如风科技有限公司)") == 1)
        print("自检（26/2801/1）：%s" % ("通过 ✅" if ok else "未通过 ❌"))
        print("用量：%s" % json.dumps(usage(), ensure_ascii=False))
