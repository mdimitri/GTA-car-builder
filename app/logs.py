"""Always-on logging: logs/app.log (rotating) plus one file per shape job and per game model.

VB_LOG_DIR moves the folder (the tests use it). Secrets from the settings are blanked before anything
is written; request headers and bodies are never logged.
"""
import faulthandler
import hashlib
import json
import logging
import logging.handlers
import os
import platform
import re
import subprocess
import sys
import threading
import time
from importlib import metadata
from pathlib import Path

from . import APP_ID, VERSION
from .config import ROOT
from .events import hub

MAX_BYTES, BACKUPS = 5 * 1024 * 1024, 10
KEEP_ITEM_LOGS = 400                       # per-job and per-model files
FORMAT = "%(asctime)s %(levelname)-7s %(name)s [%(threadName)s] %(message)s"
PACKAGES = ("torch", "numpy", "scipy", "trimesh", "pymeshlab", "scikit-image", "diffusers", "transformers",
            "huggingface-hub", "rembg", "onnxruntime", "fastapi", "uvicorn", "pillow", "psutil", "requests")
log = logging.getLogger("vb")
_secrets = set()
_lock = threading.Lock()
_handler = None
_crash_file = None


def folder():
    return Path(os.environ.get("VB_LOG_DIR") or ROOT / "logs")


def hide(values):
    """Remember strings that must never appear in a log (API tokens, the contact address)."""
    _secrets.update(v for v in values if isinstance(v, str) and len(v) >= 4)


def clean(text):
    for secret in _secrets:
        text = text.replace(secret, "[hidden]")
    return re.sub(r"(?i)(authorization|token|api[_-]?key|password)([\"']?\s*[:=]\s*(?:bearer\s+)?[\"']?)[^\s\"',&}]{4,}",
                  r"\1\2[hidden]", text)


class _Formatter(logging.Formatter):
    def format(self, record):
        return clean(super().format(record))


class _ToStatusBar(logging.Handler):
    """The same records as app.log, for the status bar. Routine request lines are left out."""

    def emit(self, record):
        if record.name == "vb.http" and record.levelno < logging.WARNING:
            return
        try:
            hub.line(self.format(record))
        except Exception:  # showing a line must never break what is being logged
            self.handleError(record)


_bar = _ToStatusBar()
_bar.setFormatter(_Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))


def setup():
    """Point the "vb" logger (and uvicorn's) at the log folder. Safe to call again."""
    global _handler, _crash_file
    target = folder()
    (target / "jobs").mkdir(parents=True, exist_ok=True)
    path = target / "app.log"
    with _lock:
        if _handler and Path(_handler.baseFilename) == path.resolve():
            return path
        if _handler:
            for name in ("vb", "uvicorn", "uvicorn.error"):
                logging.getLogger(name).removeHandler(_handler)
            _handler.close()
        _handler = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS,
                                                        encoding="utf-8")
        _handler.setFormatter(_Formatter(FORMAT))
        for name in ("vb", "uvicorn", "uvicorn.error"):
            logger = logging.getLogger(name)
            logger.addHandler(_handler)
            logger.setLevel(logging.DEBUG if name == "vb" else logging.INFO)
        log.propagate = False
        if _bar not in log.handlers:
            log.addHandler(_bar)
        prune(target / "jobs")
    return path


def catch_crashes():
    """For the real launcher: unhandled errors and native crashes end up in the logs."""
    global _crash_file

    def unhandled(kind, value, trace):
        log.critical("unhandled exception", exc_info=(kind, value, trace))
        sys.__excepthook__(kind, value, trace)

    sys.excepthook = unhandled
    threading.excepthook = lambda a: log.critical("unhandled exception in thread %s", a.thread and a.thread.name,
                                                  exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    _crash_file = open(folder() / "crash.log", "a", encoding="utf-8")
    faulthandler.enable(_crash_file)


def shutdown():
    global _handler
    with _lock:
        if _handler:
            for name in ("vb", "uvicorn", "uvicorn.error"):
                logging.getLogger(name).removeHandler(_handler)
            _handler.close()
            _handler = None


def prune(items):
    files = sorted(items.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[KEEP_ITEM_LOGS:]:
        old.unlink(missing_ok=True)


def _write(path, text):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(path, "a", encoding="utf-8", errors="replace") as handle:
            handle.write(clean(text))
    except OSError:
        log.exception("could not write %s", path.name)


def append(name, text):
    """Add raw text to logs/jobs/<name>.log. Never raises: logging must not break a job."""
    _write(folder() / "jobs" / f"{name}.log", text)
    hub.line(clean(text))


def append_worker(text):
    """Output of the shape model worker while it belongs to no job: logs/worker.log."""
    path = folder() / "worker.log"
    try:
        if path.stat().st_size > MAX_BYTES:
            os.replace(path, folder() / "worker.log.1")
    except OSError:
        pass
    _write(path, text)
    hub.line(clean(text))


def event(name, message, *args, level=logging.INFO):
    """One line in both app.log and the item's own file, e.g. name="job-3"."""
    text = message % args if args else message
    log.log(level, "[%s] %s", name.replace("-", " "), text)
    _write(folder() / "jobs" / f"{name}.log",
           f"{time.strftime('%Y-%m-%d %H:%M:%S')} {logging.getLevelName(level)} {text}\n")


def digest(value):
    """Short SHA-256 of a file path or of JSON data, to tell inputs apart in the logs."""
    hasher = hashlib.sha256()
    try:
        if isinstance(value, Path):
            with open(value, "rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    hasher.update(block)
        else:
            hasher.update(json.dumps(value, sort_keys=True, default=str).encode())
    except OSError as exc:
        return f"unreadable ({exc.strerror})"
    return hasher.hexdigest()[:16]


def gpu_query(fields="memory.used,memory.total,utilization.gpu,temperature.gpu"):
    """nvidia-smi values as text, or None where there is no NVIDIA GPU."""
    try:
        done = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader"], capture_output=True,
                              text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def package_versions():
    out = {}
    for name in PACKAGES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = None
    return out


def public_settings(settings):
    shown = json.loads(json.dumps(settings))
    shown["api_keys"] = {k: "set" if v else "" for k, v in shown.get("api_keys", {}).items()}
    shown["contact"] = "set" if shown.get("contact") else ""
    return shown


def remember_secrets(settings):
    hide([*settings.get("api_keys", {}).values(), settings.get("contact", "")])


def banner(settings, engine, data):
    """What is running, so a log from any day can be read on its own."""
    remember_secrets(settings)
    log.info("==== %s %s starting (engine %s) ====", APP_ID, VERSION, engine)
    log.info("python %s on %s; executable %s", platform.python_version(), platform.platform(), sys.executable)
    log.info("command line: %s", sys.argv)
    log.info("project %s; data %s; logs %s", ROOT, data, folder())
    log.info("settings: %s", json.dumps(public_settings(settings)))
    log.info("packages: %s", json.dumps(package_versions()))

    def hardware():  # in the background: nvidia-smi can take a moment
        log.info("gpu (name, driver, memory total, memory used): %s",
                 gpu_query("name,driver_version,memory.total,memory.used"))

    threading.Thread(target=hardware, name="gpu-info", daemon=True).start()
    log.info("CUDA build of PyTorch: %s", package_versions().get("torch"))
