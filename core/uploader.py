"""统一图床层：pixhost 上传（eh/xrw 原逻辑合并）。"""
import os
import time

import requests

from .images import detect_ext, is_valid_image

UPLOAD_VERIFY = os.getenv("UPLOAD_VERIFY", "1") != "0"   # 0 = 上传后不回读校验（快一倍）
MAX_RETRIES = 3
RETRY_DELAY_BASE = 5
RETRY_DELAY_MAX = 15


def verify_image_url(url):
    """下载上传后的直链并用 PIL 验证是否为真实图片"""
    try:
        r = requests.get(url, timeout=15)
        if r.status_code == 200 and len(r.content) > 5000:
            return is_valid_image(r.content)
    except Exception:
        pass
    return False


PIXHOST_IMAGE_HOSTS = ("img3", "img2", "img4", "img1")  # pixhost CDN 域名会轮换（2026-08 新图已从 img2 迁到 img3）


def upload_pixhost(image_data):
    """pixhost.to 上传（content_type=1 成人内容）+ 验证 + 递增退避重试。成功返回直链，失败返回 None。"""
    ext = detect_ext(image_data)
    for attempt in range(MAX_RETRIES + 1):  # 总共尝试 4 次
        url = None
        try:
            r = requests.post(
                "https://api.pixhost.to/images",
                data={"content_type": "1"},  # 1 = 成人内容
                files={"img": (f"image.{ext}", image_data, f"image/{ext}")},
                timeout=30,
            )
            if r.status_code == 200:
                resp = r.json()
                show_url = resp.get("show_url") or ""
                if show_url:
                    path = show_url.replace("https://pixhost.to/show/", "")
                    for host in PIXHOST_IMAGE_HOSTS:
                        candidate = f"https://{host}.pixhost.to/images/{path}"
                        if not UPLOAD_VERIFY or verify_image_url(candidate):
                            url = candidate
                            break
        except Exception as e:
            print(f"    ⚠️ pixhost 异常: {e}")

        if url:
            return url

        if attempt < MAX_RETRIES:
            delay = min(RETRY_DELAY_BASE * (attempt + 1), RETRY_DELAY_MAX)
            print(f"    🔄 重试 {attempt+1}/{MAX_RETRIES}，等待 {delay}s...")
            time.sleep(delay)

    return None
