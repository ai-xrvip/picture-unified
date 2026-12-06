#!/usr/bin/env python3
"""清空预览频道（换机器人专用，只清预览频道，会员群一条都不动）。

两种模式：
  --mode user  用 Telethon 用户号：可读历史、可删任意年龄的消息（推荐，能全清）
  --mode bot   用 Bot API：只能在 48 小时内删除；更早的会返回 "message can't be deleted"
               需要 --max-id（留 auto 就临时发一条再删掉，用它的 id 当上界往下扫）

前置动作（只做一次）：
  把预览频道里 Bot 设成管理员并给「删除消息」权限；user 模式用的是你自己的号，本身有权限。

用法：
  set TELETHON_API_ID / TELETHON_API_HASH / TELETHON_SESSION，然后
  python tools/purge_preview.py --mode user --dry-run          # 先数一下有多少条
  python tools/purge_preview.py --mode user                     # 真删（分块 100 条）
  python tools/purge_preview.py --mode user --keep-last 3       # 留最新 3 条（发置顶公告用）
  python tools/purge_preview.py --mode bot --max-id auto --dry-run
  python tools/purge_preview.py --mode bot --max-id 12345
"""
import argparse
import asyncio
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import requests  # noqa: E402

from sources import meirentu as mr  # noqa: E402
from tools.repost_preview import pick_channel  # noqa: E402

BOT_API = "https://api.telegram.org/bot{token}/{method}"


# ── Bot API 模式 ───────────────────────────────────────────
def bot_call(token, method, payload=None):
    try:
        r = requests.post(BOT_API.format(token=token, method=method),
                          data=payload or {}, timeout=30)
        return r.status_code, r.json()
    except Exception as e:
        return 0, {"error": str(e)}


def bot_ceiling(token, chat_id, auto):
    """取频道当前最大 message_id 作为清扫上界。"""
    if auto:
        code, resp = bot_call(token, "sendMessage",
                              {"chat_id": chat_id, "text": "·", "disable_notification": "true"})
        if code == 200 and resp.get("ok"):
            mid = resp["result"]["message_id"]
            bot_call(token, "deleteMessage", {"chat_id": chat_id, "message_id": mid})
            print(f"  上界自动探测: {mid}（临时消息已删）")
            return mid
        print(f"  ⚠️ 探测上界失败: {resp}")
        return 0
    return int(auto)


def purge_bot(token, chat_id, max_id, dry_run, sleep=0.35):
    deleted = too_old = missing = 0
    for mid in range(max_id, 0, -1):
        if dry_run:
            deleted += 1
            continue
        code, resp = bot_call(token, "deleteMessage",
                              {"chat_id": chat_id, "message_id": mid})
        if code == 200 and resp.get("ok"):
            deleted += 1
            if deleted % 50 == 0:
                print(f"  已删 {deleted} 条（当前 id {mid}）")
        else:
            desc = str(resp.get("description", ""))
            if "not found" in desc or "message to delete" in desc:
                missing += 1
            elif "too old" in desc or "can't be deleted" in desc:
                too_old += 1
                if too_old == 1:
                    print(f"  ⚠️ id {mid} 超过 48 小时，Bot 删不掉 —— 这批要用 --mode user")
            else:
                missing += 1
        time.sleep(sleep)
    return deleted, too_old, missing


# ── Telethon 用户模式 ──────────────────────────────────────
async def purge_user(chat_id, dry_run, keep_last=0, chunk=100, api_id=None,
                     api_hash=None, session_str=None, session_file=None):
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        print("❌ 需要 telethon：pip install telethon")
        return 1

    if not api_id or not api_hash:
        print("❌ 缺少 TELETHON_API_ID / TELETHON_API_HASH（https://my.telegram.org 申请）")
        return 1
    if session_str:
        client = TelegramClient(StringSession(session_str), int(api_id), api_hash)
    else:
        client = TelegramClient(session_file or "preview_purge", int(api_id), api_hash)

    await client.start()
    ids = []
    async for msg in client.iter_messages(chat_id):
        ids.append(msg.id)
    ids.sort()
    if keep_last:
        ids = ids[:-keep_last] if len(ids) > keep_last else []
    print(f"  频道 {chat_id} 共 {len(ids)} 条待删（keep_last={keep_last}）")
    if dry_run:
        print("  [dry-run] 不执行删除")
        await client.disconnect()
        return 0

    deleted = 0
    for i in range(0, len(ids), chunk):
        batch = ids[i:i + chunk]
        await client.delete_messages(chat_id, batch, revoke=True)
        deleted += len(batch)
        print(f"  已删 {deleted}/{len(ids)}")
    await client.disconnect()
    print(f"  ✅ 删除完成：{deleted} 条")
    return 0


# ── 主流程 ────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="清空预览频道（不动会员群）")
    ap.add_argument("--mode", choices=["user", "bot"], default="user")
    ap.add_argument("--role", default="preview", help="目标频道 role（默认 preview）")
    ap.add_argument("--chat-id", default="", help="直接指定频道 id（覆盖 role 查找）")
    ap.add_argument("--max-id", default="auto", help="bot 模式上界；auto=自动探测")
    ap.add_argument("--keep-last", type=int, default=0, help="user 模式保留最新 N 条")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--session-file", default="preview_purge",
                    help="user 模式会话文件名（没有 TELETHON_SESSION 时用，会要求验证码登录）")
    args = ap.parse_args()

    chat_id = args.chat_id
    if not chat_id:
        channel = pick_channel(mr.load_channels(), args.role)
        if not channel:
            print("❌ 找不到目标频道（channels.json / --chat-id）")
            return 1
        chat_id = channel["chat_id"]
    print(f"🎯 要清空的频道: {chat_id}（会员群不在其中）")
    print("   会员群照常更新，日更流程不受影响；state/meirentu_seen.json 不会被改。")

    if args.mode == "bot":
        token = mr.TOKEN
        if not token:
            print("❌ 缺少 TG_TOKEN")
            return 1
        ceiling = bot_ceiling(token, chat_id, args.max_id)
        if not ceiling:
            print("❌ 拿不到上界 message_id，改用 --mode user")
            return 1
        print(f"▶️ bot 模式从 {ceiling} 往下扫（48 小时内的才能删）")
        d, old, miss = purge_bot(token, chat_id, ceiling, args.dry_run)
        print(f"✅ bot 模式结束：删 {d} 条，超 48 小时删不掉 {old} 条，不存在 {miss} 条")
        if old:
            print("   → 剩下的历史消息用 --mode user 清")
        return 0

    return asyncio.run(purge_user(
        chat_id, args.dry_run, args.keep_last,
        api_id=os.getenv("TELETHON_API_ID", "").strip(),
        api_hash=os.getenv("TELETHON_API_HASH", "").strip(),
        session_str=os.getenv("TELETHON_SESSION", "").strip(),
        session_file=args.session_file,
    ))


if __name__ == "__main__":
    sys.exit(main())
