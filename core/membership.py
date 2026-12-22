"""会员分级：每频道独立 seen + 「哪些图集进会员群 / 公开频道放多少张」。

一套图集的分级规则（全部可用环境变量调）：

    BIG_IMAGES_THRESHOLD=30  张数 > 30          → 进会员群
    HOT_VIEW_THRESHOLD=0     浏览/收藏 ≥ N      → 进会员群（0 = 关闭热度规则）
    BIG_PUBLIC_IMAGES=30     超大图集公开只放 N 张
    HOT_PUBLIC_IMAGES=8      热门图集公开只放 N 张（热度越高给得越少）
    VIP_MIRROR_PUBLIC=1      会员专属的要不要在公开频道留个钩子（0 = 公开完全不发）
    VIP_ALWAYS_FULL=0        1 = 所有图集都进会员群（不只是热门/大图集）

频道角色由 channels.json 的 role 决定：
    role: "vip"      → 会员群：命中规则的图集发全量，页脚不带导购（成员已经进来了）
    role: "preview"  → 公开频道：一律发，张数按上面的规则截断，页脚挂会员导购
    role: ""         → 同 preview（老配置兼容）
"""
import os
import re

from . import config as cfg
from . import state as state_core


def int_env(name, default):
    raw = cfg.getenv(name) or str(default)
    try:
        return int(raw)
    except ValueError:
        print(f"  ⚠️ {name}={raw!r} 不是整数，按 {default} 处理")
        return default


def _rule(source, key, default):
    """阈值读取顺序：<KEY>_<SOURCE> → <KEY> → 代码默认。"""
    if source:
        v = cfg.getenv(f"{key}_{source.upper()}")
        if v:
            return v
    return cfg.getenv(key) or str(default)


# ── 分级阈值（运行时读，方便 Actions 里改 Variables）──────────
def rules(source=""):
    base_kw = cfg.getenv("HOT_KEYWORDS") or ""
    src_kw = cfg.getenv(f"HOT_KEYWORDS_{source.upper()}") if source else ""
    keywords = [k.strip().lower() for k in (base_kw + "," + src_kw).replace("，", ",").split(",")
                if k.strip()]
    return {
        "source": source,
        "big_images": int(_rule(source, "BIG_IMAGES_THRESHOLD", 30)),
        "hot_views": int(_rule(source, "HOT_VIEW_THRESHOLD", 0)),
        "big_public": int(_rule(source, "BIG_PUBLIC_IMAGES", 30)),
        "hot_public": int(_rule(source, "HOT_PUBLIC_IMAGES", 8)),
        "mirror_public": cfg.getenv("VIP_MIRROR_PUBLIC", "1") != "0",
        "always_full": cfg.getenv("VIP_ALWAYS_FULL", "0") == "1",
        # 1 = 没命中的普通图集照旧挂推广搜图 bot（fljtkwbot）；0 = 不挂页脚
        "promo_footer": cfg.getenv("PROMO_FOOTER", "1") != "0",
        "hot_keywords": keywords,
        # 4khd 标题里自带体积/张数（如 [300MB-32photos]）：体积 ≥ 阈值也算重量级
        "big_size_mb": int(_rule(source, "BIG_SIZE_MB", 0)),
        # 最近列表里同一 coser/系列出现 ≥ N 次 → 站方在连推，视为热门
        "series_min": int(_rule(source, "SERIES_MIN", 0)),
        # 1 = 命中会员群的图集，公开频道即使"以前发过"也补一条预览（默认 0 跳过）
        "public_mirror_always": cfg.getenv("PUBLIC_MIRROR_ALWAYS", "0") == "1",
        # 每次抓取按热度取前 1/N 进会员群（1/N，向下取整）；0 = 关闭，改用固定 HOT_VIEW_THRESHOLD
        "top_num": int(_rule(source, "VIP_TOP_NUM", 1)),
        "top_den": int(_rule(source, "VIP_TOP_DEN", 2)),   # 默认 1/2
        "view_floor": int(_rule(source, "VIP_VIEW_FLOOR", 0)),
    }


def parse_title_meta(title):
    """从 4khd 标题尾部的方括号里解析体积与声明张数：'[300MB-32photos]' / '[3.24GB-27photos]'。

    返回 (size_mb, photos)：抓不到就是 (0, 0)。
    """
    t = title or ""
    size_mb = photos = 0
    for block in re.findall(r"\[([^\]]*)\]", t):
        m = re.search(r"([\d.]+)\s*(GB|MB)", block, re.I)
        if m and not size_mb:
            size_mb = int(float(m.group(1)) * (1024 if m.group(2).upper() == "GB" else 1))
        m2 = re.search(r"(\d+)\s*(?:photos?|P)\b", block, re.I)
        if m2 and not photos:
            photos = int(m2.group(1))
    return size_mb, photos


def top_fraction_cutoff(values, num=1, den=3):
    """按热度取前 num/den 的门槛值（向下取整）。返回 0 表示不启用。"""
    try:
        num, den = int(num), int(den)
    except (TypeError, ValueError):
        return 0
    if num <= 0 or den <= 0 or num >= den:
        return 0
    vals = sorted((v for v in values if isinstance(v, (int, float)) and v > 0), reverse=True)
    if not vals:
        return 0
    k = len(vals) * num // den
    if k <= 0:
        return 0
    return int(vals[k - 1])


def classify(image_count, views=0, hot=False, title="", size_mb=0, series_count=0, r=None, hot_cutoff=0, view_floor=0):
    """判断这一套是不是「会员专属」。

    image_count: 总张数
    views:       数值型热度（eh 用收藏数）
    hot:         布尔型热度（4khd 用「是否上站点 popular 榜」）
    title:       标题（HOT_KEYWORDS 关键词命中也算热门）
    size_mb:     体积（4khd 标题里带）
    series_count:同 coser/系列在最近列表里出现次数
    """
    r = r or rules()
    big = bool(r["big_images"]) and image_count > r["big_images"]
    if hot_cutoff:
        need = max(int(hot_cutoff), int(view_floor or 0))
        hot_by_views = views >= need
    else:
        hot_by_views = bool(r["hot_views"]) and views >= r["hot_views"]
    low_title = (title or "").lower()
    hot_kw = next((k for k in r["hot_keywords"] if k in low_title), "")
    hot_size = bool(r["big_size_mb"]) and size_mb >= r["big_size_mb"]
    hot_series = bool(r["series_min"]) and series_count >= r["series_min"]
    hit_hot = bool(hot) or hot_by_views or bool(hot_kw)
    src = "popular" if hot else ("views" if hot_by_views else ("keyword" if hot_kw else ""))
    return {
        "source": r.get("source", ""),
        "images": image_count,
        "views": views,
        "big": big,
        "hot": hit_hot,
        "hot_src": src,
        "hot_kw": hot_kw,
        "size_mb": size_mb,
        "series_count": series_count,
        "hot_size": hot_size,
        "hot_series": hot_series,
        "vip_only": big or hit_hot or hot_size or hot_series,
        "always_full": r["always_full"],
    }


def public_count(channel_max, flags, r=None):
    """命中会员规则时，公开频道放几张（0 表示全量）。不命中的不截断，直接走频道 max_images。"""
    r = r or rules()
    base = channel_max or 0
    cap = 0
    if flags["hot"] and r["hot_public"]:
        cap = r["hot_public"]
    elif flags["big"] and r["big_public"]:
        cap = r["big_public"]
    if not cap:
        return base
    return min(base, cap) if base else cap


def plan(channels, image_count, views=0, hot=False, title="", size_mb=0, series_count=0, source="", hot_cutoff=0, view_floor=0):
    """返回 ([(channel, count)], flags)；count=0 表示该频道发全量。

    命中（热门 / 大图集 / 大体积 / 连推系列）→ 会员群全量 + 公开频道截断
    没命中                                  → 公开频道全量（跟改造前一模一样）
    """
    r = rules(source)
    flags = classify(image_count, views, hot, title, size_mb, series_count, r, hot_cutoff, view_floor)
    out = []
    for ch in channels:
        if ch.get("role") == "vip":
            if flags["vip_only"] or flags["always_full"]:
                out.append((ch, 0))
            continue
        if flags["vip_only"] and not r["mirror_public"]:
            continue
        if ch.get("cap") is False:            # 镜像群：不套分级截断
            out.append((ch, ch["max_images"] or 0))
            continue
        if not flags["vip_only"]:             # 普通图集：不截断
            out.append((ch, ch["max_images"] or 0))
            continue
        out.append((ch, public_count(ch["max_images"], flags, r)))
    return out, flags


def describe(flags):
    """一句话说明这套图为什么(没)进会员群。"""
    r = rules(flags.get("source", ""))
    why = []
    if flags["big"]:
        why.append(f"超 {r['big_images']} 张")
    if flags["hot"]:
        if flags.get("hot_src") == "popular":
            why.append("站点热门榜")
        elif flags.get("hot_src") == "keyword":
            why.append(f"关键词「{flags['hot_kw']}」")
        else:
            why.append(f"热度 {flags['views']} 达标")
    if flags.get("hot_size"):
        why.append(f"体积 {flags['size_mb']}MB")
    if flags.get("hot_series"):
        why.append(f"同系列连推 {flags['series_count']} 次")
    if flags["always_full"]:
        why.append("配置为全量进会员群")
    return "会员群：" + ("+".join(why) if why else "不命中（仅公开）")


# ── 每频道独立 seen（eh / 4khd / meirentu 共用同一份实现）────

def channel_seen_path(state_dir, ch, prefix):
    name = (ch.get("seen") or "").strip()
    if not name:
        raw = ch["chat_id"].lstrip("-")
        name = f"{prefix}_seen_{raw}.json"
    return os.path.join(state_dir, name)


class ChannelSeen:
    """chat_id → 已发集合，各写各的文件；清一个不影响另一个。

    多个频道指向同一个 seen 文件时（比如 4khd 的镜像群和主频道），共用同一个集合，
    避免「一个发成功一个失败」互相覆盖导致重复发布。
    """

    def __init__(self, state_dir, channels, prefix, dry_run=False):
        self.dry_run = dry_run
        self.prefix = prefix
        self._store = {}      # path -> (StateFile, set)
        self._ref = {}        # chat_id -> path
        for ch in channels:
            path = channel_seen_path(state_dir, ch, prefix)
            self._ref[str(ch["chat_id"])] = path
            if path not in self._store:
                sf = state_core.StateFile(path)
                self._store[path] = (sf, sf.load())

    def _entry(self, ch):
        return self._store[self._ref[str(ch["chat_id"])]]

    def missing(self, ch, key):
        return key not in self._entry(ch)[1]

    def add(self, ch, key):
        sf, ids = self._entry(ch)
        ids.add(key)
        if not self.dry_run:
            sf.save(ids)

    def count(self, ch):
        return len(self._entry(ch)[1])



def decided_public(chan_seen, channels, key):
    """图集已经只发过公开频道、从未进过会员群 → 视为已经判定为"公开"，
    之后浏览量再涨也不再改判进会员群（会员规则只在首次处理时判一次）。

    例外：会员群发过、公开没发（半失败）→ 不算 decided_public，下次会补。
    """
    seen_public = any(
        (ch.get("role") or "preview") != "vip" and not chan_seen.missing(ch, key)
        for ch in channels
    )
    seen_vip = any(
        ch.get("role") == "vip" and not chan_seen.missing(ch, key)
        for ch in channels
    )
    return seen_public and not seen_vip


def footer_of(ch, flags=None):
    """页脚规则：
      会员群                        → 不挂页脚
      公开频道 + 命中会员规则        → 会员导购链接（vip）
      公开频道 + 没命中（普通图集）  → 原来的推广搜图 bot（promo）
    PROMO_FOOTER=0 可把普通图集的推广页脚也关掉。
    """
    if ch.get("role") == "vip":
        return None, None
    hit = bool(flags and flags.get("vip_only")) or bool(flags and flags.get("always_full"))
    if hit:
        return ("vip", ch["vip_link"]) if ch.get("vip_link") else (None, None)
    if rules((flags or {}).get("source", ""))["promo_footer"]:
        return "promo", None
    return None, None
