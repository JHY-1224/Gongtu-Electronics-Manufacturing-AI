"""Decode evidence locally, keeping original bytes separate from model copies."""

from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_AUDIO_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 18_000_000
IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}
AUDIO_SUFFIXES = {".wav", ".m4a", ".mp3", ".webm", ".ogg", ".opus", ".flac"}


class InvalidImage(ValueError):
    pass


def normalize_image(data: bytes, edge: int = 1536) -> bytes:
    preview, _ = prepare_image(data, edge=edge)
    return preview


def prepare_image(data: bytes, edge: int = 1536, *, raw_orientation: bool = False):
    try:
        with Image.open(BytesIO(data)) as src:
            if src.format not in IMAGE_FORMATS or getattr(src, "n_frames", 1) != 1:
                raise InvalidImage("请选择单帧 JPEG、PNG 或 WebP 图像")
            if src.width * src.height > MAX_PIXELS:
                raise InvalidImage("单张图片不得超过 1800 万像素")
            raster = src if raw_orientation else ImageOps.exif_transpose(src)
            if raster.mode.startswith("I;16"):
                raster = raster.convert("I").point(lambda value: value * (255 / 65535)).convert("L")
            pixels = raster.convert("RGB")
            pixels.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            output = BytesIO()
            # Encoding fresh pixel bytes drops metadata carried by Pillow's conversion.
            clean = Image.frombytes("RGB", pixels.size, pixels.tobytes())
            clean.save(output, format="PNG")
            return output.getvalue(), {"width": src.width, "height": src.height, "format": src.format}
    except InvalidImage:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as error:
        raise InvalidImage("图片无法解码，请核对实际文件格式与内容") from error
