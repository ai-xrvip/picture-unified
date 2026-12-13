#!/usr/bin/env python3
"""全仓扫描导购链接：到底哪一行还写着旧 bot。

用法（仓库根目录）：
    python tools/find_link.py
    python tools/find_link.py --root E:\\path\\to\\repo

输出：每个文件里出现的 t.me 链接（含行号），并标出旧 bot / 新 bot / 其他；
      顺带列出 `${{ secrets.VIP_LINK }}` 这类引用，方便确认 workflow 读的是哪个名字。
"""
import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

LINK_RE = re.compile(r"https?://t\.me/[A-Za-z0-9_]+(?:\?[A-Za-z0-9_=&%.-]*)?")
SECRET_RE = re.compile(r"secrets\.([A-Za-z0-9_]+)")
OLD_KEYS = ("xiuren88bot", "buy_487")
NEW_KEYS = ("tg302.xuyuangai.workers.dev",)

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "state", "docs"}
TEXT_EXT = {".py", ".json", ".yml", ".yaml", ".example", ".env", ".sh", ".ps1"}


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            ext = os.path.splitext(name)[1].lower()
            if ext in TEXT_EXT or name.startswith(".env"):
                yield os.path.join(dirpath, name)


def classify(link):
    if any(k in link for k in OLD_KEYS):
        return "❌ 旧 bot"
    if any(k in link for k in NEW_KEYS):
        return "✅ 新 bot"
    return "•  其他 bot"


def main():
    ap = argparse.ArgumentParser(description="扫描仓库里的 t.me 链接")
    ap.add_argument("--root", default=ROOT, help="仓库根目录（默认脚本上一级）")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    print(f"📂 扫描 {root}\n")

    hits, old_hits, secret_names = [], [], set()
    for path in iter_files(root):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for no, line in enumerate(f, 1):
                    for m in LINK_RE.finditer(line):
                        link = m.group(0).rstrip('").,')
                        kind = classify(link)
                        rel = os.path.relpath(path, root)
                        hits.append((rel, no, link, kind))
                        if kind.startswith("❌"):
                            old_hits.append((rel, no, link))
                    for sm in SECRET_RE.finditer(line):
                        if "VIP" in sm.group(1).upper():
                            secret_names.add((os.path.relpath(path, root), no, sm.group(1)))
        except OSError:
            continue

    if not hits:
        print("没扫到任何 t.me 链接 —— 说明仓库版本和交付包不一致，" )
        print("把交付包里的 sources/meirentu.py、channels.json、core/telegraph.py 覆盖上去即可。")
        return 1

    for rel, no, link, kind in hits:
        print(f"{kind}  {rel}:{no}")
        print(f"        {link}")

    if secret_names:
        print("\n🔑 workflow 里读的 secret 名字：")
        for rel, no, name in sorted(secret_names):
            print(f"    {rel}:{no}  →  secrets.{name}")

    print()
    if old_hits:
        print(f"❌ 还有 {len(old_hits)} 处旧 bot，逐个改成新链接：")
        for rel, no, link in old_hits:
            print(f"    {rel}:{no}")
        print("\n   只需要改两处最省事：")
        print("   - channels.json 的 vip_link（如果是写死的 URL）")
        print("   - sources/meirentu.py 里 DEFAULT_VIP_LINK 那行的兜底 URL")
        return 2

    print("✅ 仓库里没有旧 bot 残留。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
