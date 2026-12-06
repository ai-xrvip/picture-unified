#!/usr/bin/env python3
"""按日期清理某个频道/群的历史消息（用户号 Telethon，可删任意年龄）。

用途：换机器人后，把"某个日期之后"的旧帖清掉重发，更早的归档不动。

前置（只需一次）：
  1. https://my.telegram.org → API development tools → 拿 api_id / api_hash
  2. 运行时会要求输入手机验证码（登录一次，之后用 session 文件）

用法：
  # 先看：有多少条落在范围内、按月分布、前几条长什么样（不删）
  python tools/purge_range.py --chat-id -1002165432980 --since 2025-05-24 --dry-run

  # 真删（>= 2025-05-24 的全部，保留更早的）
  python tools/purge_range.py --chat-id -1002165432980 --since 2025-05-24 --yes

  # 只删一个区间
  python tools/purge_range.py --chat-id -100... --since 2025-05-24 --until 2026-02-01 --yes

  # 只看不删，顺便导出清单
  python tools/purge_range.py --chat-id -100... --since 2025-05-24 --dry-run --out deleted_plan.json
"""
import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

TZ = timezone(timedelta(hours=8))  # Asia/Shanghai


def parse_date(s, end_of_day=False):
    if not s:
        return None
    d = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=TZ)
    return d + timedelta(days=1) if end_of_day else d


def in_range(dt, since, until):
    if since and dt < since:
        return False
    if until and dt >= until:
        return False
    return True


async def run(args):
    try:
        from telethon import TelegramClient
        from telethon.errors import FloodWaitError
        from telethon.sessions import StringSession
    except ImportError:
        print("❌ 需要 telethon：pip install telethon")
        return 1

    api_id = os.getenv("TELETHON_API_ID", "").strip()
    api_hash = os.getenv("TELETHON_API_HASH", "").strip()
    session_str = os.getenv("TELETHON_SESSION", "").strip()
    if not api_id or not api_hash:
        print("❌ 缺 TELETHON_API_ID / TELETHON_API_HASH（https://my.telegram.org 申请）")
        return 1

    if session_str:
        client = TelegramClient(StringSession(session_str), int(api_id), api_hash)
    else:
        sess = os.path.expanduser(args.session or "~/.picture-unified/tg")
        os.makedirs(os.path.dirname(sess), exist_ok=True)
        client = TelegramClient(sess, int(api_id), api_hash)

    await client.start()
    me = await client.get_me()
    print(f"✅ 登录身份: {me.first_name} @{me.username or me.id}")

    since = parse_date(args.since)
    until = parse_date(args.until, end_of_day=True)
    print(f"🎯 目标: {args.chat_id}｜范围: {'≥' + args.since if args.since else '不限'} "
          f"{'<' + args.until if args.until else ''}")

    entity = await client.get_entity(int(args.chat_id) if str(args.chat_id).lstrip("-").isdigit()
                                     else args.chat_id)
    title = getattr(entity, "title", str(entity))
    print(f"   频道: {title}")

    hits = []
    hist = Counter()
    total = 0
    async for msg in client.iter_messages(entity):
        total += 1
        dt = msg.date.astimezone(TZ)
        if in_range(dt, since, until):
            hits.append(msg)
            hist[dt.strftime("%Y-%m")] += 1
    print(f"\n📊 频道共 {total} 条消息；落在范围内 {len(hits)} 条")
    if hist:
        for k in sorted(hist):
            print(f"   {k}: {hist[k]} 条")
    for msg in hits[:5]:
        cap = (msg.message or "").replace("\n", " ")[:60]
        print(f"   样例 {msg.id} {msg.date.astimezone(TZ):%Y-%m-%d %H:%M}  {cap}")

    if args.out:
        data = [{"id": m.id, "date": m.date.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                 "text": (m.message or "")[:200]} for m in hits]
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"   清单已导出 → {args.out}")

    if args.dry_run:
        print("\n[dry-run] 没有删除任何消息")
        await client.disconnect()
        return 0
    if not hits:
        print("\n没有需要删除的消息")
        await client.disconnect()
        return 0
    if not args.yes:
        print("\n⚠️ 真要删就加 --yes（当前什么都没做）")
        await client.disconnect()
        return 0

    ids = [m.id for m in hits]
    deleted = 0
    for i in range(0, len(ids), args.chunk):
        batch = ids[i:i + args.chunk]
        while True:
            try:
                await client.delete_messages(entity, batch, revoke=True)
                break
            except FloodWaitError as e:
                print(f"  ⏳ 限流，等待 {e.seconds}s")
                await asyncio.sleep(e.seconds + 5)
        deleted += len(batch)
        print(f"  已删 {deleted}/{len(ids)}")
        await asyncio.sleep(args.sleep)
    print(f"\n✅ 删除完成：{deleted} 条")
    await client.disconnect()
    return 0


def main():
    ap = argparse.ArgumentParser(description="按日期清理频道历史（Telethon 用户号）")
    ap.add_argument("--chat-id", required=True, help="频道/群 id，如 -1002165432980")
    ap.add_argument("--since", default="", help="起始日期 YYYY-MM-DD（含当天）")
    ap.add_argument("--until", default="", help="结束日期 YYYY-MM-DD（含当天）")
    ap.add_argument("--dry-run", action="store_true", help="只统计不删")
    ap.add_argument("--yes", action="store_true", help="确认执行删除")
    ap.add_argument("--chunk", type=int, default=100, help="每批删除条数")
    ap.add_argument("--sleep", type=float, default=1.0, help="批次间隔秒数")
    ap.add_argument("--session", default="", help="session 文件路径（默认 ~/.picture-unified/tg）")
    ap.add_argument("--out", default="", help="把命中消息导出成 json")
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
