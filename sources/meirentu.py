"""meirentu.cc 图集源（原 xrw 项目 scrape.py 移植）。

流程：从 index/11.html 往前爬（页内从最底往上）→ 抓图集原图 → pixhost 上传 →
每频道独立 Telegraph 页面（max_images / vip_link 差异化）→ 封面发对应频道。
标题自动清洗：秀人付费→[Xiuren私购流出]，删除 秀人番外、.B011/No.N002、[]88P 等多余字符，保留 Vol.N007 编号。
状态：state/meirentu_seen.json + state/meirentu_page.txt
"""
import json
import os
import re
import sys
import time

from bs4 import BeautifulSoup
import urllib3

urllib3.disable_warnings()

from core import ai as ai_core
from core import config as cfg
from core import images as img_core
from core import network
from core import state as state_core
from core import telegraph as tg_core
from core import telegram as tg_send
from core import uploader as up_core
from .base import register

# ── 环境变量 ──────────────────────────────────────────────
TOKEN = cfg.getenv("TG_TOKEN")
TELEGRAPH_TOKEN = cfg.getenv("TELEGRAPH_TOKEN")
# AI 打标签：优先 AI_API_KEY（DeepSeek，与 eh/4khd 共用）；未配置时复用 eh 的 AGNES_API_KEY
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
# 换机器人后的兜底导购链接（只有预览频道用；会员群 vip_link 显式 "" 不引导）
DEFAULT_VIP_LINK = cfg.getenv("VIP_LINK") or "https://t.me/aigril_linxibot?start=buy_1819"

ALBUMS_PER_DAY = int(cfg.getenv("ALBUMS_PER_DAY", "6"))
START_PAGE = int(cfg.getenv("START_PAGE", "11"))
MIN_PAGE = 1

# ── 常量 ──────────────────────────────────────────────────
BASE_URL = "https://meirentu.cc"
LIST_URL = BASE_URL + "/index/{page}.html"
TG_INTERVAL = 5      # 每套图集处理完后的休息秒数
UPLOAD_INTERVAL = int(cfg.getenv("PIXHOST_INTERVAL", "1"))  # 每张图片上传间隔（秒），默认 1s
MAX_ALBUM_IMAGES = int(cfg.getenv("MAX_ALBUM_IMAGES", "200"))  # 单套最多上传张数，超过只取前 N 张并仍标记 seen

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

SESSION = network.new_session(HEADERS)
SESSION.verify = False


def load_channels():
    channels = cfg.load_channels("meirentu")
    for ch in channels:
        # "${VIP_LINK}" 未设置 → 用全局默认引导链接；显式 "" = 不引导
        if ch["vip_link"] is None:
            ch["vip_link"] = DEFAULT_VIP_LINK
        if ch.get("role") == "vip" and ch["vip_link"]:
            # 会员群不该带导购链接：换机器人只改预览频道，会员群保持纯净
            print(f"  ⚠️ 会员群 {ch['chat_id']} 配了 vip_link，会插引导页脚；"
                  f"如只想改预览频道，把它改回 \"\"")
    return channels


# ==================== 每频道独立 seen ====================

def _int_env(name, default):
    raw = cfg.getenv(name) or str(default)
    try:
        return int(raw)
    except ValueError:
        print(f"  ⚠️ {name}={raw!r} 不是整数，按 {default} 处理")
        return default


def channel_key(ch):
    return str(ch["chat_id"])


def channel_seen_path(state_dir, ch):
    """每频道一个 seen 文件。channels.json 里用 "seen" 指定，不填就按 chat_id 生成。"""
    name = (ch.get("seen") or "").strip()
    if not name:
        slug = re.sub(r"[^0-9A-Za-z]+", "_", str(ch["chat_id"])).strip("_") or "chan"
        name = f"meirentu_seen_{slug}.json"
    return os.path.join(state_dir, name)


class SeenMap:
    """chat_id → 已发集合，各写各的文件；清一个不影响另一个。"""

    def __init__(self, state_dir, channels, dry_run=False):
        self.dry_run = dry_run
        self.files = {}
        self.sets = {}
        for ch in channels:
            k = channel_key(ch)
            sf = state_core.StateFile(channel_seen_path(state_dir, ch))
            self.files[k] = sf
            self.sets[k] = sf.load()

    def missing(self, ch, album_id):
        return album_id not in self.sets.get(channel_key(ch), set())

    def add(self, ch, album_id):
        k = channel_key(ch)
        self.sets.setdefault(k, set()).add(album_id)
        if not self.dry_run:
            self.files[k].save(self.sets[k])

    def count(self, ch):
        return len(self.sets.get(channel_key(ch), set()))


# ==================== 回填清单（按页 N→1 冻结）====================

QUEUE_NAME = "meirentu_backfill_queue.json"


def build_backfill_queue(from_page, to_page, backfill_channels, other_channels, seen,
                         require_known=True):
    """页 from_page → to_page、页内从底往上（旧→新），列出要回填的图集。

    require_known=True：只回填「其它频道已有、回填频道没有」的（正常补缺）。
    require_known=False：连「其它频道也没有的」一起排（频道被清空后重建，例如清空预览频道）。

    冻结成 id 清单而不是每次按页号重走：列表页会随新图发布整体下移
    （每天 6 套 ≈ 5 天掉一页），跨几十天按页号走必然漏图/重发。
    """
    items, seen_ids = [], set()
    for p in range(from_page, to_page - 1, -1):
        albums = get_albums_from_list(p)
        if not albums:
            print(f"  ⚠️ 第 {p} 页没抓到内容，跳过")
            continue
        for a in reversed(albums):
            aid = a["album_id"]
            if aid in seen_ids:
                continue
            seen_ids.add(aid)
            need = any(seen.missing(ch, aid) for ch in backfill_channels)
            if not need:
                continue
            known = any(not seen.missing(ch, aid) for ch in other_channels)
            if require_known:
                if not known:
                    continue
            elif p == to_page and not known:
                # 最新页里"谁都没发过"的属于新图，交给日更通道，别冻进回填清单
                continue
            items.append({
                "album_id": aid, "url": a["url"],
                "title": a.get("title", ""), "date": a.get("date", ""),
                "page": p,
            })
    return items


def load_queue(path):
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            q = json.load(f)
        q.setdefault("items", [])
        q.setdefault("cursor", 0)
        return q
    except Exception as e:
        print(f"  ⚠️ 回填清单读取失败（重建）: {e}")
        return None


def save_queue(path, q):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def clean_title(title):
    """清洗标题：秀人付费→[Xiuren私购流出]；删除 秀人番外；去掉其他 [xxx] 标签与 .B011/No.N002 系列编号；保留 Vol.N007 类型编号；去末尾 88P。"""
    t = title or ""
    # [秀人付费] → [Xiuren私购流出]（先替换，避免被下面的括号规则删掉）
    t = t.replace("[秀人付费]", "[Xiuren私购流出]")
    t = t.replace("秀人付费", "[Xiuren私购流出]")  # 兜底：无括号形式
    # 合并连续重复的 [Xiuren私购流出]（标题可能同时出现裸词与括号形式）
    t = re.sub(r"(?:\[Xiuren私购流出\]\s*)+", "[Xiuren私购流出] ", t)
    # 去掉其余 [xxx] 括号标签（保留 [Xiuren私购流出]，如 [XiuRen 秀人] / [128P] / []）
    t = re.sub(r"\[(?!Xiuren私购流出\])[^\]]*\]", "", t)
    # 删除分类词 秀人番外
    t = t.replace("秀人番外", "")
    # 去掉 .B011 / No.N002 这类系列编号，但保留 Vol.N007 类型（.N007 前有 Vol 不动）
    t = re.sub(r"(?<![Vv][Oo][Ll])(?:\bNo\.?\s*|\.\s*)[A-Za-z]\d{2,4}\b", "", t)
    # 去掉末尾页数标记（88P / 79P）
    t = re.sub(r"\s*\d+\s*P\s*$", "", t, flags=re.IGNORECASE)
    # 压缩空白并去掉首尾多余分隔符
    return re.sub(r"\s+", " ", t).strip(" .-·")


def generate_tags(title):
    """DeepSeek 生成 3-5 个中文标签；未配置/失败返回空串。"""
    if not AI_API_KEY or not title:
        return ""
    prompt = (
        "你是秀人写真标题标签专家。根据下面的写真标题，生成 3-5 个最贴切的标签。\n"
        "要求：\n"
        "1. 标签用中文，每个以 # 开头\n"
        "2. 优先提取：模特名、主题/场景（如 浴室、泡泡浴、校园）、服装/风格（如 丝袜、制服、泳装）\n"
        "3. 只输出标签，用空格分隔，不要任何解释、冒号或引号\n\n"
        f"标题：{title}\n\n"
        "示例输出：#潘思沁 #浴室 #泡泡浴 #主题写真"
    )
    content = ai_core.ask_chat(
        AI_BASE_URL, AI_API_KEY, AI_MODEL, "",
        prompt, max_tokens=100, temperature=0.3, attempts=1,
    )
    if not content:
        return ""
    tags = re.findall(r"#[\w一-鿿\-_]+", content)
    if not tags:
        tags = re.findall(r"[\w一-鿿]{2,8}", content)
        tags = [f"#{t}" for t in tags]
    return " ".join(list(dict.fromkeys(tags))[:5])


def fix_url(src):
    if not src:
        return None
    src = src.strip()
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("/"):
        return BASE_URL + src
    return src


# ==================== 列表页 ====================

def get_albums_from_list(page):
    url = LIST_URL.format(page=page)
    print(f"📄 列表页: {url}")
    r = network.safe_get(SESSION, url)
    if not r:
        return []
    soup = BeautifulSoup(r.text, "html.parser")

    albums = []
    seen_ids = set()
    for li in soup.select("li.i_list"):
        a = li.find("a", href=re.compile(r"/pic/(\d+)\.html"))
        if not a:
            continue
        m = re.search(r"/pic/(\d+)\.html", a["href"])
        if not m:
            continue
        album_id = m.group(1)
        if album_id in seen_ids:
            continue
        seen_ids.add(album_id)

        title = ""
        t = li.select_one(".meta-title")
        if t:
            title = clean_title(t.get_text(strip=True))
        date = ""
        d = li.select_one(".meta-post span")
        if d:
            date = d.get_text(strip=True)

        # 列表缩略图就是官方海报（XIUREN logo + 编号 + 模特 + 张数），老帖封面用的就是它
        cover = ""
        img = li.find("img")
        if img:
            cover = (img.get("data-src") or img.get("src") or "").strip()
            if cover.startswith("//"):
                cover = "https:" + cover
            elif cover.startswith("/"):
                cover = BASE_URL + cover

        albums.append({
            "album_id": album_id,
            "url": f"{BASE_URL}/pic/{album_id}.html",
            "title": title,
            "date": date,
            "cover": cover,
        })

    print(f"  找到 {len(albums)} 套图集")
    return albums


# ==================== 图集详情 + 原图链接 ====================

def collect_images(soup):
    """收集详情页正文区的图片直链"""
    urls = []
    for img in soup.select("div.content_left img"):
        src = img.get("src") or ""
        if "/mmdb.cc/file/" in src:
            urls.append(src)
    if not urls:
        for img in soup.select("img[src*='mmdb.cc/file/']"):
            urls.append(img.get("src"))
    return urls


def parse_album(album, max_images=0):
    """抓取图集图片直链，返回 (图片直链列表, 标题)。

    max_images>0 时够了就停（回填只发前 20 张，不用把整套都爬下来）。
    """
    album_id = album["album_id"]
    title = album.get("title", "")

    r = network.safe_get(SESSION, album["url"])
    if not r:
        return [], title
    soup = BeautifulSoup(r.text, "html.parser")

    h1 = soup.find("h1")
    if h1:
        title = clean_title(h1.get_text(strip=True)) or title

    urls = collect_images(soup)
    page_num = 1
    max_pages = 300
    while page_num < max_pages:
        if max_images and len(set(urls)) >= max_images:
            print(f"  ✋ 已够 {len(set(urls))} 张不重复图（目标 {max_images}），不再翻页")
            break
        next_href = None
        for a in soup.select("div.page a[href]"):
            txt = a.get_text(strip=True)
            if txt in ("下页", "下一页"):
                next_href = a["href"]
                break
        if not next_href:
            break
        page_url = fix_url(next_href)
        print(f"  📂 分页 {page_num + 1}: {page_url}")
        r2 = network.safe_get(SESSION, page_url)
        if not r2:
            break
        soup = BeautifulSoup(r2.text, "html.parser")
        urls.extend(collect_images(soup))
        page_num += 1
        time.sleep(0.5)

    # 去重保序
    dedup = []
    seen = set()
    for u in urls:
        if u not in seen:
            seen.add(u)
            dedup.append(u)
    if max_images and len(dedup) > max_images:
        dedup = dedup[:max_images]
    return dedup, title


# ==================== 下载 / 上传 / Telegraph / 发送 ====================

def pixhost_ok():
    """启动自检：pixhost 从当前机器/runner IP 是否可上传（曾整批失败白跑 2 小时）。"""
    try:
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        img = Image.frombytes("RGB", (160, 160), os.urandom(160 * 160 * 3))
        img.save(buf, format="JPEG", quality=80)
        data = buf.getvalue()
    except Exception as e:
        print(f"  ⚠️ 生成测试图失败（{e}），跳过自检")
        return True
    return bool(up_core.upload_pixhost(data))


def parse_canonical(session, album):
    """从详情页 <meta name="description"> 取官方系列/日期/编号/模特，复原老帖格式。

    desc 样例：
      "秀人网 2025.09.25 No.10804 娜比 蓝色泳衣 [58P]模特@娜比 ..."     → [XiuRen秀人网] 2025.09.25 No.10804 #娜比
      "花漾 2025.09.25 VOL.646 王婉悠Queen 肉色短裙 [62P]模特@..."      → [Xiuren花漾] 2025.09.25 VOL.646 #王婉悠Queen
    返回 {"label","date","num","model"} 或 None
    """
    r = network.safe_get(session, album["url"], retries=2)
    if not r:
        return None
    soup = BeautifulSoup(r.text, "html.parser")
    meta = soup.find("meta", attrs={"name": "description"})
    desc = (meta.get("content") if meta else "") or ""
    m = re.match(r"\s*(\S{2,8})\s+(\d{4}\.\d{2}\.\d{2})\s+"
                 r"((?:No|VOL)\.?\s*\d{2,6})\s+([^\s\[\(（]+)", desc, re.I)
    if not m:
        return None
    brand, date, num, model = m.group(1), m.group(2), m.group(3), m.group(4)
    num = re.sub(r"\s+", "", num).replace("no.", "No.").replace("no", "No", 1)
    if num.lower().startswith("vol"):
        num = "VOL." + re.sub(r"\D", "", num)
    label = "XiuRen秀人网" if brand in ("秀人网", "XiuRen") else f"Xiuren{brand}"
    return {"label": label, "date": date, "num": num, "model": model.strip("@#")}


def build_title(session, album, title):
    """老帖格式优先：`[XiuRen秀人网] 2025.09.25 No.10804 #娜比`；私购流出保持清洗后的标题。"""
    if "私购流出" in (title or ""):
        return title, ""
    canon = parse_canonical(session, album)
    if canon:
        return f"[{canon['label']}] {canon['date']} {canon['num']} #{canon['model']}", "canon"
    return title, ""


def fetch_cover(album, image_urls):
    """封面：优先官方海报（列表缩略图 /0.jpg，带 Referer 才给），失败退回第一张图。

    海报会试多个 host（cdn20 / 图集实际所在 host），以及 图集页 / 站点首页 两种 Referer。
    """
    cands = []
    cover = (album.get("cover") or "").strip()
    if cover:
        cands.append(cover)
        m = re.search(r"/file/(\d{8})/(\d+)/", cover)
        if m:
            for host in ("cdn20", "p12", "p11", "cdn21"):
                cands.append(f"https://{host}.mmdb.cc/file/{m.group(1)}/{m.group(2)}/0.jpg")
    if image_urls:
        m = re.search(r"(https://[^/]+)/file/(\d{8})/(\d+)/", image_urls[0])
        if m:
            host = m.group(1)
            cands.append(f"{host}/file/{m.group(2)}/{m.group(3)}/0.jpg")
            cands.append(f"https://cdn20.mmdb.cc/file/{m.group(2)}/{m.group(3)}/0.jpg")

    seen = set()
    for url in cands:
        if not url or url in seen:
            continue
        seen.add(url)
        for referer in (album["url"], BASE_URL + "/"):
            data, ctype = img_core.download_image(SESSION, url, referer=referer,
                                                  validate=False, max_size_mb=20)
            if data:
                print(f"  🖼️ 封面=官方海报 {url[-46:]} (ref={referer.split('/')[-1] or '/'})")
                return data, ctype
    print(f"  ⚠️ 海报没拿到（试了 {len(seen)} 个地址），退回图集第一张")
    return None, None


def process_album(album, channels, seen, dry_run, fetch_cap=0):
    """处理一套图集并发送到【指定频道】；只把真正发出去的频道记进各自 seen。

    fetch_cap>0：只抓/只上传前 N 张（回填只发预览频道时用，会员群本来就有全集）。
    """
    print(f"\n{'='*55}")
    print(f"处理图集: {album['url']}")

    image_urls, title = parse_album(album, fetch_cap)
    if not title:
        title = album.get("title") or "无标题"

    # 老帖格式：官方编号套 `[XiuRen秀人网] 2026.02.02 No.11306 #模特`；私购流出保持清洗后标题
    title, canon = build_title(SESSION, album, title)
    if canon:
        print(f"  📝 标题（官方编号）: {title}")
        tag_str = ""
    else:
        print(f"  📝 标题: {title}")
        tag_str = None

    if not image_urls:
        print("  ⚠️ 无图片，跳过（标记已处理，避免反复重试）")
        for ch in channels:
            seen.add(ch, album["album_id"])
        return False

    print(f"  🖼️ 原图 {len(image_urls)} 张")
    if MAX_ALBUM_IMAGES and len(image_urls) > MAX_ALBUM_IMAGES:
        print(f"  ✂️ 超过单套上限 {MAX_ALBUM_IMAGES} 张，只发前 {MAX_ALBUM_IMAGES} 张（仍标记已处理）")
        image_urls = image_urls[:MAX_ALBUM_IMAGES]

    if dry_run:
        for ch in channels:
            n = ch["max_images"]
            count = len(image_urls) if n == 0 else min(len(image_urls), n)
            vip_desc = "带会员引导" if ch["vip_link"] else "无引导"
            print(f"  [dry-run] 频道 {ch['chat_id']}: {count} 张（{vip_desc}）")
        return True

    if tag_str is None:
        tag_str = generate_tags(title)
        if tag_str:
            print(f"  🏷️ 标签: {tag_str}")

    # 下载封面：官方海报优先，多 host / 多 referer 兜底，最后退回图集第一张
    print("  📥 下载封面...")
    cover_data, cover_type = fetch_cover(album, image_urls)
    if not cover_data:
        cover_data, cover_type = img_core.download_image(
            SESSION, image_urls[0], referer=album["url"])
        if cover_data:
            print("  🖼️ 封面=图集第一张")
    if not cover_data:
        print("  ⚠️ 封面下载失败，跳过该图集")
        return False

    # 上传所有图片至 pixhost
    print(f"  ☁️ 上传 {len(image_urls)} 张图片到 pixhost...")
    pixhost_urls = []
    for i, u in enumerate(image_urls):
        data, ctype = img_core.download_image(SESSION, u, referer=album["url"])
        if not data:
            print(f"    [{i+1}/{len(image_urls)}] 下载失败，跳过")
            continue
        img_url = up_core.upload_pixhost(data.getvalue())
        if img_url:
            pixhost_urls.append(img_url)
            print(f"    [{i+1}/{len(image_urls)}] 上传成功")
        else:
            print(f"    [{i+1}/{len(image_urls)}] 上传失败，跳过")
        time.sleep(UPLOAD_INTERVAL)

    if not pixhost_urls:
        print("  ❌ 所有图片上传失败，跳过该图集")
        return False

    # 每个频道独立生成 Telegraph 页面并发送（图片只上传一次）
    delivered = []
    for ch in channels:
        n = ch["max_images"]
        urls = pixhost_urls if n == 0 else pixhost_urls[:n]
        vip_desc = "带会员引导" if ch["vip_link"] else "无引导"
        print(f"  📝 频道 {ch['chat_id']}: 创建 Telegraph 页面（{len(urls)} 张，{vip_desc}）...")
        telegraph_url = tg_core.create_page(
            TELEGRAPH_TOKEN, title, urls,
            author_name="XiuRen Bot", footer="vip", vip_link=ch["vip_link"],
        )
        if not telegraph_url:
            print(f"  ❌ 频道 {ch['chat_id']} 页面创建失败，跳过（该频道不标记已发）")
            continue
        print(f"  ✅ 页面: {telegraph_url}")

        caption_head = f"{title}\n{tag_str}" if tag_str else title
        caption = f"{caption_head}\n\n<a href=\"{telegraph_url}\">👉 点击观看图集</a>"
        print(f"  📸 发送封面到频道 {ch['chat_id']}...")
        if tg_send.send_photo(TOKEN, ch["chat_id"], cover_data, cover_type, caption):
            delivered.append(ch)
        else:
            print(f"  ❌ 频道 {ch['chat_id']} 发送失败（该频道不标记已发，下次重试）")

    if not delivered:
        print("  ❌ 所有目标频道发送失败，该图集不标记已处理，下次重试")
        return False

    for ch in delivered:
        seen.add(ch, album["album_id"])
    time.sleep(TG_INTERVAL)
    return True


# ==================== 主流程 ====================

def run(args):
    channels = load_channels()
    if not TOKEN and not args.dry_run:
        print("❌ 缺少 TG_TOKEN")
        return 1
    if not channels:
        print("❌ 频道配置为空（channels.json / CHANNELS_MEIRENTU）")
        return 1
    if not TELEGRAPH_TOKEN and not args.dry_run:
        print("❌ 未配置 TELEGRAPH_TOKEN，无法创建 Telegraph 页面，退出")
        return 1

    dry_run = args.dry_run
    os.makedirs(args.state_dir, exist_ok=True)
    seen = SeenMap(args.state_dir, channels, dry_run)

    backfill_channels = [ch for ch in channels if ch.get("backfill")]
    other_channels = [ch for ch in channels if not ch.get("backfill")]

    print("✅ 频道配置:")
    for ch in channels:
        desc = "全部图片" if ch["max_images"] == 0 else f"前 {ch['max_images']} 张"
        flags = ["带会员引导"] if ch["vip_link"] else []
        if ch.get("backfill"):
            flags.append("回填")
        tail = ("，" + "，".join(flags)) if flags else ""
        print(f"   - {ch['chat_id']}（{desc}{tail}）已发 {seen.count(ch)} 套"
              f" ← {os.path.basename(channel_seen_path(args.state_dir, ch))}")
    print("🚀 meirentu.cc 图集抓取 → pixhost → Telegraph → 多频道（每频道独立 seen）")

    if not dry_run:
        print("🔍 pixhost 自检（上传 1x1 测试图）...")
        if not pixhost_ok():
            print("❌ pixhost 当前不可用（上传测试失败），本次运行终止，避免整批失败白跑；稍后手动重试")
            return 2
        print("✅ pixhost 可用")

    # ── 回填清单先备好：日更通道要参考它，避开「留给回填」的老图集，保证回填是干净的 旧→新 ──
    bf_limit = 0
    backfill = None
    bf_pending = set()
    bf_qpath = os.path.join(args.state_dir, QUEUE_NAME)
    if backfill_channels and not getattr(args, "daily_only", False):
        bf_limit = getattr(args, "backfill_limit", 0) or _int_env("BACKFILL_PER_DAY", 6)
        backfill = None if getattr(args, "backfill_rebuild", False) else load_queue(bf_qpath)
        if backfill is None:
            from_page = _int_env("BACKFILL_FROM_PAGE", _int_env("BACKFILL_PAGES", 20))
            to_page = _int_env("BACKFILL_TO_PAGE", 1)
            require_known = _int_env("BACKFILL_REQUIRE_KNOWN", 1) == 1
            print(f"🧾 [回填] 扫列表页 {from_page}→{to_page} 生成清单"
                  f"（页内从底往上 = 旧→新；require_known={require_known}）")
            items = build_backfill_queue(from_page, to_page, backfill_channels,
                                         other_channels, seen, require_known)
            backfill = {"built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "cursor": 0, "items": items,
                        "from_page": from_page, "to_page": to_page,
                        "require_known": require_known}
            if not dry_run:
                save_queue(bf_qpath, backfill)
            print(f"   清单 {len(items)} 套 → {os.path.basename(bf_qpath)}")
        bf_pending = {it["album_id"] for it in backfill["items"][backfill["cursor"]:]}
        print(f"🧾 [回填] 待发 {len(bf_pending)} 套，本次上限 {bf_limit} 套")

    def wants(ch, aid):
        """日更通道要不要发：回填频道的老图集交给回填清单，避免打乱顺序。"""
        if ch.get("backfill") and aid in bf_pending:
            return False
        return seen.missing(ch, aid)

    # ── 日更通道：最新页，该发的频道都发（会员群靠这条不停更）──
    processed = 0
    page_path = os.path.join(args.state_dir, "meirentu_page.txt")
    page = state_core.load_page(page_path, args.start_page or START_PAGE)
    if not getattr(args, "backfill_only", False):
        limit = args.limit or ALBUMS_PER_DAY
        print(f"📌 [日更] 当前页码: {page}，每日上限: {limit} 套")
        while processed < limit:
            albums = get_albums_from_list(page)
            if not albums:
                print("❌ 列表页无内容，退出")
                return 1

            new_albums = [a for a in albums
                          if any(wants(ch, a["album_id"]) for ch in channels)]
            print(f"  新图集: {len(new_albums)}/{len(albums)}")

            if not new_albums:
                if page <= MIN_PAGE:
                    print("✅ 已爬完最新一页，任务完成")
                    break
                page -= 1
                if not dry_run:
                    state_core.save_page(page_path, page)
                print(f"本页已全部处理，翻到上一页（更新）→ 第 {page} 页")
                continue

            # 从页面最底往上处理（列表顶部是最新内容）
            new_albums = list(reversed(new_albums))
            quota_left = limit - processed
            taken = new_albums[:quota_left]
            for album in taken:
                targets = [ch for ch in channels if wants(ch, album["album_id"])]
                if targets:
                    process_album(album, targets, seen, dry_run)
                processed += 1

            remaining_on_page = len(new_albums) - len(taken)
            if remaining_on_page > 0:
                print(f"本页还剩 {remaining_on_page} 套，明天继续")
                break

    # ── 回填通道：按冻结清单（页 N→1、页内从底往上 = 旧→新）补缺的频道，不占日更额度 ──
    backfilled = 0
    bf_total = bf_cursor = 0
    if backfill_channels and not getattr(args, "daily_only", False):
        bf_total, bf_cursor = len(backfill["items"]), backfill["cursor"]
        print(f"\n▶️ [回填] 进度 {bf_cursor}/{bf_total}，本次上限 {bf_limit} 套")
        while backfill["cursor"] < bf_total and backfilled < bf_limit:
            item = backfill["items"][backfill["cursor"]]
            targets = [ch for ch in backfill_channels if seen.missing(ch, item["album_id"])]
            if targets:
                print(f"\n[{backfill['cursor']+1}/{bf_total}] 回填 "
                      f"{item.get('date','')} {item.get('title','')}")
                # 回填只发预览频道：会员群早有全集，只抓/只传前 N 张
                caps = [ch["max_images"] for ch in targets if ch["max_images"]]
                cap = max(caps) if caps and len(caps) == len(targets) else 0
                process_album(item, targets, seen, dry_run, fetch_cap=cap)
                backfilled += 1
            backfill["cursor"] += 1
            if not dry_run:
                save_queue(bf_qpath, backfill)
        bf_cursor = backfill["cursor"]
        if bf_total and bf_cursor >= bf_total:
            print("\n✅ [回填] 清单已跑完")
        elif bf_total:
            left = bf_total - bf_cursor
            print(f"\n⏳ [回填] 还剩 {left} 套，按每天 {bf_limit} 套约 {left // max(bf_limit, 1) + 1} 天")

    print(f"\n🎉 本次日更 {processed} 套；回填 {backfilled} 套"
          + (f"（回填进度 {bf_cursor}/{bf_total}）" if bf_total else ""))
    if not getattr(args, "backfill_only", False):
        print(f"   下次日更从第 {page} 页继续")
    return 0


register("meirentu", "meirentu.cc 图集（原 xrw）", run)
