import tkinter as tk
from tkinter import ttk

# Catppuccin Mocha Color Palette
COLORS = {
    "base": "#1e1e2e",
    "mantle": "#181825",
    "crust": "#11111b",
    "surface": "#313244",
    "surface_hover": "#3b3d52",
    "overlay": "#45475a",
    "overlay_light": "#585b70",
    "border_subtle": "#313244",
    "card_inactive": "#1a1a28",
    "text": "#cdd6f4",
    "subtext_bright": "#bac2de",
    "subtext": "#a6adc8",
    "muted": "#6c7086",
    "mauve": "#cba6f7",
    "mauve2": "#b4befe",
    "green": "#a6e3a1",
    "red": "#f38ba8",
    "yellow": "#f9e2af",
}


def configure_ttk_theme(root: tk.Misc) -> ttk.Style:
    """Configures dark Catppuccin Mocha styles for ttk Combobox and Scrollbar widgets."""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    # Style Combobox popdown Listbox (tk option database controls the dropdown list)
    root.option_add("*TCombobox*Listbox.background", COLORS["surface"])
    root.option_add("*TCombobox*Listbox.foreground", COLORS["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", COLORS["mauve"])
    root.option_add("*TCombobox*Listbox.selectForeground", COLORS["crust"])
    root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 9))

    style.configure(
        "Dark.TCombobox",
        fieldbackground=COLORS["surface"],
        background=COLORS["surface"],
        foreground=COLORS["text"],
        arrowcolor=COLORS["subtext_bright"],
        bordercolor=COLORS["overlay"],
        lightcolor=COLORS["surface"],
        darkcolor=COLORS["surface"],
        selectbackground=COLORS["surface"],
        selectforeground=COLORS["text"],
        padding=(8, 4),
    )
    style.map(
        "Dark.TCombobox",
        fieldbackground=[
            ("readonly", COLORS["surface"]),
            ("active", COLORS["surface_hover"]),
            ("focus", COLORS["surface"]),
        ],
        background=[
            ("active", COLORS["surface_hover"]),
            ("pressed", COLORS["overlay"]),
        ],
        foreground=[
            ("readonly", COLORS["text"]),
            ("disabled", COLORS["muted"]),
        ],
        bordercolor=[
            ("focus", COLORS["mauve"]),
            ("hover", COLORS["overlay_light"]),
        ],
        arrowcolor=[
            ("active", COLORS["mauve"]),
            ("hover", COLORS["text"]),
        ],
    )

    style.configure(
        "Dark.Vertical.TScrollbar",
        troughcolor=COLORS["mantle"],
        background=COLORS["overlay"],
        bordercolor=COLORS["mantle"],
        arrowcolor=COLORS["subtext"],
        darkcolor=COLORS["overlay"],
        lightcolor=COLORS["overlay"],
        relief="flat",
        gripcount=0,
        width=10,
    )
    style.map(
        "Dark.Vertical.TScrollbar",
        background=[
            ("pressed", COLORS["mauve"]),
            ("active", COLORS["overlay_light"]),
        ],
        arrowcolor=[
            ("active", COLORS["text"]),
        ],
    )

    return style
