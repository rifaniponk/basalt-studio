"""Basalt Studio — Native Windows Desktop Launcher (Edge WebView2 + FastAPI)."""
from __future__ import annotations

import argparse
import ctypes
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

if getattr(sys, "frozen", False):
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    APP_ROOT = Path(sys.executable).resolve().parent
else:
    BUNDLE_ROOT = Path(__file__).resolve().parent
    APP_ROOT = BUNDLE_ROOT

DATA_DIR = APP_ROOT / "data"
APP_LOG_PATH = DATA_DIR / "app.log"


def _ensure_streams() -> None:
    """Under pythonw.exe on Windows, sys.stdout and sys.stderr are None.
    Redirect them to data/app.log so uvicorn/logging never fail on isatty()."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        log_file = open(APP_LOG_PATH, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file


def _show_error_box(title: str, message: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
        except Exception:
            pass


def _pick_free_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return 8765


def _start_server(app_obj, port: int):
    import uvicorn

    config = uvicorn.Config(
        app_obj,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        log_config=None,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    err_holder: list[BaseException] = []

    def _run() -> None:
        try:
            server.run()
        except BaseException as exc:
            err_holder.append(exc)

    t = threading.Thread(target=_run, daemon=True)
    t.start()

    deadline = time.time() + 10.0
    while time.time() < deadline:
        if err_holder:
            raise err_holder[0]
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError(f"Local UI server failed to start on 127.0.0.1:{port}")


def main() -> None:
    _ensure_streams()
    os.chdir(APP_ROOT)
    if str(APP_ROOT) not in sys.path:
        sys.path.insert(0, str(APP_ROOT))

    from backend.api import app, basalt, settings_store

    parser = argparse.ArgumentParser(description="Basalt Studio Desktop App")
    parser.add_argument("--port", type=int, default=8765, help="Local UI server port")
    parser.add_argument("--browser", action="store_true", help="Open in default web browser instead of native window")
    parser.add_argument("--headless", action="store_true", help="Run server only (no window)")
    args = parser.parse_args()

    port = _pick_free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    server = _start_server(app, port)

    if args.headless:
        print(f"Basalt Studio server running at {url}", flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    elif args.browser:
        print(f"Basalt Studio running at {url}", flush=True)
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    else:
        import webview

        if os.name == "nt":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BasaltStudio.DesktopApp")
            except Exception:
                pass

        icon_path = BUNDLE_ROOT / "assets" / "basalt-studio.ico"
        window = webview.create_window(
            "Basalt Studio",
            url=url,
            width=1440,
            height=900,
            min_size=(960, 620),
            background_color="#0c0d11",
            text_select=True,
        )

        def on_closing():
            s = settings_store.get()
            if s.get("stop_basalt_on_exit", True) and basalt.is_managed_running():
                basalt.stop()

        window.events.closing += on_closing
        webview.start(
            gui="edgechromium",
            debug=False,
            icon=str(icon_path) if icon_path.is_file() else None,
        )

    s = settings_store.get()
    if s.get("stop_basalt_on_exit", True) and basalt.is_managed_running():
        basalt.stop()
    server.should_exit = True


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _ensure_streams()
        tb = traceback.format_exc()
        try:
            with open(APP_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"\n=== Startup Error ({time.strftime('%Y-%m-%d %H:%M:%S')}) ===\n{tb}\n")
        except Exception:
            pass
        _show_error_box("Basalt Studio Failed to Start", f"{tb}\n\nLog saved to: {APP_LOG_PATH}")
        sys.exit(1)
