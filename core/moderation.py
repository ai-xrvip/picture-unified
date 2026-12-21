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
    # "BUTTOCKS_EXPOSED",   # 选项 A：不处理臀部（检测框位置常偏移到腿/胯，误判率高）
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


def _iou(a, b):
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ax1, ay1 = ax0 + aw, ay0 + ah
    bx1, by1 = bx0 + bw, by0 + bh
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw, ih = max(0, ix1 - ix0), max(0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def _dedupe(hits):
    """同一处被多次检出（整图 + 条带）时，保留分数最高的那个。"""
    hits = sorted(hits, key=lambda x: x[1], reverse=True)
    kept = []
    for h in hits:
        if any(_iou(h[2], k[2]) >= 0.45 for k in kept):
            continue
        kept.append(h)
    return kept


def _detect_tiles(im, threshold, classes, rows=3, cols=2):
    """把图切成带重叠的网格再检测，提升整身/小目标的检出（模型输入只有 320px）。"""
    W, H = im.size
    out = []
    for r in range(rows):
        y0 = max(0, int(H * r / rows) - 60)
        y1 = min(H, int(H * (r + 1) / rows) + 60)
        for c in range(cols):
            x0 = max(0, int(W * c / cols) - 50)
            x1 = min(W, int(W * (c + 1) / cols) + 50)
            crop = im.crop((x0, y0, x1, y1))
            buf = io.BytesIO()
            crop.save(buf, format="JPEG", quality=95)
            try:
                res = _get_detector().detect(buf.getvalue())
            except Exception:
                continue
            for d in res:
                cls = d.get("class", "")
                sc = float(d.get("score", 0))
                if cls in classes and sc >= threshold:
                    bx, by, bw, bh = [int(v) for v in d["box"]]
                    out.append((cls, sc, [bx + x0, by + y0, bw, bh]))
    return out


def detect(image_bytes, threshold=None, classes=None, tiles=None):
    """返回 [(class, score, [x, y, w, h]), ...]，只含敏感类别且过阈值。

    tiles 默认开：整图检测 + 3 条横带检测去重，整身照里的小目标也能检出。
    """
    if threshold is None:
        threshold = float(os.getenv("COVER_MODERATION_THRESHOLD", "0.45"))
    if classes is None:
        env_cls = os.getenv("COVER_MODERATION_CLASSES", "").strip()
        classes = tuple(c.strip() for c in env_cls.split(",") if c.strip()) if env_cls else DEFAULT_CLASSES
    classes = tuple(classes)
    if tiles is None:
        tiles = os.getenv("COVER_MODERATION_TILES", "1") != "0"
    try:
        raw = _get_detector().detect(image_bytes)
    except Exception as e:
        print(f"  ⚠️ 封面检测失败（{type(e).__name__}: {e}），按原图发")
        return []
    out = []
    for r in raw:
        cls = r.get("class", "")
        if cls in classes and float(r.get("score", 0)) >= threshold:
            out.append((cls, float(r["score"]), [int(v) for v in r["box"]]))
    if tiles:
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            out += _detect_tiles(im, threshold, classes)
            out = _dedupe(out)
        except Exception as e:
            print(f"  ⚠️ 条带检测失败（{type(e).__name__}: {e}）")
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
    """贴纸遮挡：优先用 assets/18_sticker.png（圆形 18+ 标），没有就画黄底红框。"""
    from PIL import Image, ImageDraw, ImageFont
    w, h = region.size
    path = os.getenv("COVER_MODERATION_STICKER") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "18_sticker.png")
    if os.path.exists(path):
        try:
            st = Image.open(path).convert("RGBA")
            if st.getbbox():
                st = st.crop(st.getbbox())
            side = int(max(w, h) * 1.5)
            ratio = side / max(st.size)
            st = st.resize((max(1, int(st.size[0] * ratio)), max(1, int(st.size[1] * ratio))))
            layer = region.convert("RGBA")
            ox = (w - st.size[0]) // 2
            oy = (h - st.size[1]) // 2
            layer.alpha_composite(st, (ox, oy))
            return layer.convert(region.mode)
        except Exception as e:
            print(f"  ⚠️ 贴纸图加载失败（{e}），改用绘制")

    layer = region.convert("RGBA")
    d = ImageDraw.Draw(layer)
    d.rectangle([0, 0, w, h], fill=(255, 230, 120, 255))
    d.rectangle([2, 2, w - 3, h - 3], outline=(200, 40, 40, 255), width=max(3, w // 40))
    text = "18+"
    font = None
    for fp in (r"C:\Windows\Fonts\arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
               "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(fp):
            size = max(12, min(w, h) // 3)
            for _ in range(12):
                font = ImageFont.truetype(fp, size)
                tw = d.textlength(text, font=font)
                if tw <= w * 0.78 and size <= h * 0.55:
                    break
                size = max(8, int(size * 0.85))
            break
    if font is None:
        d.text((w // 4, h // 3), text, fill=(200, 40, 40, 255))
    else:
        tw = d.textlength(text, font=font)
        bbox = d.textbbox((0, 0), text, font=font)
        th = bbox[3] - bbox[1]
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


def _refine(im, hits, threshold, classes):
    """对粗框做放大二次检测，返回更小的精准框列表 [(cls,score,[x,y,w,h])]。

    第一次检测的框经常包住整个胸部/臀部；把该区域裁出来放大 2–3 倍再检一次，
    通常会给出只覆盖乳头/隐私部位的小框。二次检测不到就退回原框。
    """
    W, H = im.size
    refined = []
    for cls, score, (x, y, w, h) in hits:
        margin = max(80, int(max(w, h) * 0.5))
        x0, y0 = max(0, x - margin), max(0, y - margin)
        x1, y1 = min(W, x + w + margin), min(H, y + h + margin)
        if x1 - x0 < 20 or y1 - y0 < 20:
            refined.append((cls, score, [x, y, w, h]))
            continue
        crop = im.crop((x0, y0, x1, y1))
        cw, ch = crop.size
        scale = min(3.0, max(1.5, 700.0 / max(cw, ch)))
        big = crop.resize((int(cw * scale), int(ch * scale)))
        buf = io.BytesIO()
        big.save(buf, format="JPEG", quality=95)
        try:
            res = _get_detector().detect(buf.getvalue())
        except Exception:
            refined.append((cls, score, [x, y, w, h]))
            continue
        sub = []
        for r in res:
            c = r.get("class", "")
            if c in tuple(classes) and float(r.get("score", 0)) >= threshold:
                bx, by, bw, bh = [int(v) for v in r["box"]]
                sub.append((c, float(r["score"]),
                            [int(x0 + bx / scale), int(y0 + by / scale),
                             int(bw / scale), int(bh / scale)]))
        refined += sub if sub else [(cls, score, [x, y, w, h])]
    return refined



def _sticker_layer():
    """加载 assets/18_sticker.png（RGBA），失败返回 None。"""
    from PIL import Image
    path = os.getenv("COVER_MODERATION_STICKER") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "18_sticker.png")
    if not os.path.exists(path):
        return None
    try:
        return Image.open(path).convert("RGBA")   # 不裁剪，整张用
    except Exception as e:
        print(f"  ⚠️ 贴纸图加载失败（{e}）")
        return None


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
        pad = float(os.getenv("COVER_MODERATION_PAD", "0.08"))
        block = int(os.getenv("COVER_MODERATION_BLOCK", str(max(6, min(w, h) // 40))))
        if os.getenv("COVER_MODERATION_PRECISE", "1") != "0":
            thr = float(os.getenv("COVER_MODERATION_THRESHOLD", "0.45")) if threshold is None else threshold
            # 只对"大框"做二次精化；网格检测出来的小框保持原样（否则会被精化合并回一个）
            big = [it for it in hits if max(it[2][2], it[2][3]) > 0.30 * max(w, h)]
            small = [it for it in hits if it not in big]
            if big:
                hits = small + _refine(im, big, thr, tuple(classes or DEFAULT_CLASSES))
            print(f"  🔍 精确化后 {len(hits)} 个框（原 {len(small)+len(big)}）")
        shrink = float(os.getenv("COVER_MODERATION_SHRINK", "1.0"))
        boxes = []
        for _c, _s, (x, y, bw, bh) in hits:
            if shrink != 1.0:
                nw, nh = max(4, int(bw * shrink)), max(4, int(bh * shrink))
                x, y = x + (bw - nw) // 2, y + (bh - nh) // 2
                bw, bh = nw, nh
            boxes.append([x, y, bw, bh])
        rects = [_expand(box, w, h, pad) for box in boxes]
        rects = _merge_boxes([list(r) for r in rects])
        if mode == "sticker":
            st = _sticker_layer()
            layer = im.convert("RGBA")
            default_factor = float(os.getenv("COVER_MODERATION_STICKER_SCALE", "0.65"))
            for _c, _s, (bx, by, bw, bh) in hits:      # 点对点：逐个检测框、不合并、不外扩
                # 可按类别单独调比例，如 COVER_MODERATION_STICKER_SCALE_BUTTOCKS=0.5
                key = "COVER_MODERATION_STICKER_SCALE_" + _c.replace("_EXPOSED", "")
                factor = float(os.getenv(key, "0.5" if _c == "BUTTOCKS_EXPOSED" else default_factor))
                if bw < 4 or bh < 4:
                    continue
                cx, cy = bx + bw // 2, by + bh // 2
                if st is not None:
                    side = max(4, int(max(bw, bh) * factor))
                    ratio = side / max(st.size)
                    piece = st.resize((max(1, int(st.size[0] * ratio)),
                                       max(1, int(st.size[1] * ratio))))
                    layer.alpha_composite(piece, (cx - piece.size[0] // 2, cy - piece.size[1] // 2))
                else:
                    region = _sticker(im.crop((bx, by, bx + bw, by + bh)))
                    layer.paste(region.convert("RGBA"), (bx, by))
            im = layer.convert("RGB")
        else:
            for x0, y0, x1, y1 in rects:
                if x1 - x0 < 4 or y1 - y0 < 4:
                    continue
                region = im.crop((x0, y0, x1, y1))
                if mode == "blur":
                    from PIL import ImageFilter
                    region = region.filter(ImageFilter.GaussianBlur(max(6, min(region.size) // 12)))
                else:
                    region = _mosaic(region, block)
                im.paste(region, (x0, y0))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=92, subsampling=0)
        return buf.getvalue(), hits
    except Exception as e:
        print(f"  ⚠️ 封面遮挡失败（{type(e).__name__}: {e}），按原图发")
        return image_bytes, hits
