import os
import time
from typing import Iterable, Mapping

VIDEO_EXTENSIONS: tuple[str, ...] = (".mp4", ".webm", ".mkv")
NEW_WALLPAPER_WINDOW_SECONDS: int = 48 * 3600

SORT_OPTIONS: list[tuple[str, str]] = [
    ("newest", "Mais recentes"),
    ("oldest", "Mais antigos"),
    ("name_asc", "Nome (A–Z)"),
    ("name_desc", "Nome (Z–A)"),
]


def clean_name(filename: str) -> str:
    """Removes common suffixes and file extension for a clean UI display name."""
    stem, _ = os.path.splitext(filename)
    return (
        stem
        .replace("-moewalls-com", "")
        .replace("-", " ")
        .strip()
    )


def get_file_added_timestamp(filepath: str) -> float:
    """Returns the most recent of creation and modification timestamps for a wallpaper file."""
    try:
        st = os.stat(filepath)
        return float(max(st.st_ctime, st.st_mtime))
    except OSError:
        return 0.0


def scan_wallpapers(wallpaper_dir: str) -> dict[str, float]:
    """Lists supported video wallpapers in wallpaper_dir mapped to their added timestamps."""
    if not wallpaper_dir or not os.path.isdir(wallpaper_dir):
        return {}

    result: dict[str, float] = {}
    try:
        entries = os.listdir(wallpaper_dir)
    except OSError:
        return {}

    for entry in entries:
        if entry.lower().endswith(VIDEO_EXTENSIONS):
            full_path = os.path.join(wallpaper_dir, entry)
            result[entry] = get_file_added_timestamp(full_path)
    return result


def sort_wallpapers(
    filenames: Iterable[str],
    timestamps: Mapping[str, float],
    sort_mode: str = "newest",
) -> list[str]:
    """Sorts wallpaper filenames deterministically according to sort_mode."""
    items = list(filenames)

    if sort_mode == "oldest":
        return sorted(
            items,
            key=lambda name: (timestamps.get(name, 0.0), clean_name(name).lower(), name.lower()),
        )
    if sort_mode == "name_asc":
        return sorted(
            items,
            key=lambda name: (clean_name(name).lower(), name.lower()),
        )
    if sort_mode == "name_desc":
        return sorted(
            items,
            key=lambda name: (clean_name(name).lower(), name.lower()),
            reverse=True,
        )

    # Default (including unknown sort_mode fallback): newest first
    return sorted(
        items,
        key=lambda name: (-timestamps.get(name, 0.0), clean_name(name).lower(), name.lower()),
    )


def detect_new_wallpapers(
    filenames: Iterable[str],
    timestamps: Mapping[str, float],
    existing_thumbs: set[str],
    now: float | None = None,
    window_seconds: float = NEW_WALLPAPER_WINDOW_SECONDS,
) -> set[str]:
    """Identifies wallpapers without cached thumbnails or added within window_seconds."""
    current_time = time.time() if now is None else now
    new_set: set[str] = set()
    for name in filenames:
        if name not in existing_thumbs:
            new_set.add(name)
            continue
        added_ts = timestamps.get(name, 0.0)
        if added_ts > 0.0 and (current_time - added_ts) <= window_seconds:
            new_set.add(name)
    return new_set


def filter_and_sort_wallpapers(
    filenames: Iterable[str],
    timestamps: Mapping[str, float],
    active_map: Mapping[str, bool],
    search_term: str = "",
    filter_mode: str = "all",
    sort_mode: str = "newest",
) -> list[str]:
    """Filters wallpapers by search term and active state, then applies sort_mode."""
    term = search_term.strip().lower()
    filtered: list[str] = []
    for name in filenames:
        if term and term not in clean_name(name).lower():
            continue
        is_active = bool(active_map.get(name, False))
        if filter_mode == "active" and not is_active:
            continue
        if filter_mode == "inactive" and is_active:
            continue
        filtered.append(name)

    return sort_wallpapers(filtered, timestamps, sort_mode=sort_mode)
