import gc
import queue
import threading
import tkinter as tk
import traceback
from typing import Callable

from src import state
from src.utils.logger import log

_POLL_INTERVAL_MS = 50
_SHUTDOWN_SENTINEL = object()

_runtime_lock = threading.Lock()
_ui_thread: threading.Thread | None = None
_ui_thread_id: int | None = None
_ui_ready = threading.Event()
_ui_init_failed = False
_task_queue: queue.Queue[Callable[[tk.Tk], None] | object] = queue.Queue()


def _drain_pending_tasks() -> None:
    """Discards any remaining items in the task queue."""
    while True:
        try:
            _task_queue.get_nowait()
        except queue.Empty:
            break


def _shutdown_root(root: tk.Tk) -> None:
    """Destroys child toplevels (unblocking modal wait_window calls) and exits mainloop."""
    try:
        for child in list(root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
    except Exception:
        pass
    try:
        root.quit()
    except Exception:
        pass


def _ui_thread_main() -> None:
    """Runs the single persistent Tk interpreter loop dedicated to all UI operations."""
    global _ui_thread, _ui_thread_id, _ui_init_failed

    root: tk.Tk | None = None
    try:
        root = tk.Tk()
        root.withdraw()
    except Exception as exc:
        log(f"ERROR initializing Tkinter UI runtime: {exc}\n{traceback.format_exc()}")
        with _runtime_lock:
            _ui_init_failed = True
            _ui_thread = None
            _ui_thread_id = None
        _ui_ready.set()
        return

    with _runtime_lock:
        _ui_thread_id = threading.get_ident()
        _ui_init_failed = False
    _ui_ready.set()

    def _drain_queue() -> None:
        if state.stop_event.is_set():
            _shutdown_root(root)
            return

        while True:
            try:
                task = _task_queue.get_nowait()
            except queue.Empty:
                break

            if task is _SHUTDOWN_SENTINEL:
                _shutdown_root(root)
                return

            if callable(task):
                try:
                    task(root)
                except Exception as exc:
                    log(f"ERROR in Tkinter UI task: {exc}\n{traceback.format_exc()}")

        try:
            if root.winfo_exists():
                root.after(_POLL_INTERVAL_MS, _drain_queue)
        except tk.TclError:
            pass

    try:
        root.after(_POLL_INTERVAL_MS, _drain_queue)
        root.mainloop()
    finally:
        try:
            root.destroy()
        except Exception:
            pass
        root = None
        gc.collect()
        with _runtime_lock:
            _drain_pending_tasks()
            _ui_thread = None
            _ui_thread_id = None
            _ui_ready.clear()


def _ensure_ui_thread() -> bool:
    """Starts the persistent Tkinter UI thread on demand if it is not already running."""
    global _ui_thread, _ui_init_failed

    if state.stop_event.is_set():
        return False

    with _runtime_lock:
        if state.stop_event.is_set():
            return False
        if _ui_thread is None or not _ui_thread.is_alive():
            _drain_pending_tasks()
            _ui_ready.clear()
            _ui_init_failed = False
            _ui_thread = threading.Thread(
                target=_ui_thread_main,
                daemon=True,
                name="TkinterUIRuntime",
            )
            _ui_thread.start()

    _ui_ready.wait(timeout=5.0)
    with _runtime_lock:
        return (
            not state.stop_event.is_set()
            and not _ui_init_failed
            and _ui_thread is not None
            and _ui_thread.is_alive()
        )


def is_ui_thread() -> bool:
    """Returns True when called from the dedicated Tkinter UI thread."""
    with _runtime_lock:
        return _ui_thread_id is not None and threading.get_ident() == _ui_thread_id


def dispatch_on_ui_thread(callback: Callable[[tk.Tk], None]) -> bool:
    """
    Schedules `callback(root)` to execute on the dedicated Tkinter UI thread.
    Returns True if the task was queued, or False if the UI runtime could not be started.
    """
    if not _ensure_ui_thread():
        return False
    _task_queue.put(callback)
    return True


def shutdown_tk_runtime(timeout: float = 2.0) -> None:
    """Signals the dedicated Tkinter UI thread to exit cleanly and waits up to `timeout` seconds."""
    with _runtime_lock:
        thread = _ui_thread

    if thread is None or not thread.is_alive():
        with _runtime_lock:
            _drain_pending_tasks()
        return

    _task_queue.put(_SHUTDOWN_SENTINEL)
    if threading.get_ident() != thread.ident:
        thread.join(timeout=timeout)
