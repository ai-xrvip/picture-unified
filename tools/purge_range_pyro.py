#!/usr/bin/env python3
"""按日期清理频道历史（Pyrogram 版，跑本地已有 .session 时用这个）。

video_upload 项目里的 `xiuren88bot.session` 是 **Pyrogram** 会话（tables: sessions/peers/version），
Telethon 读不了，所以这里用 pyrogram 直接跑，凭据从那个项目的 .env 读：
    TG_API_ID / TG_API_HASH / session 文件名

用法：
  python tools/purge_range_pyro.py \
      --session-dir E:\\codex\\video_upload --session-name xiuren88bot \
      --chat-id -1002165432980 --since 2025-05-24 --dry-run

  # 真删
  python tools/purge_range_pyro.py ... --yes
"""
import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

TZ = timezone(timedelta(hours=8))


def load_env(env_path):
    data = {}
    if not os.path.exists(env_path):
        return data
    for line in open(env_path, encoding="utf-8-sig", errors="replace"):
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def parse_date(s, end_of_day=False):
    if not s:
        return None
    d = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=TZ)
    return d + timedelta(days=1) if end_of_day else d


async def run(args):
    from pyrogram import Client
    from pyrogram.errors import FloodWait

    env = load_env(os.path.join(args.session_dir, ".env"))
    api_id = int(os.getenv("TG_API_ID") or env.get("TG_API_ID") or 0)
    api_hash = os.getenv("TG_API_HASH") or env.get("TG_API_HASH") or ""
    session_string = os.getenv("TG_SESSION_STRING") or env.get("TG_SESSION_STRING") or ""
    if not api_id or not api_hash:
        print("❌ 缺 TG_API_ID / TG_API_HASH")
        return 1

    if session_string:
        app = Client("purge_range", api_id=api_id, api_hash=api_hash,
                     session_string=session_string, in_memory=True)
        mode = "StringSession（.env 里的 TG_SESSION_STRING）"
    else:
        app = Client(args.session_name, api_id=api_id, api_hash=api_hash,
                     workdir=args.session_dir)
        mode = f".session 文件（{args.session_name}）"
    await app.start()
    me = await app.get_me()
    print(f"✅ 登录身份: {me.first_name} (@{me.username or me.id}, id={me.id})｜{mode}")

    since = parse_date(args.since)
    until = parse_date(args.until, end_of_day=True)
    chat = None
    for ref in (args.chat_id, int(args.chat_id) if args.chat_id.lstrip("-").isdigit() else None):
        if ref is None:
            continue
        try:
            chat = await app.get_chat(ref)
            break
        except Exception:
            continue
    if chat is None:
        print(f"❌ 解析不到频道 {args.chat_id}（试过字符串与数字 id）")
        await app.stop()
        return 1
    print(f"🎯 频道: {chat.title} ({chat.type}) id={chat.id}")
    print(f"   范围: {'≥' + args.since if args.since else '不限'} "
          f"{'<' + args.until if args.until else ''}")

    hits, hist, total = [], Counter(), 0
    async for msg in app.get_chat_history(chat.id):
        total += 1
        if not msg.date:
            continue
        dt = msg.date.astimezone(TZ)
        if since and dt < since:
            continue
        if until and dt >= until:
            continue
        hits.append(msg)
        hist[dt.strftime("%Y-%m")] += 1

    print(f"\n📊 共 {total} 条消息；命中 {len(hits)} 条")
    for k in sorted(hist):
        print(f"   {k}: {hist[k]} 条")
    for m in hits[:5]:
        cap = ((m.text or m.caption or "") or "").replace("\n", " ")[:60]
        print(f"   样例 {m.id} {m.date.astimezone(TZ):%Y-%m-%d %H:%M}  {cap}")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump([{"id": m.id,
                        "date": m.date.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                        "text": ((m.text or m.caption or "") or "")[:200]} for m in hits],
                      f, ensure_ascii=False, indent=2)
        print(f"   清单已导出 → {args.out}")

    if args.dry_run or not hits:
        print("\n[dry-run] 未删除" if args.dry_run else "\n没有需要删除的消息")
        await app.stop()
        return 0
    if not args.yes:
        print("\n⚠️ 真要删就加 --yes")
        await app.stop()
        return 0

    ids = [m.id for m in hits]
    deleted = 0
    failed = 0
    for i in range(0, len(ids), args.chunk):
        batch = ids[i:i + args.chunk]
        while True:
            try:
                await app.delete_messages(chat.id, batch)
                break
            except FloodWait as e:
                print(f"  ⏳ 限流，等待 {e.value}s", flush=True)
                await asyncio.sleep(e.value + 5)
            except Exception as e:
                print(f"  ⚠️ 这一批失败（{type(e).__name__}: {str(e)[:80]}），改逐条删", flush=True)
                for mid in batch:
                    try:
                        await app.delete_messages(chat.id, mid)
                        deleted += 1
                    except FloodWait as fw:
                        await asyncio.sleep(fw.value + 5)
                    except Exception:
                        failed += 1
                    await asyncio.sleep(0.15)
                batch = []
                break
        deleted += len(batch)
        print(f"  已删 {deleted}/{len(ids)}（失败 {failed}）", flush=True)
        await asyncio.sleep(args.sleep)
    print(f"\n✅ 删除完成：成功 {deleted} 条，失败 {failed} 条")
    await app.stop()
    return 0


def main():
    ap = argparse.ArgumentParser(description="按日期清理频道历史（Pyrogram）")
    ap.add_argument("--session-dir", default=r"E:\codex\video_upload")
    ap.add_argument("--session-name", default="xiuren88bot")
    ap.add_argument("--chat-id", required=True)
    ap.add_argument("--since", default="")
    ap.add_argument("--until", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--chunk", type=int, default=100)
    ap.add_argument("--sleep", type=float, default=1.0)
    ap.add_argument("--out", default="")
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
