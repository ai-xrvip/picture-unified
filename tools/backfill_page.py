#!/usr/bin/env python3
"""按页回填预览频道（本地跑）：一次一页，30 套，直接发，不管 seen。

设计要点（按用户要求）：
  * 单套上限 200 张（MAX_ALBUM_IMAGES=200）
  * 回填不再限"每天 6 套"，而是一页一页走，页号 39 → 1（越旧页号越大）
  * 已发过的不管：不查 seen、不跳过、不冻结队列
  * 标题用老帖格式：[XiuRen秀人网] 2026.02.02 No.11306 #模特

用法：
  # 先看一页的标题/张数（不下载不上传不发）
  python tools/backfill_page.py --page 39 --preview

  # 正式发这一页
  python tools/backfill_page.py --page 39

  # 从游标继续（默认读 state/preview_page_cursor.txt，发完一页自动 -1）
  python tools/backfill_page.py

  # 一页里只发前 3 套试水
  python tools/backfill_page.py --page 39 --limit 3
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from core import state as state_core                 # noqa: E402
from sources import meirentu as mr                   # noqa: E402

CURSOR = "preview_page_cursor.txt"


def load_cursor(path, default):
    if not os.path.exists(path):
        return default
    try:
        return int(open(path).read().strip())
    except Exception:
        return default


def save_cursor(path, page):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(str(page))


def main():
    ap = argparse.ArgumentParser(description="按页回填预览频道（本地）")
    ap.add_argument("--page", type=int, default=0, help="要发的页码（不填=读游标）")
    ap.add_argument("--from-page", type=int, default=0, help="起始页（写进游标，默认 39）")
    ap.add_argument("--limit", type=int, default=0, help="本页只发前 N 套")
    ap.add_argument("--skip", type=int, default=0, help="跳过本页最前 N 套（接着上次发）")
    ap.add_argument("--preview", action="store_true", help="只看标题/张数，不发送")
    ap.add_argument("--all-channels", action="store_true", help="连会员群一起发（默认只发预览频道）")
    ap.add_argument("--no-advance", action="store_true", help="发完不推进游标")
    ap.add_argument("--state-dir", default=os.path.join(ROOT, "state"))
    args = ap.parse_args()

    channels = mr.load_channels()
    previews = [c for c in channels if c.get("backfill")]
    targets = channels if args.all_channels else previews
    if not targets:
        print("❌ channels.json 里没有 backfill 频道")
        return 1

    cursor_path = os.path.join(args.state_dir, CURSOR)
    page = args.page or load_cursor(cursor_path, args.from_page or 39)

    seen = mr.SeenMap(args.state_dir, channels, dry_run=args.preview)
    print(f"🎯 目标频道: {[c['chat_id'] for c in targets]}"
          f"（{'含会员群' if args.all_channels else '只预览'}）")
    print(f"📄 本次页: {page}｜单套上限 {mr.MAX_ALBUM_IMAGES} 张｜已有预览 seen {seen.count(targets[0])} 套")

    albums = mr.get_albums_from_list(page)
    if not albums:
        print(f"❌ 第 {page} 页没有内容（可能已到底）")
        return 1
    albums = list(reversed(albums))          # 页内从底往上 = 旧→新
    if args.skip:
        albums = albums[args.skip:]
        print(f"   跳过前 {args.skip} 套（上次已发）")
    if args.limit:
        albums = albums[:args.limit]
    print(f"   本页取 {len(albums)} 套\n")

    if args.preview:
        for i, a in enumerate(albums, 1):
            urls, title = mr.parse_album(a)
            title2, canon = mr.build_title(mr.SESSION, a, title)
            n = len(urls)
            print(f"  [{i:>2}/{len(albums)}] {title2}")
            print(f"        原图 {n} 张 → 预览频道发 {min(n, 20)} 张"
                  f"{'｜页脚会员导购' if targets[0]['vip_link'] else ''}")
        print("\n[preview] 只看了标题，没有下载/上传/发送")
        return 0

    ok = fail = 0
    caps = [c["max_images"] for c in targets if c["max_images"]]
    cap = max(caps) if caps and len(caps) == len(targets) else 0
    if cap:
        print(f"   ✂️ 只抓/只传前 {cap} 张（会员群已有全集）")
    for i, a in enumerate(albums, 1):
        print(f"\n[{i}/{len(albums)}] {a['url']}")
        try:
            good = mr.process_album(a, targets, seen, False, fetch_cap=cap)
        except Exception as e:
            print(f"  ❌ 异常: {type(e).__name__}: {e}")
            good = False
        ok, fail = (ok + 1, fail) if good else (ok, fail + 1)

    print(f"\n🎉 第 {page} 页完成：成功 {ok}，失败 {fail}")
    if not args.no_advance and ok:
        save_cursor(cursor_path, page - 1)
        print(f"   游标推进 → 下次发第 {page - 1} 页")
    return 0


if __name__ == "__main__":
    sys.exit(main())
