#!/usr/bin/env python3
"""香橼树登录与凭据管理。

用法:
    python3 scripts/xys_login.py --save --user <账号> --password <密码>
    python3 scripts/xys_login.py --check       # 已登录直接过，未登录按凭据自动登录
    python3 scripts/xys_login.py --status      # 看凭据文件位置与账号（不显示密码）

凭据文件：~/.xys/credential（权限 600），可用 XYS_CREDENTIAL_FILE 覆盖。
该文件不进 skill、不进仓库、不进日志。
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import inco_client as INCO

XYS = "https://main.xysip.com/#/pt/orgData/agentYearStatistics"
HOST = "xysip.com"
CRED = os.path.expanduser(os.environ.get("XYS_CREDENTIAL_FILE", "~/.xys/credential"))
USER_SEL = 'input[placeholder="用户名/手机号"]'
PASS_SEL = 'input[placeholder="密码"]'


def load_credential() -> tuple[str, str] | None:
    if not os.path.exists(CRED):
        return None
    try:
        d = json.load(open(CRED, encoding="utf-8"))
    except Exception:
        return None
    u, p = (d.get("user") or "").strip(), (d.get("password") or "").strip()
    return (u, p) if u and p else None


def save_credential(user: str, password: str) -> str:
    os.makedirs(os.path.dirname(CRED), exist_ok=True)
    tmp = CRED + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"user": user, "password": password}, f, ensure_ascii=False)
    os.replace(tmp, CRED)
    os.chmod(CRED, 0o600)
    return CRED


def _tab(sid: str) -> str:
    """本会话窗口内的香橼树标签页；没有就开一个。"""
    win = INCO._session_window(sid)
    d = INCO._bsk("tab", "list", "--session", sid, "--json")
    tabs = (d.get("tabs") if isinstance(d, dict) else []) or []
    if win is not None:
        mine = [t for t in tabs if str(t.get("window_id")) == str(win)]
        tabs = mine or tabs
    for t in tabs:
        if HOST in (t.get("url") or ""):
            return str(t.get("tab_id"))
    d = INCO._bsk("tab", "create", "--session", sid, "--url", XYS, "--json")
    tid = str(d.get("tab_id") or "")
    if not tid:
        raise INCO.IncoError("无法打开香橼树标签页：%s" % d)
    for _ in range(10):
        time.sleep(1.5)
        if INCO._tab_url(sid, tid).startswith("http"):
            break
    return tid


def _state(sid: str, tid: str) -> dict:
    code = ("JSON.stringify({url:location.href,"
            "user:!!document.querySelector(%r),"
            "pass:!!document.querySelector(%r),"
            "body:(document.body.innerText||'').slice(0,300)})" % (USER_SEL, PASS_SEL))
    d = INCO.js(code, sid, tid)
    return d if isinstance(d, dict) else {}


def is_logged_in(sid: str | None = None, tid: str | None = None) -> bool:
    sid = sid or INCO.session()
    tid = tid or _tab(sid)
    st = _state(sid, tid)
    if not st.get("user") and not st.get("pass"):
        # 登录表单不在；确保不是停在白屏
        return "xysip.com" in (st.get("url") or "")
    return False


def login(user: str, password: str, sid: str | None = None,
          tid: str | None = None) -> dict:
    sid = sid or INCO.session()
    tid = tid or _tab(sid)
    INCO.goto(XYS, wait=3, sid=sid, tid=tid)
    time.sleep(2)
    st = _state(sid, tid)
    if not st.get("user") or not st.get("pass"):
        if is_logged_in(sid, tid):
            return {"ok": True, "action": "already", "url": st.get("url")}
        return {"ok": False, "error": "登录页未就绪（找不到账号/密码输入框）", "state": st}

    INCO._fill(USER_SEL, user, sid, tid)
    INCO._fill(PASS_SEL, password, sid, tid)
    d = INCO.js(
        "(()=>{const b=[...document.querySelectorAll('button')]"
        ".find(x=>x.innerText.trim()==='登录');"
        "if(!b)return JSON.stringify({error:'no login button'});"
        "b.click();return JSON.stringify({ok:1});})()", sid, tid)
    if d.get("error"):
        return {"ok": False, "error": d["error"]}
    time.sleep(6)
    ok = is_logged_in(sid, tid)
    st = _state(sid, tid)
    return {"ok": ok, "action": "login", "user": user,
            "url": st.get("url"), "error": None if ok else "登录后仍停在登录页"}


def ensure_login(force: bool = False) -> dict:
    cred = load_credential()
    if not force and is_logged_in():
        return {"ok": True, "action": "already"}
    if not cred:
        return {"ok": False, "action": "need_credential",
                "error": f"未登录且无凭据文件（{CRED}）。先跑 "
                         f"`python3 scripts/xys_login.py --save`。"}
    r = login(cred[0], cred[1])
    r.setdefault("action", "login")
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="香橼树登录与凭据管理")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--user")
    ap.add_argument("--password")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--force", action="store_true", help="已在登录态也重走登录表单")
    a = ap.parse_args(argv)
    if a.status:
        print(f"凭据文件：{CRED}")
        print(f"状态：{'存在' if os.path.exists(CRED) else '不存在'}")
        if os.path.exists(CRED):
            print(f"权限：{oct(os.stat(CRED).st_mode & 0o777)}")
            cred = load_credential()
            print(f"账号：{cred[0] if cred else '格式不对'}")
        return 0
    if a.save:
        user = a.user or input("香橼树账号：").strip()
        pwd = a.password or getpass.getpass("香橼树密码（不回显）：")
        if not user or not pwd:
            print("账号或密码为空", file=sys.stderr)
            return 2
        print(f"已保存凭据到 {save_credential(user, pwd)}（权限 600）")
        return 0
    if a.check:
        r = ensure_login(force=a.force)
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ok") else 1
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
