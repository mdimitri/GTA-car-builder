"""HTTP routes for the game model: alignment, drawn outlines, low-poly build and export."""
import functools
import hashlib
import json
import logging
import math
import shutil
import threading
import time
from pathlib import Path

from fastapi import Body, HTTPException
from fastapi.responses import FileResponse

from . import APP_ID, VERSION, config, exporter, logs
from .jobs import git_state
from .lowpoly import spec as specs
from .lowpoly.run import TaskError, run_task

PREPARED_FILES = ("half.npz", "view.glb", "side.png", "front.png", "rear.png")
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
    if "side" in body:
        if body["side"] not in (1, -1):
            raise HTTPException(422, "side: must be 1 (right) or -1 (left)")
        align["side"] = body["side"]
    if "fit" in body:
        if body["fit"] not in ("box", "length"):
            raise HTTPException(422, "fit: must be box or length")
        align["fit"] = body["fit"]
    return align


def check_wheels(body, current):
    wheels = dict(current)
    for name, low, high in (("front_x", -10, 10), ("rear_x", -10, 10), ("radius", 0.1, 1.2),
                            ("width", 0.05, 0.8), ("z", 0.1, 3)):
        if name in body:
            wheels[name] = round(number(body[name], name, low, high), 4)
    if wheels["front_x"] - wheels["rear_x"] < 2 * wheels["radius"]:
        raise HTTPException(422, "the front axle must be ahead of the rear axle by more than a wheel")
    return wheels


def colour(value):
    text = str(value or "")
    if not config.HEX_COLOUR.fullmatch(text):
        raise HTTPException(422, "paint: must be a colour like #8a1f24")
    return [int(text[i:i + 2], 16) for i in (1, 3, 5)]


def register(app, db, store, data, state, need):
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

    def task(folder, request, model_id):
        with lock:
            try:
                return run_task(folder, request, name=f"model-{model_id}")
            except TaskError as exc:
                logs.event(f"model-{model_id}", "%s failed: %s", request["task"], exc, level=logging.ERROR)
                raise HTTPException(422, str(exc))

    def prepare(model_id, job, align):
        """Prepare into a scratch folder and swap in only on success, so a failure changes nothing."""
        mesh = store.path(job["output_sha256"], "glb")
        if not mesh.exists():
            raise HTTPException(404, "the shape mesh is missing from the data folder")
        folder = folder_of(model_id)
        scratch = folder / "new"
        shutil.rmtree(scratch, ignore_errors=True)
        info = task(scratch, {"task": "prepare", "mesh": str(mesh), **align}, model_id)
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

    def model_view(model_id):
        model = need("model", model_id)
        spec = latest_spec(model_id)
        model["vehicle_name"] = db.get("vehicle", model["vehicle_id"])["name"]
        model["spec"] = spec["data"]
        model["spec_id"] = spec["id"]
        model["spec_warnings"] = specs.warnings(spec["data"])
        model["spec_versions"] = db.query("SELECT id, created_at FROM spec WHERE model_id=? ORDER BY id DESC LIMIT 200",
                                          (model_id,))
        model["builds"] = [build_row(r) for r in
                           db.query("SELECT * FROM build WHERE model_id=? ORDER BY id DESC LIMIT 50", (model_id,))]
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
                                   "side": 1, "fit": "box"})
        model_id = db.insert("model", vehicle_id=job["vehicle_id"], job_id=job["id"], align=align, deleted=1)
        logs.event(f"model-{model_id}", "created from shape job %s (mesh sha %s), alignment %s", job["id"],
                   job["output_sha256"][:16], align)
        folder_of(model_id).mkdir(parents=True, exist_ok=True)
        info = prepare(model_id, job, align)  # on failure the row stays hidden
        db.update("model", model_id, info=info, wheels=info["wheels"], deleted=0)
        return {"id": model_id}

    @app.get("/api/models/{model_id}")
    def get_model(model_id: int):
        return model_view(model_id)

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

    @app.post("/api/models/{model_id}/build")
    @exclusive
    def build(model_id: int, body: dict = Body(default={})):
        model = need("model", model_id)
        profile = state["settings"]["profile"]
        paint = body.get("paint") or profile["paint"]
        options = {"target": profile["target_triangles"], "limit": profile["triangle_limit"],
                   "wheel_segments": profile["wheel_segments"], "paint": colour(paint)}
        if "target" in body:
            options["target"] = int(number(body["target"], "target", 800, options["limit"]))
        spec = latest_spec(model_id)
        half = folder_of(model_id) / "half.npz"
        scratch = folder_of(model_id) / "build"
        shutil.rmtree(scratch, ignore_errors=True)
        started = time.time()
        report = task(scratch, {"task": "build", "half": str(half), "wheels": model["wheels"],
                                "spec": spec["data"], "options": options}, model_id)
        glb_sha = store.put_file(scratch / "model.glb", "glb")
        preview_sha = store.put_file(scratch / "preview.jpg", "jpg")
        job = db.get("job", model["job_id"])
        manifest = {
            "stage": "low-poly",
            "app": {"name": APP_ID, "version": VERSION, "code": git_state()},
            "shape_job": {"id": job["id"], "mesh_sha256": job["output_sha256"], "manifest": job["manifest"]},
            "prepared_half_sha256": hashlib.sha256(half.read_bytes()).hexdigest(),
            "align": model["align"], "wheels": model["wheels"], "spec_id": spec["id"], "spec": spec["data"],
            "options": options, "report": report, "outputs": {"model.glb": glb_sha, "preview.jpg": preview_sha},
            "started": started, "duration_seconds": round(time.time() - started, 1),
        }
        build_id = db.insert("build", model_id=model_id, spec_id=spec["id"], options=options, report=report,
                             output_sha256=glb_sha, preview_sha256=preview_sha, manifest=manifest)
        shutil.rmtree(scratch, ignore_errors=True)
        logs.event(f"model-{model_id}", "build %s stored: glb sha %s, preview sha %s, %.1f s", build_id, glb_sha[:16],
                   preview_sha[:16], time.time() - started)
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

    @app.get("/api/builds/{build_id}/manifest.json")
    def build_manifest(build_id: int):
        return need("build", build_id)["manifest"]

    @app.post("/api/builds/{build_id}/export")
    @exclusive
    def export_build(build_id: int, body: dict = Body(...)):
        row = need("build", build_id)
        model = need("model", row["model_id"])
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
