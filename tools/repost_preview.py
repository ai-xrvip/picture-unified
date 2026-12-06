#!/usr/bin/env python3
"""预览频道重发器（换机器人专用，只碰预览频道）。

场景：机器人换了，预览频道里历史帖子的 Telegraph 页脚还是旧导购链接，
      会员群照常更新、内容不动，只把预览频道清空重发。

本工具做的事：
  1. 按列表页重建「时间顺序」清单（page N → page 1，页内从底往上 = 旧→新）；
  2. 只取 state/meirentu_seen.json 里已经发过的图集（= 频道里现存的那批）；
  3. 逐套重新抓图 → pixhost → 新 Telegraph 页面（页脚 = 新导购链接）→ 只发预览频道；
  4. 进度写 state/meirentu_repost.json，断了接着跑。

写死保证：
  * 绝不写 state/meirentu_seen.json —— 日更流程和会员群完全不受影响；
  * 只发 channels.json 里 role=preview 的那一个频道；
  * 只读，不改本站任何数据。

用法：
  python tools/repost_preview.py --plan-only            # 只出清单，看起点终点
  python tools/repost_preview.py --limit 5 --dry-run    # 空跑 5 套（不下载不上传不发）
  python tools/repost_preview.py --limit 30             # 正式重发 30 套
  python tools/repost_preview.py --order newest --limit 30   # 从最新往旧发
  python tools/repost_preview.py --from-index 120 --limit 30 # 从清单第 120 条开始
"""
import argparse
import json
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

from core import images as img_core            # noqa: E402
from core import state as state_core           # noqa: E402
from core import telegraph as tg_core          # noqa: E402
from core import telegram as tg_send           # noqa: E402
from core import uploader as up_core           # noqa: E402
from sources import meirentu as mr             # noqa: E402

CURSOR_NAME = "meirentu_repost.json"
PLAN_NAME = "repost_plan.json"


# ── 频道选择 ──────────────────────────────────────────────
def pick_channel(channels, role="preview"):
    """按 role 取目标频道；role 没配时兜底取第一个 max_images>0 的频道。"""
    for ch in channels:
        if ch.get("role") == role:
            return ch
    for ch in channels:
        if ch["max_images"] > 0:
            return ch
    return channels[0] if channels else None


# ── 清单构建 ──────────────────────────────────────────────
def build_plan(pages, seen, include_unseen=False):
    """返回按时间顺序（旧→新）排列的图集列表。"""
    ordered = []
    for p in range(pages, 0, -1):
        albums = mr.get_albums_from_list(p)
        if not albums:
            print(f"  ⚠️ 第 {p} 页没抓到内容，跳过")
            continue
        ordered.extend(list(reversed(albums)))   # 页内从底往上：旧 → 新

    dedup, seen_ids = [], set()
    for a in ordered:
        aid = a["album_id"]
        if aid in seen_ids:
            continue
        seen_ids.add(aid)
        if include_unseen or aid in seen:
            dedup.append(a)
    return dedup


def write_plan(path, plan):
    data = [{
        "album_id": a["album_id"],
        "url": a["url"],
        "title": a.get("title", ""),
        "date": a.get("date", ""),
    } for a in plan]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def read_plan(path):
    """复用冻结清单：日更期间新发的图集不会混进来，重发不会重复。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [{
            "album_id": str(d["album_id"]),
            "url": d.get("url") or f"{mr.BASE_URL}/pic/{d['album_id']}.html",
            "title": d.get("title", ""),
            "date": d.get("date", ""),
        } for d in data]
    except Exception as e:
        print(f"  ⚠️ 已有清单读取失败（重建）: {e}")
        return []


# ── 游标 ──────────────────────────────────────────────────
def load_cursor(path):
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return {"done": [], "failed": [], "order": "oldest", "updated": ""}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("done", [])
        data.setdefault("failed", [])
        return data
    except Exception as e:
        print(f"  ⚠️ 游标解析失败（按空处理）: {e}")
        return {"done": [], "failed": [], "order": "oldest", "updated": ""}


def save_cursor(path, data):
    data["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ── 单套发布（只发一个频道）────────────────────────────────
def publish_album(album, channel, max_images=0, use_ai=True):
    """重发一套图集，返回 (成功?, 说明)。"""
    image_urls, title = mr.parse_album(album)
    title = mr.clean_title(title) or album.get("title") or "无标题"
    if not image_urls:
        return False, "抓不到图片"
    if max_images and len(image_urls) > max_images:
        image_urls = image_urls[:max_images]
    print(f"  📝 {title} | {len(image_urls)} 张")

    tag_str = mr.generate_tags(title) if use_ai else ""
    if tag_str:
        print(f"  🏷️ {tag_str}")

    cover_data, cover_type = img_core.download_image(
        mr.SESSION, image_urls[0], referer=album["url"])
    if not cover_data:
        return False, "封面下载失败"

    pixhost_urls = []
    for i, u in enumerate(image_urls):
        data, _ = img_core.download_image(mr.SESSION, u, referer=album["url"])
        if not data:
            print(f"    [{i+1}/{len(image_urls)}] 下载失败，跳过")
            continue
        url = up_core.upload_pixhost(data.getvalue())
        if url:
            pixhost_urls.append(url)
            print(f"    [{i+1}/{len(image_urls)}] 上传成功")
        else:
            print(f"    [{i+1}/{len(image_urls)}] 上传失败，跳过")
        time.sleep(mr.UPLOAD_INTERVAL)
    if not pixhost_urls:
        return False, "全部图片上传失败"

    telegraph_url = tg_core.create_page(
        mr.TELEGRAPH_TOKEN, title, pixhost_urls,
        author_name="XiuRen Bot", footer="vip", vip_link=channel["vip_link"],
    )
    if not telegraph_url:
        return False, "Telegraph 页面创建失败"

    caption_head = f"{title}\n{tag_str}" if tag_str else title
    caption = f"{caption_head}\n\n<a href=\"{telegraph_url}\">👉 点击观看图集</a>"
    if not tg_send.send_photo(mr.TOKEN, channel["chat_id"], cover_data, cover_type, caption):
        return False, "发频道失败"
    return True, telegraph_url


# ── 主流程 ────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="预览频道重发（只动预览频道）")
    ap.add_argument("--pages", type=int, default=20, help="扫描列表页数（1..N，默认 20）")
    ap.add_argument("--limit", type=int, default=0, help="本次最多重发几套（0=清单全部）")
    ap.add_argument("--order", choices=["oldest", "newest"], default="oldest",
                    help="重发顺序：oldest=从最旧开始（默认，重建时间线）；newest=从最新开始")
    ap.add_argument("--from-index", type=int, default=-1,
                    help="从清单第 N 条开始（0 基，覆盖游标位置）")
    ap.add_argument("--role", default="preview", help="目标频道 role（默认 preview）")
    ap.add_argument("--max-images", type=int, default=0,
                    help="每套最多张数（0=用频道配置 max_images）")
    ap.add_argument("--vip-link", default="", help="覆盖导购链接（默认用频道配置）")
    ap.add_argument("--state-dir", default=os.path.join(ROOT, "state"))
    ap.add_argument("--no-ai", action="store_true", help="不调 AI 打标签（省时省额度）")
    ap.add_argument("--include-unseen", action="store_true",
                    help="连没见过（没发过）的图集一起发，慎用：会和日更重复")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不下载不上传不发")
    ap.add_argument("--plan-only", action="store_true", help="只生成 state/repost_plan.json")
    ap.add_argument("--rebuild", action="store_true",
                    help="重建清单（默认复用 state/repost_plan.json，避免日更新图混进来重复发）")
    ap.add_argument("--sleep", type=float, default=5.0, help="每套之间的休息秒数")
    args = ap.parse_args()

    # 频道
    channels = mr.load_channels()
    channel = pick_channel(channels, args.role)
    if not channel:
        print("❌ channels.json 里没有可用的 meirentu 频道配置")
        return 1
    if args.vip_link:
        channel["vip_link"] = args.vip_link
    if not channel["vip_link"]:
        print("❌ 预览频道没配 vip_link，重发出来还是旧链接/无链接，先修 channels.json 或 VIP_LINK")
        return 1
    max_images = args.max_images or (channel["max_images"] or 0)
    print(f"🎯 目标频道: {channel['chat_id']}（role={channel.get('role') or '-'}，"
          f"每套 {max_images or '全部'} 张，导购链接 {channel['vip_link']}）")
    for ch in channels:
        if ch is not channel:
            print(f"   ⛔ 不动: {ch['chat_id']}（role={ch.get('role') or '-'}，会员群照常更新）")

    # 清单（默认复用冻结清单：日更期间新发的图不会混进重发队列）
    plan_path = os.path.join(args.state_dir, PLAN_NAME)
    plan = []
    if not args.rebuild:
        plan = read_plan(plan_path)
        if plan:
            print(f"🧾 复用冻结清单 {plan_path}（{len(plan)} 套；要重建加 --rebuild）")
    if not plan:
        seen_path = os.path.join(args.state_dir, "meirentu_seen.json")
        seen = state_core.StateFile(seen_path).load()
        print(f"📦 已发记录 {len(seen)} 套，开始扫列表页 1..{args.pages}")
        plan = build_plan(args.pages, seen, args.include_unseen)
        if not plan:
            print("❌ 清单为空（列表页没命中已发记录？确认 --pages 或网络）")
            return 1
        write_plan(plan_path, plan)
        print(f"🧾 新建清单 {len(plan)} 套 → {plan_path}")

    if args.order == "newest":
        plan = list(reversed(plan))
    print(f"   起点: {plan[0]['date']} {plan[0]['title']} ({plan[0]['url']})")
    print(f"   终点: {plan[-1]['date']} {plan[-1]['title']} ({plan[-1]['url']})")
    est_imgs = len(plan) * (max_images or 30)
    print(f"   估算: 约 {est_imgs} 张图，pixhost 按 1s/张 ≈ {est_imgs/3600:.1f} 小时上传")
    if args.plan_only:
        return 0
    if args.dry_run:
        for i, a in enumerate(plan[:20]):
            print(f"   [dry-run {i}] {a['date']} {a['title']} → {a['url']}")
        print(f"   …（共 {len(plan)} 套）")
        return 0

    # 游标
    cursor_path = os.path.join(args.state_dir, CURSOR_NAME)
    cursor = load_cursor(cursor_path)
    done = set(cursor["done"])
    start = args.from_index if args.from_index >= 0 else 0
    todo = [a for a in plan[start:] if a["album_id"] not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"▶️ 本次待发 {len(todo)} 套（已发过 {len(done)} 套会跳过）")

    ok = fail = 0
    try:
        for n, album in enumerate(todo, 1):
            print(f"\n{'='*55}\n[{n}/{len(todo)}] {album['date']} {album['title']}")
            print(f"   {album['url']}")
            success, info = publish_album(album, channel, max_images, use_ai=not args.no_ai)
            if success:
                ok += 1
                cursor["done"].append(album["album_id"])
                print(f"  ✅ 已发: {info}")
            else:
                fail += 1
                if album["album_id"] not in cursor["failed"]:
                    cursor["failed"].append(album["album_id"])
                print(f"  ❌ 失败: {info}（下次再试）")
            save_cursor(cursor_path, cursor)
            time.sleep(args.sleep)
    except KeyboardInterrupt:
        print("\n⏹️ 手动中断，进度已保存")
    finally:
        save_cursor(cursor_path, cursor)

    print(f"\n🎉 本次成功 {ok} 套，失败 {fail} 套；累计完成 {len(cursor['done'])}/{len(plan)}")
    if cursor["failed"]:
        print(f"   失败待重试 {len(cursor['failed'])} 套（重跑会自动再试）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
