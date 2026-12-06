#!/usr/bin/env python3
"""把 Secrets / Variables 一键写进 GitHub 仓库（换机器人上线用）。

用法：
    set GH_TOKEN=github_pat_xxx        # 需要 repo 权限（classic 勾 repo + workflow）
    set GH_REPO=owner/repo

    python tools/gh_setup.py --list
    python tools/gh_setup.py --secrets secrets.json --vars vars.json
    python tools/gh_setup.py --secrets secrets.json --dry-run

secrets.json / vars.json 都是 {"名字": "值", ...}。
secret 走 libsodium sealed box 加密（GitHub 要求），变量直接 PUT。

需要的 token 权限（二选一）：
  classic：勾 repo + workflow（还要是仓库 admin，否则写 secret 会 403）
  fine-grained：Contents R/W、Workflows R/W、Actions R/W、Secrets R/W、Variables R/W
"""
import argparse
import base64
import json
import os
import sys

import requests
from nacl import encoding, public

API = "https://api.github.com"


def headers(token):
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "picture-unified-gh-setup",
    }


def check_token(token, repo):
    r = requests.get(f"{API}/user", headers=headers(token), timeout=20)
    if r.status_code != 200:
        print(f"❌ token 无效（{r.status_code}）: {r.text[:200]}")
        return None
    who = r.json().get("login")
    r2 = requests.get(f"{API}/repos/{repo}", headers=headers(token), timeout=20)
    if r2.status_code != 200:
        print(f"❌ 仓库 {repo} 访问失败（{r2.status_code}）: {r2.text[:200]}")
        return None
    perm = (r2.json().get("permissions") or {})
    print(f"✅ 身份 {who}｜仓库 {repo}｜admin={perm.get('admin')} push={perm.get('push')}")
    if not perm.get("admin"):
        print("  ⚠️ 不是仓库 admin：写 Secrets 可能 403")
    return who


def list_all(token, repo):
    r = requests.get(f"{API}/repos/{repo}/actions/secrets", headers=headers(token), timeout=20)
    names = [s["name"] for s in r.json().get("secrets", [])] if r.status_code == 200 else []
    print(f"\n已有 Secrets（{len(names)}）: {', '.join(sorted(names)) or '-'}")
    r2 = requests.get(f"{API}/repos/{repo}/actions/variables", headers=headers(token), timeout=20)
    vnames = [v["name"] for v in r2.json().get("variables", [])] if r2.status_code == 200 else []
    print(f"已有 Variables（{len(vnames)}）: {', '.join(sorted(vnames)) or '-'}")


def put_secret(token, repo, name, value, dry_run=False):
    r = requests.get(f"{API}/repos/{repo}/actions/secrets/public-key",
                     headers=headers(token), timeout=20)
    if r.status_code != 200:
        return False, f"{r.status_code} {r.text[:120]}"
    key = r.json()
    pk = public.PublicKey(base64.b64decode(key["key"]))
    sealed = public.SealedBox(pk).encrypt(value.encode("utf-8"))
    payload = {
        "encrypted_value": base64.b64encode(sealed).decode(),
        "key_id": key["key_id"],
    }
    if dry_run:
        return True, "dry-run"
    r2 = requests.put(f"{API}/repos/{repo}/actions/secrets/{name}",
                      headers=headers(token), json=payload, timeout=20)
    return (True, "ok") if r2.status_code in (201, 204) else (False, f"{r2.status_code} {r2.text[:120]}")


def put_var(token, repo, name, value, dry_run=False):
    if dry_run:
        return True, "dry-run"
    body = {"name": name, "value": str(value)}
    r = requests.patch(f"{API}/repos/{repo}/actions/variables/{name}",
                       headers=headers(token), json=body, timeout=20)
    if r.status_code in (201, 204):
        return True, "updated"
    r = requests.post(f"{API}/repos/{repo}/actions/variables",
                      headers=headers(token), json=body, timeout=20)
    return (True, "created") if r.status_code == 201 else (False, f"{r.status_code} {r.text[:120]}")


def load_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise SystemExit(f"❌ {path} 必须是 {{\"名字\": \"值\"}} 形式")
    return data


# 哪些名字是 Secret、哪些是 Variable（其余大写名字按 Secret 处理）
VAR_NAMES = {
    "BIG_IMAGES_THRESHOLD", "HOT_VIEW_THRESHOLD", "BIG_PUBLIC_IMAGES", "HOT_PUBLIC_IMAGES",
    "BIG_SIZE_MB", "SERIES_MIN", "BACKFILL_PER_DAY", "BACKFILL_PAGES", "HOT_KEYWORDS",
    "PROMO_FOOTER", "VIP_MIRROR_PUBLIC", "VIP_ALWAYS_FULL",
}


def is_var(name):
    base = name.rsplit("_", 1)[0] if name.endswith(("_EH", "_4KHD", "_MEIRENTU")) else name
    return name in VAR_NAMES or base in VAR_NAMES


def load_envfile(path):
    """接受 KEY=VALUE 一行一条的 txt（# 开头是注释），返回 dict。"""
    data = {}
    with open(path, "r", encoding="utf-8-sig") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def mask(v):
    v = str(v)
    if len(v) <= 8:
        return "*" * len(v)
    return f"{v[:4]}…{v[-4:]}（{len(v)} 字符）"


def main():
    ap = argparse.ArgumentParser(description="写 GitHub Secrets / Variables")
    ap.add_argument("--repo", default=os.getenv("GH_REPO", ""), help="owner/repo")
    ap.add_argument("--token", default=os.getenv("GH_TOKEN", ""), help="GitHub token（默认读 GH_TOKEN）")
    ap.add_argument("--secrets", default="", help="secrets.json 路径")
    ap.add_argument("--vars", default="", help="vars.json 路径")
    ap.add_argument("--envfile", default="", help="KEY=VALUE 文本文件（GH_TOKEN / GH_REPO 也放里面）")
    ap.add_argument("--parse-only", action="store_true", help="只解析 envfile，不联网")
    ap.add_argument("--list", action="store_true", help="只列出已有名称")
    ap.add_argument("--dry-run", action="store_true", help="只验证不写入")
    args = ap.parse_args()

    secrets, variables = {}, {}
    if args.envfile:
        env = load_envfile(args.envfile)
        args.token = args.token or env.pop("GH_TOKEN", "")
        args.repo = args.repo or env.pop("GH_REPO", "")
        env.pop("GITHUB_TOKEN", None)
        env.pop("GITHUB_REPOSITORY", None)
        for k, v in env.items():
            (variables if is_var(k) else secrets)[k] = v
        print(f"📄 {args.envfile}: secret {len(secrets)} 个，variable {len(variables)} 个")
        for k, v in secrets.items():
            print(f"   secret   {k:<26} {mask(v)}")
        for k, v in variables.items():
            print(f"   variable {k:<26} {v}")
    if args.secrets:
        secrets.update(load_json(args.secrets))
    if args.vars:
        variables.update(load_json(args.vars))

    if args.parse_only:
        print("✅ 解析完成（--parse-only，未联网）")
        return 0

    if not args.token or not args.repo:
        print("❌ 需要 GH_TOKEN 和 GH_REPO（--token/--repo、环境变量或 --envfile 里）")
        return 2
    if check_token(args.token, args.repo) is None:
        return 1
    if args.list:
        list_all(args.token, args.repo)
        return 0

    ok = fail = 0
    for name, value in secrets.items():
        good, info = put_secret(args.token, args.repo, name, str(value), args.dry_run)
        print(f"  {'✅' if good else '❌'} secret {name}: {info}")
        ok, fail = (ok + 1, fail) if good else (ok, fail + 1)
    for name, value in variables.items():
        good, info = put_var(args.token, args.repo, name, value, args.dry_run)
        print(f"  {'✅' if good else '❌'} variable {name}: {info}")
        ok, fail = (ok + 1, fail) if good else (ok, fail + 1)

    print(f"\n完成：成功 {ok}，失败 {fail}")
    if not args.dry_run:
        list_all(args.token, args.repo)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
