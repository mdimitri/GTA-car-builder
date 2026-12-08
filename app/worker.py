"""The shape model worker:  python -m app.worker --serve <engine> <server pid>

A long-lived child process. It loads the shape pipeline at once, then runs one job for every line
{"job_dir": ...} on its standard input: it reads request.json there and writes model.glb and result.json.
Lines starting with "@@" report the stage of a job; lines starting with "@!" carry a JSON message
(loading, ready, load_failed, progress, done).
Exit code 0 = told to stop, 2 = error, 3 = out of GPU memory. Anything else is treated as a crash.
After a failed job the process ends, so the next one starts from a clean GPU.
"""
import json
import os
import platform
import sys
import threading
import time
import traceback
from importlib import metadata
from pathlib import Path

from .config import ROOT, cache_env
from .previews import Previews
from .store import sha256_file


class SetupError(RuntimeError):
    """Something about this machine or install is not ready."""


def say(stage):
    print(f"@@{stage}", flush=True)


def tell(kind, **values):
    """A message for the server (status bar and job state)."""
    print("@!" + json.dumps({"type": kind, **values}), flush=True)


def report(text, fraction=None):
    tell("progress", text=text, fraction=fraction)


def watch_parent(pid):
    """Stop if the server that started this worker is gone, so the GPU is not held by an orphan."""
    import psutil

    def loop():
        while psutil.pid_exists(pid):
            time.sleep(2)
        os._exit(4)

    threading.Thread(target=loop, daemon=True).start()


def clean_mesh(mesh):
    """(the mesh of the car alone, debris triangles removed, baseplate triangles removed)."""
    import numpy as np
    import trimesh

    from .lowpoly.clean import car_only

    merged = trimesh.Trimesh(mesh.vertices, mesh.faces, process=True)
    v, f, debris, plate = car_only(np.asarray(merged.vertices), np.asarray(merged.faces))
    return (trimesh.Trimesh(v, f, process=False) if debris or plate else mesh), debris, plate


def mesh_metrics(mesh):
    metrics = {
        "triangles": len(mesh.faces),
        "vertices": len(mesh.vertices),
        "extents_xyz": [round(float(v), 3) for v in mesh.extents],
        "watertight": bool(mesh.is_watertight),
    }
    try:
        metrics["bodies"] = int(mesh.body_count)
    except Exception:
        metrics["bodies"] = None
    return metrics


def environment():
    packages = {}
    for name in ("torch", "numpy", "diffusers", "transformers", "trimesh", "rembg", "onnxruntime", "huggingface-hub"):
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    import hashlib
    frozen = sorted(f"{d.metadata['Name']}=={d.version}".lower() for d in metadata.distributions())
    return {"python": platform.python_version(), "os": platform.platform(), "packages": packages,
            "installed_packages_sha256": hashlib.sha256("\n".join(frozen).encode()).hexdigest()}


def weight_hash(path):
    """SHA-256 of the 7 GB checkpoint, computed once and remembered by size and time."""
    cache = ROOT / "cache" / "weights_sha256.json"
    stat = path.stat()
    key = {"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    try:
        saved = json.loads(cache.read_text())
        if saved["key"] == key:
            return saved["sha256"]
    except (OSError, ValueError, KeyError):
        pass
    tell("loading", step=0, of=1, text="hashing the model weights (first run only)")
    start = time.time()
    digest = sha256_file(path)
    note(f"weights hashed in {time.time() - start:.1f} s")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"key": key, "sha256": digest}))
    return digest


def run_fake(request, out):
    """Stand-in engine for tests: a box, with failures on demand through VB_FAKE_MODE."""
    import trimesh
    mode = request.get("fake_mode") or ""
    marker = Path(request["job_dir"]) / "fake_attempted"
    say("diffusion")
    report("Diffusion step 1/2", 0.5)
    if mode == "oom":
        raise MemoryError("CUDA out of memory (simulated)")
    if mode == "error":
        raise RuntimeError("surface extraction failed (simulated)")
    if mode == "crash" or (mode == "crash-once" and not marker.exists()):
        marker.touch()
        os._exit(139)
    if mode == "hang" or (mode == "hang-once" and not marker.exists()):
        marker.touch()
        time.sleep(600)
    mesh = trimesh.creation.box(extents=(1.0, 0.7, 2.0))
    for _ in range(4):  # enough triangles for the game model steps to work on
        mesh = mesh.subdivide()
    if request.get("previews"):
        previews = Previews(request["job_dir"], request["params"]["steps"], say)
        previews.write(mesh.export(file_type="glb"), "diffusion-step-1-of-2")
        if mode == "preview-hang":
            time.sleep(600)
    mesh.export(out)
    stats = {"seconds": 0.1, "peak_alloc_mb": 0, "peak_reserved_mb": 0,
             "decoder": request["params"].get("decoder", "standard"),
             "guidance": request["params"].get("guidance", 5.0), "diffusion_seconds": 0.05, "decode_seconds": 0.05}
    return mesh, stats, {"engine": "fake"}


def note(message):
    """A line for the log, with the GPU memory PyTorch holds if it is loaded."""
    torch = sys.modules.get("torch")
    memory = ""
    if torch is not None and torch.cuda.is_available() and torch.cuda.is_initialized():
        memory = (f" [GPU MB allocated {torch.cuda.memory_allocated() >> 20}, reserved {torch.cuda.memory_reserved() >> 20},"
                  f" peak {torch.cuda.max_memory_allocated() >> 20}]")
    print(f"{message}{memory}", flush=True)


def driver_version():
    import subprocess
    try:
        return subprocess.run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
                              capture_output=True, text=True, timeout=20,
                              stdin=subprocess.DEVNULL).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


class Model:
    """The loaded shape pipeline, kept between jobs."""

    def __init__(self, engine):
        self.engine = engine
        self.pipe = None
        self.digest = None
        self.load_seconds = 0.0

    def load(self):
        start = time.time()
        tell("loading", step=0, of=1, text="importing libraries")
        if self.engine == "fake":
            if os.environ.get("VB_FAKE_LOAD") == "fail":
                raise SetupError("model weights are missing (simulated)")
        else:
            self._load_hunyuan()
        self.load_seconds = round(time.time() - start, 1)
        note(f"model ready in {self.load_seconds} s")
        tell("ready", seconds=self.load_seconds)

    def _load_hunyuan(self):
        import torch

        from . import shape
        if not torch.cuda.is_available():
            raise SetupError("no CUDA GPU is available to PyTorch")
        weights = shape.snapshot_path() / "model.fp16.ckpt"
        if not weights.exists():
            raise SetupError(f"model weights are missing ({weights}); run setup.ps1")
        note(f"torch {torch.__version__}, CUDA {torch.version.cuda}, cudnn {torch.backends.cudnn.version()}, "
             f"GPU {torch.cuda.get_device_name(0)}, driver {driver_version()}")
        start = time.time()
        self.digest = weight_hash(weights)
        note(f"weights {weights} sha256 {self.digest[:16]} checked in {time.time() - start:.1f} s")
        self.pipe = shape.load_pipeline(lambda step, of, text: tell("loading", step=step, of=of, text=text))

    def run(self, request, out):
        if self.engine == "fake":
            return run_fake(request, out)
        return self._run_hunyuan(request, out)

    def _run_hunyuan(self, request, out):
        import torch
        from PIL import Image

        from . import shape
        say("starting")
        params = request["params"]
        shape.limit_vram(params["vram_cap"])
        rgba = Image.open(request["cutout"]).convert("RGBA")
        say("diffusion")
        previews = Previews(request["job_dir"], params["steps"], say) if request.get("previews") else None
        note(f"generating: cutout {rgba.size} sha {sha256_file(Path(request['cutout']))[:16]}, parameters {params}")
        mesh, stats = shape.generate(self.pipe, rgba, params["steps"], params["octree"], params["seed"], previews,
                                     guidance=params.get("guidance", 5.0), decoder=params.get("decoder", "standard"),
                                     report=report)
        note(f"generated: {stats}")
        say("writing the mesh")
        start = time.time()
        mesh, debris, plate = clean_mesh(mesh)
        stats["debris_triangles_removed"] = debris
        stats["plate_triangles_removed"] = plate
        note(f"removed {debris} triangles of loose debris and {plate} of a baseplate")
        mesh.export(out)
        note(f"mesh written in {time.time() - start:.1f} s ({out.stat().st_size} bytes)")
        stats["model_load_seconds"] = self.load_seconds
        licence = ROOT / "repo" / "LICENSE"
        info = {
            "engine": "hunyuan3d-2.1-shape",
            "model": {"repository": shape.REPO, "subfolder": shape.SUB, "revision": shape.REV,
                      "weights_sha256": self.digest, "num_chunks": shape.NUM_CHUNKS,
                      "licence_file_sha256": sha256_file(licence) if licence.exists() else None},
            "gpu": {"name": torch.cuda.get_device_name(0), "cuda": torch.version.cuda,
                    "total_mb": round(torch.cuda.get_device_properties(0).total_memory / 2**20),
                    "driver": driver_version()},
        }
        return mesh, stats, info


def is_oom(exc):
    return isinstance(exc, MemoryError) or type(exc).__name__ == "OutOfMemoryError" or "out of memory" in str(exc).lower()


def error_result(exc):
    traceback.print_exc()
    kind = "oom" if is_oom(exc) else "environment" if isinstance(exc, SetupError) else "error"
    return {"ok": False, "error_class": kind, "error": f"{type(exc).__name__}: {exc}"[:1000]}


def run_job(model, job_dir):
    """Run the request in job_dir and write result.json. Returns the exit code for this job."""
    job_dir = Path(job_dir)
    try:
        request = json.loads((job_dir / "request.json").read_text(encoding="utf-8"))
        request["job_dir"] = str(job_dir)
        note(f"worker started: python {platform.python_version()}, request {json.dumps(request)}")
        mesh, stats, info = model.run(request, job_dir / "model.glb")
        result = {"ok": True, "stats": {**stats, **mesh_metrics(mesh)}, "environment": environment(), **info}
        code = 0
    except BaseException as exc:  # report everything, including SystemExit from libraries
        result = error_result(exc)
        code = 3 if result["error_class"] == "oom" else 2
    (job_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return code


def finish(code):
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # skip slow or fragile native teardown


def serve(engine, parent_pid):
    os.environ.update(cache_env())
    os.environ["HF_HUB_OFFLINE"] = "1"  # weights come from the pinned local revision only
    watch_parent(parent_pid)
    note(f"shape model worker pid {os.getpid()} starting, engine {engine}")
    model = Model(engine)
    try:
        model.load()
    except BaseException as exc:
        result = error_result(exc)
        tell("load_failed", error_class=result["error_class"], error=result["error"])
        finish(3 if result["error_class"] == "oom" else 2)
    while True:
        line = sys.stdin.readline()
        if not line.strip():
            note("worker told to stop")
            finish(0)
        code = run_job(model, json.loads(line)["job_dir"])
        sys.stdout.flush()
        sys.stderr.flush()
        tell("done", code=code)
        if code:
            note("ending the worker after a failed job; a new one will load the model again")
            finish(code)
        if model.pipe is not None:
            model.pipe.release()  # nothing stays on the GPU between jobs
            note("GPU memory released; the model stays loaded in main memory")


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "--serve":
        sys.exit("usage: python -m app.worker --serve <engine> <server pid>")
    serve(sys.argv[2], int(sys.argv[3]))
