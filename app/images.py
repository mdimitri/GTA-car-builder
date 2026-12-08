"""Checks and normalisation for incoming photos. The type is read from the content, not the name."""
import io
import warnings

from PIL import Image, ImageOps

MAX_BYTES = 40 * 1024 * 1024
MAX_PIXELS = 60_000_000
FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "BMP": "bmp", "TIFF": "tif", "GIF": "gif", "MPO": "jpg"}


class BadImage(ValueError):
    pass


def png_bytes(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def read_image(data):
    """Return (ext, normalised image, thumbnail JPEG bytes, warnings) or raise BadImage."""
    if len(data) > MAX_BYTES:
        raise BadImage(f"file is larger than {MAX_BYTES // 2**20} MB")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
            fmt = image.format
            if fmt not in FORMATS:
                raise BadImage(f"unsupported image type {fmt}")
            if image.width * image.height > MAX_PIXELS:
                raise BadImage(f"image has more than {MAX_PIXELS // 10**6} million pixels")
            image.load()
        image = ImageOps.exif_transpose(image)
        has_alpha = image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info
        image = image.convert("RGBA" if has_alpha else "RGB")
    except BadImage:
        raise
    except Exception as exc:  # Pillow raises many types for broken files
        raise BadImage(f"not a readable image ({type(exc).__name__})")
    notes = []
    if max(image.size) < 768:
        notes.append(f"Small photo ({image.width}x{image.height}); 768 px or more on the long side works better.")
    thumb = image.copy()
    thumb.thumbnail((360, 360))
    flat = Image.new("RGB", thumb.size, "white")
    flat.paste(thumb, mask=thumb.getchannel("A") if thumb.mode == "RGBA" else None)
    out = io.BytesIO()
    flat.save(out, "JPEG", quality=85)
    return FORMATS[fmt], image, out.getvalue(), notes
