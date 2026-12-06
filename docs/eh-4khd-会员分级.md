# eh / 4khd 会员分级：热门和大图集进会员群

> 规则就一句话：**普通的照旧（全量 + 搜图 bot 页脚），只有热门/大图集才变成会员专属（公开截断 + 会员导购，会员群全量无页脚）。**

## 一、一套图集怎么分流

```
抓图集 → 拿到总张数 + 热度（eh=收藏数 / 4khd=浏览量）
   │
   ├─ 命中：张数 > 30  或  热度 ≥ 阈值
   │     ├─ 会员群（role=vip）：全量图片，页脚不挂任何链接
   │     └─ 公开频道：只放 30 张（热度命中的只放 8 张），页脚挂会员导购
   │
   └─ 不命中（普通图集）
         └─ 公开频道：全部图片（不截断），页脚照旧 = 搜图 bot（fljtkwbot）
```

真实页面 dry-run 输出：

```
eh    📊 张数 44｜收藏 98  → 会员群：超 30 张   [-100vip] 全量，页脚 无
4khd  📊 张数 39｜浏览 0   → 会员群：超 30 张   [-100vip] 全量，页脚 无
4khd  📊 张数 28｜浏览 0   → 会员群：不命中      ⏭️ 公开频道已发过（首发时是「全量 + 搜图bot」）
```

## 二、行为对照表

| 情形 | 公开频道 | 会员群 |
|---|---|---|
| 普通图集（≤30 张且热度没达标） | **全量**，页脚 = 搜图 bot | 不发 |
| 张数 > `BIG_IMAGES_THRESHOLD` | 前 `BIG_PUBLIC_IMAGES` 张（默认 30），页脚 = 会员导购 | 全量，无页脚 |
| 热度 ≥ `HOT_VIEW_THRESHOLD` | 前 `HOT_PUBLIC_IMAGES` 张（默认 8），页脚 = 会员导购 | 全量，无页脚 |
| 4khd 镜像群（`cap:false`） | 全量，无页脚（纯镜像，不套分级） | — |

## 三、阈值（环境变量 / Actions Variables）

| 变量 | 默认 | 含义 |
|---|---|---|
| `BIG_IMAGES_THRESHOLD` | 30 | 张数 **>** 这个值 → 命中会员规则 |
| `HOT_VIEW_THRESHOLD` | 0 | 热度 **≥** 这个值 → 命中；**0 = 关闭热度规则** |
| `BIG_PUBLIC_IMAGES` | 30 | 命中「大图集」时公开频道放几张 |
| `HOT_PUBLIC_IMAGES` | 8 | 命中「热门」时公开频道放几张（热度越高给得越少） |
| `VIP_MIRROR_PUBLIC` | 1 | 1=命中图集在公开频道留钩子；0=公开完全不发（纯专属） |
| `VIP_ALWAYS_FULL` | 0 | 1=所有图集都当命中处理（公开永远截断） |
| `HOT_KEYWORDS` | 空 | 标题命中即视为热门，逗号分隔，如 `明日方舟,碧蓝航线,兔女郎` |
| `PROMO_FOOTER` | **1** | 1=普通图集保留搜图 bot 页脚（现状）；0=普通图集也不挂页脚 |

### 热度到底从哪来（实测）

**eh：收藏数**。图集详情页 `#gdd` 表里有这几行（实测抓到的原文）：

```
Posted: 2026-12-06 11:45     Length: 22 pages     Favorited: 83 times
```

- `Length` → 总张数（判「>30 张」用）
- `Favorited` → 热度
- 页面**没有** Rating 行（未登录看不到），所以不用它

近 10 套 cosplay 实测分布：**页数 14–49，收藏 15–491**

| 判断 | 命中率 |
|---|---|
| 张数 > 30 | 3/10 |
| 收藏 ≥ 200 | 2/10 |
| 收藏 ≥ 300 | 1/10 |

所以 `HOT_VIEW_THRESHOLD` 建议 **200**（抓 top 20%），想更严就 300。

**4khd：浏览量在列表页**（不是帖子页）。列表条目里是这么写的：

```html
<time datetime="2026-12-06T18:45:00+08:00">12/6</time>
<div class="is-nowrap ... has-tiny-font-size"><div class="eyeicon"></div>2270</div>
```

即 `<div class="eyeicon">` 的父节点文本 = 浏览量。解析位置：
[k4hd.py `parse_item_views()`](<E:/dsh/_pu/picture-unified-master/sources/k4hd.py>)，跟着列表条目一起抓，不额外加请求。

实测（18 条样本）：`826 841 1045 1109 1164 1342 1355 1604 1966 1969 2089 2151 2322 2348 2893 3045 3188 3238`
—— 中位数约 **1968**，最高 3238。

| 阈值 | 命中率 |
|---|---|
| 浏览 ≥ 1500 | 11/18 (61%) |
| 浏览 ≥ 2000 | 8/18 (44%) |
| **浏览 ≥ 2500** | **4/18 (22%)** |
| 浏览 ≥ 3000 | 3/18 (16%) |

所以 `HOT_VIEW_THRESHOLD_4KHD` 建议 **2500**。

其余信号作为补充（任一命中即算热门）：

| 信号 | eh | 4khd | 实测命中率（4khd 18 条） |
|---|---|---|---|
| **浏览量/收藏数** `views` | ✅ 收藏数 | ✅ 列表 `eyeicon` | ≥2500 → 22%；≥2000 → 44% |
| **标题里的体积** `BIG_SIZE_MB` | — | ✅ `[1.44GB-25photos]` | ≥1000MB → 3/18 (16%) |
| **张数**（标题声明 or 实抓） | ✅ | ✅ `BIG_IMAGES_THRESHOLD` | >70 → 5/18 (27%)；>30 → 12/18 (66%) |
| **连推系列** `SERIES_MIN` | — | ✅ 同 coser 出现次数 | ≥2 → 4/18 (22%) |
| 站方热门榜 `popular` | — | ✅ `/pages/popular` | 新帖 0（榜上全是老帖） |
| 标题关键词 `HOT_KEYWORDS` | ✅ | ✅ | 取决于你填的词 |

组合效果：**张数>70 或 浏览≥2500 → 9/18 (50%)**；再加体积≥1000MB → 11/18 (61%)。

### 每源独立阈值

阈值支持按源覆盖：`<KEY>_EH` / `<KEY>_4KHD` 优先于全局 `<KEY>`。
推荐一套起步配置：

```
# eh（收藏数 + 张数）
BIG_IMAGES_THRESHOLD_EH = 30
HOT_VIEW_THRESHOLD_EH   = 200     # 实测：≥200 → 2/10，≥300 → 1/10

# 4khd（浏览量 + 张数，其余可选）
BIG_IMAGES_THRESHOLD_4KHD = 70
HOT_VIEW_THRESHOLD_4KHD   = 2500  # 实测：≥2500 → 4/18，≥3000 → 3/18
# 可选补充信号
BIG_SIZE_MB_4KHD          = 1000
SERIES_MIN_4KHD           = 2
HOT_KEYWORDS_4KHD         = 明日方舟,碧蓝航线,原神,NIKKE,Fate
```

### Telegram 浏览量（可选，更硬的第二层）

频道帖自带 `views`，bot 读不到，但 Telethon 用户号能读。可以每周跑一次，把已发帖的真实浏览数写进
`state/views.json`，用来「事后补录」：某套当时没进会员群、但浏览数后来爆了 → 会员群补发全量。
这条是可选增强，不影响现在按列表浏览量分级。



起点建议：`BIG_IMAGES_THRESHOLD=30`、`HOT_VIEW_THRESHOLD=500`（eh）；4khd 先留 0，观察一段再加。

## 四、频道结构（`channels.json`）

```json
"eh": [
  { "chat_id": "${MAIN_CHANNEL_ID}", "role": "preview", "max_images": 0,
    "vip_link": "${VIP_LINK_EH}", "seen": "eh_seen.json" },
  { "chat_id": "${EH_VIP_CHANNEL_ID}", "role": "vip", "max_images": 0,
    "vip_link": "", "optional": true, "seen": "eh_seen_vip.json" }
],
"4khd": [
  { "chat_id": "${TG_CHAT_ID_4KHD}", "role": "preview", "max_images": 0,
    "vip_link": "${VIP_LINK_4KHD}", "seen": "4khd_seen.json" },
  { "chat_id": "${TG_CHAT_ID_4KHD_VIP}", "role": "vip", "max_images": 0,
    "vip_link": "", "optional": true, "seen": "4khd_seen_vip.json" },
  { "chat_id": "${TG_GROUP_ID}", "optional": true, "seen": "4khd_seen.json",
    "vip_link": "", "cap": false }
]
```

| 字段 | 作用 |
|---|---|
| `role: "vip"` | 会员群：只收命中规则的图集，全量，无页脚 |
| `role: "preview"` | 公开频道：普通图集全量、命中图集截断；页脚按命中与否切换 |
| `max_images` | 该频道基础张数上限（0 = 不限）。命中会员规则时，实际张数由 `BIG/HOT_PUBLIC_IMAGES` 决定 |
| `vip_link` | 会员导购链接，只在「命中图集」的公开帖上出现 |
| `seen` | 该频道独立的已发记录文件 |
| `cap: false` | 不套会员分级截断（4khd 镜像群用） |

`seen` 直接继承旧文件名是关键：`eh_seen.json`（3864 条）、`4khd_seen.json`（1896 条）本来就是公开频道发过的，
所以公开频道**不会重发历史**；会员群用新的空文件 `*_seen_vip.json`，会把最近列表页里还翻得到的命中图集补进去。

## 五、页脚对照

| 帖子类型 | 页脚 |
|---|---|
| 普通图集的公开帖 | 搜图 bot（`fljtkwbot` 推广图 + 链接）—— **和现在完全一样** |
| 命中图集的公开帖 | 会员导购链接（`VIP_LINK_EH` / `VIP_LINK_4KHD`） |
| 会员群任何帖 | 无页脚 |
| 4khd 镜像群 | 无页脚 |

两者互斥：同一张页面不可能既挂搜图 bot 又挂会员导购。想彻底去掉搜图 bot：`PROMO_FOOTER=0`。

## 六、上线要配的东西

Secrets（Settings → Secrets and variables → Actions → **Secrets**）：

| 名字 | 值 |
|---|---|
| `EH_VIP_CHANNEL_ID` | eh 私密频道 id，形如 `-1001234567890` |
| `VIP_LINK_EH` | eh 会员购买链接 |
| `TG_CHAT_ID_4KHD_VIP` | 4khd 私密频道 id |
| `VIP_LINK_4KHD` | 4khd 会员购买链接 |

Variables（同一页面 **Variables** 标签，可不配，走默认）：

```
BIG_IMAGES_THRESHOLD = 30
HOT_VIEW_THRESHOLD   = 500
BIG_PUBLIC_IMAGES    = 30
HOT_PUBLIC_IMAGES    = 8
VIP_MIRROR_PUBLIC    = 1
```

私密频道 id 怎么拿：bot 拉进频道 → 设管理员（发消息权限）→ 频道里发一条，转发给 `@RawDataBot`；
或把消息链接 `t.me/c/<内部id>/<消息id>` 里的数字前补 `-100`。

不配 `*_VIP_CHANNEL_ID` 也能跑：标了 `optional: true` 的会员群会被跳过，等于退回单频道老行为。

## 七、上线前自查

```powershell
python -m py_compile core/membership.py sources/eh.py sources/k4hd.py

$env:BOT_TOKEN="..."; $env:TELEGRAPH_TOKEN="..."; $env:MAIN_CHANNEL_ID="@你的eh频道"
$env:EH_VIP_CHANNEL_ID="-100..."; $env:VIP_LINK_EH="https://t.me/xxx?start=buy_1"
$env:HOT_VIEW_THRESHOLD="500"
python run.py eh --dry-run --limit 2

$env:TG_TOKEN_4KHD="..."; $env:TG_CHAT_ID_4KHD="@你的4khd频道"
$env:TG_CHAT_ID_4KHD_VIP="-100..."; $env:VIP_LINK_4KHD="https://t.me/xxx?start=buy_2"
python run.py 4khd --dry-run --limit 2
```

期望：

```
- @你的eh频道（preview，全部图片，带会员导购）已发 3864 条
- -100...（vip，全部图片）已发 0 条
📊 张数 44｜收藏 98 → 会员群：超 30 张
[dry-run] 频道 -100...（vip）: 全量，页脚 无
```

## 八、坑位

| 现象 | 原因 | 处理 |
|---|---|---|
| 会员群一条没收到 | 图集都没命中 | 调小 `BIG_IMAGES_THRESHOLD`，或 `VIP_ALWAYS_FULL=1` 先看通路 |
| 会员群收到一堆 | 首次上线 `*_seen_vip.json` 为空 | 正常：只补当前列表能翻到的命中图集 |
| 普通图集帖少了图 | `max_images` 被设成非 0 | eh/4khd 的 preview 频道 `max_images` 保持 **0** |
| 普通图集帖页脚变成会员导购 | `VIP_ALWAYS_FULL=1` | 去掉该变量 |
| 4khd 热度一直 0 | 主题没暴露浏览量 | 只按张数走，或改 `parse_post_views()` 选择器 |
| 4khd 镜像群漏发某条 | 群和主频道共用 `4khd_seen.json`，主频道成功即算已发 | 接受（镜像群不重试），或给群单独配 `seen` |

## 九、和 meirentu 的关系

meirentu 有自己的双频道 + 回填（`docs/双通道-每频道seen与回填.md`），**不走**这套分级：
公开频道固定 20 张 + 会员导购，会员群全量，`channels.json` 里它的两条没变。
eh/4khd 用新模块 `core/membership.py`，两边互不影响。
