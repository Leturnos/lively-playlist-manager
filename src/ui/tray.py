import os
import threading
import tkinter as tk
from tkinter import colorchooser
import pystray
from src import state
from src.config import config, save_config, SOLID_COLOR_PRESETS
from src.ui.catalog import clean_name
from src.ui.tk_runtime import dispatch_on_ui_thread, shutdown_tk_runtime
from src.ui.win32_theme import create_app_icon_image, enable_dark_menus
from src.utils.logger import log
from src.utils.solid_color import apply_solid_background

tray_icon = None
_picker_lock = threading.Lock()
_is_picker_open = False

def create_tray_icon_image():
    """Generates a procedural icon for the system tray."""
    return create_app_icon_image(64)

def set_mode(mode: str):
    """Updates the rotation mode and dynamically adjusts the active limit without skipping."""
    config["mode"] = mode
    save_config(config)
    log(f"Mode changed to: {mode}")
    update_menu()

def set_rotation_order(order: str):
    """Updates the rotation order (shuffle vs sequential) and notifies the engine."""
    config["rotation_order"] = order
    save_config(config)
    log(f"Rotation order changed to: {order}")
    update_menu()
    state.playlist_needs_reload = True
    state.skip_event.set()

def set_playlist(playlist_name: str):
    """Updates the active sublist and notifies the engine."""
    if playlist_name == "Todos os Wallpapers":
        config["current_playlist"] = "All Wallpapers"
    else:
        config["current_playlist"] = playlist_name
    save_config(config)
    log(f"Active sublist changed to: {playlist_name}")
    update_menu()
    state.playlist_needs_reload = True
    state.skip_event.set()

def toggle_pause():
    """Toggles the global pause state."""
    state.is_paused = not state.is_paused
    status = "paused" if state.is_paused else "resumed"
    log(f"Rotation {status}")
    update_menu()

def skip_next():
    """Triggers the engine to move to the next wallpaper."""
    log("Skipping to next wallpaper (manual)")
    state.skip_event.set()

def play_previous():
    """Triggers the engine to play the previous wallpaper (history or sequential reverse)."""
    log("Navigating to previous wallpaper")
    state.play_previous_event.set()
    state.skip_event.set()

def set_target_monitor(mon: str | int):
    """Updates the target monitor setting and notifies the engine."""
    config["target_monitor"] = mon
    save_config(config)
    log(f"Target monitor changed to: {mon}")
    update_menu()
    state.skip_event.set()

def set_desktop_background_mode(mode: str):
    """Updates desktop background mode ('sync_wallpaper', 'solid_color', or 'disabled')."""
    config["desktop_background_mode"] = mode
    save_config(config)
    if mode == "sync_wallpaper":
        from src.utils.solid_color import sync_desktop_wallpaper_now
        curr_video = state.current_video or config.get("last_played_wallpaper")
        if curr_video:
            from src.config import WALLPAPER_DIR
            wp_path = os.path.join(WALLPAPER_DIR, curr_video)
            if os.path.exists(wp_path):
                sync_desktop_wallpaper_now(wp_path)
        log("Desktop background mode set to: sync_wallpaper")
    elif mode == "disabled":
        from src.utils.solid_color import disable_solid_background
        disable_solid_background()
        log("Desktop background mode set to: disabled (Windows default)")
    update_menu()

def set_solid_color(hex_val: str):
    """Updates the solid background color, applies it, and updates the tray menu."""
    if hex_val == "disabled":
        set_desktop_background_mode("disabled")
        return

    from src.utils.solid_color import apply_solid_background
    config["desktop_background_mode"] = "solid_color"
    apply_solid_background(hex_val)
    log(f"Solid background color changed to: {hex_val}")
    update_menu()

def pick_custom_solid_color():
    """Opens a native color chooser dialog on the dedicated Tkinter UI thread."""
    global _is_picker_open
    with _picker_lock:
        if _is_picker_open:
            return
        _is_picker_open = True

    def _picker_task(master: tk.Tk):
        global _is_picker_open
        picker_parent: tk.Toplevel | None = None
        try:
            picker_parent = tk.Toplevel(master)
            picker_parent.withdraw()
            picker_parent.attributes("-topmost", True)

            initial = config.get("solid_background_color", "#18181b")
            color = colorchooser.askcolor(
                color=initial,
                title="Escolher Cor de Fundo Sólida",
                parent=picker_parent,
            )

            if color and color[1]:
                set_solid_color(color[1].lower())
        except Exception as e:
            log(f"Error in custom color picker: {e}")
        finally:
            if picker_parent is not None:
                try:
                    picker_parent.destroy()
                except Exception:
                    pass
            with _picker_lock:
                _is_picker_open = False

    if not dispatch_on_ui_thread(_picker_task):
        with _picker_lock:
            _is_picker_open = False

def toggle_sync_lockscreen():
    """Toggles the lockscreen synchronization feature.

    Enabling is gated on a registry permission check: if the process cannot
    write to PersonalizationCSP, the toggle stays off and the user is notified
    to run setup_lockscreen_permission.bat as Administrator.
    The checkmark therefore only appears after permissions are confirmed.
    """
    from src.utils.lockscreen import (
        restore_lockscreen_registry,
        sync_lockscreen_worker,
        check_lockscreen_permissions,
    )
    from src.config import WALLPAPER_DIR

    currently_enabled = config.get("sync_lockscreen", False)

    if not currently_enabled:
        # Enabling: gate on registry write permission
        if not check_lockscreen_permissions():
            log("Lockscreen: permission denied. Run setup_lockscreen_permission.bat as Admin.")
            if tray_icon:
                try:
                    tray_icon.notify(
                        "Execute setup_lockscreen_permission.bat como Administrador para ativar as alterações.",
                        "Tela de Bloqueio",
                    )
                except Exception:
                    pass
            # Permission not granted: abort without changing config
            return

        config["sync_lockscreen"] = True
        save_config(config)
        log("Lockscreen synchronization enabled")

        if state.current_video:
            video_path = os.path.join(WALLPAPER_DIR, state.current_video)
            if os.path.exists(video_path):
                threading.Thread(
                    target=sync_lockscreen_worker,
                    args=(video_path,),
                    daemon=True,
                    name="LockscreenManualSyncWorker",
                ).start()
    else:
        # Disabling always works unconditionally
        config["sync_lockscreen"] = False
        save_config(config)
        log("Lockscreen synchronization disabled")
        restore_lockscreen_registry()

    update_menu()

def quit_app():
    """Signals all threads to stop and shuts down the tray icon."""
    state.stop_event.set()
    shutdown_tk_runtime()
    if state.hotkey_thread_id:
        try:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(state.hotkey_thread_id, 0x0012, 0, 0)
        except Exception:
            pass
    if tray_icon:
        tray_icon.stop()

def open_manager():
    """Opens the Tkinter Playlist Manager window on the dedicated UI thread."""
    from .manager import open_playlist_manager
    open_playlist_manager()

def build_menu():
    """Constructs the system tray context menu."""
    from src.lively import get_lively_monitors

    def make_playlist_setter(p):
        return lambda: set_playlist(p)

    playlists = config.get("playlists", {})
    playlist_items = [
        pystray.MenuItem(
            "Todos os Wallpapers",
            make_playlist_setter("Todos os Wallpapers"),
            checked=lambda item: config.get("current_playlist", "All Wallpapers") in ("All Wallpapers", "Todos os Wallpapers"),
        )
    ]
    for pl_name in playlists.keys():
        playlist_items.append(
            pystray.MenuItem(
                pl_name,
                make_playlist_setter(pl_name),
                checked=(lambda p=pl_name: lambda item: config.get("current_playlist") == p)(),
            )
        )

    # Monitor menu items
    curr_mon = config.get("target_monitor")
    is_auto = (curr_mon in (None, "auto"))

    monitor_items = [
        pystray.MenuItem(
            "Seguir Lively (Auto)",
            lambda: set_target_monitor("auto"),
            checked=lambda item: config.get("target_monitor") in (None, "auto"),
        )
    ]
    for mon in get_lively_monitors():
        idx = mon["index"]
        name = mon["name"]
        primary_suffix = " (Principal)" if mon.get("is_primary") else ""
        label = f"Monitor {idx}: {name}{primary_suffix}"
        monitor_items.append(
            pystray.MenuItem(
                label,
                (lambda i=idx: lambda: set_target_monitor(i))(),
                checked=(lambda i=idx: lambda item: config.get("target_monitor") not in (None, "auto") and str(config.get("target_monitor")) == str(i))(),
            )
        )

    # Desktop background mode menu items
    curr_bg_mode = config.get("desktop_background_mode", "sync_wallpaper")
    curr_color = str(config.get("solid_background_color", "#18181b")).lower()

    def make_color_setter(hex_val):
        return lambda: set_solid_color(hex_val)

    solid_color_submenu = []
    preset_hexes = set()
    for label, hex_val in SOLID_COLOR_PRESETS:
        h_lower = hex_val.lower()
        preset_hexes.add(h_lower)
        solid_color_submenu.append(
            pystray.MenuItem(
                f"{label} ({hex_val})",
                make_color_setter(hex_val),
                checked=(lambda h=h_lower: lambda item: curr_bg_mode == "solid_color" and curr_color == h)(),
            )
        )

    solid_color_submenu.append(pystray.Menu.SEPARATOR)
    is_custom = (curr_bg_mode == "solid_color" and curr_color not in preset_hexes)
    custom_label = f"Personalizada... ({curr_color})" if is_custom else "Personalizada..."
    solid_color_submenu.append(
        pystray.MenuItem(
            custom_label,
            pick_custom_solid_color,
            checked=lambda item: curr_bg_mode == "solid_color" and curr_color not in preset_hexes,
        )
    )

    desktop_bg_items = [
        pystray.MenuItem(
            "Sincronizar com Wallpaper (Recomendado)",
            lambda: set_desktop_background_mode("sync_wallpaper"),
            checked=lambda item: config.get("desktop_background_mode", "sync_wallpaper") == "sync_wallpaper",
        ),
        pystray.MenuItem(
            "Cor Sólida",
            pystray.Menu(*solid_color_submenu),
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            "Desativado (Padrão do Windows)",
            lambda: set_desktop_background_mode("disabled"),
            checked=lambda item: config.get("desktop_background_mode", "sync_wallpaper") == "disabled",
        ),
    ]

    pause_label = "Retomar Troca" if state.is_paused else "Pausar Troca"
    has_history = len(state.history) > 0
    can_go_back = has_history or config.get("rotation_order", "shuffle") == "sequential"

    top_items = []
    if state.current_video:
        now_playing = clean_name(state.current_video)
        if len(now_playing) > 36:
            now_playing = now_playing[:35].rstrip() + "…"
        top_items.append(
            pystray.MenuItem(f"Tocando: {now_playing}", lambda: None, enabled=False)
        )

    top_items.extend([
        pystray.MenuItem("Gerenciar Playlist", open_manager, default=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Sublista Ativa", pystray.Menu(*playlist_items)),
        pystray.MenuItem("Tempo de Troca", pystray.Menu(
            pystray.MenuItem("Duração do Vídeo", lambda: set_mode("video"), checked=lambda item: config.get("mode") == "video"),
            pystray.MenuItem("30 segundos", lambda: set_mode("30s"), checked=lambda item: config.get("mode") == "30s"),
            pystray.MenuItem("1 minuto", lambda: set_mode("1min"), checked=lambda item: config.get("mode") == "1min"),
            pystray.MenuItem("5 minutos", lambda: set_mode("5min"), checked=lambda item: config.get("mode") == "5min"),
            pystray.MenuItem("10 minutos", lambda: set_mode("10min"), checked=lambda item: config.get("mode") == "10min"),
            pystray.MenuItem("30 minutos", lambda: set_mode("30min"), checked=lambda item: config.get("mode") == "30min"),
            pystray.MenuItem("1 hora", lambda: set_mode("1h"), checked=lambda item: config.get("mode") == "1h"),
        )),
        pystray.MenuItem("Modo de Rotação", pystray.Menu(
            pystray.MenuItem("Aleatório (Shuffle)", lambda: set_rotation_order("shuffle"), checked=lambda item: config.get("rotation_order", "shuffle") == "shuffle"),
            pystray.MenuItem("Sequencial", lambda: set_rotation_order("sequential"), checked=lambda item: config.get("rotation_order", "shuffle") == "sequential"),
        )),
        pystray.MenuItem("Monitor", pystray.Menu(*monitor_items)),
        pystray.MenuItem("Fundo da Área de Trabalho", pystray.Menu(*desktop_bg_items)),
        pystray.MenuItem(
            "Sincronizar Tela de Bloqueio",
            toggle_sync_lockscreen,
            checked=lambda item: config.get("sync_lockscreen", False),
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(pause_label, toggle_pause),
        pystray.MenuItem("Voltar Anterior (Win+Alt+PgUp)", play_previous, enabled=can_go_back),
        pystray.MenuItem("Próximo Agora (Win+Alt+PgDn)", skip_next),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Sair", quit_app),
    ])

    return pystray.Menu(*top_items)

def update_menu():
    """Refreshes the tray icon menu and dynamic tooltip to reflect state changes."""
    if tray_icon:
        curr_mode = config.get("mode", "video")
        mode_label = {
            "video": "Vídeo",
            "30s": "30s",
            "1min": "1m",
            "5min": "5m",
            "10min": "10m",
            "30min": "30m",
            "1h": "1h"
        }.get(curr_mode, curr_mode or "Vídeo")

        if state.current_video:
            clean_title = (
                state.current_video
                .replace("-moewalls-com", "")
                .replace("-", " ")
                .split(".")[0]
            )
            pause_tag = " [Pausado]" if state.is_paused else ""
            tray_icon.title = f"Lively: {clean_title} ({mode_label}){pause_tag}"
        else:
            tray_icon.title = f"Wallpaper Playlist ({mode_label})"

        tray_icon.menu = build_menu()

def start_tray():
    """Initializes and runs the system tray icon."""
    global tray_icon
    enable_dark_menus()
    tray_icon = pystray.Icon(
        "wallpaper_playlist", 
        create_tray_icon_image(),
        "Wallpaper Playlist",
    )
    
    def setup(icon):
        icon.visible = True
        update_menu()

    tray_icon.run(setup=setup)
