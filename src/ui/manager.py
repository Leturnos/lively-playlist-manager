import os
import tkinter as tk
from tkinter import ttk
import traceback
from PIL import ImageTk

from src import state
from src.config import config, save_config, WALLPAPER_DIR
from src.lively import open_lively_gui
from src.ui.catalog import (
    SORT_OPTIONS,
    clean_name,
    detect_new_wallpapers,
    filter_and_sort_wallpapers,
    scan_wallpapers,
)
from src.ui.dialogs import prompt_dialog, confirm_dialog, info_dialog
from src.ui.theme import COLORS, configure_ttk_theme
from src.ui.tk_runtime import dispatch_on_ui_thread
from src.ui.win32_theme import apply_dark_titlebar, apply_window_icon
from src.utils.cache import scan_orphans, cleanup_orphans
from src.utils.logger import log
from src.utils.thumbnails import (
    THUMB_W,
    THUMB_H,
    create_spinner_frames,
    has_thumbnail_on_disk,
    load_card_thumbnail,
    start_thumbnail_generator,
)

CARD_SLOT_WIDTH = THUMB_W + 26  # 220px thumb + 12px card pad + 4px border + 10px grid pad = 246px
MANAGER_MIN_WIDTH = 820
MANAGER_MIN_HEIGHT = 560
SEARCH_PLACEHOLDER = "Buscar wallpaper..."
SPINNER_INTERVAL_MS = 120
THUMB_POLL_INTERVAL_MS = 400
SEARCH_DEBOUNCE_MS = 140

_active_window: tk.Toplevel | None = None


def _focus_window(win: tk.Toplevel | tk.Tk) -> None:
    """Restores and reliably brings a Tk window to the foreground on Windows."""
    win.deiconify()
    try:
        if win.state() == "iconic":
            win.state("normal")
    except tk.TclError:
        pass
    win.lift()
    win.attributes("-topmost", True)
    win.focus_force()

    def _clear_topmost() -> None:
        try:
            if win.winfo_exists():
                win.attributes("-topmost", False)
        except tk.TclError:
            pass

    win.after(200, _clear_topmost)


def compute_grid_columns(viewport_width: int, card_slot_width: int = CARD_SLOT_WIDTH) -> int:
    """Computes the number of card columns that fit cleanly inside viewport_width."""
    if viewport_width <= 10:
        return 3
    return max(1, viewport_width // max(1, card_slot_width))


def should_trigger_search_redraw(new_term: str, last_term: str) -> bool:
    """Returns True only when the effective search term genuinely changed."""
    return new_term.strip().lower() != last_term.strip().lower()


def should_reflow_grid(
    viewport_width: int,
    last_cols: int,
    card_slot_width: int = CARD_SLOT_WIDTH,
) -> tuple[bool, int]:
    """Determines whether a canvas resize should reflow cards (ignores minimize and unchanged column counts)."""
    if viewport_width <= 10:
        return (False, last_cols)
    new_cols = compute_grid_columns(viewport_width, card_slot_width)
    return (new_cols != last_cols, new_cols)


def truncate_card_title(text: str, max_chars: int = 48) -> str:
    """Truncates long wallpaper titles with an ellipsis so card heights remain uniform."""
    clean = text.strip()
    if len(clean) <= max_chars:
        return clean
    return clean[: max(1, max_chars - 1)].rstrip() + "…"


def effective_search_term(raw_value: str, placeholder_active: bool) -> str:
    """Returns the effective search query, ignoring placeholder text."""
    if placeholder_active:
        return ""
    return raw_value.strip()


def _bind_hover(widget: tk.Widget, normal_bg: str, hover_bg: str) -> None:
    """Applies subtle background hover feedback to a Tkinter button."""
    widget.bind("<Enter>", lambda _e: widget.configure(bg=hover_bg))
    widget.bind("<Leave>", lambda _e: widget.configure(bg=normal_bg))


def open_playlist_manager():
    """
    Requests opening the Tkinter-based playlist management window (or bringing it
    to the front if already open) on the dedicated Tkinter UI thread.
    Safe to call from any thread.
    """
    if not dispatch_on_ui_thread(_open_or_focus_manager):
        log("ERROR: Could not dispatch Playlist Manager to Tkinter UI thread.")


def _open_or_focus_manager(master: tk.Tk) -> None:
    """Creates or focuses the playlist manager Toplevel window on the UI thread."""
    global _active_window
    if _active_window is not None:
        try:
            if _active_window.winfo_exists():
                _focus_window(_active_window)
                return
        except tk.TclError:
            pass
        _active_window = None
        state.is_window_open = False

    state.is_window_open = True
    root: tk.Toplevel | None = None
    try:
        root = _build_manager_window(master)
        _active_window = root
    except Exception as exc:
        log(f"ERROR opening Playlist Manager: {exc}\n{traceback.format_exc()}")
        state.is_window_open = False
        _active_window = None
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


def _build_manager_window(master: tk.Tk) -> tk.Toplevel:
    """Creates the Toplevel window and populates it, destroying it cleanly on any build error."""
    root = tk.Toplevel(master)
    try:
        _populate_manager_window(root)
        return root
    except Exception:
        try:
            root.unbind_all("<MouseWheel>")
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass
        raise


def _populate_manager_window(root: tk.Toplevel) -> None:
    """Populates the playlist management Toplevel window on the UI thread."""
    file_timestamps = scan_wallpapers(WALLPAPER_DIR)
    all_files = list(file_timestamps.keys())

    # Register already-existing disk thumbnails immediately so frame 0 renders without flicker
    existing_thumbs: set[str] = set()
    for name in all_files:
        disk_thumb = has_thumbnail_on_disk(name)
        if disk_thumb is not None:
            existing_thumbs.add(name)
            with state.thumbs_lock:
                state.thumbs_ready[name] = disk_thumb

    new_wallpapers = detect_new_wallpapers(all_files, file_timestamps, existing_thumbs)

    # Trigger background thumbnail capture immediately on open (newest & missing first)
    start_thumbnail_generator()

    current_pl = config.get("current_playlist", "All Wallpapers")
    current_pl_ui = "Todos os Wallpapers" if current_pl == "All Wallpapers" else current_pl

    if current_pl_ui == "Todos os Wallpapers":
        saved_active = config.get("active_wallpapers", [])
    else:
        playlists = config.get("playlists", {})
        saved_active = playlists.get(current_pl_ui, [])

    checks: dict[str, tk.BooleanVar] = {}
    rendered_thumb_cache: dict[tuple[str, str, bool, bool, bool], ImageTk.PhotoImage] = {}
    image_labels: dict[str, tk.Label] = {}
    cards_map: dict[str, tk.Frame] = {}
    card_widgets: dict[str, dict[str, tk.Widget]] = {}
    pending_thumbs: set[str] = set()
    spinner_tk_cache: dict[tuple[bool, bool], list[ImageTk.PhotoImage]] = {}
    spinner_frame_idx = 0

    spinner_timer_id: str | None = None
    thumb_poll_timer_id: str | None = None
    resize_timer_id: str | None = None
    search_debounce_id: str | None = None
    initial_render_id: str | None = None

    def _cancel_timer(timer_id: str | None) -> None:
        if timer_id is not None:
            try:
                root.after_cancel(timer_id)
            except Exception:
                pass

    def on_close():
        global _active_window
        _cancel_timer(initial_render_id)
        _cancel_timer(spinner_timer_id)
        _cancel_timer(thumb_poll_timer_id)
        _cancel_timer(resize_timer_id)
        _cancel_timer(search_debounce_id)
        try:
            root.unbind_all("<MouseWheel>")
        except Exception:
            pass
        rendered_thumb_cache.clear()
        spinner_tk_cache.clear()
        checks.clear()
        cards_map.clear()
        image_labels.clear()
        card_widgets.clear()
        pending_thumbs.clear()
        state.is_window_open = False
        if _active_window is root:
            _active_window = None
        try:
            root.destroy()
        except Exception:
            pass

    root.title("Gerenciador de Playlist de Wallpapers")
    root.geometry("860x720")
    root.minsize(MANAGER_MIN_WIDTH, MANAGER_MIN_HEIGHT)
    root.configure(bg=COLORS["base"])
    root.resizable(True, True)

    configure_ttk_theme(root)
    apply_window_icon(root)
    apply_dark_titlebar(root)

    # Bring to front initially
    _focus_window(root)

    root.protocol("WM_DELETE_WINDOW", on_close)

    for name in all_files:
        checks[name] = tk.BooleanVar(master=root, value=(not saved_active or name in saved_active))

    # --- Search, Filter & Non-Persistent Sort ---
    filter_var = tk.StringVar(master=root, value="all")
    search_var = tk.StringVar(master=root, value=SEARCH_PLACEHOLDER)
    search_placeholder_active = True
    last_applied_search_term = ""

    sort_label_to_key = {label: key for key, label in SORT_OPTIONS}
    sort_labels = [label for _, label in SORT_OPTIONS]
    sort_label_var = tk.StringVar(master=root, value=sort_labels[0])  # Always defaults to "Mais recentes"

    def get_current_sort_mode() -> str:
        return sort_label_to_key.get(sort_label_var.get(), "newest")

    def get_filtered_list() -> list[str]:
        active_map = {n: checks[n].get() for n in all_files if n in checks}
        return filter_and_sort_wallpapers(
            all_files,
            file_timestamps,
            active_map,
            search_term=effective_search_term(search_var.get(), search_placeholder_active),
            filter_mode=filter_var.get(),
            sort_mode=get_current_sort_mode(),
        )

    def get_spinner_tk_frames(is_new: bool, is_playing: bool) -> list[ImageTk.PhotoImage]:
        key = (is_new, is_playing)
        cached = spinner_tk_cache.get(key)
        if cached is not None:
            return cached
        pil_frames = create_spinner_frames(8, is_new=is_new, is_playing=is_playing)
        tk_frames = [ImageTk.PhotoImage(frame, master=root) for frame in pil_frames]
        spinner_tk_cache[key] = tk_frames
        return tk_frames

    def get_cached_card_photo(
        name: str,
        thumb_path: str,
        *,
        is_new: bool,
        is_playing: bool,
        is_inactive: bool,
    ) -> ImageTk.PhotoImage | None:
        cache_key = (name, thumb_path, is_new, is_playing, is_inactive)
        cached = rendered_thumb_cache.get(cache_key)
        if cached is not None:
            return cached
        pil = load_card_thumbnail(
            thumb_path,
            is_new=is_new,
            is_playing=is_playing,
            is_inactive=is_inactive,
        )
        if pil is None:
            return None
        tk_img = ImageTk.PhotoImage(pil, master=root)
        rendered_thumb_cache[cache_key] = tk_img
        return tk_img

    # --- Header with Title, Counter Pill & Quick Actions ---
    header = tk.Frame(root, bg=COLORS["base"])
    header.pack(fill="x", padx=16, pady=(14, 10))

    title_group = tk.Frame(header, bg=COLORS["base"])
    title_group.pack(side="left")

    tk.Label(
        title_group,
        text="Wallpaper Playlist",
        bg=COLORS["base"],
        fg=COLORS["mauve"],
        font=("Segoe UI", 14, "bold"),
    ).pack(side="left", padx=(0, 10))

    counter_var = tk.StringVar(master=root)
    tk.Label(
        title_group,
        textvariable=counter_var,
        bg=COLORS["surface"],
        fg=COLORS["subtext_bright"],
        font=("Segoe UI", 8, "bold"),
        padx=10,
        pady=3,
    ).pack(side="left")

    actions_group = tk.Frame(header, bg=COLORS["base"])
    actions_group.pack(side="right")

    def open_wallpaper_dir():
        try:
            os.startfile(WALLPAPER_DIR)
        except Exception as e:
            log(f"Error opening wallpaper dir: {e}")

    def open_lively():
        open_lively_gui()

    def run_cache_cleanup():
        orphans = scan_orphans()
        n_thumbs = len(orphans["orphan_thumbs"])
        n_frames = len(orphans.get("orphan_frames", []))
        n_cache = len(orphans["orphan_cache"])
        if n_thumbs == 0 and n_frames == 0 and n_cache == 0:
            info_dialog(
                root,
                "Cache Limpo",
                "Nenhum arquivo órfão encontrado. Seu cache, frames e miniaturas estão totalmente sincronizados com os wallpapers.",
            )
            return

        msg = (
            f"Foram encontrados {n_thumbs} miniatura(s), {n_frames} frame(s) estático(s) e "
            f"{n_cache} registro(s) de duração de vídeos que não existem mais na pasta wallpapers.\n\n"
            f"Deseja limpá-los com segurança?"
        )
        if confirm_dialog(root, "Limpeza de Cache Órfão", msg):
            res = cleanup_orphans()
            info_dialog(
                root,
                "Sucesso",
                f"Limpeza concluída!\n\nRemovidas {res['cleaned_thumbs']} miniaturas, "
                f"{res.get('cleaned_frames', 0)} frames e {res['cleaned_cache']} entradas de duração.",
            )

    def reload_wallpapers():
        nonlocal all_files, file_timestamps, new_wallpapers
        file_timestamps = scan_wallpapers(WALLPAPER_DIR)
        all_files = list(file_timestamps.keys())
        valid_set = set(all_files)

        # Prune deleted files & invalidate stale cached photos
        for stale in list(checks.keys()):
            if stale not in valid_set:
                del checks[stale]
                pending_thumbs.discard(stale)
        rendered_thumb_cache.clear()

        refreshed_existing: set[str] = set()
        for n in all_files:
            if n not in checks:
                checks[n] = tk.BooleanVar(master=root, value=True)
            disk_thumb = has_thumbnail_on_disk(n)
            if disk_thumb is not None:
                refreshed_existing.add(n)
                with state.thumbs_lock:
                    state.thumbs_ready[n] = disk_thumb

        detected = detect_new_wallpapers(all_files, file_timestamps, refreshed_existing)
        new_wallpapers = (new_wallpapers & valid_set) | detected

        redraw(force=True)
        update_counter()
        start_thumbnail_generator()
        ensure_spinner_running()
        log(f"Wallpapers reloaded: {len(all_files)} files found.")

    def _make_action_btn(parent_frame, text, command, fg_color, pady: int = 5):
        btn = tk.Button(
            parent_frame,
            text=text,
            command=command,
            bg=COLORS["surface"],
            fg=fg_color,
            activebackground=COLORS["surface_hover"],
            activeforeground=fg_color,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=10,
            pady=pady,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=COLORS["overlay"],
        )
        _bind_hover(btn, COLORS["surface"], COLORS["surface_hover"])
        return btn

    _make_action_btn(actions_group, "Abrir Pasta", open_wallpaper_dir, COLORS["text"]).pack(side="left", padx=(0, 6))
    _make_action_btn(actions_group, "Abrir Lively", open_lively, COLORS["mauve"]).pack(side="left", padx=(0, 6))
    _make_action_btn(actions_group, "Limpar Cache", run_cache_cleanup, COLORS["yellow"]).pack(side="left", padx=(0, 6))
    _make_action_btn(actions_group, "Atualizar", reload_wallpapers, COLORS["subtext_bright"]).pack(side="left")

    # --- Playlist Selector & Actions (fluid width) ---
    playlist_frame = tk.Frame(root, bg=COLORS["base"])
    playlist_frame.pack(fill="x", padx=16, pady=(0, 8))

    tk.Label(
        playlist_frame,
        text="Sublista:",
        bg=COLORS["base"],
        fg=COLORS["subtext_bright"],
        font=("Segoe UI", 9, "bold"),
    ).pack(side="left", padx=(0, 8))

    playlist_names = ["Todos os Wallpapers"] + list(config.get("playlists", {}).keys())
    playlist_var = tk.StringVar(master=root, value=current_pl_ui)

    cb = ttk.Combobox(
        playlist_frame,
        textvariable=playlist_var,
        values=playlist_names,
        state="readonly",
        style="Dark.TCombobox",
        font=("Segoe UI", 10),
        width=1,  # Allows smooth horizontal shrinking and expansion with the window
    )
    cb.pack(side="left", fill="x", expand=True, padx=(0, 8))

    def on_playlist_changed(_e):
        cb.selection_clear()
        selected_pl = playlist_var.get()
        load_playlist_selection(selected_pl, should_redraw=False)
        if selected_pl == "Todos os Wallpapers":
            set_filter("all", force=True)
        else:
            set_filter("active", force=True)

    cb.bind("<<ComboboxSelected>>", on_playlist_changed)

    def create_playlist():
        name = prompt_dialog(root, "Nova Sublista", "Digite o nome da nova sublista:")
        if not name:
            return
        name = name.strip()
        if not name or name == "Todos os Wallpapers":
            return

        playlists = config.get("playlists", {})
        if name in playlists:
            info_dialog(root, "Aviso", f"A sublista '{name}' já existe.")
            return

        playlists[name] = []
        config["playlists"] = playlists
        save_config(config)

        updated_names = ["Todos os Wallpapers"] + list(playlists.keys())
        cb.configure(values=updated_names)
        playlist_var.set(name)
        load_playlist_selection(name, should_redraw=False)
        set_filter("all", force=True)
        log(f"Sublist created empty: {name}")

    def rename_playlist():
        curr_pl = playlist_var.get()
        if curr_pl == "Todos os Wallpapers":
            return

        playlists = config.get("playlists", {})
        if curr_pl not in playlists:
            return

        new_name = prompt_dialog(
            root,
            "Renomear Sublista",
            f"Digite o novo nome para '{curr_pl}':",
            initial_value=curr_pl,
        )
        if not new_name:
            return
        new_name = new_name.strip()
        if not new_name or new_name == curr_pl or new_name == "Todos os Wallpapers":
            return

        if new_name in playlists:
            info_dialog(root, "Erro", f"Já existe uma sublista chamada '{new_name}'.", is_error=True)
            return

        playlists[new_name] = playlists.pop(curr_pl)
        config["playlists"] = playlists
        if config.get("current_playlist") == curr_pl:
            config["current_playlist"] = new_name
        save_config(config)

        updated_names = ["Todos os Wallpapers"] + list(playlists.keys())
        cb.configure(values=updated_names)
        playlist_var.set(new_name)
        load_playlist_selection(new_name)
        log(f"Sublist renamed: '{curr_pl}' para '{new_name}'")

    def delete_playlist():
        curr_pl = playlist_var.get()
        if curr_pl == "Todos os Wallpapers":
            return

        if not confirm_dialog(
            root,
            "Confirmar Exclusão",
            f"Tem certeza que deseja excluir a sublista '{curr_pl}'?",
            is_destructive=True,
        ):
            return

        playlists = config.get("playlists", {})
        if curr_pl in playlists:
            del playlists[curr_pl]
            config["playlists"] = playlists
            if config.get("current_playlist") == curr_pl:
                config["current_playlist"] = "All Wallpapers"
            save_config(config)

            updated_names = ["Todos os Wallpapers"] + list(playlists.keys())
            cb.configure(values=updated_names)
            playlist_var.set("Todos os Wallpapers")
            load_playlist_selection("Todos os Wallpapers")
            log(f"Sublist deleted: {curr_pl}")

    _make_action_btn(playlist_frame, "+ Nova", create_playlist, COLORS["green"]).pack(side="left", padx=(0, 6))
    _make_action_btn(playlist_frame, "Renomear", rename_playlist, COLORS["yellow"]).pack(side="left", padx=(0, 6))
    _make_action_btn(playlist_frame, "Excluir", delete_playlist, COLORS["red"]).pack(side="left")

    # --- Toolbar: Search (fluid width) + Non-Persistent Sort + Filter Pills ---
    toolbar = tk.Frame(root, bg=COLORS["base"])
    toolbar.pack(fill="x", padx=16, pady=(0, 8))

    search_wrap = tk.Frame(
        toolbar,
        bg=COLORS["surface"],
        highlightthickness=1,
        highlightbackground=COLORS["overlay"],
    )
    search_wrap.pack(side="left", fill="x", expand=True, padx=(0, 10))

    tk.Label(
        search_wrap,
        text="🔍",
        bg=COLORS["surface"],
        fg=COLORS["muted"],
        font=("Segoe UI", 10),
        padx=7,
    ).pack(side="left")

    search_entry = tk.Entry(
        search_wrap,
        textvariable=search_var,
        bg=COLORS["surface"],
        fg=COLORS["muted"],
        insertbackground=COLORS["text"],
        relief="flat",
        font=("Segoe UI", 10),
        bd=5,
        width=1,  # Allows smooth horizontal shrinking and expansion with the window
    )
    search_entry.pack(side="left", fill="x", expand=True)

    def clear_search():
        nonlocal search_placeholder_active, last_applied_search_term
        _cancel_timer(search_debounce_id)
        search_placeholder_active = False
        search_var.set("")
        search_entry.configure(fg=COLORS["text"])
        search_entry.focus_set()
        clear_btn.pack_forget()
        if should_trigger_search_redraw("", last_applied_search_term):
            last_applied_search_term = ""
            redraw()
            canvas.yview_moveto(0.0)

    clear_btn = tk.Button(
        search_wrap,
        text="✕",
        command=clear_search,
        bg=COLORS["surface"],
        fg=COLORS["subtext"],
        activebackground=COLORS["surface_hover"],
        activeforeground=COLORS["text"],
        relief="flat",
        font=("Segoe UI", 8, "bold"),
        padx=7,
        cursor="hand2",
    )

    def on_search_focus_in(_e):
        nonlocal search_placeholder_active
        search_wrap.configure(highlightbackground=COLORS["mauve"])
        if search_placeholder_active:
            search_placeholder_active = False
            search_var.set("")
            search_entry.configure(fg=COLORS["text"])

    def on_search_focus_out(_e):
        nonlocal search_placeholder_active
        search_wrap.configure(highlightbackground=COLORS["overlay"])
        if not search_var.get().strip():
            search_placeholder_active = True
            search_var.set(SEARCH_PLACEHOLDER)
            search_entry.configure(fg=COLORS["muted"])
            clear_btn.pack_forget()

    search_entry.bind("<FocusIn>", on_search_focus_in)
    search_entry.bind("<FocusOut>", on_search_focus_out)

    # Sort selector (non-persistent)
    sort_frame = tk.Frame(toolbar, bg=COLORS["base"])
    sort_frame.pack(side="left", padx=(0, 10))

    tk.Label(
        sort_frame,
        text="Ordem:",
        bg=COLORS["base"],
        fg=COLORS["subtext"],
        font=("Segoe UI", 9, "bold"),
    ).pack(side="left", padx=(0, 6))

    sort_cb = ttk.Combobox(
        sort_frame,
        textvariable=sort_label_var,
        values=sort_labels,
        state="readonly",
        style="Dark.TCombobox",
        font=("Segoe UI", 9),
        width=14,
    )
    sort_cb.pack(side="left")

    def on_sort_changed(_e):
        sort_cb.selection_clear()
        redraw()
        canvas.yview_moveto(0.0)

    sort_cb.bind("<<ComboboxSelected>>", on_sort_changed)

    # Segmented filter toggles
    filter_frame = tk.Frame(
        toolbar,
        bg=COLORS["mantle"],
        padx=3,
        pady=3,
        highlightthickness=1,
        highlightbackground=COLORS["border_subtle"],
    )
    filter_frame.pack(side="left")

    btn_refs: dict[str, tk.Button] = {}

    def set_filter(f: str, force: bool = False):
        prev = filter_var.get()
        filter_var.set(f)
        for k, b in btn_refs.items():
            active = (k == f)
            b.configure(
                bg=COLORS["mauve"] if active else COLORS["mantle"],
                fg=COLORS["crust"] if active else COLORS["subtext_bright"],
            )
        if force or prev != f:
            redraw(force=force)
            canvas.yview_moveto(0.0)

    for label, key in [("Todos", "all"), ("Ativos", "active"), ("Inativos", "inactive")]:
        is_default = (key == "all")
        b = tk.Button(
            filter_frame,
            text=label,
            bg=COLORS["mauve"] if is_default else COLORS["mantle"],
            fg=COLORS["crust"] if is_default else COLORS["subtext_bright"],
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=10,
            pady=4,
            cursor="hand2",
            activebackground=COLORS["overlay"],
            activeforeground=COLORS["text"],
            command=lambda k=key: set_filter(k),
        )
        b.pack(side="left", padx=1)
        btn_refs[key] = b

    # --- Scrollable Card Grid ---
    container = tk.Frame(
        root,
        bg=COLORS["mantle"],
        highlightthickness=1,
        highlightbackground=COLORS["border_subtle"],
    )
    container.pack(fill="both", expand=True, padx=16, pady=(2, 8))

    canvas = tk.Canvas(container, bg=COLORS["mantle"], highlightthickness=0)
    sb = ttk.Scrollbar(container, orient="vertical", command=canvas.yview, style="Dark.Vertical.TScrollbar")
    grid_frame = tk.Frame(canvas, bg=COLORS["mantle"], padx=6, pady=6)

    current_displayed_list: list[str] = []
    last_canvas_width = 0
    last_grid_cols = 3
    max_configured_cols = 0

    def configure_grid_columns(cols: int) -> None:
        """Distributes card columns evenly across the full canvas width."""
        nonlocal max_configured_cols
        for c in range(cols):
            grid_frame.grid_columnconfigure(c, weight=1, uniform="card_col")
        for c in range(cols, max_configured_cols):
            grid_frame.grid_columnconfigure(c, weight=0, uniform="")
        max_configured_cols = max(max_configured_cols, cols)

    grid_frame.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    cw = canvas.create_window((0, 0), window=grid_frame, anchor="nw")
    canvas.configure(yscrollcommand=sb.set)
    canvas.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y", padx=(0, 2), pady=2)

    saved_top_item: str | None = None

    def on_canvas_configure(e):
        nonlocal resize_timer_id, saved_top_item, last_canvas_width, last_grid_cols
        if e.width <= 10:
            # Ignore minimized/unmapped configure events
            return

        if e.width != last_canvas_width:
            last_canvas_width = e.width
            canvas.itemconfig(cw, width=e.width)

        usable_w = max(1, e.width - 12)
        needs_reflow, target_cols = should_reflow_grid(usable_w, last_grid_cols)
        if not needs_reflow:
            return

        if saved_top_item is None:
            top_y = canvas.canvasy(0)
            for name in current_displayed_list:
                card = cards_map.get(name)
                if card and card.winfo_exists():
                    if card.winfo_y() + card.winfo_height() >= top_y:
                        saved_top_item = name
                        break

        _cancel_timer(resize_timer_id)

        def apply_layout(cols_to_apply: int = target_cols):
            nonlocal saved_top_item, resize_timer_id, last_grid_cols
            resize_timer_id = None
            if not root.winfo_exists():
                return

            last_grid_cols = cols_to_apply
            configure_grid_columns(cols_to_apply)
            for idx, name in enumerate(current_displayed_list):
                if name in cards_map and cards_map[name].winfo_exists():
                    row, col = divmod(idx, cols_to_apply)
                    cards_map[name].grid(row=row, column=col, padx=5, pady=5, sticky="n")

            root.update_idletasks()
            bbox = canvas.bbox("all")
            if bbox:
                canvas.configure(scrollregion=bbox)
                total_h = bbox[3] - bbox[1]
                viewport_h = canvas.winfo_height()

                if total_h <= viewport_h:
                    canvas.yview_moveto(0.0)
                elif saved_top_item and saved_top_item in cards_map and cards_map[saved_top_item].winfo_exists():
                    new_y = cards_map[saved_top_item].winfo_y()
                    canvas.yview_moveto(max(0.0, min(1.0, (new_y - 6) / max(1, total_h))))
                else:
                    y_first, y_last = canvas.yview()
                    if y_last > 1.0 or y_first > 0.95:
                        canvas.yview_moveto(0.0)

            saved_top_item = None

        resize_timer_id = root.after(90, apply_layout)

    canvas.bind("<Configure>", on_canvas_configure)

    def on_mouse_wheel(event):
        if not canvas.winfo_exists():
            return
        if isinstance(event.widget, tk.Listbox):
            return
        canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    root.bind_all("<MouseWheel>", on_mouse_wheel)

    def update_counter():
        n_at = sum(v.get() for v in checks.values())
        counter_var.set(f"{n_at} de {len(checks)} ativos")

    def get_border_color(name: str) -> str:
        is_playing = (name == state.current_video)
        is_checked = checks[name].get()
        if is_playing:
            return COLORS["green"]
        if is_checked:
            return COLORS["mauve"]
        return COLORS["border_subtle"]

    def get_card_bg(name: str) -> str:
        is_playing = (name == state.current_video)
        is_checked = checks[name].get()
        if is_playing or is_checked:
            return COLORS["base"]
        return COLORS["card_inactive"]

    def resolve_ready_thumb_path(name: str) -> str | None:
        with state.thumbs_lock:
            tp = state.thumbs_ready.get(name)
        if tp and os.path.exists(tp):
            return tp
        disk_tp = has_thumbnail_on_disk(name)
        if disk_tp is not None:
            with state.thumbs_lock:
                state.thumbs_ready[name] = disk_tp
            return disk_tp
        return None

    def refresh_card_visuals(name: str) -> None:
        """Updates border, card background, title contrast, check label, and thumbnail dimming in place."""
        widgets = card_widgets.get(name)
        if not widgets:
            return
        card = widgets["card"]
        if not card.winfo_exists():
            return

        is_playing = (name == state.current_video)
        is_checked = checks[name].get()
        is_inactive = not is_checked
        card_bg = get_card_bg(name)

        card.configure(bg=card_bg, highlightbackground=get_border_color(name))
        widgets["img_lbl"].configure(bg=card_bg)
        widgets["title_lbl"].configure(
            bg=card_bg,
            fg=COLORS["text"] if (is_checked or is_playing) else COLORS["subtext"],
        )
        widgets["bottom"].configure(bg=card_bg)
        widgets["chk"].configure(
            bg=card_bg,
            activebackground=card_bg,
            fg=COLORS["mauve"] if is_checked else COLORS["muted"],
            text="Ativo" if is_checked else "Inativo",
        )

        if name not in pending_thumbs:
            tp = resolve_ready_thumb_path(name)
            if tp:
                tk_img = get_cached_card_photo(
                    name,
                    tp,
                    is_new=(name in new_wallpapers),
                    is_playing=is_playing,
                    is_inactive=is_inactive,
                )
                if tk_img is not None:
                    widgets["img_lbl"].configure(image=tk_img)

    def load_playlist_selection(playlist_name: str, should_redraw: bool = True):
        if playlist_name == "Todos os Wallpapers":
            active_list = config.get("active_wallpapers", [])
        else:
            playlists = config.get("playlists", {})
            active_list = playlists.get(playlist_name, [])

        for name in all_files:
            if playlist_name == "Todos os Wallpapers" and not active_list:
                checks[name].set(True)
            else:
                checks[name].set(name in active_list)

        if should_redraw:
            redraw(force=True)
        else:
            update_counter()

    def ensure_spinner_running() -> None:
        nonlocal spinner_timer_id
        if spinner_timer_id is None and pending_thumbs and root.winfo_exists():
            spinner_timer_id = root.after(SPINNER_INTERVAL_MS, animate_spinners)

    def create_cards(list_to_show: list[str], force: bool = False):
        nonlocal current_displayed_list, last_grid_cols
        if not force and list_to_show == current_displayed_list and (cards_map or not list_to_show):
            update_counter()
            return

        current_displayed_list = list_to_show

        for w in grid_frame.winfo_children():
            w.destroy()
        cards_map.clear()
        image_labels.clear()
        card_widgets.clear()
        pending_thumbs.clear()

        if not list_to_show:
            configure_grid_columns(1)
            empty_msg = (
                "Nenhum wallpaper encontrado na pasta wallpapers."
                if not all_files
                else "Nenhum wallpaper encontrado com os filtros atuais."
            )
            tk.Label(
                grid_frame,
                text=empty_msg,
                bg=COLORS["mantle"],
                fg=COLORS["subtext"],
                font=("Segoe UI", 10),
                pady=48,
                padx=24,
            ).grid(row=0, column=0, sticky="nsew")
            update_counter()
            return

        usable_w = max(1, canvas.winfo_width() - 12)
        cols = compute_grid_columns(usable_w)
        last_grid_cols = cols
        configure_grid_columns(cols)

        for idx, name in enumerate(list_to_show):
            row, col = divmod(idx, cols)
            var = checks[name]
            is_playing = (name == state.current_video)
            is_new = (name in new_wallpapers)
            is_checked = var.get()
            is_inactive = not is_checked
            card_bg = get_card_bg(name)

            card = tk.Frame(
                grid_frame,
                bg=card_bg,
                padx=6,
                pady=6,
                highlightthickness=2,
                highlightbackground=get_border_color(name),
            )
            card.grid(row=row, column=col, padx=5, pady=5, sticky="n")
            cards_map[name] = card

            tp = resolve_ready_thumb_path(name)
            tk_img = (
                get_cached_card_photo(
                    name,
                    tp,
                    is_new=is_new,
                    is_playing=is_playing,
                    is_inactive=is_inactive,
                )
                if tp
                else None
            )

            if tk_img is None:
                spinner_frames = get_spinner_tk_frames(is_new=is_new, is_playing=is_playing)
                tk_img = spinner_frames[spinner_frame_idx % len(spinner_frames)]
                pending_thumbs.add(name)

            lbl = tk.Label(card, image=tk_img, bg=card_bg, cursor="hand2", bd=0)
            lbl.pack()
            image_labels[name] = lbl

            def _toggle(_e=None, n=name):
                checks[n].set(not checks[n].get())
                refresh_card_visuals(n)
                update_counter()

            lbl.bind("<Button-1>", _toggle)

            display_title = truncate_card_title(clean_name(name), max_chars=44)
            title_lbl = tk.Label(
                card,
                text=display_title,
                bg=card_bg,
                fg=COLORS["text"] if (is_checked or is_playing) else COLORS["subtext"],
                font=("Segoe UI", 9, "bold"),
                wraplength=THUMB_W - 4,
                justify="left",
                anchor="nw",
                height=2,
            )
            title_lbl.pack(fill="x", pady=(6, 4))
            title_lbl.bind("<Button-1>", _toggle)

            bottom = tk.Frame(card, bg=card_bg)
            bottom.pack(fill="x")

            chk = tk.Checkbutton(
                bottom,
                variable=var,
                bg=card_bg,
                activebackground=card_bg,
                selectcolor=COLORS["surface"],
                fg=COLORS["mauve"] if is_checked else COLORS["muted"],
                activeforeground=COLORS["mauve"],
                text="Ativo" if is_checked else "Inativo",
                font=("Segoe UI", 8, "bold"),
                cursor="hand2",
                command=lambda n=name: (refresh_card_visuals(n), update_counter()),
            )
            chk.pack(side="left")

            def play_now(n=name):
                state.next_video_request = os.path.join(WALLPAPER_DIR, n)
                state.play_specific_event.set()
                state.skip_event.set()
                log(f"Manual play requested: {n}")

            play_btn = tk.Button(
                bottom,
                text="▶ Tocar",
                command=play_now,
                bg=COLORS["surface"],
                fg=COLORS["mauve"],
                activebackground=COLORS["surface_hover"],
                activeforeground=COLORS["mauve2"],
                relief="flat",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=2,
                cursor="hand2",
            )
            play_btn.pack(side="right")
            _bind_hover(play_btn, COLORS["surface"], COLORS["surface_hover"])

            card_widgets[name] = {
                "card": card,
                "img_lbl": lbl,
                "title_lbl": title_lbl,
                "bottom": bottom,
                "chk": chk,
            }

        update_counter()
        ensure_spinner_running()

    def redraw(force: bool = False):
        if not search_placeholder_active and search_var.get().strip():
            clear_btn.pack(side="right")
        else:
            clear_btn.pack_forget()
        create_cards(get_filtered_list(), force=force)

    def on_search_var_change(*_):
        nonlocal search_debounce_id, last_applied_search_term
        new_term = effective_search_term(search_var.get(), search_placeholder_active)
        if new_term:
            clear_btn.pack(side="right")
        else:
            clear_btn.pack_forget()

        if not should_trigger_search_redraw(new_term, last_applied_search_term):
            return

        _cancel_timer(search_debounce_id)

        def apply_search():
            nonlocal search_debounce_id, last_applied_search_term
            search_debounce_id = None
            if not root.winfo_exists():
                return
            term_now = effective_search_term(search_var.get(), search_placeholder_active)
            if not should_trigger_search_redraw(term_now, last_applied_search_term):
                return
            last_applied_search_term = term_now
            redraw()
            canvas.yview_moveto(0.0)

        search_debounce_id = root.after(SEARCH_DEBOUNCE_MS, apply_search)

    search_var.trace_add("write", on_search_var_change)

    # Defer initial card grid population slightly so the window paints immediately
    def _initial_render():
        nonlocal initial_render_id
        initial_render_id = None
        if not root.winfo_exists():
            return
        create_cards(get_filtered_list(), force=True)

    initial_render_id = root.after(10, _initial_render)

    def animate_spinners():
        nonlocal spinner_frame_idx, spinner_timer_id
        spinner_timer_id = None
        if not root.winfo_exists() or not pending_thumbs:
            return

        spinner_frame_idx += 1
        for name in list(pending_thumbs):
            lbl = image_labels.get(name)
            if lbl is None or not lbl.winfo_exists():
                pending_thumbs.discard(name)
                continue
            frames = get_spinner_tk_frames(
                is_new=(name in new_wallpapers),
                is_playing=(name == state.current_video),
            )
            lbl.configure(image=frames[spinner_frame_idx % len(frames)])

        if pending_thumbs and root.winfo_exists():
            spinner_timer_id = root.after(SPINNER_INTERVAL_MS, animate_spinners)

    def check_new_thumbs():
        nonlocal thumb_poll_timer_id
        thumb_poll_timer_id = None
        if not root.winfo_exists():
            return

        if pending_thumbs:
            for name in list(pending_thumbs):
                tp = resolve_ready_thumb_path(name)
                if not tp:
                    continue
                lbl = image_labels.get(name)
                if lbl is None or not lbl.winfo_exists():
                    pending_thumbs.discard(name)
                    continue
                is_playing = (name == state.current_video)
                is_inactive = not checks[name].get()
                tk_img = get_cached_card_photo(
                    name,
                    tp,
                    is_new=(name in new_wallpapers),
                    is_playing=is_playing,
                    is_inactive=is_inactive,
                )
                if tk_img is not None:
                    lbl.configure(image=tk_img)
                    pending_thumbs.discard(name)

        if root.winfo_exists():
            thumb_poll_timer_id = root.after(THUMB_POLL_INTERVAL_MS, check_new_thumbs)

    thumb_poll_timer_id = root.after(THUMB_POLL_INTERVAL_MS, check_new_thumbs)
    ensure_spinner_running()

    def select_all():
        visible = get_filtered_list()
        for n in visible:
            checks[n].set(True)
        if filter_var.get() == "all":
            for n in visible:
                refresh_card_visuals(n)
            update_counter()
        else:
            redraw(force=True)

    def deselect_all():
        visible = get_filtered_list()
        for n in visible:
            checks[n].set(False)
        if filter_var.get() == "all":
            for n in visible:
                refresh_card_visuals(n)
            update_counter()
        else:
            redraw(force=True)

    def save_and_close():
        selected = [n for n, v in checks.items() if v.get()]
        curr_pl = playlist_var.get()
        target_pl_key = "All Wallpapers" if curr_pl == "Todos os Wallpapers" else curr_pl

        prev_pl = config.get("current_playlist", "All Wallpapers")
        if target_pl_key == "All Wallpapers":
            prev_selected = set(config.get("active_wallpapers", []) or all_files)
            new_selected = set(selected)
            changed = (prev_pl != target_pl_key or prev_selected != new_selected)
            config["active_wallpapers"] = [] if len(selected) == len(all_files) else selected
            config["current_playlist"] = "All Wallpapers"
        else:
            if "playlists" not in config:
                config["playlists"] = {}
            prev_selected = set(config.get("playlists", {}).get(curr_pl, []))
            new_selected = set(selected)
            changed = (prev_pl != target_pl_key or prev_selected != new_selected)
            config["playlists"][curr_pl] = selected
            config["current_playlist"] = curr_pl

        save_config(config)
        log(f"Selection saved for '{curr_pl}': {len(selected)} active")
        if changed:
            state.playlist_needs_reload = True
            state.skip_event.set()
        on_close()

    # --- Footer: Batch Actions Left + Primary Save CTA Right ---
    footer = tk.Frame(root, bg=COLORS["base"])
    footer.pack(fill="x", padx=16, pady=(2, 14))

    batch_frame = tk.Frame(footer, bg=COLORS["base"])
    batch_frame.pack(side="left")

    btn_sel_all = _make_action_btn(batch_frame, "✓ Selecionar todos", select_all, COLORS["subtext_bright"])
    btn_sel_all.pack(side="left", padx=(0, 6))

    btn_desel_all = _make_action_btn(batch_frame, "✗ Desmarcar todos", deselect_all, COLORS["subtext_bright"])
    btn_desel_all.pack(side="left")

    btn_save = tk.Button(
        footer,
        text="✔  Salvar e Fechar",
        command=save_and_close,
        bg=COLORS["mauve"],
        fg=COLORS["crust"],
        activebackground=COLORS["mauve2"],
        activeforeground=COLORS["crust"],
        relief="flat",
        font=("Segoe UI", 10, "bold"),
        padx=22,
        pady=7,
        cursor="hand2",
    )
    btn_save.pack(side="right")
    _bind_hover(btn_save, COLORS["mauve"], COLORS["mauve2"])
