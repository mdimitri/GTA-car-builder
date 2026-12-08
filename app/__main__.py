"""Launcher:  python -m app [--no-browser] [--fake-engine]"""
import argparse
import faulthandler
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

from . import APP_ID, logs
from .config import SETTINGS_PATH, cache_env, data_dir, load_settings


def running_instance(url):
    try:
        with urllib.request.urlopen(url + "api/health", timeout=2) as response:
            return json.load(response).get("app") == APP_ID
    except (OSError, ValueError):
        return False


def port_free(port):
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def lock_data_folder(folder):
    """Only one server may own a data folder, or two could use the GPU at once."""
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(folder / "app.lock", "a+")
    if os.name == "nt":
        import msvcrt
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            sys.exit(f"Another Vehicle Builder is already using {folder}.")
    return handle


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--fake-engine", action="store_true", help="make boxes instead of using the GPU (for testing)")
    ap.add_argument("--settings", default=str(SETTINGS_PATH))
    args = ap.parse_args()

    print("Starting Vehicle Builder...", flush=True)
    # If startup ever stalls, say where instead of sitting silently.
    faulthandler.dump_traceback_later(60)
    os.environ.update(cache_env())
    log_path = logs.setup()
    logs.catch_crashes()
    print(f"Logs: {log_path.parent}", flush=True)
    logs.log.info("launcher started with %s", sys.argv[1:])
    settings = load_settings(args.settings)
    url = f"http://127.0.0.1:{settings['port']}/"
    if not port_free(settings["port"]):
        if running_instance(url):
            print(f"Already running at {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return
        logs.log.error("port %s is used by another program", settings["port"])
        sys.exit(f"Port {settings['port']} is used by another program. Change \"port\" in {args.settings}.")
    lock = lock_data_folder(data_dir(settings))
    print("Loading libraries...", flush=True)

    import uvicorn

    from .server import create_app
    app = create_app(args.settings, engine="fake" if args.fake_engine else "hunyuan")
    faulthandler.cancel_dump_traceback_later()

    if not args.no_browser:
        def open_when_ready():
            for _ in range(100):
                if running_instance(url):
                    webbrowser.open(url)
                    return
                time.sleep(0.2)

        threading.Thread(target=open_when_ready, daemon=True).start()
    print(f"Vehicle Builder: {url}  (close this window or press Ctrl+C to stop)", flush=True)
    logs.log.info("serving %s", url)
    try:
        # the status bar keeps a stream open, so do not wait for open connections for ever
        uvicorn.run(app, host="127.0.0.1", port=settings["port"], log_level="warning", log_config=None,
                    timeout_graceful_shutdown=3)
    finally:
        logs.log.info("server stopped")
    lock.close()


if __name__ == "__main__":
    main()
