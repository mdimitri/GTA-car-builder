"""The GPU queue: one job at a time, in a long-lived model worker that may die without hurting the server.

The worker loads the shape model as soon as the app starts and keeps it between jobs. If it dies, or a job
fails, a fresh one is started and loads the model again.
"""
import contextlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

import psutil

from . import APP_ID, VERSION, logs
from .config import DEFAULTS, ROOT, SHAPE_PARAMS, cache_env, check_param
from .events import hub
from .store import sha256_file

MAX_ATTEMPTS = 3          # first run plus two retries, for crashes and interrupted runs only
MAX_IDLE_CRASHES = 3      # then wait for a job before loading the model again
MIN_FREE_BYTES = 2 * 1024**3
# progress bar lines of the pipeline: "<name>: 46%|####   | 23/50 [..."
PROGRESS = re.compile(r"(Diffusion Sampling|FlashVDM Volume Decoding|Volume Decoding)[^|]*?(\d+)%\|[^|]*\|\s*(\d+)/(\d+)")


log = logging.getLogger("vb.jobs")
GPU_SAMPLE_SECONDS = 5


def parse_progress(line):
    """(stage, percent, plain text) of a progress bar line, or None."""
    found = PROGRESS.search(line)
    if not found:
        return None
    name, percent, done, total = found.group(1), int(found.group(2)), found.group(3), found.group(4)
    if name.startswith("Diffusion"):
        return "diffusion", percent, f"Diffusion step {done}/{total}"
    which = "FlashVDM, coarse level" if name.startswith("FlashVDM") else "standard"
    return "decoding the volume", percent, f"Decoding volume ({which}) chunk {done}/{total}"


def kill_tree(pid):
    try:
        parent = psutil.Process(pid)
        procs = parent.children(recursive=True) + [parent]
    except psutil.Error:
        return
    for proc in procs:
        try:
            proc.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=10)


def remove_previews(job_dir):
    for path in job_dir.glob("preview_*"):
        path.unlink(missing_ok=True)


def latest_preview(job_dir):
    """(path, number, label) of the newest preview mesh, or None."""
    found = sorted(job_dir.glob("preview_*.glb"))
    if not found:
        return None
    _, number, label = found[-1].stem.split("_", 2)
    return found[-1], int(number), label.replace("-", " ")


def git_state():
    def git(*args):
        try:
            return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    import hashlib
    diff = git("diff", "HEAD", "--", "app")
    untracked = git("ls-files", "--others", "--exclude-standard", "--", "app")
    return {"commit": git("rev-parse", "HEAD") or None,
            "uncommitted_app_changes_sha256": hashlib.sha256((diff + untracked).encode()).hexdigest()
            if diff or untracked else None}


class Worker:
    """The long-lived shape model process. A thread collects its output so that nothing ever blocks on it."""

    def __init__(self, engine):
        env = {**os.environ, **cache_env(), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.command = [sys.executable, "-m", "app.worker", "--serve", engine, str(os.getpid())]
        self.proc = subprocess.Popen(self.command, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
        self.chunks = queue.Queue()
        self.buffer = b""
        self.ready = False
        self.load_failed = None
        self.closed = False
        threading.Thread(target=self._read, name="worker-output", daemon=True).start()

    @property
    def pid(self):
        return self.proc.pid

    def alive(self):
        return not self.closed and self.proc.poll() is None

    def _read(self):
        try:
            while True:
                chunk = self.proc.stdout.read1(4096)
                if not chunk:
                    break
                self.chunks.put(chunk)
        except (OSError, ValueError):
            pass
        self.chunks.put(None)

    def read(self, timeout):
        """(raw bytes, complete lines) of what arrived, (b"", []) if nothing did, None once it has ended."""
        try:
            chunk = self.chunks.get(timeout=timeout) if timeout else self.chunks.get_nowait()
        except queue.Empty:
            return b"", []
        if chunk is None:
            self.closed = True
            return None
        self.buffer += chunk
        *lines, self.buffer = re.split(rb"[\r\n]", self.buffer)
        return chunk, [raw.decode("utf-8", "replace") for raw in lines if raw.strip()]

    def send(self, job_dir):
        self.proc.stdin.write((json.dumps({"job_dir": str(job_dir)}) + "\n").encode())
        self.proc.stdin.flush()

    def end(self):
        """Wait for it to leave, then make sure it is gone. Returns the exit code."""
        self.closed = True
        try:
            code = self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            kill_tree(self.proc.pid)
            code = self.proc.wait(timeout=30)
        for pipe in (self.proc.stdin, self.proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        return code


class JobManager:
    def __init__(self, db, store, data, settings, engine="hunyuan", on_success=None):
        """`settings` is a function returning the current settings; on_success is called with a finished job id."""
        self.db, self.store, self.settings, self.engine = db, store, settings, engine
        self.jobs_dir = data / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.wake = threading.Event()
        self.stopping = False
        self.current = None       # (job id, Popen)
        self.cancelled = set()
        self.lock = threading.Lock()
        self.thread = None
        self.worker = None
        self.idle_crashes = 0
        self.hold_preload = False  # set after loading failed: wait for a job instead of trying for ever
        self.on_success = on_success
        self.gpu = threading.Lock()  # held by the queue while it works with the card, or by whoever borrows it
        self.borrowing = threading.Event()  # the queue stands back, so that a borrower gets the card

    # ---- requests -------------------------------------------------------------------------------

    def enqueue(self, cutout_id, params=None, variation=None):
        """Queue a shape job. An identical job already waiting or running is returned instead."""
        cutout = self.db.get("cutout", cutout_id)
        if not cutout:
            raise KeyError("no such cutout")
        photo = self.db.get("photo", cutout["photo_id"])
        settings = self.settings()
        clean = {name: check_param(name, (params or {}).get(name) if (params or {}).get(name) is not None
                                   else settings.get(name, DEFAULTS[name])) for name in SHAPE_PARAMS}
        clean["vram_cap"] = settings["vram_cap"]
        if variation:
            clean["variation"] = variation
        with self.lock:
            for job in self.db.query("SELECT * FROM job WHERE cutout_id=? AND state IN ('queued','running')",
                                     (cutout_id,)):
                if job["params"] == clean:
                    log.info("job %s with the same settings is already waiting", job["id"])
                    return job["id"], False
            job_id = self.db.insert("job", vehicle_id=photo["vehicle_id"], photo_id=photo["id"],
                                    cutout_id=cutout_id, params=clean, state="queued")
        logs.event(f"job-{job_id}", "queued: vehicle %s, photo %s (sha %s), cutout %s (sha %s), parameters %s",
                   photo["vehicle_id"], photo["id"], photo["sha256"][:16], cutout_id, cutout["sha256"][:16], clean)
        self.wake.set()
        return job_id, True

    def retry(self, job_id):
        job = self.db.get("job", job_id)
        if not job or job["state"] not in ("failed", "cancelled"):
            raise ValueError("only a failed or cancelled job can be retried")
        self.cancelled.discard(job_id)
        logs.event(f"job-{job_id}", "retry requested (was %s)", job["state"])
        self.db.update("job", job_id, state="queued", attempts=0, error=None, error_class=None,
                       stage=None, progress=None, started_at=None, finished_at=None)
        self.wake.set()

    def cancel(self, job_id):
        logs.event(f"job-{job_id}", "cancel requested")
        if self.db.update("job", job_id, where_state="queued", state="cancelled", finished_at=time.time()):
            return
        with self.lock:
            job = self.db.get("job", job_id)
            if not job or job["state"] != "running":
                raise ValueError("that job is not queued or running")
            self.cancelled.add(job_id)
            if self.current and self.current[0] == job_id:
                kill_tree(self.current[1].pid)

    # ---- life cycle -----------------------------------------------------------------------------

    def recover(self):
        """Jobs left 'running' by a closed window, crash or power cut go back to the queue."""
        for job in self.db.query("SELECT * FROM job WHERE state='running'"):
            logs.event(f"job-{job['id']}", "found 'running' at start-up (pid %s); recovering", job["pid"])
            if job["pid"]:
                try:
                    if "app.worker" in psutil.Process(job["pid"]).cmdline():
                        kill_tree(job["pid"])
                except psutil.Error:
                    pass
            self._requeue_or_fail(job["id"], "crash", "The app stopped while this job was running.")

    @contextlib.contextmanager
    def borrow_gpu(self):
        """The graphics card for another program: the shape model leaves it and is loaded again afterwards.

        Raises ValueError while a shape job runs or waits.
        """
        busy = "a shape job is running or waiting; try again when the queue is empty"
        if self.db.one("SELECT id FROM job WHERE state IN ('queued', 'running')"):
            raise ValueError(busy)
        self.borrowing.set()
        if not self.gpu.acquire(timeout=20):
            self.borrowing.clear()
            raise ValueError(busy)
        try:
            if self.db.one("SELECT id FROM job WHERE state IN ('queued', 'running')"):
                raise ValueError(busy)
            with self.lock:
                worker, self.worker = self.worker, None
            if worker:
                log.info("shape model worker pid %s stopped to free the graphics card", worker.pid)
                kill_tree(worker.pid)
                worker.end()
                hub.finish("model", "Stopped to free the graphics card")
                hub.worker("off", "Shape model set aside while the graphics card is used for something else.")
            yield
        finally:
            self.borrowing.clear()
            self.gpu.release()
            self.wake.set()

    def start(self):
        self.recover()
        self.stopping = False
        self.thread = threading.Thread(target=self._loop, name="gpu-queue", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping = True
        self.wake.set()
        with self.lock:
            if self.current:
                kill_tree(self.current[1].pid)
        if self.thread:
            self.thread.join(timeout=30)
        with self.lock:
            worker, self.worker = self.worker, None
        if worker:
            kill_tree(worker.pid)
            worker.end()
        hub.worker("off", "Shape model not loaded.")

    # ---- the model worker -----------------------------------------------------------------------

    def _spawn(self):
        with self.lock:
            if self.stopping:
                return None
            worker = self.worker = Worker(self.engine)
        logs.log.info("shape model worker started: pid %s, command %s, gpu %s", worker.pid, worker.command,
                      logs.gpu_query() if self.engine != "fake" else None)
        hub.worker("loading", "Starting the shape model worker")
        hub.update("model", "Loading shape model", "Starting the worker process", None)
        return worker

    def _message(self, worker, line):
        """Handle an "@!" line. Returns the message, or None for any other line."""
        if not line.startswith("@!"):
            return None
        try:
            message = json.loads(line[2:])
            kind = message["type"]
        except (ValueError, KeyError, TypeError):
            return None
        if kind == "loading":
            step, of, text = message.get("step", 0), message.get("of", 1), message.get("text", "")
            detail = f"Loading shape model: {text}" + (f" (step {step}/{of})" if of > 1 else "")
            hub.worker("loading", detail)
            hub.update("model", "Loading shape model", detail, (step - 1) / of if step and of > 1 else None)
        elif kind == "ready":
            worker.ready = True
            self.idle_crashes = 0
            logs.log.info("shape model loaded and ready (%.1f s, worker pid %s)", message.get("seconds", 0), worker.pid)
            hub.worker("ready", "Shape model loaded and ready.")
            hub.finish("model", f"Shape model loaded in {message.get('seconds', 0)} s")
        elif kind == "load_failed":
            worker.load_failed = message
            self.hold_preload = True
            logs.log.error("loading the shape model failed (%s): %s", message.get("error_class"), message.get("error"))
            hub.worker("failed", f"Loading the shape model failed: {message.get('error')}")
            hub.finish("model", f"Loading failed: {message.get('error')}", ok=False)
        return message

    def _lost(self, worker, during_job=False):
        """The worker is gone; forget it. The loop starts a fresh one, which loads the model again."""
        code = worker.end()
        with self.lock:
            if self.worker is worker:
                self.worker = None
        if not self.stopping:
            logs.log.warning("shape model worker pid %s ended with code %s%s", worker.pid, code,
                             " during a job" if during_job else "")
        if not worker.ready and not worker.load_failed:
            hub.finish("model", "The worker ended while loading", ok=False)
        if not worker.load_failed:
            hub.worker("off", "Shape model not loaded.")
            if not during_job and not self.stopping:
                self.idle_crashes += 1
        return code

    def _keep_output(self, worker, lines):
        """What the worker says while it belongs to no job goes to logs/worker.log."""
        for line in lines:
            logs.append_worker(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {line}\n")
            self._message(worker, line)

    def _idle(self):
        """Between jobs: keep a loaded worker ready and listen to it."""
        if not self.worker and not self.hold_preload and self.idle_crashes < MAX_IDLE_CRASHES:
            self._spawn()
        worker = self.worker
        if not worker:
            self.wake.wait(1.0)
            self.wake.clear()
            return
        got = worker.read(0.3)
        if got is None:
            self._lost(worker)
            return
        self._keep_output(worker, got[1])

    def _loop(self):
        while not self.stopping:
            job = None
            if self.borrowing.is_set() or not self.gpu.acquire(timeout=0.5):
                time.sleep(0.2)
                continue  # the card is borrowed
            try:
                job = self.db.one("SELECT * FROM job WHERE state='queued' ORDER BY id LIMIT 1")
                if job:
                    self._run(job)
                else:
                    self._idle()
            except Exception as exc:  # a bug here must not stop the queue
                if not job:
                    log.exception("the queue hit an error")
                    time.sleep(2)
                    continue
                log.exception("job %s: the queue hit an error", job["id"])
                logs.append(f"job-{job['id']}", traceback.format_exc())
                self._fail(job["id"], "error", f"{type(exc).__name__}: {exc}")
                if self.worker:  # its state is unknown now
                    kill_tree(self.worker.pid)
                    self._lost(self.worker, during_job=True)
            finally:
                self.current = None
                self.gpu.release()

    def _fail(self, job_id, kind, message):
        logs.event(f"job-{job_id}", "FAILED (%s): %s", kind, message, level=logging.ERROR)
        self.db.update("job", job_id, state="failed", error_class=kind, error=message[:1000],
                       pid=None, finished_at=time.time())

    def _requeue_or_fail(self, job_id, kind, message):
        """Retry with the same seed and settings; nothing is ever changed to make a job fit."""
        job = self.db.get("job", job_id)
        logs.event(f"job-{job_id}", "attempt %s ended badly (%s): %s", job["attempts"], kind, message,
                   level=logging.WARNING)
        if job["attempts"] < MAX_ATTEMPTS:
            self.db.update("job", job_id, state="queued", error_class=kind, error=message, pid=None,
                           stage=None, progress=None)
        else:
            self._fail(job_id, kind, f"{message} Gave up after {job['attempts']} attempts.")

    # ---- one job --------------------------------------------------------------------------------

    def _run(self, job):
        job_id = job["id"]
        started = time.time()
        if not self.db.update("job", job_id, where_state="queued", state="running", attempts=job["attempts"] + 1,
                              started_at=started, finished_at=None, stage="starting", progress=None,
                              error=None, error_class=None):
            return  # cancelled in the meantime
        task = f"job-{job_id}"
        hub.update(task, f"Shape job #{job_id} (seed {job['params']['seed']})", "Starting", None)
        try:
            self._run_in_worker(job, started)
        finally:
            state = self.db.get("job", job_id)
            if state["state"] == "succeeded":
                hub.finish(task, f"Finished in {time.time() - started:.0f} s")
            else:
                hub.finish(task, state["error"] or state["state"], ok=False)

    def _ready_worker(self):
        """The worker to hand a job to: the current one if it is still good, else a new one."""
        worker = self.worker
        while worker:
            got = worker.read(0)
            if got is None:
                break
            if not got[0]:
                break
            self._keep_output(worker, got[1])
        if worker and (worker.load_failed or not worker.alive()):
            self._lost(worker)
            worker = None
        if not worker:
            self.hold_preload, self.idle_crashes = False, 0
            worker = self._spawn()
        return worker

    def _run_in_worker(self, job, started):
        job_id = job["id"]
        name = f"job-{job_id}"
        job_dir = self.jobs_dir / str(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        for stale in ("result.json", "model.glb", "manifest.json"):
            (job_dir / stale).unlink(missing_ok=True)
        remove_previews(job_dir)
        if shutil.disk_usage(job_dir).free < MIN_FREE_BYTES:
            return self._fail(job_id, "environment", f"Less than 2 GB free on the drive of {job_dir}.")
        cutout = self.db.get("cutout", job["cutout_id"])
        cutout_path = self.store.path(cutout["sha256"], "png")
        if not cutout_path.exists() or sha256_file(cutout_path) != cutout["sha256"]:
            return self._fail(job_id, "environment", "The stored cutout is missing or damaged.")
        request = {"job_id": job_id, "engine": self.engine, "cutout": str(cutout_path),
                   "params": job["params"], "previews": bool(self.settings()["previews"])}
        if self.engine == "fake":
            request["fake_mode"] = os.environ.get("VB_FAKE_MODE", "")
        (job_dir / "request.json").write_text(json.dumps(request, indent=2), encoding="utf-8")

        worker = self._ready_worker()
        if not worker:  # the app is closing
            return self.db.update("job", job_id, state="queued", attempts=job["attempts"], stage=None)
        logs.event(name, "attempt %s starting in worker pid %s (model %s); command %s; cwd %s", job["attempts"] + 1,
                   worker.pid, "loaded" if worker.ready else "still loading", worker.command, ROOT)
        logs.event(name, "request %s", json.dumps(request))
        logs.event(name, "input cutout verified, sha %s; free disk %.1f GB; code %s; gpu %s", cutout["sha256"][:16],
                   shutil.disk_usage(job_dir).free / 1024**3, git_state(), logs.gpu_query())
        timeout = self.settings()["job_timeout_minutes"] * 60
        timed_out = threading.Event()
        finished = threading.Event()

        def expire():
            timed_out.set()
            kill_tree(worker.pid)

        def sample():
            while not finished.wait(GPU_SAMPLE_SECONDS):
                values = logs.gpu_query()
                if values:
                    logs.append(name, f"{time.strftime('%Y-%m-%d %H:%M:%S')} GPU used, total, load, temperature: {values}\n")

        timer = threading.Timer(timeout, expire)
        with open(job_dir / "worker.log", "ab") as output:
            output.write(f"\n--- attempt {job['attempts'] + 1} at {time.ctime()} ---\n".encode())
            with self.lock:
                self.current = (job_id, worker.proc)
                if self.stopping or job_id in self.cancelled:
                    kill_tree(worker.pid)
            self.db.update("job", job_id, pid=worker.pid)
            logs.event(name, "worker pid %s, time limit %s s", worker.pid, timeout)
            timer.start()
            if self.engine != "fake":
                threading.Thread(target=sample, name=f"gpu-sampler-{job_id}", daemon=True).start()
            try:
                try:
                    worker.send(job_dir)
                except OSError as exc:
                    logs.event(name, "could not hand the job to the worker: %s", exc, level=logging.WARNING)
                code = self._follow(job_id, worker, output)
            finally:
                timer.cancel()
                finished.set()
        died = code is None
        if died or code:  # it ended without saying so, or it ends itself after a failed job
            exit_code = self._lost(worker, during_job=True)
            code = exit_code if died else code
        logs.event(name, "worker finished the job with code %s after %.1f s", code, time.time() - started)
        with self.lock:
            self.current = None

        if job_id in self.cancelled:
            self.cancelled.discard(job_id)
            logs.event(name, "cancelled")
            return self.db.update("job", job_id, state="cancelled", pid=None, finished_at=time.time())
        try:
            result = json.loads((job_dir / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
        if code == 0 and result and result.get("ok"):
            return self._succeed(job_id, job_dir, result, started)
        if self.stopping:
            logs.event(name, "the app is closing; back to the queue")
            # an orderly shutdown does not count as an attempt
            return self.db.update("job", job_id, state="queued", attempts=job["attempts"], pid=None,
                                  stage=None, progress=None)
        if timed_out.is_set():
            return self._fail(job_id, "timeout", f"Stopped after {timeout // 60} minutes.")
        if result and not result.get("ok"):
            return self._fail(job_id, result["error_class"], result["error"])
        if worker.load_failed:
            return self._fail(job_id, worker.load_failed["error_class"], worker.load_failed["error"])
        self._requeue_or_fail(job_id, "crash", f"The worker process died (exit code {code}); see the log.")

    def _follow(self, job_id, worker, output):
        """Copy the worker's output to the logs until the job is done. Returns its code, or None if it died."""
        name = task = f"job-{job_id}"
        stage, since, saved = "starting", time.time(), None
        while True:
            got = worker.read(0.5)
            if got is None:
                return None
            chunk, lines = got
            if not chunk:
                continue
            output.write(chunk)
            output.flush()
            code, state = None, None
            for line in lines:
                message = self._message(worker, line)
                if message:
                    kind = message["type"]
                    if kind == "done":
                        code = message.get("code", 0)
                    elif kind == "progress":
                        hub.update(task, text=message.get("text"), fraction=message.get("fraction"))
                        logs.append(name, f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {message.get('text')}\n")
                    else:
                        logs.append(name, f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {line}\n")
                        if kind == "loading":
                            hub.update(task, text="Waiting for the shape model to load", fraction=None)
                            state = ("loading the model", None)
                    continue
                logs.append(name, f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {line}\n")
                if line.startswith("@@preview"):
                    continue  # the file itself tells the front end
                if line.startswith("@@"):
                    state = (line[2:100], None)
                    hub.update(task, text=line[2:100].capitalize(), fraction=None)
                    continue
                found = parse_progress(line)
                if found:
                    state = (found[0], found[1])
                    hub.update(task, text=found[2], fraction=found[1] / 100)
            if state and state != saved:
                saved = state
                if state[0] != stage:
                    logs.event(name, "stage '%s' ended after %.1f s; stage '%s' started", stage, time.time() - since,
                               state[0])
                    stage, since = state[0], time.time()
                self.db.update("job", job_id, stage=state[0], progress=state[1])
            if code is not None:
                return code

    def _succeed(self, job_id, job_dir, result, started):
        glb = job_dir / "model.glb"
        with open(glb, "rb") as handle:
            if handle.read(4) != b"glTF":
                return self._fail(job_id, "error", "The output is not a valid GLB file.")
        sha = self.store.put_file(glb, "glb")
        finished = time.time()
        job = self.db.get("job", job_id)
        cutout = self.db.get("cutout", job["cutout_id"])
        photo = self.db.get("photo", job["photo_id"])
        vehicle = self.db.get("vehicle", job["vehicle_id"])
        worker_log = job_dir / "worker.log"
        manifest = {
            "job_id": job_id,
            "stage": "shape",
            "app": {"name": APP_ID, "version": VERSION, "code": git_state()},
            "vehicle": {"id": vehicle["id"], "name": vehicle["name"]},
            "inputs": {
                "photo": {k: photo[k] for k in ("id", "sha256", "work_sha256", "source_kind", "source_url",
                                                "file_url", "title", "author", "licence", "licence_url")},
                "cutout": {k: cutout[k] for k in ("id", "sha256", "base_sha256", "rembg_model",
                                                  "fill_holes", "ops")},
            },
            "parameters": job["params"],
            "decoder": job["params"].get("decoder", "standard"),
            "timings_seconds": {k: v for k, v in result["stats"].items() if k.endswith("_seconds")},
            "engine": result.get("engine"),
            "model": result.get("model"),
            "environment": result.get("environment"),
            "gpu": result.get("gpu"),
            "execution": {"started": started, "finished": finished, "duration_seconds": round(finished - started, 1),
                          "attempts": job["attempts"],
                          "peak_vram_alloc_mb": result["stats"].get("peak_alloc_mb"),
                          "peak_vram_reserved_mb": result["stats"].get("peak_reserved_mb"),
                          "log_sha256": sha256_file(worker_log)},
            "outputs": [{"name": "model.glb", "sha256": sha, "bytes": glb.stat().st_size}],
            "metrics": result["stats"],
        }
        (job_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        self.db.update("job", job_id, state="succeeded", output_sha256=sha, manifest=manifest, pid=None,
                       stage=None, progress=None, error=None, error_class=None, finished_at=finished)
        glb.unlink()  # the content store holds it
        remove_previews(job_dir)
        logs.event(f"job-{job_id}", "SUCCEEDED in %.1f s: mesh sha %s, %s", finished - started, sha[:16],
                   json.dumps(result["stats"]))
        logs.event(f"job-{job_id}", "engine %s; model %s; gpu %s; environment %s", result.get("engine"),
                   result.get("model"), result.get("gpu"), result.get("environment"))
        logs.event(f"job-{job_id}", "decoder %s: diffusion %s s, volume decoding %s s, surface %s s",
                   result["stats"].get("decoder"), result["stats"].get("diffusion_seconds"),
                   result["stats"].get("decode_seconds"), result["stats"].get("surface_seconds"))
        if self.on_success:
            self.on_success(job_id)
