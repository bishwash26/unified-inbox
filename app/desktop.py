"""Desktop launcher: runs the app on this computer and opens it in a window.

- Data (SQLite database, settings, log) lives in the user's app-data folder.
- The server listens on 127.0.0.1 only, on port 8765 or a free one if that's taken.
- Each run makes a random launch token and session secret. The window opens /desktop/start with the token,
  which signs the local user in; there is no password because whoever runs the app owns its data.
- The window is a native web view (pywebview). Where none is available (some Linux setups), or with
  --browser, the app opens in the default browser instead and runs until you press Quit.
"""
from __future__ import annotations

import logging
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

APP_NAME = "Unified Inbox"
PREFERRED_PORT = 8765


def data_dir() -> Path:
    override = os.getenv("UNIFIED_INBOX_DATA_DIR")
    if override:
        return Path(override)
    import platformdirs
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False, roaming=True))


def pick_port(preferred: int = PREFERRED_PORT) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return s.getsockname()[1]
    raise RuntimeError("No free port on 127.0.0.1")


def configure_environment(folder: Path, port: int) -> str:
    """Set the variables the app reads at start-up. Returns this run's launch token."""
    folder.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    db_path = (folder / "inbox.db").as_posix()
    os.environ.update({
        "APP_ENV": "desktop",
        "AUTH_MODE": "desktop",
        "DATA_DIR": str(folder),
        "DATABASE_URL": f"sqlite:///{db_path}",
        "DESKTOP_LAUNCH_TOKEN": token,
        "SESSION_SECRET": secrets.token_urlsafe(48),
        "PUBLIC_BASE_URL": f"http://127.0.0.1:{port}",
    })
    # keys from the shell must not override the one chosen in the app
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "AGENT_PROVIDER", "AGENT_MODEL"):
        os.environ.pop(var, None)
    return token


def _redirect_output(folder: Path) -> None:
    """Windowed builds have no console (sys.stdout is None), which breaks logging. Write to a log file instead."""
    if sys.stdout is None or sys.stderr is None:
        log = open(folder / "app.log", "a", buffering=1, encoding="utf-8")  # noqa: SIM115 - lives for the process
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def _open_window(url: str) -> bool:
    """Show the app in a native window. Returns False if no window toolkit is available."""
    if sys.platform.startswith("linux"):
        import importlib.util
        if not any(importlib.util.find_spec(m) for m in ("gi", "PyQt6", "PyQt5", "PySide6")):
            return False  # no GTK or Qt bindings: use the browser without the noisy import errors
    try:
        import webview
    except Exception:  # noqa: BLE001
        return False
    try:
        webview.create_window(APP_NAME, url, width=1240, height=820, min_size=(820, 560))
        webview.start()
        return True
    except Exception as e:  # noqa: BLE001 - e.g. no GTK/Qt on Linux
        logging.getLogger("desktop").warning("No native window (%s); opening the browser instead", e)
        return False


def run(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    _redirect_output(folder)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    port = pick_port()
    token = configure_environment(folder, port)

    import uvicorn
    from app.config import reset_settings
    from app.db import reset_engine
    reset_settings()
    reset_engine()
    from app.main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(300):
        if server.started or not thread.is_alive():
            break
        time.sleep(0.05)
    if not server.started:
        raise SystemExit("Unified Inbox couldn't start its local server. See app.log in " + str(folder))

    url = f"http://127.0.0.1:{port}/desktop/start?token={token}"
    if "--browser" in argv or os.getenv("UNIFIED_INBOX_BROWSER") or not _open_window(url):
        if "--no-open" in argv:
            print(f"{APP_NAME} is running. Open this address on this computer: {url}", flush=True)
        else:
            print(f"{APP_NAME} is running at http://127.0.0.1:{port} (press Quit in the app, or Ctrl+C here, to stop)",
                  flush=True)
            webbrowser.open(url)
        try:
            while thread.is_alive():
                thread.join(0.5)
        except KeyboardInterrupt:
            pass
    server.should_exit = True
    thread.join(5)


if __name__ == "__main__":
    run()
