"""Local OCR for uploaded images and scanned PDF pages."""
from functools import lru_cache
from io import BytesIO
from threading import Lock
from PIL import Image, ImageOps

lock = Lock()


def validate_image(body, ext):
    with Image.open(BytesIO(body)) as image:
        expected = "PNG" if ext == ".png" else "JPEG"
        if image.format != expected or image.width * image.height > 16_000_000:
            raise ValueError("Invalid image")
        image.verify()
    with Image.open(BytesIO(body)) as image:
        image.load()


@lru_cache
def engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)


def recognize(image):
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((2300, 2300))
    lines, _ = engine()(image)
    return "\n".join(line[1] for line in lines or [])


def read_image(path):
    with lock, Image.open(path) as image:
        return recognize(image)


def read_page(path, index):
    import pypdfium2 as pdfium
    # PDFium and the cached OCR pipeline are shared across upload workers.
    with lock, pdfium.PdfDocument(path) as pdf:
        page = pdf[index]
        scale = min(2.5, 2300 / max(page.get_size()))
        bitmap = page.render(scale=scale)
        try:
            return recognize(bitmap.to_pil())
        finally:
            bitmap.close()
            page.close()


def thumbnail_bytes(path):
    return render_preview(path, 1, 480)[0]


def render_preview(path, number, size):
    """Return one rendered page and the total page count."""
    count = 1
    if path.suffix == ".pdf":
        import pypdfium2 as pdfium
        with lock, pdfium.PdfDocument(path) as pdf:
            count = len(pdf)
            page = pdf[number-1]
            bitmap = page.render(scale=size / max(page.get_size()))
            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
                page.close()
    else:
        if number != 1:
            raise ValueError
        with Image.open(path) as original:
            original.thumbnail((size, size))
            image = ImageOps.exif_transpose(original).convert("RGB")
    output = BytesIO()
    image.save(output, "JPEG", quality=82)
    return output.getvalue(), count
