import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL import Image

logger = logging.getLogger(__name__)

# Qwen's image processor refuses a picture whose long side is over 200 times its short side.
MAX_ASPECT_RATIO = 100


def resize_image_for_vision(
    image: "Image.Image", max_pixels: int, context_msg: str = "vision processing"
) -> "Image.Image":
    """
    Resizes an image so that its total pixel count does not exceed max_pixels.
    Preserves aspect ratio using Lanczos resampling.
    """
    from PIL import Image

    w, h = image.size
    if w * h > max_pixels:
        scale = (max_pixels / (w * h)) ** 0.5
        new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        image.thumbnail(new_size, Image.Resampling.LANCZOS)
        logger.info(
            f"Resized image for {context_msg}: {w}x{h} -> {image.size} "
            f"(Max allowed: {max_pixels} pixels)"
        )
    return image


def widen_thin_image(image: "Image.Image", max_pixels: int) -> "Image.Image":
    """Stretch the short side of a line or spacer picture, so the model accepts it."""
    shortest = -(-max(image.size) // MAX_ASPECT_RATIO)
    if min(image.size) >= shortest:
        return image
    width, height = max(image.width, shortest), max(image.height, shortest)
    # Apply the limit to the new size first, so a long line never becomes a huge picture
    scale = min(1, (max_pixels / (width * height)) ** 0.5)
    return image.resize((max(1, int(width * scale)), max(1, int(height * scale))))
