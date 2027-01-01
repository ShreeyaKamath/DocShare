"""Render a cited PDF page or scan. Only mark text we can align to the source."""
from io import BytesIO
from PIL import Image, ImageDraw, ImageOps
from . import ocr


def locate(text, passage):
    # PDF extractors often disagree on spaces and line breaks.
    offsets = [i for i, ch in enumerate(text) if not ch.isspace()]
    clean = "".join(text[i] for i in offsets).lower()
    wanted = "".join(passage.split()).lower()
    start = clean.find(wanted)
    if not wanted or start < 0 or clean.count(wanted) != 1:
        return None
    return offsets[start], offsets[start + len(wanted) - 1] + 1


def scan_boxes(image, passage):
    lines, _ = ocr.engine()(image)
    lines = lines or []
    span = locate("\n".join(line[1] for line in lines), passage)
    if span:
        pos = 0
        for points, text, _ in lines:
            if pos < span[1] and pos + len(text) > span[0]:
                xs, ys = zip(*points)
                yield min(xs), min(ys), max(xs), max(ys)
            pos += len(text) + 1


def pdf_boxes(page, bitmap, image, passage):
    textpage = page.get_textpage()
    try:
        text = textpage.get_text_range()
        if not text.strip():
            return list(scan_boxes(image, passage))
        span = locate(text, passage)
        if not span or len(text) != textpage.count_chars():
            return []
        convert = bitmap.get_posconv(page).to_bitmap
        boxes = []
        for i in range(textpage.count_rects(span[0], span[1] - span[0])):
            left, bottom, right, top = textpage.get_rect(i)
            x, y = convert(left, top)
            x2, y2 = convert(right, bottom)
            boxes.append((min(x, x2), min(y, y2), max(x, x2), max(y, y2)))
        return boxes
    finally:
        textpage.close()


def render(path, page_number, passage):
    with ocr.lock:
        if path.suffix == ".pdf":
            import pypdfium2 as pdfium
            with pdfium.PdfDocument(path) as pdf:
                page = pdf[page_number - 1]
                bitmap = page.render(scale=min(2.5, 2300 / max(page.get_size())))
                try:
                    image = bitmap.to_pil().convert("RGB")
                    boxes = pdf_boxes(page, bitmap, image, passage)
                finally:
                    bitmap.close()
                    page.close()
        else:
            with Image.open(path) as original:
                image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((2300, 2300))
            boxes = list(scan_boxes(image, passage))
    if not boxes:
        return None
    draw = ImageDraw.Draw(image, "RGBA")
    for box in boxes:
        draw.rectangle(box, fill=(255, 210, 12, 100))
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()
