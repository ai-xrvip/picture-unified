#!/usr/bin/env python3
"""导购链接自检：打印每个频道最终会用的链接，以及它是从哪来的。

用法（在仓库根目录）：
    python tools/check_link.py

输出示例：
    @预览频道       前20张   https://t.me/aigril_linxibot?start=buy_1819   [来源: 环境变量/secrets.VIP_LINK]
    -100xxxx        全图     (无)                                        [会员群，不带链接]

判定规则（和线上完全一致）：
    channels.json 里 vip_link: "${VIP_LINK}" → 环境变量有值就用它，没值就回落
    sources/meirentu.py 的 DEFAULT_VIP_LINK（硬编码兜底）
    vip_link: "" → 永远不带链接
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from core import config as cfg          # noqa: E402
from sources import meirentu as mr      # noqa: E402

OLD_HINTS = ("xiuren88bot", "buy_487")


def main():
    env_link = cfg.getenv("VIP_LINK")
    print(f"环境变量 VIP_LINK = {env_link or '(空)'}")
    print(f"代码兜底 DEFAULT_VIP_LINK = {mr.DEFAULT_VIP_LINK}")
    print("-" * 72)

    try:
        raw = cfg.getenv("CHANNELS_MEIRENTU")
        if raw:
            print("⚠️ 检测到 CHANNELS_MEIRENTU 覆盖，channels.json 不生效，下面按覆盖值算")
    except Exception:
        pass

    channels = mr.load_channels()
    if not channels:
        print("❌ 没读到任何频道：检查 channels.json 或 TG_CHAT_ID_A / TG_CHAT_ID_B")
        return 1

    bad = False
    for i, ch in enumerate(channels, 1):
        count = "全图" if ch["max_images"] == 0 else f"前{ch['max_images']}张"
        link = ch["vip_link"] or ""
        if not link:
            src = "会员群/不引导（vip_link 为空）"
            shown = "(无)"
        else:
            src = ("环境变量/secrets.VIP_LINK" if env_link and link == env_link
                   else "代码兜底 DEFAULT_VIP_LINK（说明 secret 没配或为空）")
            shown = link
            if any(h in link for h in OLD_HINTS):
                src += "  ❌ 还是旧 bot"
                bad = True
        print(f"{i}. {ch['chat_id']:<28} {count:<6} {shown}")
        print(f"     来源: {src}")

    print("-" * 72)
    if bad:
        print("❌ 有频道仍指向旧 bot：改 GitHub Secret VIP_LINK，或改 sources/meirentu.py")
        print("   第 43 行 DEFAULT_VIP_LINK 的兜底地址。")
        return 2
    print("✅ 预览频道会用新链接；会员群不带链接（会员群内容与更新都不受影响）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
