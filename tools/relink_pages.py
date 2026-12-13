"""批量改写 Telegraph 页面页脚的会员购链接。

用法：
    python tools/relink_pages.py --token xrw  --limit 100
    python tools/relink_pages.py --token 4khd --limit 100
    python tools/relink_pages.py --token eh   --limit 100
    python tools/relink_pages.py --token xrw  --limit 3 --dry-run

映射（按原 href 判断，只改会员购链接，其它链接不动）：
    buy_1819 → https://tg302.xuyuangai.workers.dev/vip
    buy_1823 → https://tg302.xuyuangai.workers.dev/cos
    buy_1824 → https://tg302.xuyuangai.workers.dev/xz
"""
import argparse
import json
import os
import re
import time

import requests

API = "https://api.telegra.ph"
TOKENS = {
    "xrw": os.getenv("TELEGRAPH_TOKEN_XRW") or r"E:\codex\picture\xrw\handoff.md",
    "4khd": os.getenv("TELEGRAPH_TOKEN_4KHD") or r"E:\codex\picture\4khd\telegraph_token.txt",
    "eh": os.getenv("TELEGRAPH_TOKEN_EH") or r"E:\codex\picture\eh\HANDOFF.md",
}
REMAP = {
    "buy_1819": "https://tg302.xuyuangai.workers.dev/vip",
    "buy_1823": "https://tg302.xuyuangai.workers.dev/cos",
    "buy_1824": "https://tg302.xuyuangai.workers.dev/xz",
}


def load_token(name):
    src = TOKENS[name]
    if src.lower().startswith(("http",)) or len(src) == 60:
        return src
    text = open(src, encoding="utf-8-sig", errors="replace").read()
    if name == "4khd":
        return text.strip()
    m = re.search(r"`([0-9a-f]{60})`", text) or re.search(r"([0-9a-f]{60})", text)
    return m.group(1) if m else None


def walk(node, out):
    """递归收集所有 a 节点。"""
    if isinstance(node, dict):
        if node.get("tag") == "a":
            out.append(node)
        for c in node.get("children") or []:
            walk(c, out)
    elif isinstance(node, list):
        for c in node:
            walk(c, out)


def rewrite(content):
    """就地改写会员购 href，返回改动条数。"""
    anchors = []
    walk(content, anchors)
    changed = 0
    for a in anchors:
        href = (a.get("attrs") or {}).get("href", "")
        for old, new in REMAP.items():
            if old in href:
                a["attrs"]["href"] = new
                changed += 1
                break
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", required=True, choices=list(TOKENS))
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sleep", type=float, default=0.35)
    args = ap.parse_args()

    token = load_token(args.token)
    if not token:
        raise SystemExit(f"取不到 {args.token} 的 Telegraph token")

    pl = requests.get(f"{API}/getPageList", params={
        "access_token": token, "limit": min(200, args.limit), "offset": args.offset}, timeout=60).json()
    if not pl.get("ok"):
        raise SystemExit(f"getPageList 失败: {pl}")
    pages = pl["result"]["pages"]
    total = pl["result"].get("total_count")
    print(f"[{args.token}] 总页面 {total}，本次处理 {len(pages)} 个（offset={args.offset}）")

    stat = {"changed": 0, "no_footer": 0, "failed": 0, "edited": 0}
    log = []
    for i, p in enumerate(pages, 1):
        path = p["path"]
        d = requests.get(f"{API}/getPage", params={"path": path, "return_content": "true"},
                         timeout=60).json()
        if not d.get("ok"):
            stat["failed"] += 1
            log.append({"path": path, "status": "get_failed", "error": d.get("error")})
            continue
        res = d["result"]
        content = res.get("content") or []
        n = rewrite(content)
        if not n:
            stat["no_footer"] += 1
            log.append({"path": path, "status": "no_old_link"})
            continue
        stat["changed"] += 1
        if args.dry_run:
            log.append({"path": path, "status": "dry", "links": n})
            if i <= 3:
                print(f"  [dry] {path[:44]} → 改 {n} 个链接")
            continue
        e = requests.post(f"{API}/editPage/{path}", data={
            "access_token": token,
            "title": res["title"],
            "author_name": res.get("author_name") or "",
            "content": json.dumps(content, ensure_ascii=False),
        }, timeout=60).json()
        if e.get("ok"):
            stat["edited"] += 1
            log.append({"path": path, "status": "edited", "links": n})
        else:
            stat["failed"] += 1
            log.append({"path": path, "status": "edit_failed", "error": e.get("error")})
        if i % 20 == 0:
            print(f"  进度 {i}/{len(pages)}：已改 {stat['edited']}，无旧链 {stat['no_footer']}，失败 {stat['failed']}")
        time.sleep(args.sleep)

    out = f"state/relink_{args.token}_{args.offset}_{args.limit}.json"
    json.dump(log, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\n完成：改链接 {stat['changed']}，实际改页 {stat['edited']}，无旧链 {stat['no_footer']}，失败 {stat['failed']}")
    print(f"明细: {out}")


if __name__ == "__main__":
    main()
