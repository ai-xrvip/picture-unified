# 手动改哪里：GitHub 网页操作清单

> 仓库在 GitHub 上、你自己手动改，所以这里只列**改哪个文件、哪一行、改成什么**。
> 结论先给：**必改只有 1 处（GitHub Secret `VIP_LINK`）**。
> `channels.json` 不动 —— 预览还是 20 张，会员群那条本来就是空链接。

## 零、先确认你是「哪种看不到」

`VIP_LINK` 有 4 种可能「看不到」，处理方式完全不同：

| 现象 | 说明 | 怎么办 |
|---|---|---|
| Secrets 列表里**没有** `VIP_LINK` 这一行 | 很可能从来没建过。这时候旧链接能出现在频道里，是因为走了 `sources/meirentu.py` 第 43 行的硬编码兜底 `xiuren88bot?start=buy_487` | 新建（见第一节）或改第 43 行 |
| 列表里**有名字**，但点进去看不到值 | 正常，GitHub secret 不可回显，只能 Update 覆盖 | 直接 Update 成新链接 |
| 在仓库文件里搜不到 `VIP_LINK` 的链接 | 正常：文件里只有占位符 `${VIP_LINK}`，真值从环境变量/secrets 注入 | 不用改文件 |
| 以为在 Variables 里 | `Settings → Secrets and variables → Actions` 下有 **Secrets** 和 **Variables** 两个 tab，`${{ secrets.X }}` 只读 Secrets tab | 切到 Secrets tab |

**一条命令看清真相**（本地仓库根目录跑，会打印每个频道最终用的链接、以及它来自 secret 还是兜底）：

```powershell
python tools/check_link.py
```

输出里 `来源:` 是 `代码兜底 DEFAULT_VIP_LINK（说明 secret 没配或为空）` → 就说明你的 `VIP_LINK` 压根没生效，
改第 43 行比配 secret 更快；显示 `环境变量/secrets.VIP_LINK` → secret 已生效，但它值可能是旧的，直接 Update。

## 一、必改（1 处，2 分钟）

### 1. GitHub Secret `VIP_LINK`

仓库 → **Settings** → Secrets and variables → **Actions** → Repository secrets → 找到 `VIP_LINK` → **Update**

```
https://t.me/aigril_linxibot?start=buy_1819
```

- 生效范围：**以后新发**的帖子（预览频道 Telegraph 页面的页脚链接）。
- 会员群不受影响：`channels.json` 里 `TG_CHAT_ID_B` 那条 `vip_link` 是 `""`，本来就不带链接。
- 历史帖子不会变 —— 见第三节「清空重发」。

## 二、建议改（1 行，一起改了省事）

**行号别死记**：原始仓库里它在 `sources/meirentu.py` **第 42 行**；改造包里因为上面多了一行注释，变成第 43 行。
直接在 GitHub 打开文件后 `Ctrl+F` 搜 `xiuren88bot` —— 全仓只有这一处命中，就是它。

```python
# 旧
DEFAULT_VIP_LINK = cfg.getenv("VIP_LINK") or "https://t.me/xiuren88bot?start=buy_487"

# 新
DEFAULT_VIP_LINK = cfg.getenv("VIP_LINK") or "https://t.me/aigril_linxibot?start=buy_1819"
```

作用：secret 万一丢了/没配，不会又回落成旧 bot。
**secret 已经加好了的话这行改不改都行**（secret 优先），跑 `python tools/check_link.py` 看 `来源:` 就知道谁在生效。

找不到旧链接在哪一行？跑扫描器，它把每个文件每一行的 t.me 链接全列出来：

```powershell
python tools/find_link.py
# ❌ 旧 bot  sources/meirentu.py:42
#        https://t.me/xiuren88bot?start=buy_487
```

同一文件里「会员群误配 `vip_link` 就告警」的保险（可选，不加不影响功能）：

```python
        if ch.get("role") == "vip" and ch["vip_link"]:
            print(f"  ⚠️ 会员群 {ch['chat_id']} 配了 vip_link，会插引导页脚；"
                  f"如只想改预览频道，把它改回 \"\"")
```

（这段依赖 `role` 字段，`channels.json` 不用加也能跑，加了才会触发。）

## 三、想清空重发预览频道：加 3 个文件

GitHub 网页 → **Add file** → **Create new file** → 填路径 → 粘贴内容 → Commit。
（`tools/` 目录不存在时，路径里直接写 `tools/xxx.py` 会自动建目录。）

| 新文件 | 内容来源 |
|---|---|
| `tools/__init__.py` | 一个空文件（网页端必须至少一个字符，写个 `#` 就行） |
| `tools/check_link.py` | 见交付包（自检用，可留可删） |
| `tools/find_link.py` | 见交付包（扫全仓旧链接用，可留可删） |
| `tools/purge_preview.py` | 见交付包 `tools/purge_preview.py`（176 行） |
| `tools/repost_preview.py` | 见交付包 `tools/repost_preview.py`（285 行） |

可选：`.github/workflows/repost-preview.yml`（想让 Actions 分批跑重发就加；只在你自己电脑上跑就不用加）。

**注意**：这两个脚本**不要**在 Actions 里跑「清空」那一步 —— Telethon 首次登录要收手机验证码，Actions 里没法交互，得在你电脑上跑。

## 四、清空预览频道（在你自己电脑上跑）

```powershell
git clone <你的仓库> && cd picture-unified
pip install -r requirements.txt telethon

$env:PYTHONUTF8="1"
$env:TG_TOKEN="你的bot token"
$env:TG_CHAT_ID_A="@预览频道"
$env:TG_CHAT_ID_B="-100xxxx"                      # 会员群，脚本只读不写
$env:TELEGRAPH_TOKEN="..."
$env:VIP_LINK="https://t.me/aigril_linxibot?start=buy_1819"

# Telethon 用户号（my.telegram.org 建应用拿 api_id/api_hash）
$env:TELETHON_API_ID="123456"
$env:TELETHON_API_HASH="xxxxxxxxxxxxxxxx"

python tools/purge_preview.py --mode user --dry-run   # 先看有多少条
python tools/purge_preview.py --mode user             # 全删，100 条一批
```

只删预览频道，会员群不在脚本视野里（脚本按 `TG_CHAT_ID_A` 那条配置定位；如果你给两个频道都配了 `max_images>0`，用 `--chat-id` 明确指定预览频道更稳）。

Bot API 那条路只能删 48 小时内的，461 条历史删不动，别浪费时间：`--mode bot` 只是应急试水。

## 五、重发（本地或 Actions 都行）

```powershell
python tools/repost_preview.py --plan-only        # 出清单：461 套，起点 2026-02-24，终点 2026-12-05
python tools/repost_preview.py --limit 3 --dry-run
python tools/repost_preview.py --limit 30         # 正式，一次 30 套 ≈ 600 张 ≈ 15–20 分钟
```

- 总共 461 套 × 20 张 ≈ **9,220 张**，约 **2.6 小时**纯上传，分 **16 批**左右收尾。
- 进度存在 `state/meirentu_repost.json`，重跑自动跳过已完成；`--order newest` 可以从最新往回发。
- 清单会冻结成 `state/repost_plan.json`，跨天跑不会把日更新图混进来重复发。

跑完如果不想在仓库里留这些脚本，`git rm` 掉即可 —— 一次性工具，不影响日更。

## 六、这些千万别动

| 别动 | 原因 |
|---|---|
| `state/meirentu_seen.json` | 它是「已发过」的唯一真相。删了/清空，日更会把 461 套老图集重新发进**会员群** |
| `channels.json` 的 `max_images: 20` | 你说不改就不改，预览继续 20 张；重发也自动按 20 张 |
| `channels.json` 会员群那条 | `max_images: 0` + `vip_link: ""`，会员群就该全图无链接 |
| `meirentu.yml` 的 cron | 会员群照常更新，日更节奏不动 |

## 七、改完怎么验（3 步）

1. 日更跑一次，日志里应看到：`@预览频道（前 20 张，带会员引导）` / `会员群（全部图片）`，且没有「会员群配了 vip_link」的告警。
2. 点开新帖的 Telegraph 页面，页脚链接是 `t.me/aigril_linxibot?start=buy_1819`。
3. 会员群新帖：全图、无页脚链接、帖子只增不减。
