"""Mesh preparation and low-poly build, run in a child process: ``python -m app.lowpoly.run <folder>``.

The folder holds request.json; result.json says what happened. A native crash or a hang in a mesh
library then costs one request, never the app.
"""
import json
import logging
import subprocess
import sys
import time
import traceback
from pathlib import Path

import numpy as np

from .. import logs
from ..config import ROOT, cache_env

TIMEOUT = 600
VIEW_FACES = 50000       # the prepared mesh, enough to draw on and to build from
PIXEL = 0.005            # metres per pixel of the drawing views


class TaskError(RuntimeError):
    """Carries a message that can be shown to the user."""


def step(message, since=None):
    """Progress lines of the child process; they end up in the model's log."""
    took = f" ({time.time() - since:.1f} s)" if since else ""
    print(f"{time.strftime('%H:%M:%S')} {message}{took}", flush=True)
    return time.time()


def run_task(folder, request, timeout=TIMEOUT, name="mesh-task"):
    """Run one task in its own process and return its result."""
    import os
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    result = folder / "result.json"
    result.unlink(missing_ok=True)
    (folder / "request.json").write_text(json.dumps(request, indent=2), encoding="utf-8")
    env = {**os.environ, **cache_env(), "PYTHONIOENCODING": "utf-8"}
    command = [sys.executable, "-m", "app.lowpoly.run", str(folder)]
    source = request.get("mesh") or request.get("half")
    logs.event(name, "%s starting; command %s", request["task"], command)
    logs.event(name, "input %s sha %s; request %s", source, logs.digest(Path(source)) if source else None,
               json.dumps(request))
    (folder / "task.log").unlink(missing_ok=True)
    started = time.time()
    try:
        with open(folder / "task.log", "ab") as output:
            code = subprocess.run(command, cwd=ROOT, env=env, stdout=output, stderr=subprocess.STDOUT,
                                  timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        logs.event(name, "%s timed out after %s s", request["task"], timeout, level=logging.ERROR)
        raise TaskError(f"stopped after {timeout // 60} minutes")
    finally:
        try:
            logs.append(name, (folder / "task.log").read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    logs.event(name, "%s exited with code %s after %.1f s", request["task"], code, time.time() - started)
    try:
        answer = json.loads(result.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logs.event(name, "the mesh process left no result", level=logging.ERROR)
        raise TaskError(f"the mesh process died (exit code {code}); see the Logs page")
    logs.event(name, "result %s", json.dumps(answer))
    if not answer.get("ok"):
        raise TaskError(answer.get("error") or "unknown error")
    return answer["value"]


# ---------------------------------------------------------------- tasks (child process)

def reduce_faces(v, f, target):
    if len(f) <= target:
        return v, f
    from .build import coarsen
    return coarsen(v, f, target)


def prepare(folder, request):
    """Shape mesh -> aligned half mesh at real size, wheel guess, 3D view and the three drawing views."""
    import trimesh
    from PIL import Image

    from . import align, render
    from .glb import write_glb

    t = step("prepare: loading the shape mesh")
    mesh = trimesh.load(request["mesh"], force="mesh", process=False)
    v, f = np.asarray(mesh.vertices, np.float64), np.asarray(mesh.faces, np.int64)
    if not len(f):
        raise ValueError("the shape mesh is empty")
    merged = trimesh.Trimesh(v, f, process=True)
    v, f = np.asarray(merged.vertices, np.float64), np.asarray(merged.faces, np.int64)
    t = step(f"loaded {len(f)} faces", t)
    v, f = reduce_faces(v, f, VIEW_FACES * 2)
    t = step(f"reduced to {len(f)} faces", t)
    dims = request["dims"]
    v = align.to_game(v, request["front_flip"])
    v = align.scale_to(v, dims["length"], dims["width"], dims["height"], request["fit"])
    yaw, dz = align.mirror_fit(v)
    t = step(f"mirror fit: yaw {np.degrees(yaw):.2f} deg, shift {dz * 1000:.1f} mm", t)
    v = align.turn(v, yaw, dz)
    v[:, 0] -= (v[:, 0].min() + v[:, 0].max()) / 2
    v[:, 1] -= v[:, 1].min()
    half_v, half_f = align.half_mesh(v, f, request["side"])
    half_v, half_f = reduce_faces(half_v, half_f, VIEW_FACES // 2)
    half_v = half_v.copy()
    half_v[half_v[:, 2] <= align.SEAM, 2] = 0.0
    np.savez_compressed(folder / "half.npz", v=half_v, f=half_f)
    wheels = align.fit_wheels(half_v, dims["wheel_radius"], dims["wheel_width"])
    t = step(f"half mesh {len(half_f)} faces; wheel fit {wheels}", t)

    full_v, full_f = align.mirrored(half_v, half_f)
    flat = full_v[full_f].reshape(-1, 3)
    normals = np.cross(flat[1::3] - flat[0::3], flat[2::3] - flat[0::3])
    normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-12)[:, None]
    write_glb(folder / "view.glb", [{"name": "body", "primitives": [{
        "material": "paint", "positions": flat, "normals": np.repeat(normals, 3, axis=0),
        "colours": np.ones_like(flat), "indices": np.arange(len(flat)).reshape(-1, 3)}]}],
        {"paint": (150, 158, 170), "glass": (44, 58, 74)})

    length, height, width = full_v.max(0) - full_v.min(0)
    top = round(float(max(height, dims["height"])) + 0.25, 2)
    views = {}
    for view in render.VIEWS:
        half_span = round(float(max(length, dims["length"]) if view == "side"
                                else max(width, dims["width"])) / 2 + 0.2, 2)
        bounds = (-half_span, -0.15, half_span, top)
        Image.fromarray(render.backdrop(full_v, full_f, view, bounds, PIXEL)).save(folder / f"{view}.png")
        views[view] = bounds
        t = step(f"drawing view {view} {bounds}", t)
    return {"wheels": wheels, "views": views, "yaw_degrees": round(float(np.degrees(yaw)), 2),
            "shift_mm": round(float(dz) * 1000, 1), "extents": np.round((length, height, width), 3).tolist(),
            "faces": int(len(half_f) * 2)}


def build_model(folder, request):
    from PIL import Image

    from . import render
    from .build import build, preview_colours
    from .glb import read_glb

    t = step("build: starting")
    half = np.load(request["half"])
    report = build(half["v"], half["f"], request["wheels"], request["spec"], request["options"],
                   folder / "model.glb")
    t = step(f"model written: {report['triangles_total']} triangles, passed {report['passed']}", t)
    v, f, colours = preview_colours(read_glb(folder / "model.glb"), request["options"]["paint"])
    shots = [render.picture(v, f, colours, yaw, pitch) for yaw, pitch in ((40, 16), (-140, 16))]
    Image.fromarray(np.concatenate(shots, axis=1)).save(folder / "preview.jpg", quality=90)
    step("preview picture written", t)
    return report


TASKS = {"prepare": prepare, "build": build_model}


def main():
    folder = Path(sys.argv[1])
    try:
        request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
        answer = {"ok": True, "value": TASKS[request["task"]](folder, request)}
    except ValueError as exc:
        traceback.print_exc()
        answer = {"ok": False, "error": str(exc)}
    except Exception as exc:
        traceback.print_exc()
        answer = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}
    (folder / "result.json").write_text(json.dumps(answer), encoding="utf-8")
    return 0 if answer["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
