import ctypes
import sys
from PIL import Image, ImageDraw, ImageTk

from src.ui.theme import COLORS

# Windows DWM attribute constants (Windows 10 2004+ / Windows 11)
DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY = 19
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

# Windows uxtheme PreferredAppMode values
PREFERRED_APP_MODE_FORCE_DARK = 2


def hex_to_colorref(hex_color: str) -> int:
    """Converts a '#RRGGBB' hex color string into a Win32 COLORREF (0x00BBGGRR)."""
    if not isinstance(hex_color, str):
        raise ValueError(f"Expected hex color string, got {type(hex_color).__name__}")
    raw = hex_color.strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if len(raw) != 6:
        raise ValueError(f"Invalid hex color '{hex_color}': expected 6 hex digits")
    try:
        r = int(raw[0:2], 16)
        g = int(raw[2:4], 16)
        b = int(raw[4:6], 16)
    except ValueError as exc:
        raise ValueError(f"Invalid hex color '{hex_color}'") from exc
    return (b << 16) | (g << 8) | r


def create_app_icon_image(size: int = 64) -> Image.Image:
    """Generates the procedural circular dark-purple play icon used by the tray and windows."""
    # Render at 2x and downsample for crisp antialiased edges
    scale = 2
    hi = size * scale
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    pad = max(2, int(hi * 0.03))
    stroke = max(2, int(hi * 0.05))
    d.ellipse(
        [pad, pad, hi - pad, hi - pad],
        fill=(30, 30, 46, 255),
        outline=(203, 166, 247, 255),
        width=stroke,
    )

    # Play triangle proportioned cleanly inside the circle
    left_x = int(hi * 0.36)
    right_x = int(hi * 0.75)
    top_y = int(hi * 0.28)
    bot_y = int(hi * 0.72)
    mid_y = hi // 2
    d.polygon(
        [(left_x, top_y), (left_x, bot_y), (right_x, mid_y)],
        fill=(203, 166, 247, 255),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def enable_dark_menus() -> bool:
    """Enables native Windows 10/11 dark mode for Win32 popup context menus (pystray)."""
    if sys.platform != "win32":
        return False

    try:
        uxtheme = ctypes.WinDLL("uxtheme", use_last_error=True)
        # Ordinal 135: SetPreferredAppMode(PreferredAppMode)
        set_preferred_app_mode = uxtheme[135]
        set_preferred_app_mode.argtypes = [ctypes.c_int]
        set_preferred_app_mode.restype = ctypes.c_int
        set_preferred_app_mode(PREFERRED_APP_MODE_FORCE_DARK)

        # Ordinal 136: FlushMenuThemes()
        flush_menu_themes = uxtheme[136]
        flush_menu_themes.argtypes = []
        flush_menu_themes.restype = None
        flush_menu_themes()
        return True
    except Exception:
        return False


def apply_dark_titlebar(
    window,
    caption_hex: str = COLORS["mantle"],
    text_hex: str = COLORS["text"],
    border_hex: str = COLORS["overlay"],
) -> bool:
    """Applies Windows DWM dark mode and Catppuccin Mocha caption colors to a Tk window."""
    if sys.platform != "win32":
        return False

    try:
        window.update_idletasks()
        widget_hwnd = window.winfo_id()
        parent_hwnd = ctypes.windll.user32.GetParent(widget_hwnd)
        hwnd = parent_hwnd if parent_hwnd else widget_hwnd
        if not hwnd:
            return False

        dwm_set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute

        dark_val = ctypes.c_int(1)
        res = dwm_set_attr(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_val),
            ctypes.sizeof(dark_val),
        )
        if res != 0:
            dwm_set_attr(
                hwnd,
                DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY,
                ctypes.byref(dark_val),
                ctypes.sizeof(dark_val),
            )

        for attr, hex_val in (
            (DWMWA_CAPTION_COLOR, caption_hex),
            (DWMWA_TEXT_COLOR, text_hex),
            (DWMWA_BORDER_COLOR, border_hex),
        ):
            color_ref = ctypes.c_int(hex_to_colorref(hex_val))
            dwm_set_attr(
                hwnd,
                attr,
                ctypes.byref(color_ref),
                ctypes.sizeof(color_ref),
            )
        return True
    except Exception:
        return False


def apply_window_icon(window) -> bool:
    """Replaces the default Tk feather icon with the app's own icon."""
    try:
        icon_img = create_app_icon_image(64)
        photo = ImageTk.PhotoImage(icon_img, master=window)
        window.iconphoto(True, photo)
        # Keep a reference on the window so Tkinter does not garbage-collect it
        window._app_icon_ref = photo
        return True
    except Exception:
        return False
