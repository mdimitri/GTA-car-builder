"""Mesh preparation and low-poly build, run in a child process: ``python -m app.lowpoly.run <folder>``.

The folder holds request.json; result.json says what happened. A native crash or a hang in a mesh
library then costs one request, never the app.
"""
import json
import logging
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np

from .. import logs
from ..config import ROOT, cache_env
from ..events import hub
from .progress import say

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


def run_task(folder, request, timeout=TIMEOUT, name="mesh-task", title=None):
    """Run one task in its own process and return its result. Its progress goes to the log and status bar."""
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
    key = f"{name}-{request['task']}"
    hub.update(key, title or f"{request['task']} ({name})", "Starting", None)
    started = time.time()
    expired = threading.Event()
    done = False
    try:
        proc = subprocess.Popen(command, cwd=ROOT, env={**env, "PYTHONUNBUFFERED": "1"}, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)

        def expire():
            expired.set()
            proc.kill()

        timer = threading.Timer(timeout, expire)
        timer.start()
        try:
            with open(folder / "task.log", "ab") as output, proc.stdout:
                for raw in iter(proc.stdout.readline, b""):
                    output.write(raw)
                    line = raw.decode("utf-8", "replace").rstrip()
                    if line.startswith("@!"):
                        try:
                            message = json.loads(line[2:])
                            line = message["text"]
                            hub.update(key, text=line, fraction=message.get("fraction"))
                        except (ValueError, KeyError, TypeError):
                            pass
                    if line:
                        logs.append(name, f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {line}\n")
            code = proc.wait()
        finally:
            timer.cancel()
        done = code == 0
    finally:
        hub.finish(key, f"Finished in {time.time() - started:.1f} s" if done else "Failed; see the log", ok=done)
    if expired.is_set():
        logs.event(name, "%s timed out after %s s", request["task"], timeout, level=logging.ERROR)
        raise TaskError(f"stopped after {timeout // 60} minutes")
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


def load_mesh(path):
    """The shape mesh with doubled vertices merged and debris and any plate under the car removed, in the model's own frame."""
    import trimesh

    mesh = trimesh.load(path, force="mesh", process=False)
    v, f = np.asarray(mesh.vertices, np.float64), np.asarray(mesh.faces, np.int64)
    if not len(f):
        raise ValueError("the shape mesh is empty")
    merged = trimesh.Trimesh(v, f, process=True)
    from .clean import car_only

    v, f, debris, plate = car_only(np.asarray(merged.vertices, np.float64), np.asarray(merged.faces, np.int64))
    if debris:
        step(f"removed {debris} triangles of loose debris")
    if plate:
        step(f"removed a plate under the car: {plate} triangles, {len(f)} left")
    return v, f


def oriented(v, request):
    """The request with turn and side "auto" replaced by what the mesh and the camera say."""
    from . import align

    if "auto" not in (request.get("turn"), request.get("side")):
        return request, None
    found = align.orientation(v, request.get("camera"))
    step(f"orientation from {found['source']}: turn {found['turn']}, side {found['side']}")
    out = dict(request)
    for name in ("turn", "side"):
        if out.get(name) == "auto":
            out[name] = found[name]
    if request.get("turn") == "auto":
        out["front_flip"] = False
    return out, found


def align_mesh(v, request):
    """Game axes, real size, mirror alignment, on the ground. Returns (vertices, yaw, sideways shift)."""
    from . import align

    dims = request["dims"]
    v = align.to_game(v, request["front_flip"], request.get("turn", 0))
    v = align.scale_to(v, dims["length"], dims["width"], dims["height"], request["fit"])
    yaw, dz = align.mirror_fit(v)
    v = align.turn(v, yaw, dz)
    v[:, 0] -= (v[:, 0].min() + v[:, 0].max()) / 2
    v[:, 1] -= v[:, 1].min()
    return v, yaw, dz


def write_edges(folder, full_v, full_f, views):
    """Crease points of each drawing view, for snapping in the outline editor."""
    from .creases import edge_points

    for number, (view, bounds) in enumerate(views.items()):
        say(f"Finding creases in the {view} view", 0.85 + 0.05 * number)
        t = time.time()
        points = edge_points(full_v, full_f, view, bounds, PIXEL)
        (folder / f"{view}_edges.json").write_text(json.dumps(points), encoding="utf-8")
        step(f"creases of view {view}: {len(points)} points", t)


def prepare(folder, request):
    """Shape mesh -> aligned half mesh at real size, wheel guess, 3D view and the three drawing views."""
    from PIL import Image

    from . import align, render
    from .glb import write_glb

    t = step("prepare: loading the shape mesh")
    say("Preparing: loading the shape mesh", 0.02)
    v, f = load_mesh(request["mesh"])
    t = step(f"loaded {len(f)} faces", t)
    say(f"Preparing: reducing {len(f):,} faces", 0.1)
    v, f = reduce_faces(v, f, VIEW_FACES * 2)
    t = step(f"reduced to {len(f)} faces", t)
    request, found = oriented(v, request)
    dims = request["dims"]
    say("Preparing: size, orientation and mirror alignment", 0.35)
    v, yaw, dz = align_mesh(v, request)
    t = step(f"mirror fit: yaw {np.degrees(yaw):.2f} deg, shift {dz * 1000:.1f} mm", t)
    say("Preparing: keeping one half and finding the wheels", 0.5)
    half_v, half_f = align.half_mesh(v, f, request["side"])
    half_v, half_f = reduce_faces(half_v, half_f, VIEW_FACES // 2)
    half_v = half_v.copy()
    half_v[half_v[:, 2] <= align.SEAM, 2] = 0.0
    np.savez_compressed(folder / "half.npz", v=half_v, f=half_f)
    wheels = align.complete(align.find_wheels(
        half_v, half_f, align.fit_wheels(half_v, dims["wheel_radius"], dims["wheel_width"])))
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
    for number, view in enumerate(render.VIEWS):
        say(f"Preparing: drawing the {view} view", 0.6 + 0.08 * number)
        half_span = round(float(max(length, dims["length"]) if view == "side"
                                else max(width, dims["width"])) / 2 + 0.2, 2)
        bounds = (-half_span, -0.15, half_span, top)
        Image.fromarray(render.backdrop(full_v, full_f, view, bounds, PIXEL)).save(folder / f"{view}.png")
        views[view] = bounds
        t = step(f"drawing view {view} {bounds}", t)
    write_edges(folder, full_v, full_f, views)
    return {"turn": request.get("turn", 0), "side": request["side"], "front_flip": request["front_flip"],
            "turn_from": found["source"] if found else None, "wheels": wheels, "views": views, "yaw_degrees": round(float(np.degrees(yaw)), 2),
            "shift_mm": round(float(dz) * 1000, 1), "extents": np.round((length, height, width), 3).tolist(),
            "faces": int(len(half_f) * 2)}


def edges(folder, request):
    """Crease maps for a model prepared before they existed."""
    from . import align

    half = np.load(request["half"])
    full_v, full_f = align.mirrored(half["v"], half["f"])
    write_edges(folder, full_v, full_f, request["views"])
    return {"views": list(request["views"])}


def build_model(folder, request):
    from PIL import Image

    from . import render
    from .build import build, preview_colours
    from .glb import read_glb

    t = step("build: starting")
    half = np.load(request["half"])
    weights = None
    if request.get("weights"):
        weights = np.load(request["weights"])["w"]
        if len(weights) != len(half["v"]):
            raise ValueError("the painted detail weights do not belong to this prepared mesh")
    report = build(half["v"], half["f"], request["wheels"], request["spec"], request["options"],
                   folder / "model.glb", weights=weights, heat_path=folder / "heat.glb")
    t = step(f"model written: {report['triangles_total']} triangles, passed {report['passed']}", t)
    say("Low-poly: drawing the preview picture", 0.96)
    v, f, colours = preview_colours(read_glb(folder / "model.glb"), request["options"]["paint"])
    shots = [render.picture(v, f, colours, yaw, pitch) for yaw, pitch in ((40, 16), (-140, 16))]
    Image.fromarray(np.concatenate(shots, axis=1)).save(folder / "preview.jpg", quality=90)
    step("preview picture written", t)
    return report


def load_cutout(path):
    from PIL import Image

    pixels = np.array(Image.open(path).convert("RGBA"))
    return pixels[..., :3], pixels[..., 3]


def score_mesh(folder, request):
    """Fit the camera of the photo to a shape mesh and measure how good the mesh is."""
    from PIL import Image

    from . import camera, score

    t = step("score: loading the shape mesh and the cutout")
    say("Camera fit: loading the mesh and the photo", 0.02)
    v, f = load_mesh(request["mesh"])
    photo, alpha = load_cutout(request["cutout"])
    small_v, small_f = reduce_faces(v, f, 5000)
    t = step(f"mesh {len(f)} faces, {len(small_f)} for the camera fit; cutout {alpha.shape[::-1]}", t)
    if np.any(np.abs(np.ptp(small_v, axis=0) - np.ptp(v, axis=0)) > 0.05 * np.ptp(v, axis=0).max()):
        raise ValueError("reducing the mesh changed its size; the shape mesh is damaged")
    calls = [0]

    def progress(text):
        calls[0] += 1
        say(text, min(0.85, 0.05 + calls[0] * 0.01))

    if request.get("camera"):  # set by hand: keep it as it is
        fitted = {**camera.describe(small_v, small_f, alpha, camera.clip(request["camera"])), "manual": True}
    else:
        fitted = camera.fit(small_v, small_f, alpha, progress=progress)
    t = step(f"camera: { {k: v for k, v in fitted.items() if k != 'params'} }", t)
    say(f"Camera fit: IoU {fitted['iou']:.3f}; drawing the overlay", 0.88)
    factor = min(1.0, 900 / max(alpha.shape))
    size = (round(alpha.shape[1] * factor), round(alpha.shape[0] * factor))
    pixels = camera.shrink(alpha, max(size))
    size = (pixels.shape[1], pixels.shape[0])
    mask = camera.silhouette(small_v, small_f, fitted["params"], np.array(fitted["centre"]), fitted["radius"], size)
    flat = np.array(Image.fromarray(photo).resize(size))
    flat[~pixels] = (flat[~pixels] * 0.35 + 165).astype(np.uint8)  # the removed background, faded
    Image.fromarray(camera.overlay(flat, mask)).save(folder / "overlay.jpg", quality=88)
    say("Scoring: mirror symmetry and wheel shape", 0.92)
    turn = request.get("turn")
    if turn is None:  # no game model yet that says which way the mesh faces
        from . import align
        turn = align.orientation(v, fitted)["turn"]
    parts = score.residuals(reduce_faces(v, f, VIEW_FACES)[0], request["dims"], turn)
    total = score.total(fitted["iou"], parts["mirror_mm"], parts["wheel_mm"])
    step(f"score {total}: IoU {fitted['iou']}, mirror residual {parts['mirror_mm']} mm, "
         f"wheel residual {parts['wheel_mm']} mm", t)
    return {"camera": fitted, "score": {"total": total, "iou": fitted["iou"], **parts}}


def refine_camera(folder, request):
    """Improve a camera the user set by hand; nothing is stored."""
    from . import camera

    say("Refining the camera: loading the mesh and the photo", 0.05)
    v, f = reduce_faces(*load_mesh(request["mesh"]), 5000)
    _, alpha = load_cutout(request["cutout"])
    result = camera.refine(v, f, alpha, request["camera"], progress=lambda text: say(text, 0.6))
    step(f"refined camera: IoU {result['iou']}, parameters {result['params']}")
    return result


def photo_colours(folder, request):
    """Paint, roof and trim colour of a model from its photo."""
    from . import align, photocolour
    from .build import cut_shapes, paint_faces, remove_wheels, snap_seam

    t = step("colours: labelling the body")
    say("Photo colours: labelling the body from the outlines", 0.05)
    v, f = load_mesh(request["mesh"])
    v, f = reduce_faces(v, f, VIEW_FACES * 2)
    aligned, _, _ = align_mesh(v, request["align"])
    # the affine map from the shape mesh's frame to game axes, to take the body back for the camera
    design = np.column_stack((v, np.ones(len(v))))
    affine = np.linalg.lstsq(design, aligned, rcond=None)[0]  # aligned = v @ affine[:3] + affine[3]
    half = np.load(request["half"])
    hv, hf = remove_wheels(half["v"], half["f"], request["wheels"])
    hv, hf = reduce_faces(hv, hf, 14000)
    hv, hf = snap_seam(hv, hf)
    from . import spec as specs
    shapes = [s for s in request["spec"]["shapes"] if s["kind"] not in specs.ADDED_KINDS]
    hv, hf = cut_shapes(hv, hf, shapes)
    labels, _ = paint_faces(hv, hf, shapes)
    full_v, full_f = align.mirrored(hv, hf)
    labels = np.concatenate((labels, labels))
    raw = (full_v - affine[3]) @ np.linalg.inv(affine[:3])
    t = step(f"body of {len(full_f)} faces labelled", t)
    say("Photo colours: projecting the paint faces into the photo", 0.6)
    photo, alpha = load_cutout(request["cutout"])
    result = photocolour.detect(full_v, full_f, labels, raw, request["camera"], photo, alpha)
    result["outlines_drawn"] = len(shapes)
    step(f"colours {result}", t)
    return result


TRUSTED_IOU = 0.85        # below this the camera is too far off to read parts from the photo


def detect_parts(folder, request):
    """Propose the outlines of a model's parts from its shape and, with a good camera, its photo."""
    from . import align, detect, rectify

    t = step("parts: loading")
    say("Finding parts: loading the mesh", 0.05)
    half = np.load(request["half"])
    full_v, full_f = align.mirrored(half["v"], half["f"])
    views = rectify.shape_views(full_v, full_f, request["views"])
    t = step("shape views drawn", t)
    camera, problems = request.get("camera"), []
    trusted = camera and (camera["iou"] >= TRUSTED_IOU or camera.get("manual"))
    if trusted:
        try:
            say("Finding parts: laying the photo onto the car", 0.25)
            v, f = load_mesh(request["mesh"])
            v, f = reduce_faces(v, f, VIEW_FACES * 2)
            aligned = align_mesh(v, request["align"])[0]
            # the affine map from the shape mesh's frame to game axes, to take the body back for the camera
            affine = np.linalg.lstsq(np.column_stack((v, np.ones(len(v)))), aligned, rcond=None)[0]
            raw = (full_v - affine[3]) @ np.linalg.inv(affine[:3])
            photo, alpha = load_cutout(request["cutout"])
            rectify.add_photo(views, full_v, full_f, raw, camera, photo, alpha)
            seen = {n: round(float((w["weight"] > 0).sum() / max(1, w["surface"].sum())), 2) for n, w in views.items()}
            t = step(f"photo laid onto the views (camera IoU {camera['iou']}); share seen {seen}", t)
        except Exception as exc:  # noqa: BLE001  the shape alone still gives proposals
            traceback.print_exc()
            problems.append(f"The photo could not be used ({type(exc).__name__}); parts come from the shape alone.")
            for view in views.values():
                view.pop("rgb", None)
                view.pop("weight", None)
    elif camera:
        problems.append(f"The camera fit is weak (IoU {camera['iou']:.2f}), so the photo was not used. "
                        "Align the camera by hand and detect again.")
    else:
        problems.append("There is no camera for this photo, so parts come from the shape alone.")
    say("Finding parts", 0.6)
    result = detect.detect(views, request["wheels"], log=lambda text: print(text, flush=True))
    result["problems"] = problems + result["problems"]
    step(f"{len(result['parts'])} parts proposed; problems {result['problems']}", t)
    return result


def body_mesh(path):
    """The triangles of the body of a built model."""
    from .glb import read_glb

    nodes = read_glb(path)
    corners = np.concatenate([p["positions"][p["indices"]].reshape(-1, 3) for p in nodes["body"]["primitives"]])
    return np.asarray(corners, np.float64), np.arange(len(corners)).reshape(-1, 3)


def segment_parts(folder, request):
    """Take the outlines of the finder's parts from the pieces of the segmented low-poly body where they agree."""
    from . import match, partseg, rectify

    t = step("segment: loading the low-poly body")
    v, f = body_mesh(request["built"])
    cache = Path(request["cache"])
    found = None
    if cache.exists():
        try:
            found = partseg.load(cache)
            step(f"segment: pieces of this build are stored already ({len(found['pieces'])})")
        except Exception:  # noqa: BLE001  a damaged cache is made again
            traceback.print_exc()
    if found is None:
        found = partseg.segment(v, f, log=lambda text: print(text, flush=True), progress=say)
        partseg.save(cache, found)
        t = step(f"segment: {len(found['pieces'])} pieces", t)
    say("Segmentation: matching the pieces to the parts", 0.93)
    views = rectify.shape_views(v, f, request["views"])
    parts, summary = match.match(request["parts"], views, found["points"], found["normals"], found["pieces"],
                                 log=lambda text: print(text, flush=True), tuning=request.get("tuning"))
    step(f"segment: {summary}", t)
    return {"parts": parts, **summary}


TASKS = {"segment": segment_parts, "detect": detect_parts, "prepare": prepare, "build": build_model, "edges": edges, "score": score_mesh, "colours": photo_colours,
         "refine": refine_camera}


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
