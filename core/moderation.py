"""封面合规处理：检测露点/隐私部位 → 打马赛克 / 贴纸 / 模糊。

开关（环境变量）：
    COVER_MODERATION=1              总开关（默认 0 关闭）
    COVER_MODERATION_MODE=mosaic    mosaic（马赛克，默认）/ blur / sticker
    COVER_MODERATION_THRESHOLD=0.35 置信度阈值
    COVER_MODERATION_PAD=0.25       检测框向外扩的比例
"""
import io
import os

DEFAULT_CLASSES = (
    "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "ANUS_EXPOSED",
    "BUTTOCKS_EXPOSED",
)

_detector = None


def enabled():
    return os.getenv("COVER_MODERATION", "0") == "1"


def _get_detector():
    global _detector
    if _detector is None:
        from nudenet import NudeDetector
        _detector = NudeDetector()
    return _detector


def detect(image_bytes, threshold=None, classes=None):
    """返回 [(class, score, [x, y, w, h]), ...]，只含敏感类别且过阈值。"""
    threshold = float(os.getenv("COVER_MODERATION_THRESHOLD", "0.35")) if threshold is None else threshold
    classes = tuple(classes or DEFAULT_CLASSES)
    try:
        res = _get_detector().detect(image_bytes)
    except Exception as e:
        print(f"  ⚠️ 封面检测失败（{type(e).__name__}: {e}），按原图发")
        return []
    out = []
    for r in res:
        cls = r.get("class", "")
        if cls in classes and float(r.get("score", 0)) >= threshold:
            out.append((cls, float(r["score"]), [int(v) for v in r["box"]]))
    return out


def _expand(box, w, h, pad):
    x, y, bw, bh = box
    px, py = int(bw * pad), int(bh * pad)
    x0, y0 = max(0, x - px), max(0, y - py)
    x1, y1 = min(w, x + bw + px), min(h, y + bh + py)
    return x0, y0, x1, y1


def _mosaic(region, block):
    w, h = region.size
    block = max(4, min(block, max(4, min(w, h) // 2)))
    small = region.resize((max(1, w // block), max(1, h // block)), resample=1)  # 1 = BILINEAR
    return small.resize((w, h), resample=0)  # 0 = NEAREST


def _sticker(region):
    from PIL import ImageDraw
    w, h = region.size
    layer = region.convert("RGBA")
    d = ImageDraw.Draw(layer)
    d.rectangle([0, 0, w, h], fill=(255, 230, 120, 255))
    d.rectangle([2, 2, w - 3, h - 3], outline=(200, 40, 40, 255), width=max(3, w // 40))
    text = "18+"
    from PIL import ImageFont
    font_path = None
    for fp in (r"C:\Windows\Fonts\arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
               "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(fp):
            font_path = fp
            break
    font = None
    if font_path:
        size = max(12, min(w, h) // 3)
        for _ in range(12):                      # 逐步缩小字号直到塞得进框
            font = ImageFont.truetype(font_path, size)
            tw = d.textlength(text, font=font)
            if tw <= w * 0.78 and size <= h * 0.55:
                break
            size = max(8, int(size * 0.85))
    if font is None:
        d.text((w // 4, h // 3), text, fill=(200, 40, 40, 255))
    else:
        try:
            tw = d.textlength(text, font=font)
            bbox = d.textbbox((0, 0), text, font=font)
            th = bbox[3] - bbox[1]
        except Exception:
            tw, th = size * 2, size
        d.text(((w - tw) / 2, (h - th) / 2 - th * 0.15), text, fill=(200, 40, 40, 255), font=font)
    return layer.convert(region.mode)



def _merge_boxes(boxes):
    """把相交的框合并成一个大框，避免同一处贴两次。"""
    changed = True
    while changed and len(boxes) > 1:
        changed = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]:
                    boxes[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    boxes.pop(j)
                    changed = True
                    break
            if changed:
                break
    return boxes


def moderate(image_bytes, mode=None, threshold=None, classes=None):
    """检测 + 遮挡。返回 (bytes, hits)。没命中或异常时原样返回。"""
    mode = mode or os.getenv("COVER_MODERATION_MODE", "mosaic")
    hits = detect(image_bytes, threshold, classes)
    if not hits:
        return image_bytes, []
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        w, h = im.size
        pad = float(os.getenv("COVER_MODERATION_PAD", "0.25"))
        block = int(os.getenv("COVER_MODERATION_BLOCK", str(max(8, min(w, h) // 18))))
        rects = [_expand(box, w, h, pad) for _c, _s, box in hits]
        rects = _merge_boxes([list(r) for r in rects])
        for x0, y0, x1, y1 in rects:
            if x1 - x0 < 4 or y1 - y0 < 4:
                continue
            region = im.crop((x0, y0, x1, y1))
            if mode == "blur":
                from PIL import ImageFilter
                region = region.filter(ImageFilter.GaussianBlur(max(6, min(region.size) // 12)))
            elif mode == "sticker":
                region = _sticker(region)
            else:
                region = _mosaic(region, block)
            im.paste(region, (x0, y0))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=92, subsampling=0)
        return buf.getvalue(), hits
    except Exception as e:
        print(f"  ⚠️ 封面遮挡失败（{type(e).__name__}: {e}），按原图发")
        return image_bytes, hits
