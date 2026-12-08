"""HTTP routes for the game model: alignment, drawn outlines, low-poly build and export."""
import contextlib
import functools
import hashlib
import json
import logging
import math
import shutil
import threading
import time
from pathlib import Path

import numpy as np
from fastapi import Body, HTTPException
from fastapi.responses import FileResponse

from . import APP_ID, VERSION, config, exporter, logs
from .jobs import git_state
from .lowpoly.build import underside
from .lowpoly import align as shapes3d, detect as part_finder, error, match as matching, params as build_params, partseg, spec as specs
from .lowpoly.glb import read_glb
from .lowpoly.run import TaskError, run_task
from .variation import vary_build

PREPARED_FILES = ("half.npz", "view.glb", "side.png", "front.png", "rear.png",
                  "side_edges.json", "front_edges.json", "rear_edges.json")
COLOUR_NAMES = ("paint", "roof", "trim")
log = logging.getLogger("vb.models")
DIMENSIONS = ("length", "width", "height", "wheel_radius", "wheel_width")
WHEEL_FIELDS = ("front_x", "rear_x", "radius", "width", "z")


def number(value, name, low, high):
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{name}: must be a number")
    if not math.isfinite(out) or not low <= out <= high:
        raise HTTPException(422, f"{name}: must be from {low} to {high}")
    return out


def check_align(body, base):
    """Merge the requested alignment over `base` and validate every field."""
    align = {**base, "dims": dict(base["dims"])}
    given = body.get("dims") or {}
    for name in DIMENSIONS:
        if name in given:
            low, high = config.PROFILE_RANGES[name]
            align["dims"][name] = number(given[name], name, low, high)
    if "front_flip" in body:
        align["front_flip"] = bool(body["front_flip"])
    if "turn" in body:
        if body["turn"] not in (0, 90, 180, 270, "auto"):
            raise HTTPException(422, "turn: must be 0, 90, 180, 270 or auto")
        align["turn"] = body["turn"]
    if "side" in body:
        if body["side"] not in (1, -1, "auto"):
            raise HTTPException(422, "side: must be 1 (right), -1 (left) or auto")
        align["side"] = body["side"]
    if "fit" in body:
        if body["fit"] not in ("box", "length"):
            raise HTTPException(422, "fit: must be box or length")
        align["fit"] = body["fit"]
    return align


def check_wheels(body, current):
    wheels = shapes3d.complete(current)
    for name, low, high in (("front_x", -10, 10), ("rear_x", -10, 10), ("radius", 0.1, 1.2),
                            ("rear_radius", 0.1, 1.2), ("front_y", 0.05, 1.5), ("rear_y", 0.05, 1.5),
                            ("width", 0.05, 0.8), ("z", 0.1, 3), ("cut_scale", 1.0, 1.8), ("cut_depth", 0.0, 0.6),
                            ("cut_below", 0, 1)):
        if name in body:
            wheels[name] = round(number(body[name], name, low, high), 4)
    wheels["cut_below"] = int(wheels["cut_below"] > 0.5)
    if wheels["front_x"] - wheels["rear_x"] < wheels["radius"] + wheels["rear_radius"]:
        raise HTTPException(422, "the front axle must be ahead of the rear axle by more than a wheel")
    return wheels


def colour(value):
    text = str(value or "")
    if not config.HEX_COLOUR.fullmatch(text):
        raise HTTPException(422, "paint: must be a colour like #8a1f24")
    return [int(text[i:i + 2], 16) for i in (1, 3, 5)]


def check_colours(body, current):
    """Merge chosen swatches over the saved ones. null clears a colour."""
    out = dict(current)
    for name in COLOUR_NAMES:
        if name in body:
            if body[name] in (None, ""):
                out.pop(name, None)
            else:
                colour(body[name])
                out[name] = str(body[name]).lower()
    return out


def register(app, db, store, data, state, need, scorer):
    root = data / "models"
    root.mkdir(parents=True, exist_ok=True)
    lock = threading.RLock()  # one mesh change at a time: tasks use every core and share scratch folders

    def exclusive(function):
        @functools.wraps(function)
        def run(*args, **kwargs):
            with lock:
                return function(*args, **kwargs)
        return run

    def folder_of(model_id):
        return root / str(model_id)

    titles = {"prepare": "Preparing the mesh", "build": "Low-poly build", "edges": "Finding creases",
              "colours": "Photo colours", "detect": "Finding parts",
              "segment": "Segmenting the low-poly car"}

    def task(folder, request, model_id):
        with lock:
            try:
                return run_task(folder, request, name=f"model-{model_id}",
                                title=f"{titles.get(request['task'], request['task'])}, model {model_id}")
            except TaskError as exc:
                logs.event(f"model-{model_id}", "%s failed: %s", request["task"], exc, level=logging.ERROR)
                raise HTTPException(422, str(exc))

    def camera_of(job):
        """The camera fitted to the job's photo, fitting it now if needed or poor; None if that fails."""
        if not job.get("camera") or (job["camera"]["iou"] < 0.9 and not job["camera"].get("manual")):
            try:
                job = scorer.score(job["id"])
            except (ValueError, TaskError) as exc:
                log.warning("no camera for job %s, orientation comes from the shape alone: %s", job["id"], exc)
                return None
        return job["camera"]

    def prepare(model_id, job, align):
        """Prepare into a scratch folder and swap in only on success, so a failure changes nothing."""
        mesh = store.path(job["output_sha256"], "glb")
        if not mesh.exists():
            raise HTTPException(404, "the shape mesh is missing from the data folder")
        folder = folder_of(model_id)
        scratch = folder / "new"
        shutil.rmtree(scratch, ignore_errors=True)
        request = {"task": "prepare", "mesh": str(mesh), **align}
        if "auto" in (align.get("turn"), align["side"]):
            request["camera"] = camera_of(job)
        info = task(scratch, request, model_id)
        align.update({k: info[k] for k in ("turn", "side", "front_flip")})  # "auto" becomes what was found
        for name in PREPARED_FILES:
            (scratch / name).replace(folder / name)
        shutil.rmtree(scratch, ignore_errors=True)
        return info

    def latest_spec(model_id):
        row = db.one("SELECT * FROM spec WHERE model_id=? ORDER BY id DESC LIMIT 1", (model_id,))
        return row or {"id": None, "data": specs.empty()}

    def build_row(row):
        row = dict(row)
        row.pop("manifest", None)
        return row

    def saved_settings(model):
        saved = model.get("settings") or {}
        return {"build": saved.get("build") or {}, "colours": saved.get("colours") or {}}

    def build_values(model):
        """The build settings of a model: the profile's defaults with what was saved on top."""
        return {**build_params.defaults(state["settings"]["profile"]), **saved_settings(model)["build"]}

    def half_sha(model_id):
        return hashlib.sha256((folder_of(model_id) / "half.npz").read_bytes()).hexdigest()

    def painted(model_id):
        """(weights or None, True if there are weights for an older prepared mesh)."""
        path = folder_of(model_id) / "weights.npz"
        if not path.exists():
            return None, False
        with np.load(path) as stored_weights:
            if str(stored_weights["half"]) != half_sha(model_id):
                return None, True
            return stored_weights["w"], False

    def changes_since_build(model_id):
        """What the newest build does not include yet, so the page can say when to rebuild. [] if never built."""
        rows = db.query("SELECT * FROM build WHERE model_id=? ORDER BY id DESC LIMIT 1", (model_id,))
        if not rows:
            return []
        model = need("model", model_id)
        used, options = rows[0].get("manifest") or {}, rows[0]["options"]
        out = []
        half = folder_of(model_id) / "half.npz"
        if used.get("prepared_half_sha256") and half.exists() and used["prepared_half_sha256"] != half_sha(model_id):
            out.append("size or orientation")
        if used.get("wheels") and shapes3d.complete(used["wheels"]) != shapes3d.complete(model["wheels"]):
            out.append("wheels")

        def outline(spec):  # accepting a proposal changes where it came from, not what is built
            return [(s["kind"], s["view"], s.get("group"), s["points"]) for s in spec["shapes"]]

        if used.get("spec") and outline(used["spec"]) != outline(latest_spec(model_id)["data"]):
            out.append("parts")
        weights = painted(model_id)[0] if half.exists() else None
        then = used.get("painted_weights_sha256")
        if weights is not None and np.any(weights):
            same = then == hashlib.sha256(weights.tobytes()).hexdigest()
        else:  # nothing painted, or everything erased again
            with np.load(half) as stored_half:
                blank = np.zeros(len(stored_half["v"]), np.float32)
            same = then in (None, hashlib.sha256(blank.tobytes()).hexdigest())
        if not same:
            out.append("painted detail")
        # a variation moved some values by itself; compare with what the sliders said then
        moved = (used.get("variation") or {}).get("changed") or {}
        now = build_values(model)
        if any(name in options and abs(float(moved.get(name, [options[name]])[0]) - float(now[name])) > 1e-9
               for name in now):
            out.append("build settings")
        profile, chosen = state["settings"]["profile"], saved_settings(model)["colours"]
        wanted = {"paint": colour(chosen.get("paint") or profile["paint"]),
                  "roof": colour(chosen["roof"]) if chosen.get("roof") else None,
                  "trim_colour": colour(chosen["trim"]) if chosen.get("trim") else None}
        if any(name in options and options[name] != value for name, value in wanted.items()):
            out.append("colours")
        return out

    def model_view(model_id):
        model = need("model", model_id)
        spec = latest_spec(model_id)
        model["vehicle_name"] = db.get("vehicle", model["vehicle_id"])["name"]
        if model["wheels"]:
            model["wheels"] = shapes3d.complete(model["wheels"])
        model["spec"] = spec["data"]
        model["spec_id"] = spec["id"]
        model["spec_warnings"] = specs.warnings(spec["data"])
        model["spec_versions"] = db.query("SELECT id, created_at FROM spec WHERE model_id=? ORDER BY id DESC LIMIT 200",
                                          (model_id,))
        model["builds"] = [build_row(r) for r in
                           db.query("SELECT * FROM build WHERE model_id=? ORDER BY id DESC LIMIT 50", (model_id,))]
        model["build_params"] = build_params.PARAMS
        model["segmentation_missing"] = partseg.missing()
        model["part_tuning"] = matching.TUNING
        model["build_defaults"] = build_params.defaults(state["settings"]["profile"])
        model["build_values"] = build_values(model)
        model["colours"] = saved_settings(model)["colours"]
        weights, stale = painted(model_id)
        model["painted_vertices"] = 0 if weights is None else int(np.count_nonzero(weights))
        model["painting_outdated"] = stale
        model["changes"] = changes_since_build(model_id)
        job = db.get("job", model["job_id"])
        model["score"] = job["score"]
        return model

    @app.post("/api/models")
    @exclusive
    def add_model(body: dict = Body(...)):
        """Start (or reopen) the game model of a finished shape job."""
        job = need("job", body.get("job_id"))
        if job["state"] != "succeeded":
            raise HTTPException(409, "that job has no mesh yet")
        existing = db.one("SELECT id FROM model WHERE job_id=? AND deleted=0", (job["id"],))
        if existing:
            return {"id": existing["id"]}
        profile = state["settings"]["profile"]
        align = check_align(body, {"dims": {k: profile[k] for k in DIMENSIONS}, "front_flip": False,
                                   "turn": "auto", "side": "auto",
                                   # the profile's sizes are generic, so only real sizes may stretch the mesh
                                   "fit": "box" if body.get("dims") else "length"})
        model_id = db.insert("model", vehicle_id=job["vehicle_id"], job_id=job["id"], align=align, deleted=1)
        logs.event(f"model-{model_id}", "created from shape job %s (mesh sha %s), alignment %s", job["id"],
                   job["output_sha256"][:16], align)
        folder_of(model_id).mkdir(parents=True, exist_ok=True)
        info = prepare(model_id, job, align)  # on failure the row stays hidden
        db.update("model", model_id, align=align, info=info, wheels=info["wheels"], deleted=0)
        return {"id": model_id}

    @app.get("/api/models/{model_id}")
    def get_model(model_id: int):
        return model_view(model_id)

    @app.get("/api/models/{model_id}/changes")
    def get_changes(model_id: int):
        need("model", model_id)
        return {"changes": changes_since_build(model_id)}

    @app.put("/api/models/{model_id}/align")
    @exclusive
    def set_align(model_id: int, body: dict = Body(...)):
        model = need("model", model_id)
        align = check_align(body, model["align"])
        logs.event(f"model-{model_id}", "alignment change %s -> %s", model["align"], align)
        info = prepare(model_id, need("job", model["job_id"]), align)
        db.update("model", model_id, align=align, info=info, wheels=info["wheels"])
        return model_view(model_id)

    @app.put("/api/models/{model_id}/wheels")
    def set_wheels(model_id: int, body: dict = Body(...)):
        model = need("model", model_id)
        wheels = check_wheels(body, model["wheels"])
        logs.event(f"model-{model_id}", "wheels %s -> %s", model["wheels"], wheels)
        db.update("model", model_id, wheels=wheels)
        return model_view(model_id)

    @app.post("/api/models/{model_id}/wheels/fit")
    @exclusive
    def fit_wheels(model_id: int):
        """Find the tyres in the prepared mesh again; the cut settings stay as they are."""
        model = need("model", model_id)
        with np.load(folder_of(model_id) / "half.npz") as half:
            v, f = half["v"], half["f"]
        dims = model["align"]["dims"]
        guess = shapes3d.fit_wheels(v, dims["wheel_radius"], dims["wheel_width"])
        kept = {k: model["wheels"][k] for k in ("width", "cut_scale", "cut_depth", "cut_below") if k in model["wheels"]}
        wheels = shapes3d.complete({**shapes3d.find_wheels(v, f, guess), **kept})
        logs.event(f"model-{model_id}", "wheels found again %s -> %s", model["wheels"], wheels)
        db.update("model", model_id, wheels=wheels)
        return model_view(model_id)

    @app.get("/api/models/{model_id}/view.glb")
    def view_glb(model_id: int):
        need("model", model_id)
        return FileResponse(folder_of(model_id) / "view.glb", media_type="model/gltf-binary")

    @app.get("/api/models/{model_id}/views/{view}.png")
    def view_png(model_id: int, view: str):
        need("model", model_id)
        if view not in specs.VIEWS:
            raise HTTPException(404, "no such view")
        return FileResponse(folder_of(model_id) / f"{view}.png", media_type="image/png")

    @app.put("/api/models/{model_id}/spec")
    def set_spec(model_id: int, body: dict = Body(...)):
        need("model", model_id)
        try:
            clean = specs.validate(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        current = latest_spec(model_id)
        spec_id = current["id"]
        if clean != current["data"]:
            spec_id = db.insert("spec", model_id=model_id, data=clean)
            logs.event(f"model-{model_id}", "outlines version %s saved: %s shape(s), sha %s", spec_id,
                       len(clean["shapes"]), logs.digest(clean))
        return {"spec_id": spec_id, "warnings": specs.warnings(clean)}

    @app.get("/api/models/{model_id}/specs/{spec_id}")
    def get_spec(model_id: int, spec_id: int):
        row = need("spec", spec_id)
        if row["model_id"] != model_id:
            raise HTTPException(404, "no such spec")
        return row["data"]

    # ---- build settings, colours, painted detail -----------------------------------------------

    @app.put("/api/models/{model_id}/settings")
    def set_settings(model_id: int, body: dict = Body(...)):
        """Save sliders ("build") and swatches ("colours"). "reset_build": true goes back to the defaults."""
        model = need("model", model_id)
        saved = saved_settings(model)
        if body.get("reset_build"):
            saved["build"] = {}
        try:
            saved["build"].update(build_params.check(body.get("build") or {}))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        saved["colours"] = check_colours(body.get("colours") or {}, saved["colours"])
        db.update("model", model_id, settings=saved)
        logs.event(f"model-{model_id}", "settings saved: %s", saved)
        return model_view(model_id)

    @app.get("/api/models/{model_id}/paintmesh")
    def paint_mesh(model_id: int):
        """The prepared half mesh and its painted detail weights, for the brush."""
        need("model", model_id)
        with np.load(folder_of(model_id) / "half.npz") as half:
            v, f = half["v"], half["f"]
        weights, stale = painted(model_id)
        return {"half": half_sha(model_id), "outdated": stale,
                "vertices": np.round(v, 5).reshape(-1).tolist(), "faces": f.reshape(-1).tolist(),
                "weights": [0] * len(v) if weights is None else np.round(weights, 3).tolist()}

    @app.get("/api/models/{model_id}/errormap")
    @exclusive
    def error_map(model_id: int):
        """How far the newest build is from the prepared mesh, per vertex of the brush's mesh."""
        model = need("model", model_id)
        rows = db.query("SELECT * FROM build WHERE model_id=? ORDER BY id DESC LIMIT 1", (model_id,))
        if not rows:
            raise HTTPException(404, "build the model once first; the map shows where that build is off")
        path = store.path(rows[0]["output_sha256"], "glb")
        if not path.exists():
            raise HTTPException(404, "the newest build's file is missing; build again")
        with np.load(folder_of(model_id) / "half.npz") as half:
            v = half["v"]
        started = time.time()
        body = read_glb(path).get("body")
        if not body:
            raise HTTPException(422, "the newest build has no body; build again")
        corners = np.concatenate([p["positions"][p["indices"]].reshape(-1, 3) for p in body["primitives"]]).astype(np.float64)
        faces = np.arange(len(corners)).reshape(-1, 3)
        mm = error.at_vertices(v, corners, faces, model["wheels"])
        if build_values(model)["flat_underside"]:  # flattened on purpose: not an error to paint
            with np.load(folder_of(model_id) / "half.npz") as half:
                mm[underside(v, half["f"])[0]] = -1
        used = mm[mm >= 0]
        scale = error.nice_scale(float(np.percentile(used, 98))) if len(used) else 5
        logs.event(f"model-{model_id}", "error map of build %s: %s vertices, mean %.1f mm, scale %s mm, %.1f s",
                   rows[0]["id"], len(used), used.mean() if len(used) else 0, scale, time.time() - started)
        return {"build": rows[0]["id"], "half": half_sha(model_id), "mm": np.round(mm, 1).tolist(), "scale_mm": scale}

    @app.put("/api/models/{model_id}/weights")
    @exclusive
    def set_weights(model_id: int, body: dict = Body(...)):
        need("model", model_id)
        with np.load(folder_of(model_id) / "half.npz") as half:
            count = len(half["v"])
        if body.get("half") != half_sha(model_id):
            raise HTTPException(409, "the mesh was prepared again; reload before painting")
        try:
            weights = np.asarray(body.get("weights"), np.float64)
            assert weights.shape == (count,) and np.isfinite(weights).all()
        except (TypeError, ValueError, AssertionError):
            raise HTTPException(422, f"weights: need {count} numbers")
        weights = np.clip(weights, -1, 1).astype(np.float32)
        path = folder_of(model_id) / "weights.npz"
        old = path.with_name("weights.previous.npz")
        if path.exists() and painted(model_id)[1]:
            path.replace(old)  # painted on an earlier prepared mesh: keep it aside
        np.savez_compressed(path, w=weights, half=half_sha(model_id))
        more, less = int((weights > 0).sum()), int((weights < 0).sum())
        logs.event(f"model-{model_id}", "detail painting saved: %s vertices more detail, %s less, of %s",
                   more, less, count)
        return {"more": more, "less": less}

    @app.get("/api/models/{model_id}/edges/{view}")
    def view_edges(model_id: int, view: str):
        """Crease points of a drawing view, for snapping."""
        model = need("model", model_id)
        if view not in specs.VIEWS:
            raise HTTPException(404, "no such view")
        path = folder_of(model_id) / f"{view}_edges.json"
        if not path.exists():  # prepared before crease maps existed
            with lock:
                if not path.exists():
                    scratch = folder_of(model_id) / "edges"
                    task(scratch, {"task": "edges", "half": str(folder_of(model_id) / "half.npz"),
                                   "views": model["info"]["views"]}, model_id)
                    for name in specs.VIEWS:
                        (scratch / f"{name}_edges.json").replace(folder_of(model_id) / f"{name}_edges.json")
                    shutil.rmtree(scratch, ignore_errors=True)
        return FileResponse(path, media_type="application/json")

    @app.post("/api/models/{model_id}/colours/detect")
    def detect_colours(model_id: int):
        """Paint, roof and trim colour from the photo. They are only suggestions until saved."""
        model = need("model", model_id)
        job = db.get("job", model["job_id"])
        if not job["camera"] or (job["camera"]["iou"] < 0.9 and not job["camera"].get("manual")):
            try:
                job = scorer.score(job["id"])
            except (ValueError, TaskError) as exc:
                raise HTTPException(422, f"camera fit failed: {exc}")
        cutout = db.get("cutout", job["cutout_id"])
        scratch = folder_of(model_id) / "colours"
        with lock:
            shutil.rmtree(scratch, ignore_errors=True)
            found = task(scratch, {"task": "colours", "mesh": str(store.path(job["output_sha256"], "glb")),
                                   "cutout": str(store.path(cutout["sha256"], "png")), "camera": job["camera"],
                                   "align": model["align"], "wheels": model["wheels"],
                                   "half": str(folder_of(model_id) / "half.npz"),
                                   "spec": latest_spec(model_id)["data"]}, model_id)
            shutil.rmtree(scratch, ignore_errors=True)
        logs.event(f"model-{model_id}", "colours from the photo: %s", found)
        return {**found, "iou": job["camera"]["iou"]}

    @app.post("/api/models/{model_id}/parts/detect")
    @exclusive
    def detect_parts(model_id: int, body: dict = Body(default={})):
        """Proposed outlines of windows, lamps, plates and the other parts, merged with the drawn ones.

        Nothing is saved here. body: {"spec": the editor's current spec; without it the saved one,
        "segment": true to take the outlines from the segmented pieces of the newest build where they agree,
        "tuning": values of match.TUNING}.
        """
        model = need("model", model_id)
        job = db.get("job", model["job_id"])
        try:
            current = specs.validate(body["spec"]) if body.get("spec") else latest_spec(model_id)["data"]
            tuning = matching.check_tuning(body.get("tuning"))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        built = None
        if body.get("segment"):
            if partseg.missing():
                raise HTTPException(422, f"part segmentation is not installed: {partseg.missing()}. "
                                         "Run setup.ps1 -Parts.")
            rows = db.query("SELECT * FROM build WHERE model_id=? ORDER BY id DESC LIMIT 1", (model_id,))
            built = store.path(rows[0]["output_sha256"], "glb") if rows else None
            if not built or not built.exists():
                raise HTTPException(422, "segmentation works on the low-poly car; build the model first")
        mesh = store.path(job["output_sha256"], "glb")
        if not mesh.exists() or not (folder_of(model_id) / "half.npz").exists():
            raise HTTPException(404, "the mesh of this model is missing; prepare it again under Mesh")
        camera = camera_of(job)
        cutout = db.get("cutout", job["cutout_id"])
        path = store.path(cutout["sha256"], "png") if cutout else None
        scratch = folder_of(model_id) / "parts"
        shutil.rmtree(scratch, ignore_errors=True)
        found = task(scratch, {"task": "detect", "mesh": str(mesh),
                               "cutout": str(path), "camera": camera if path and path.exists() else None,
                               "align": model["align"], "wheels": shapes3d.complete(model["wheels"]),
                               "views": model["info"]["views"],
                               "half": str(folder_of(model_id) / "half.npz")}, model_id)
        shutil.rmtree(scratch, ignore_errors=True)
        logs.event(f"model-{model_id}", "parts detected: %s", [(p["kind"], p["view"], p["source"], p["confidence"])
                                                              for p in found["parts"]])
        sure = [p for p in found["parts"] if p["confidence"] >= tuning["min_confidence"]]
        if len(sure) < len(found["parts"]):
            logs.event(f"model-{model_id}", "parts left out as less certain than %s: %s",
                       tuning["min_confidence"], len(found["parts"]) - len(sure))
            found["parts"] = sure
        segmented = None
        if built:
            segmented = segment(model, built, found, tuning)
        merged, added, skipped, replaced = part_finder.merge(current, found["parts"])
        logs.event(f"model-{model_id}", "parts merged: %s added, %s left out for hand-drawn ones, %s earlier "
                   "proposals replaced", added, skipped, replaced)
        return {"spec": merged, "added": added, "skipped": skipped, "replaced": replaced,
                "problems": found["problems"], "facts": found["facts"], "segmented": segmented}

    def segment(model, built, found, tuning):
        """Refine found["parts"] with the segmentation of the build. A failure leaves them as the finder had them."""
        model_id = model["id"]
        cache = folder_of(model_id) / f"pieces-{logs.digest(built)[:16]}.npz"
        scratch = folder_of(model_id) / "segment"
        shutil.rmtree(scratch, ignore_errors=True)
        request = {"task": "segment", "built": str(built), "views": model["info"]["views"], "parts": found["parts"],
                   "cache": str(cache), "tuning": tuning}
        try:
            # the card is only needed when the pieces of this build are not stored yet
            with (contextlib.nullcontext() if cache.exists() else app.state.manager.borrow_gpu()):
                for old in folder_of(model_id).glob("pieces-*.npz"):
                    if old != cache:
                        old.unlink(missing_ok=True)
                result = run_task(scratch, request, timeout=1200, name=f"model-{model_id}",
                                  title=f"{titles['segment']}, model {model_id}")
        except (ValueError, TaskError) as exc:
            logs.event(f"model-{model_id}", "segmentation failed: %s", exc, level=logging.ERROR)
            found["problems"].insert(0, f"Segmentation did not run: {exc}")
            return None
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        found["parts"] = result.pop("parts")
        logs.event(f"model-{model_id}", "segmentation: %s", result)
        return result

    # ---- build and export ----------------------------------------------------------------------

    @app.post("/api/models/{model_id}/build")
    @exclusive
    def build(model_id: int, body: dict = Body(default={})):
        model = need("model", model_id)
        profile = state["settings"]["profile"]
        saved = saved_settings(model)
        try:
            given = build_params.check({**(body.get("settings") or {}),
                                        **({"target": body["target"]} if "target" in body else {})})
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        saved["build"].update(given)
        saved["colours"] = check_colours(body.get("colours") or {}, saved["colours"])
        if body.get("paint"):
            saved["colours"] = check_colours({"paint": body["paint"]}, saved["colours"])
        values = {**build_params.defaults(profile), **saved["build"]}
        if values["target"] > values["limit"]:
            raise HTTPException(422, "target: must not be above the triangle limit")
        variation = None
        if body.get("variation"):
            amount = number(body["variation"].get("amount", state["settings"]["vary_build"]), "amount", 0, 0.5)
            values, variation = vary_build(values, amount, body["variation"].get("seed"))
        if given or body.get("colours") or body.get("paint"):
            db.update("model", model_id, settings=saved)  # the sliders, not a variation's changed values
        chosen = saved["colours"]
        options = {**values, "paint": colour(chosen.get("paint") or profile["paint"]),
                   "roof": colour(chosen["roof"]) if chosen.get("roof") else None,
                   "trim_colour": colour(chosen["trim"]) if chosen.get("trim") else None}
        if variation:
            options["variation"] = variation
            logs.event(f"model-{model_id}", "build variation: %s", variation)
        spec = latest_spec(model_id)
        half = folder_of(model_id) / "half.npz"
        weights, stale = painted(model_id)
        if stale:
            logs.event(f"model-{model_id}", "painted detail belongs to an earlier prepared mesh and is not used",
                       level=logging.WARNING)
        scratch = folder_of(model_id) / "build"
        shutil.rmtree(scratch, ignore_errors=True)
        started = time.time()
        report = task(scratch, {"task": "build", "half": str(half), "wheels": model["wheels"],
                                "spec": spec["data"], "options": options,
                                "weights": str(folder_of(model_id) / "weights.npz")
                                if weights is not None else None}, model_id)
        if stale:
            report["warnings"].append("The painted detail belongs to an earlier size or orientation and was not "
                                      "used; paint again.")
        glb_sha = store.put_file(scratch / "model.glb", "glb")
        preview_sha = store.put_file(scratch / "preview.jpg", "jpg")
        heat_sha = store.put_file(scratch / "heat.glb", "glb")
        job = db.get("job", model["job_id"])
        manifest = {
            "stage": "low-poly",
            "app": {"name": APP_ID, "version": VERSION, "code": git_state()},
            "shape_job": {"id": job["id"], "mesh_sha256": job["output_sha256"], "manifest": job["manifest"]},
            "prepared_half_sha256": hashlib.sha256(half.read_bytes()).hexdigest(),
            "painted_weights_sha256": hashlib.sha256(weights.tobytes()).hexdigest() if weights is not None else None,
            "align": model["align"], "wheels": model["wheels"], "spec_id": spec["id"], "spec": spec["data"],
            "options": options, "variation": variation, "report": report,
            "outputs": {"model.glb": glb_sha, "preview.jpg": preview_sha, "heat.glb": heat_sha},
            "started": started, "duration_seconds": round(time.time() - started, 1),
        }
        build_id = db.insert("build", model_id=model_id, spec_id=spec["id"], options=options, report=report,
                             output_sha256=glb_sha, preview_sha256=preview_sha, heat_sha256=heat_sha,
                             manifest=manifest)
        shutil.rmtree(scratch, ignore_errors=True)
        distances = report["error"]
        logs.event(f"model-{model_id}", "build %s stored: glb sha %s, preview sha %s, %.1f s; error mean %s mm, "
                   "max %s mm", build_id, glb_sha[:16], preview_sha[:16], time.time() - started,
                   distances["mean_mm"], distances["max_mm"])
        return build_row(db.get("build", build_id))

    def stored(sha, ext, media, name=None):
        path = store.path(sha, ext)
        if not path.exists():
            raise HTTPException(404, "file is missing from the data folder")
        return FileResponse(path, media_type=media, filename=name)

    @app.get("/api/builds/{build_id}/model.glb")
    def build_glb(build_id: int):
        return stored(need("build", build_id)["output_sha256"], "glb", "model/gltf-binary", f"build{build_id}.glb")

    @app.get("/api/builds/{build_id}/preview.jpg")
    def build_preview(build_id: int):
        return stored(need("build", build_id)["preview_sha256"], "jpg", "image/jpeg")

    @app.get("/api/builds/{build_id}/heat.glb")
    def build_heat(build_id: int):
        row = need("build", build_id)
        if not row["heat_sha256"]:
            raise HTTPException(404, "this build has no error map")
        return stored(row["heat_sha256"], "glb", "model/gltf-binary")

    @app.get("/api/builds/{build_id}/manifest.json")
    def build_manifest(build_id: int):
        return need("build", build_id)["manifest"]

    @app.post("/api/builds/{build_id}/export")
    @exclusive
    def export_build(build_id: int, body: dict = Body(...)):
        row = need("build", build_id)
        model = need("model", row["model_id"])
        if "game" not in row["report"]:
            raise HTTPException(409, "this build is in the old file layout, which the game cannot read; build again")
        if not row["report"]["passed"] and not body.get("allow_failed"):
            raise HTTPException(409, "this build did not pass its checks")
        name = " ".join(str(body.get("name") or "").split())[:120] or db.get("vehicle", model["vehicle_id"])["name"]
        job = db.get("job", model["job_id"])
        photo = db.get("photo", job["photo_id"])
        settings = state["settings"]
        folder = settings["export_folder"] or str(data / "exports")
        glb, preview = store.path(row["output_sha256"], "glb"), store.path(row["preview_sha256"], "jpg")
        if not (glb.exists() and preview.exists()):
            raise HTTPException(404, "file is missing from the data folder")
        try:
            path = Path(folder)
            path = path if path.is_absolute() else config.ROOT / path
            result = exporter.export(path, name, model["id"], glb, preview, row["report"], photo, row["manifest"],
                                     replace=bool(body.get("replace")))
        except FileExistsError as exc:
            raise HTTPException(409, str(exc))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except OSError as exc:
            log.exception("export of build %s failed", build_id)
            raise HTTPException(500, f"could not write the export: {exc}"[:400])
        logs.event(f"model-{model['id']}", "build %s exported as %s to %s: %s", build_id, result["id"],
                   result["folder"], result["files"])
        return result

    @app.get("/api/vehicles/{vehicle_id}/models")
    def vehicle_models(vehicle_id: int):
        need("vehicle", vehicle_id)
        return db.query("SELECT id, job_id, created_at FROM model WHERE vehicle_id=? AND deleted=0 ORDER BY id DESC",
                        (vehicle_id,))

    return lock  # deleting must not run beside a preparation or a build
