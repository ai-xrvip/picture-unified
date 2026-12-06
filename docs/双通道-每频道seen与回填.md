# 双通道：每频道独立 seen + 回填清单（爬虫自己干）

> 目标：预览频道清空后由爬虫按「页 N→1、旧→新」自己补回来；**会员群照常更新、不停更、不重复**。
> 结论：清 `state/meirentu_seen_preview.json`（新文件，空的就是要的效果），**别动** `state/meirentu_seen.json`。

## 一、改了什么

### 1. 每频道一个 seen 文件

`channels.json`：

```json
{ "chat_id": "${TG_CHAT_ID_A}", "max_images": 20, "vip_link": "${VIP_LINK}",
  "role": "preview", "seen": "meirentu_seen_preview.json", "backfill": true },
{ "chat_id": "${TG_CHAT_ID_B}", "max_images": 0, "vip_link": "",
  "role": "vip", "seen": "meirentu_seen.json" }
```

| 字段 | 作用 |
|---|---|
| `seen` | 该频道自己的「已发」集合文件名；不填则按 chat_id 自动生成 |
| `backfill` | `true` = 这个频道要按回填清单补历史 |

于是：

- `state/meirentu_seen.json` → **会员群**已发（461 套，保持原样，一行都不删）
- `state/meirentu_seen_preview.json` → **预览频道**已发（文件不存在 = 空 = 全部重发）

`process_album()` 现在只把**真正发成功**的频道记进各自的 seen：某个频道失败不影响另一个，下次只补失败的那个。

### 2. 一次运行跑两条通道

```
python run.py meirentu
├── [日更] 最新页（第 1 页），所有频道该发的都发      ← 会员群靠这条不停更
└── [回填] 冻结清单，只发 backfill 频道（预览）        ← 每天 BACKFILL_PER_DAY 套
```

- 两条通道各有自己的额度：日更 `ALBUMS_PER_DAY`（6），回填 `BACKFILL_PER_DAY`（6）。
- 两条通道互不抢占：日更遇到「在回填清单里的老图集」会主动跳过那个频道，留给回填按顺序发，
  所以预览频道的历史是干净的 旧→新，不会因为日更插队而乱序。
- 新图集（不在清单里）照常当天进两个频道。

参数：

| 参数 | 作用 |
|---|---|
| `--daily-only` | 只跑日更，不跑回填（想临时暂停回填） |
| `--backfill-only` | 只跑回填，不做日更 |
| `--backfill-limit N` | 本次回填上限，覆盖 `BACKFILL_PER_DAY` |
| `--backfill-rebuild` | 重建回填清单 |

### 3. 回填清单为什么冻结成 id，而不是每次按页号重走
原话是「按页 16→1 跑」，方向对，但**不能真的按页号迭代**：

> 列表页每页 30 套，站上每天新增 6 套左右 → **5 天掉一页**。
> 461 套按 6 套/天要 77 天，等于期间页面整体下移约 15 页。
> 按页号 16→1 走，走到第 10 页时原来的第 16 页早就变成第 31 页了 —— 必然漏图、重发。

所以第一次回填时扫一遍列表页，把「页 N→1、页内从底往上」解析出来的 id 序列**冻结**成
`state/meirentu_backfill_queue.json`，之后每次按 cursor 往下推。顺序和时间轴完全一样，但不受翻页漂移影响。

```json
{ "built_at": "...", "cursor": 6,
  "items": [ { "album_id": "...", "url": "...", "title": "...", "date": "..." }, ... ] }
```

## 二、现在的实际数字

### 按页范围回填（预览频道被清空后重建）

清空预览频道后，「会员群已有」这个条件不再成立：老图集的 `seen` 只在会员群那份里，预览频道那份是空的，
所以要用 **`BACKFILL_REQUIRE_KNOWN=0`**（连会员群也没有的旧图一起补），并指定页范围：

```
BACKFILL_FROM_PAGE=39      # 从第 39 页开始（越旧页号越大）
BACKFILL_TO_PAGE=1         # 爬到第 1 页（最新）
BACKFILL_REQUIRE_KNOWN=0   # 预览频道被清空 → 不再要求"会员群已有"
BACKFILL_PER_DAY=6         # 每天补几套
```

实测（2026-12-07）：`39 → 1` 页 = **1169 套**，最早 `2025-10-09`，最新 `2026-12-05`。
清单冻结在 `state/meirentu_backfill_queue.json`，顺序永远是 旧→新（第 39 页最底 → 第 1 页最顶）。

成本：1169 × 20 张 ≈ 23,400 张上传 ≈ 6.5 小时纯 pixhost；按 6 套/天 ≈ **195 天**，
按 30 套/天 ≈ **39 天**。

⚠️ 页 39 只覆盖到 2025-10-09。若清的是「≥2025-05-24」的帖子，中间 2025-05-24 ~ 2025-10-09
（站上第 40–64 页，约 750 套）不会被补回来 —— 要覆盖就把 `BACKFILL_FROM_PAGE` 设成 64。

清空预览频道本身用 `tools/purge_range.py`：

```powershell
python tools/purge_range.py --chat-id -1002165432980 --since 2025-05-24 --dry-run
python tools/purge_range.py --chat-id -1002165432980 --since 2025-05-24 --yes
```


| 项 | 值 |
|---|---|
| 回填清单 | **461 套**（2026-02-24 蕾蕾 → 2026-12-05 王馨瑶，旧→新） |
| 每套张数 | 20 张（预览频道 `max_images`） |
| 每天回填 | 6 套（`BACKFILL_PER_DAY`） |
| 预计跑完 | **约 77 天**（`461 ÷ 6 ≈ 77`） |
| 每天额外 | 日更 6 套照旧进两个频道 |

想快点就调 `BACKFILL_PER_DAY`：`12` → 39 天，`30` → 16 天。
上限由 pixhost 和 Telegram 限流决定，**每套 20 张图 ≈ 20–30 秒上传**，一天 30 套约 15 分钟，随便跑。

## 三、上线步骤

1. **确认 `channels.json` 是上面那版**（`seen` / `backfill` 两个字段）。`max_images: 20` 不变。
2. **确认 `state/meirentu_seen.json` 还在**（461 条，会员群的已发记录）。
3. **确认没有 `state/meirentu_seen_preview.json`** —— 不存在就是空，等于「预览频道什么都没发过」。
   如果之前误建过，删掉它（这一删只影响预览频道）。
4. 本地先空跑看计划：

```powershell
python run.py meirentu --dry-run --limit 2 --backfill-limit 3
```

期望输出里能看到：

```
- @预览频道（前 20 张，带会员引导，回填）已发 0 套 ← meirentu_seen_preview.json
- -100xxxx（全部图片）已发 461 套 ← meirentu_seen.json
🧾 [回填] 清单 461 套 → meirentu_backfill_queue.json
📌 [日更] 当前页码: 1 …
▶️ [回填] 进度 0/461，本次上限 3 套
```

5. 正式跑一次（会真发、会写 state）：

```powershell
python run.py meirentu --backfill-limit 6
git add state/ && git commit -m "state: 双通道启动（预览回填 6/461）" && git push
```

6. 之后交给 GitHub Actions 每天自动跑。第一次运行会生成 `state/meirentu_backfill_queue.json`
   和 `state/meirentu_seen_preview.json`，workflow 的 `Commit state` 步骤会自动提交它们 —— **别忽略这两个提交**，
   否则每天都会重建清单、cursor 回到 0，天天重发头几套。

## 四、GitHub 上要配的

| 位置 | 名字 | 值 |
|---|---|---|
| Secrets | `VIP_LINK` | `https://t.me/aigril_linxibot?start=buy_1819` |
| Variables（可选） | `BACKFILL_PER_DAY` | `6`（想 16 天收尾就设 30） |
| Variables（可选） | `BACKFILL_PAGES` | `20`（扫描列表页数，够覆盖 461 套） |

不配 Variables 就用代码默认 6 / 20。

只想临时加量：`Actions → crawl-meirentu → Run workflow`，`backfill_limit` 填 30，跑完自动提交 cursor。

## 五、校验

```powershell
python run.py meirentu --dry-run --limit 1 --backfill-limit 1
#   - @预览频道 … 已发 N 套 ← meirentu_seen_preview.json       ← N 每天 +6
#   - -100xxxx … 已发 461+ 套 ← meirentu_seen.json             ← 只随新图增长
```

- 预览频道：帖子按 2026-02 → 2026-12 顺序往下排，顶部始终是最新发的；每条的 Telegraph 页脚是新链接。
- 会员群：每天 6 套新图照常到，数量只增，不出现重复（它的 seen 没被动过）。

## 六、常见坑

| 现象 | 原因 | 处理 |
|---|---|---|
| 每天日志都显示「清单 461 套 → …」 | state 没提交，cursor 丢了 | 确认 workflow 的 `Commit state` 成功，或本地 `git add state/` |
| 会员群突然重复 461 套 | 有人清了 `meirentu_seen.json` | 从 git 历史恢复该文件 |
| 预览频道一天只多几条，但清单不前进 | 回填条目发送失败 | 看日志 `❌ 频道 … 发送失败`，失败条目不会写 seen，第二天自动重试 |
| 想一次性全发完 | 不想等 77 天 | `python run.py meirentu --backfill-limit 461`（约 3 小时，中途 Ctrl+C 也会存进度） |
| 两条通道都空转 | `BACKFILL_PER_DAY=0` | 设成 6 或删掉该变量 |
