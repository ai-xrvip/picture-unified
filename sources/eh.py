"""e-hentai.org cosplay 图集源（原 eh 项目 main.py 的同步移植）。

流程：抓列表(f_cats=959) → 抓图集图片直链 → 逐张下载 → pixhost 上传 →
Telegraph 页面(页尾推广) → AI 中文标题+标签 → 封面发频道。
状态：state/eh_seen.json（uid = gid_token）
"""
import html as html_mod
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

from bs4 import BeautifulSoup

from core import ai as ai_core
from core import config as cfg
from core import images as img_core
from core import membership as member
from core import moderation
from core import network
from core import state as state_core
from core import telegraph as tg_core
from core import telegram as tg_send
from core import uploader as up_core
from .base import register

# ── 环境变量 ──────────────────────────────────────────────
BOT_TOKEN = cfg.getenv("BOT_TOKEN")
MAIN_CHANNEL = cfg.getenv("MAIN_CHANNEL_ID")
EH_MEMBER_ID = cfg.getenv("EH_MEMBER_ID")
EH_PASS_HASH = cfg.getenv("EH_PASS_HASH")
EH_CF_CLEARANCE = cfg.getenv("EH_CF_CLEARANCE")
TELEGRAPH_TOKEN = cfg.getenv("TELEGRAPH_TOKEN")
# AI 打标签：优先 DeepSeek（AI_API_KEY）；未配置时回退 Agnes（AGNES_API_KEY）
AI_API_KEY = cfg.getenv("AI_API_KEY") or cfg.getenv("AGNES_API_KEY")
AI_BASE_URL = cfg.getenv("AI_BASE_URL")
if not AI_BASE_URL:
    if cfg.getenv("AI_API_KEY"):
        AI_BASE_URL = "https://api.deepseek.com"
    else:
        AI_BASE_URL = cfg.getenv("AGNES_BASE_URL") or "https://apihub.agnes-ai.com/v1"
AI_BASE_URL = AI_BASE_URL.rstrip("/")
AI_MODEL = (cfg.getenv("AI_MODEL") or cfg.getenv("AGNES_MODEL")
            or ("deepseek-chat" if cfg.getenv("AI_API_KEY") else "agnes-2.0-flash"))

# ── 常量 ──────────────────────────────────────────────────
COSPLAY_URL = "https://e-hentai.org/?f_cats=959"
MAX_PAGES = 20
LIST_PAGES = 2  # 列表抓前 2 页（最多 50 个图集），从最旧开始处理
UPLOAD_DELAY = 1  # 每张图片上传间隔（秒）

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "Referer": "https://e-hentai.org/",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}


def build_cookies():
    cookies = {
        "ipb_member_id": EH_MEMBER_ID,
        "ipb_pass_hash": EH_PASS_HASH,
    }
    if EH_CF_CLEARANCE:
        cookies["cf_clearance"] = EH_CF_CLEARANCE
    return cookies


def load_channels():
    channels = cfg.load_channels("eh")
    default_link = cfg.getenv("VIP_LINK_EH")
    for ch in channels:
        if ch["vip_link"] is None:      # "${VIP_LINK_EH}" 没配 → 该频道不挂导购
            ch["vip_link"] = default_link or ""
    return channels


def parse_gallery_meta(session, url):
    """图集详情页 #gdd 表：Pages（总张数）/ Favorited（收藏数，当热度用）。"""
    meta = {"pages": 0, "favs": 0}
    r = network.safe_get(session, url, retries=2)
    if not r:
        return meta
    soup = BeautifulSoup(r.text, "html.parser")
    for tr in soup.select("#gdd tr"):
        tds = tr.find_all("td")
        if len(tds) < 2:
            continue
        label = tds[0].get_text(" ", strip=True).lower()
        m = re.search(r"([\d,]+)", tds[1].get_text(" ", strip=True))
        if not m:
            continue
        n = int(m.group(1).replace(",", ""))
        if label.startswith("pages") or label.startswith("length"):
            meta["pages"] = n
        elif label.startswith("favorited") or label.startswith("favorites"):
            meta["favs"] = n
    return meta


# ========= 标题清洗 / 规则标签兜底 =========

def clean_title(title):
    title = re.sub(r"\[.*?\]", "", title)
    title = re.sub(r"f:[^ ]+", "", title)
    title = re.sub(r"\s+", " ", title)
    return title.strip()


def generate_tags(title: str) -> str:
    stop_words = {
        "by", "the", "of", "and", "or", "for", "with", "from", "to", "in", "on", "at",
        "is", "are", "a", "an", "photo", "photos", "set", "collection", "comic",
        "comiket", "c", "vol", "volume", "part", "chapter", "artist", "pixiv",
        "twitter", "fanbox", "patreon", "x", "new", "view", "full", "gallery",
    }
    words = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+", title)
    tags = []
    for w in words:
        if w.lower() in stop_words:
            continue
        if len(w) <= 1 and not w.isdigit():
            continue
        if f"#{w}" not in tags:
            tags.append(f"#{w}")
    return " ".join(tags)


# ========= AI 中文标题 + 标签（DeepSeek，OpenAI 兼容） =========

AI_SYSTEM_PROMPT = (
    "你是 cosplay 图集翻译打标助手。根据图集标题，输出中文标题和 3-6 个标签。"
    "只输出一个 JSON 对象，不要输出其他任何内容，格式："
    "{\"title\": \"中文标题\", \"tags\": [\"标签1\", \"标签2\", \"标签3\"]}"
    "中文标题：把作品名、角色名、主题翻译成中文，保留作者昵称等专名，已经是中文的部分保持不变。"
    "标签：能用中文就用中文（角色名、作品名、主题），没有标准中文译名的专名保留原文。"
    "示例：「Velvet-chann - Link Ninja」→ {\"title\": \"Velvetchann - 塞尔达 林克 忍者\", \"tags\": [\"塞尔达\", \"林克\", \"忍者\", \"cosplay\"]}"
)


def parse_ai_json(content: str):
    """从 AI 返回内容中提取 JSON 对象，失败返回 None"""
    m = re.search(r"\{.*\}", content, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def generate_title_and_tags_ai(title):
    """调用 DeepSeek 生成中文标题 + 标签；失败回退 原标题 + 规则标签。返回 (标题, 标签串)"""
    if not AI_API_KEY:
        print("  ⚠️ 未配置 AI_API_KEY，使用原标题 + 规则标签")
        return title, generate_tags(title)

    content = ai_core.ask_chat(
        AI_BASE_URL, AI_API_KEY, AI_MODEL, "",
        AI_SYSTEM_PROMPT + f"\n标题：{title}",
        max_tokens=800, temperature=0.4,
        attempts=2, retry_429_wait=30,
    )
    if not content:
        print("  ⚠️ AI 重试次数用尽，使用原标题 + 规则标签")
        return title, generate_tags(title)

    data = parse_ai_json(content)
    if not data:
        print("  ⚠️ AI 返回不是有效 JSON，使用原标题 + 规则标签")
        return title, generate_tags(title)

    zh_title = str(data.get("title", "")).strip()
    raw_tags = data.get("tags")
    if isinstance(raw_tags, str):
        raw_tags = re.split(r"[\s,,、，;\n]+", raw_tags)
    tags = []
    if isinstance(raw_tags, list):
        for t in raw_tags:
            t = str(t).strip().lstrip("#")
            if not t or not any(ch.isalnum() for ch in t):
                continue
            if t.lower() not in [x.lower() for x in tags]:
                tags.append(t)
    tags = tags[:8]

    if zh_title:
        if tags:
            result = " ".join(f"#{t}" for t in tags)
            print(f"  🤖 AI 标题: {zh_title}")
            print(f"  🤖 AI 标签: {result}")
            return zh_title, result
        print("  ⚠️ AI 未返回有效标签，标签使用规则标签")
        return zh_title, generate_tags(title)
    print("  ⚠️ AI 未返回有效标题，使用原标题")
    return title, generate_tags(title)


# ========= 抓列表 =========

def get_galleries(session):
    galleries = []
    seen_urls = set()

    url = COSPLAY_URL
    for page in range(LIST_PAGES):
        print(f"  📄 列表第{page+1}页: {url}")
        r = network.safe_get(session, url, retries=2)
        if not r:
            continue
        soup = BeautifulSoup(r.text, "html.parser")

        for a in soup.select("a[href*='/g/']"):
            href = a.get("href", "")
            m = re.search(r"/g/(\d+)/([a-f0-9]+)/", href)
            if not m or href in seen_urls:
                continue
            seen_urls.add(href)

            title_node = a.select_one(".glink") or a.find(class_="glink")
            if not title_node:
                parent = a.parent
                for _ in range(5):
                    if not parent:
                        break
                    title_node = parent.select_one(".glink")
                    if title_node:
                        break
                    parent = parent.parent
            if not title_node:
                continue

            title = clean_title(title_node.text)
            if not title:
                continue

            galleries.append({
                "gid": m.group(1),
                "token": m.group(2),
                "url": href,
                "title": title,
            })

        # e-hentai 的分页是游标：#unext 里的 next=<gid>
        next_href = None
        nxt = soup.select_one("#unext")
        if nxt and nxt.get("href"):
            next_href = nxt["href"].replace("&amp;", "&")
        if not next_href:
            break
        url = next_href
        time.sleep(1)

    galleries.reverse()
    print(f"  📋 共找到 {len(galleries)} 个图集（从最旧开始处理）")
    return galleries


# ========= 抓图集所有图片直链 =========

def get_all_image_urls(session, base_url):
    r = network.safe_get(session, base_url, retries=3)
    if not r:
        return []
    soup = BeautifulSoup(r.text, "html.parser")

    max_page = 0
    for a in soup.select(".ptt a"):
        try:
            max_page = max(max_page, int(a.text))
        except Exception:
            pass

    actual_pages = min(max_page + 1, MAX_PAGES)
    print(f"📄 页数: {max_page+1}，实际抓取: {actual_pages} 页")

    all_pages = []
    for i in range(actual_pages):
        url = f"{base_url}?p={i}"
        r2 = network.safe_get(session, url, retries=2)
        if not r2:
            continue
        soup = BeautifulSoup(r2.text, "html.parser")
        thumbs = [a["href"] for a in soup.select("#gdt a")]
        all_pages.extend(thumbs)
        print(f"  第{i}页: {len(thumbs)}")
        time.sleep(1)

    print(f"👉 图片页总数: {len(all_pages)}")

    def fetch_img_url(u):
        for attempt in range(3):
            try:
                r3 = session.get(u, timeout=20)
                soup = BeautifulSoup(r3.text, "html.parser")
                img = soup.select_one("#img")
                if img:
                    return img["src"]
            except Exception as e:
                print(f"  ⚠️ 图片页抓取失败 (第{attempt+1}次): {e}")
                time.sleep(3)
        return None

    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(fetch_img_url, all_pages))
    return [x for x in results if x]


# ========= 下载单张图片 =========

def download_one(session, url):
    for attempt in range(3):
        try:
            r = session.get(url, timeout=30)
            if r.status_code == 200 and 5000 < len(r.content) < 10 * 1024 * 1024:
                if img_core.is_valid_image(r.content):
                    return r.content
                print("  ⚠️ 图片损坏，重试")
                continue
            if r.status_code == 509:
                print("  ⚠️ E-Hentai 509 流量超限，等待 60s...")
                time.sleep(60)
                continue
        except Exception as e:
            print(f"  ⚠️ 下载失败 (第{attempt+1}次): {e}")
            time.sleep(3)
    return None


# ========= 下载 → 上传 → 释放内存 =========

def download_and_upload_all(session, urls):
    """逐张下载 → pixhost 上传 → 释放内存。返回 (直链列表, 封面候选列表)"""
    img_urls = []
    cover_candidates = []
    total = len(urls)

    for i, url in enumerate(urls):
        data = download_one(session, url)
        if not data:
            print(f"  ⚠️ [{i+1}/{total}] 下载失败，跳过")
            continue

        if len(cover_candidates) < 20:
            cover_candidates.append(data)

        img_url = up_core.upload_pixhost(data)
        if img_url:
            img_urls.append(img_url)
            print(f"  ✅ [{i+1}/{total}] pixhost 上传成功")
        else:
            print(f"  ⚠️ [{i+1}/{total}] pixhost 上传失败，跳过")

        del data
        time.sleep(UPLOAD_DELAY)

    return img_urls, cover_candidates


# ========= 主流程 =========


def build_caption(zh_title, orig_title, tag_str, telegraph_url):
    """文案：中文标题 / 原标题（仅当标题被翻译过）/ 标签 / 链接。"""
    def norm(s):
        return re.sub(r"[\s\W_]+", "", (s or "")).lower()

    lines = [f"<b>{html_mod.escape(zh_title, quote=False)}</b>"]
    if orig_title and norm(orig_title) != norm(zh_title):
        lines.append(html_mod.escape(orig_title, quote=False))   # 原标题单独一行
    if tag_str:
        lines.append(tag_str)
    return "\n".join(lines) + f"\n\n<a href='{telegraph_url}'>👉 点击查看图集/View Photo Gallery</a>"


def run(args):
    if not TELEGRAPH_TOKEN and not args.dry_run:
        print("❌ 未配置 TELEGRAPH_TOKEN，退出")
        return 1
    if not BOT_TOKEN and not args.dry_run:
        print("❌ 缺少 BOT_TOKEN")
        return 1

    channels = load_channels()
    if not channels:
        print("❌ eh 频道配置为空")
        return 1

    chan_seen = member.ChannelSeen(args.state_dir, channels, "eh", args.dry_run)
    print("✅ 频道配置:")
    for ch in channels:
        role = ch.get("role") or "preview"
        desc = "全部图片" if ch["max_images"] == 0 else f"前 {ch['max_images']} 张"
        guide = "，带会员导购" if (ch["vip_link"] and role != "vip") else ""
        print(f"   - {ch['chat_id']}（{role}，{desc}{guide}）已发 {chan_seen.count(ch)} 条")

    session = network.new_session(HEADERS, build_cookies())
    galleries = get_galleries(session)

    # 先把本轮所有新图集的收藏数抓出来 → 算「前 1/N」门槛；发送顺序仍是原来的（旧→新）
    metas = {}
    for g in galleries:
        uid = f"{g['gid']}_{g['token']}"
        if all(not chan_seen.missing(ch, uid) for ch in channels):
            continue
        if member.decided_public(chan_seen, channels, uid):
            continue
        metas[uid] = parse_gallery_meta(session, g["url"])
    favs = [m["favs"] for m in metas.values()]
    _r = member.rules("eh")
    hot_cutoff = member.top_fraction_cutoff(favs, _r["top_num"], _r["top_den"])
    print(f"  📈 本轮新 {len(favs)} 套，收藏取前 {_r['top_num']}/{_r['top_den']}"
          f" → 门槛 {hot_cutoff}（下限 {_r['view_floor']}）")

    processed = 0
    for g in galleries:
        uid = f"{g['gid']}_{g['token']}"
        if all(not chan_seen.missing(ch, uid) for ch in channels):
            print(f"⏭️ 所有频道都已发: {g['title']}")
            continue
        if member.decided_public(chan_seen, channels, uid):
            print(f"⏭️ 已判定为公开（不再改判会员）: {g['title']}")
            continue

        print(f"\n处理: {g['title']}")

        meta = metas.get(uid) or parse_gallery_meta(session, g["url"])
        urls = get_all_image_urls(session, g["url"])
        image_total = max(meta["pages"], len(urls))
        targets, flags = member.plan(channels, image_total, meta["favs"],
                                     title=g["title"], source="eh",
                                     hot_cutoff=hot_cutoff,
                                     view_floor=member.rules("eh")["view_floor"])
        # 只发"该频道还没发过的"，避免公开频道重复
        targets = [(ch, n) for ch, n in targets if chan_seen.missing(ch, uid)]
        print(f"  📊 张数 {image_total}｜收藏 {meta['favs']} → {member.describe(flags)}")

        if not targets:
            print("  ⏭️ 该发的频道都已发过，跳过")
            continue

        if args.dry_run:
            for ch, n in targets:
                cnt = "全量" if n == 0 else f"{n} 张"
                footer, _link = member.footer_of(ch, flags)
                print(f"  [dry-run] 频道 {ch['chat_id']}（{ch.get('role') or 'preview'}）: "
                      f"{cnt}，页脚 {'会员导购' if footer == 'vip' else ('搜图bot' if footer == 'promo' else '无')}")
            processed += 1
            if args.limit and processed >= args.limit:
                print(f"⏹ 已达本次上限 {args.limit} 条")
                break
            continue

        if not urls:
            print("  ⚠️ 未抓到图片 URL，跳过")
            for ch, _n in targets:
                chan_seen.add(ch, uid)
            continue

        print(f"  🔗 共获取 {len(urls)} 个图片 URL")
        img_urls, cover_candidates = download_and_upload_all(session, urls)
        if not img_urls:
            print("  ⚠️ 没有图片上传成功，跳过")
            for ch, _n in targets:
                chan_seen.add(ch, uid)
            continue
        print(f"  ✅ 成功上传 {len(img_urls)}/{len(urls)} 张到 pixhost")

        zh_title, tags = generate_title_and_tags_ai(g["title"])

        if not cover_candidates:
            print("  ⚠️ 无封面候选，跳过")
            for ch, _n in targets:
                chan_seen.add(ch, uid)
            continue
        cover = img_core.pick_cover(cover_candidates)
        cover_public, mod_hits = (None, [])
        if moderation.enabled():
            cover_public, mod_hits = moderation.moderate(cover)
            if mod_hits:
                print(f"  🛡️ 封面命中 {len(mod_hits)} 处需遮挡: "
                      + ", ".join(f"{c}({s:.2f})" for c, s, _b in mod_hits))

        sent_any = False
        for ch, n in targets:
            page_urls = img_urls if n == 0 else img_urls[:n]
            footer, vip_link = member.footer_of(ch, flags)
            telegraph_url = tg_core.create_page(
                TELEGRAPH_TOKEN, zh_title, page_urls,
                author_name="EH Cosplay Bot", footer=footer, vip_link=vip_link,
            )
            if not telegraph_url:
                print(f"  ⚠️ [{ch['chat_id']}] Telegraph 页面创建失败，跳过该频道")
                continue

            caption = build_caption(zh_title, g["title"], tags, telegraph_url)
            use_cover = cover_public if (cover_public and (ch.get("role") or "preview") != "vip") else cover
            ok = tg_send.send_photo(BOT_TOKEN, ch["chat_id"], BytesIO(use_cover), "image/jpeg", caption)
            if ok:
                chan_seen.add(ch, uid)
                sent_any = True
                print(f"  ✅ 已发 {ch['chat_id']}（{len(page_urls)} 张）")
            else:
                print(f"  ❌ {ch['chat_id']} 发送失败，下次重试")

        if not sent_any:
            print("  ❌ 所有频道都失败，不标记已发（下次重试）")
            continue

        print(f"  ✅ 发送完成: {g['title']}")
        processed += 1

        if args.limit and processed >= args.limit:
            print(f"⏹ 已达本次上限 {args.limit} 条")
            break

    print(f"\n🎉 eh 本次完成 {processed} 条")
    return 0


register("eh", "e-hentai.org cosplay 图集（原 eh）", run)
