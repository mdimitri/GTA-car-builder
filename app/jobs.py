"""The GPU queue: one job at a time, each in a child process that may die without hurting the server."""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections import deque

import psutil

from . import APP_ID, VERSION, logs
from .config import ROOT, cache_env, check_param
from .store import sha256_file

MAX_ATTEMPTS = 3          # first run plus two retries, for crashes and interrupted runs only
MIN_FREE_BYTES = 2 * 1024**3
PROGRESS = re.compile(r"(Diffusion Sampling|Volume Decoding)[^|]*?(\d+)%")


log = logging.getLogger("vb.jobs")
GPU_SAMPLE_SECONDS = 5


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
            return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                                  timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    import hashlib
    diff = git("diff", "HEAD", "--", "app")
    untracked = git("ls-files", "--others", "--exclude-standard", "--", "app")
    return {"commit": git("rev-parse", "HEAD") or None,
            "uncommitted_app_changes_sha256": hashlib.sha256((diff + untracked).encode()).hexdigest()
            if diff or untracked else None}


class JobManager:
    def __init__(self, db, store, data, settings, engine="hunyuan"):
        """`settings` is a function returning the current settings."""
        self.db, self.store, self.settings, self.engine = db, store, settings, engine
        self.jobs_dir = data / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.wake = threading.Event()
        self.stopping = False
        self.current = None       # (job id, Popen)
        self.cancelled = set()
        self.lock = threading.Lock()
        self.thread = None

    # ---- requests -------------------------------------------------------------------------------

    def enqueue(self, cutout_id, params=None):
        """Queue a shape job. An identical job already waiting or running is returned instead."""
        cutout = self.db.get("cutout", cutout_id)
        if not cutout:
            raise KeyError("no such cutout")
        photo = self.db.get("photo", cutout["photo_id"])
        settings = self.settings()
        clean = {name: check_param(name, (params or {}).get(name) if (params or {}).get(name) is not None
                                   else settings[name]) for name in ("steps", "octree", "seed")}
        clean["vram_cap"] = settings["vram_cap"]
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

    def start(self):
        self.recover()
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

    # ---- worker ---------------------------------------------------------------------------------

    def _loop(self):
        while not self.stopping:
            job = self.db.one("SELECT * FROM job WHERE state='queued' ORDER BY id LIMIT 1")
            if not job:
                self.wake.wait(1.0)
                self.wake.clear()
                continue
            try:
                self._run(job)
            except Exception as exc:  # a bug here must not stop the queue
                log.exception("job %s: the queue hit an error", job["id"])
                logs.append(f"job-{job['id']}", traceback.format_exc())
                self._fail(job["id"], "error", f"{type(exc).__name__}: {exc}")
            finally:
                self.current = None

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

    def _run(self, job):
        job_id = job["id"]
        started = time.time()
        if not self.db.update("job", job_id, where_state="queued", state="running", attempts=job["attempts"] + 1,
                              started_at=started, finished_at=None, stage="starting", progress=None,
                              error=None, error_class=None):
            return  # cancelled in the meantime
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
                   "params": job["params"], "parent_pid": os.getpid(),
                   "previews": bool(self.settings()["previews"])}
        (job_dir / "request.json").write_text(json.dumps(request, indent=2), encoding="utf-8")

        env = {**os.environ, **cache_env(), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        name = f"job-{job_id}"
        command = [sys.executable, "-m", "app.worker", str(job_dir)]
        logs.event(name, "attempt %s starting; command %s; cwd %s", job["attempts"] + 1, command, ROOT)
        logs.event(name, "request %s", json.dumps(request))
        logs.event(name, "input cutout verified, sha %s; free disk %.1f GB; code %s; gpu %s", cutout["sha256"][:16],
                   shutil.disk_usage(job_dir).free / 1024**3, git_state(), logs.gpu_query())
        timeout = self.settings()["job_timeout_minutes"] * 60
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        with open(job_dir / "worker.log", "ab") as log:
            log.write(f"\n--- attempt {job['attempts'] + 1} at {time.ctime()} ---\n".encode())
            proc = subprocess.Popen(command, cwd=ROOT, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
            with self.lock:
                self.current = (job_id, proc)
                if self.stopping or job_id in self.cancelled:
                    kill_tree(proc.pid)
            self.db.update("job", job_id, pid=proc.pid)
            timed_out = threading.Event()

            def expire():
                timed_out.set()
                kill_tree(proc.pid)

            timer = threading.Timer(timeout, expire)
            timer.start()
            logs.event(name, "worker pid %s, time limit %s s", proc.pid, timeout)
            finished = threading.Event()

            def sample():
                while not finished.wait(GPU_SAMPLE_SECONDS):
                    values = logs.gpu_query()
                    if values:
                        logs.append(name, f"{time.strftime('%Y-%m-%d %H:%M:%S')} GPU used, total, load, temperature: {values}\n")

            if self.engine != "fake":
                threading.Thread(target=sample, name=f"gpu-sampler-{job_id}", daemon=True).start()
            try:
                self._follow(job_id, proc, log)
                code = proc.wait()
            finally:
                timer.cancel()
                finished.set()
                proc.stdout.close()
        logs.event(name, "worker exited with code %s after %.1f s", proc.returncode, time.time() - started)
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
        self._requeue_or_fail(job_id, "crash", f"The worker process died (exit code {code}); see the log.")

    def _follow(self, job_id, proc, log):
        """Copy output to the log and pick out the stage and the progress percentage."""
        buffer, last = b"", (None, None)
        recent = deque(maxlen=1)
        name, stage, since = f"job-{job_id}", "starting", time.time()
        while True:
            chunk = proc.stdout.read1(4096)
            if not chunk:
                break
            log.write(chunk)
            log.flush()
            buffer += chunk
            *lines, buffer = re.split(rb"[\r\n]", buffer)
            for raw in lines:
                line = raw.decode("utf-8", "replace")
                if line.strip():
                    logs.append(name, f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {line}\n")
                found = PROGRESS.search(line)
                if line.startswith("@@preview"):
                    continue  # the file itself tells the front end
                if line.startswith("@@"):
                    recent.append((line[2:100], None))
                elif found:
                    stage = "diffusion" if found.group(1).startswith("Diffusion") else "decoding the volume"
                    recent.append((stage, int(found.group(2))))
            if recent and recent[0] != last:
                last = recent[0]
                if last[0] != stage:
                    logs.event(name, "stage '%s' ended after %.1f s; stage '%s' started", stage, time.time() - since, last[0])
                    stage, since = last[0], time.time()
                self.db.update("job", job_id, stage=last[0], progress=last[1])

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
        log = job_dir / "worker.log"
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
            "engine": result.get("engine"),
            "model": result.get("model"),
            "environment": result.get("environment"),
            "gpu": result.get("gpu"),
            "execution": {"started": started, "finished": finished, "duration_seconds": round(finished - started, 1),
                          "attempts": job["attempts"],
                          "peak_vram_alloc_mb": result["stats"].get("peak_alloc_mb"),
                          "peak_vram_reserved_mb": result["stats"].get("peak_reserved_mb"),
                          "log_sha256": sha256_file(log)},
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
