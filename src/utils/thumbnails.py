import os
import threading
from typing import Iterable, Mapping

from PIL import Image, ImageDraw, ImageEnhance, ImageFont
from moviepy import VideoFileClip

from src.config import WALLPAPER_DIR, THUMBS_DIR, LOCKSCREEN_FRAMES_DIR
from src.state import thumbs_ready, thumbs_lock, stop_event
from src.ui.catalog import clean_name, scan_wallpapers
from src.utils.logger import log

THUMB_W, THUMB_H = 220, 124

_thumb_thread: threading.Thread | None = None
_thumb_thread_lock = threading.Lock()
_rescan_requested = threading.Event()
_font_cache: dict[tuple[bool, int], ImageFont.ImageFont] = {}


def _load_ui_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    """Loads Segoe UI font on Windows with a safe fallback to Pillow's default font."""
    key = (bold, size)
    cached = _font_cache.get(key)
    if cached is not None:
        return cached

    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "segoeui.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf"]
    )
    font: ImageFont.ImageFont | None = None
    for name in candidates:
        try:
            font = ImageFont.truetype(name, size)
            break
        except OSError:
            continue

    if font is None:
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:
            font = ImageFont.load_default()

    _font_cache[key] = font
    return font


def _draw_pill_badge(
    draw: ImageDraw.ImageDraw,
    text: str,
    x: int,
    y: int,
    bg_rgb: tuple[int, int, int],
    fg_rgb: tuple[int, int, int],
    font_size: int = 10,
) -> None:
    """Draws a crisp rounded pill badge onto a Pillow drawing context."""
    font = _load_ui_font(font_size, bold=True)
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    pad_x = 7
    pad_y = 3
    x2 = x + text_w + (pad_x * 2)
    y2 = y + text_h + (pad_y * 2)
    radius = max(4, (y2 - y) // 2)

    # Subtle drop border for legibility over bright artwork
    draw.rounded_rectangle(
        [x - 1, y - 1, x2 + 1, y2 + 1],
        radius=radius + 1,
        fill=(17, 17, 27),
    )
    draw.rounded_rectangle([x, y, x2, y2], radius=radius, fill=bg_rgb)
    draw.text(
        (x + pad_x - bbox[0], y + pad_y - bbox[1]),
        text,
        font=font,
        fill=fg_rgb,
    )


def _apply_badges(
    img: Image.Image,
    *,
    is_new: bool = False,
    is_playing: bool = False,
) -> Image.Image:
    """Draws NOVO and/or TOCANDO badges on a copy of the thumbnail image."""
    if not is_new and not is_playing:
        return img

    out = img.copy()
    draw = ImageDraw.Draw(out)
    if is_new:
        _draw_pill_badge(draw, "NOVO", 7, 7, (249, 226, 175), (24, 24, 37), font_size=10)
    if is_playing:
        _draw_pill_badge(
            draw,
            "▶ TOCANDO",
            7,
            THUMB_H - 25,
            (166, 227, 161),
            (24, 24, 37),
            font_size=10,
        )
    return out


def create_placeholder() -> Image.Image:
    """Creates a static placeholder image for videos without thumbnails yet."""
    img = Image.new("RGB", (THUMB_W, THUMB_H), (37, 38, 57))
    ImageDraw.Draw(img).rectangle(
        [0, 0, THUMB_W - 1, THUMB_H - 1],
        outline=(69, 71, 90),
    )
    return img


def render_card_thumbnail(
    image: Image.Image,
    *,
    is_new: bool = False,
    is_playing: bool = False,
    is_inactive: bool = False,
) -> Image.Image:
    """Resizes a thumbnail to card dimensions, dims if inactive, and applies status badges."""
    rgb = image.convert("RGB") if image.mode != "RGB" else image.copy()
    resized = rgb.resize((THUMB_W, THUMB_H), Image.Resampling.LANCZOS)

    if is_inactive and not is_playing:
        resized = ImageEnhance.Color(resized).enhance(0.45)
        resized = ImageEnhance.Brightness(resized).enhance(0.62)

    return _apply_badges(resized, is_new=is_new, is_playing=is_playing)


def load_card_thumbnail(
    thumb_path: str,
    *,
    is_new: bool = False,
    is_playing: bool = False,
    is_inactive: bool = False,
) -> Image.Image | None:
    """Safely loads and renders a thumbnail image from disk, returning None if unreadable."""
    try:
        with Image.open(thumb_path) as img:
            img.load()
            return render_card_thumbnail(
                img,
                is_new=is_new,
                is_playing=is_playing,
                is_inactive=is_inactive,
            )
    except Exception as e:
        log(f"Failed to load thumbnail '{thumb_path}': {e}")
        return None


def create_spinner_frames(
    num_frames: int = 8,
    *,
    is_new: bool = False,
    is_playing: bool = False,
) -> list[Image.Image]:
    """Pre-renders animated loading spinner frames for cards awaiting thumbnail generation."""
    frames: list[Image.Image] = []
    scale = 2
    hi_w, hi_h = THUMB_W * scale, THUMB_H * scale
    cx, cy = hi_w // 2, int(hi_h * 0.41)
    r = 14 * scale
    ring_box = [cx - r, cy - r, cx + r, cy + r]

    label_text = "Gerando prévia..."
    label_font = _load_ui_font(11, bold=False)

    for idx in range(max(1, num_frames)):
        hi = Image.new("RGB", (hi_w, hi_h), (37, 38, 57))
        d_hi = ImageDraw.Draw(hi)

        # Subtle inner border
        d_hi.rounded_rectangle(
            [4, 4, hi_w - 5, hi_h - 5],
            radius=12,
            outline=(69, 71, 90),
            width=2,
        )
        # Track ring
        d_hi.arc(ring_box, start=0, end=360, fill=(69, 71, 90), width=6)
        # Rotating mauve arc
        start_deg = int((360.0 / max(1, num_frames)) * idx)
        d_hi.arc(ring_box, start=start_deg, end=start_deg + 105, fill=(203, 166, 247), width=6)

        frame = hi.resize((THUMB_W, THUMB_H), Image.Resampling.LANCZOS)
        d = ImageDraw.Draw(frame)

        bbox = d.textbbox((0, 0), label_text, font=label_font)
        tw = bbox[2] - bbox[0]
        tx = (THUMB_W - tw) // 2
        ty = int(THUMB_H * 0.67)
        d.text((tx, ty), label_text, font=label_font, fill=(186, 194, 222))

        frame = _apply_badges(frame, is_new=is_new, is_playing=is_playing)
        frames.append(frame)

    return frames


def has_thumbnail_on_disk(filename: str) -> str | None:
    """Returns the cached thumbnail path if it exists on disk, otherwise None."""
    thumb_path = os.path.join(THUMBS_DIR, filename + ".jpg")
    if os.path.exists(thumb_path):
        return thumb_path
    return None


def prioritize_thumbnails_queue(
    filenames: Iterable[str],
    timestamps: Mapping[str, float],
    existing_thumbs: set[str],
) -> list[str]:
    """Orders wallpapers so missing thumbnails come first, sorted newest-added first."""
    return sorted(
        filenames,
        key=lambda name: (
            1 if name in existing_thumbs else 0,
            -timestamps.get(name, 0.0),
            clean_name(name).lower(),
            name.lower(),
        ),
    )


def generate_thumbnail(filename: str) -> None:
    """Extracts a frame from a video and saves it as a JPEG thumbnail, pre-caching high-res frame."""
    thumb_path = os.path.join(THUMBS_DIR, filename + ".jpg")
    cached_frame = os.path.join(LOCKSCREEN_FRAMES_DIR, filename + ".jpg")

    thumb_exists = os.path.exists(thumb_path)
    if thumb_exists:
        with thumbs_lock:
            thumbs_ready[filename] = thumb_path
        if os.path.exists(cached_frame):
            return

    video_path = os.path.join(WALLPAPER_DIR, filename)
    if not os.path.exists(video_path):
        return

    try:
        clip = VideoFileClip(video_path)
        # Get frame at 10% of duration (capped at 1.0s to avoid slow seeks on long videos)
        sample_time = min(1.0, clip.duration * 0.1) if clip.duration and clip.duration > 0 else 0
        frame = clip.get_frame(sample_time)
        clip.close()

        img = Image.fromarray(frame)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGB")

        # Opportunistically pre-cache frame for lockscreen (optimized for screen resolution)
        if not os.path.exists(cached_frame):
            os.makedirs(LOCKSCREEN_FRAMES_DIR, exist_ok=True)
            try:
                from src.utils.solid_color import get_screen_resolution
                screen_w, screen_h = get_screen_resolution()
                if img.width > screen_w or img.height > screen_h:
                    save_frame = img.copy()
                    save_frame.thumbnail((screen_w, screen_h), Image.Resampling.LANCZOS)
                else:
                    save_frame = img
            except Exception:
                save_frame = img
            save_frame.save(cached_frame, "JPEG", quality=90, progressive=False)

        if not thumb_exists:
            thumb_img = img.resize((THUMB_W, THUMB_H), Image.Resampling.LANCZOS)
            os.makedirs(THUMBS_DIR, exist_ok=True)
            thumb_img.save(thumb_path, "JPEG", quality=85)

        with thumbs_lock:
            thumbs_ready[filename] = thumb_path
    except Exception as e:
        log(f"Thumbnail generation failed for {filename}: {e}")


def background_thumbnail_generator() -> None:
    """Worker thread to generate thumbnails prioritizing missing & newest wallpapers first."""
    while not stop_event.is_set():
        _rescan_requested.clear()

        timestamps = scan_wallpapers(WALLPAPER_DIR)
        if not timestamps:
            if not _rescan_requested.is_set():
                break
            continue

        existing_thumbs = {
            name for name in timestamps
            if has_thumbnail_on_disk(name) is not None
        }
        ordered_files = prioritize_thumbnails_queue(
            timestamps.keys(),
            timestamps,
            existing_thumbs,
        )

        for filename in ordered_files:
            if stop_event.is_set():
                return
            generate_thumbnail(filename)

        if not _rescan_requested.is_set():
            break


def start_thumbnail_generator() -> threading.Thread | None:
    """
    Starts or restarts the thumbnail generation worker thread if not already running.
    If already running, requests an additional rescan pass so newly added files are
    picked up without spawning duplicate worker threads.
    """
    global _thumb_thread
    with _thumb_thread_lock:
        if _thumb_thread is not None and _thumb_thread.is_alive():
            _rescan_requested.set()
            return _thumb_thread

        _rescan_requested.clear()
        _thumb_thread = threading.Thread(
            target=background_thumbnail_generator,
            daemon=True,
            name="ThumbnailGeneratorWorker",
        )
        _thumb_thread.start()
        return _thumb_thread
