"""The HTTP API and the static front end."""
import asyncio
import copy
import json
import logging
import mimetypes
import random
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Optional

import numpy as np
from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from . import APP_ID, VERSION, config, cutout as cutouts, logs, logs_api, models_api, scoring, sources
from .db import Database
from .events import hub
from .images import MAX_BYTES, BadImage, png_bytes, read_image
from .jobs import JobManager, latest_preview
from .store import Store
from .variation import vary_shape

# Windows can map .js to text/plain in the registry, which browsers refuse for modules.
mimetypes.add_type("text/javascript", ".js")
STATIC = Path(__file__).resolve().parent / "static"
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif")
MAX_FILES = 200
KEY_MASK = "********"
log = logging.getLogger("vb.app")


def clean_name(value, fallback="Unnamed vehicle"):
    name = " ".join(str(value or "").split())[:120]
    return name or fallback


def create_app(settings_path=config.SETTINGS_PATH, engine="hunyuan", remover=None,
               client_factory=None, start_worker=True, allowed_hosts=None):
    state = {"settings": config.load_settings(settings_path)}
    boot = copy.deepcopy(state["settings"])  # port and data folder apply after a restart
    data = config.data_dir(boot)
    logs.setup()
    logs.banner(boot, engine, data)
    db = Database(data / "builder.db")
    store = Store(data / "store")
    scorer = scoring.Scorer(db, store, data, lambda: state["settings"])
    # new meshes are ranked by themselves; the test engine's boxes only on request
    manager = JobManager(db, store, data, lambda: state["settings"], engine=engine,
                         on_success=scorer.later if engine != "fake" else None)
    hub.clear()
    closing = threading.Event()
    remover = remover or cutouts.Remover()
    client_factory = client_factory or (lambda: sources.Client(state["settings"]["contact"]))
    found = OrderedDict()  # search results by key: imports use these, never a URL from the browser
    found_lock = threading.Lock()
    hosts = allowed_hosts or {f"127.0.0.1:{boot['port']}", f"localhost:{boot['port']}"}

    @asynccontextmanager
    async def lifespan(_app):
        closing.clear()
        if start_worker:
            manager.start()
            if engine != "fake":
                scorer.refresh_poor()
        yield
        closing.set()
        manager.stop()

    app = FastAPI(title="Vehicle Builder", version=VERSION, lifespan=lifespan)
    app.state.db, app.state.store, app.state.manager = db, store, manager

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # A web page elsewhere must not be able to drive this app: check the Host name
        # (DNS rebinding) and require a custom header on anything that changes data (CSRF).
        if request.headers.get("host", "") not in hosts:
            return JSONResponse({"detail": "unknown host"}, status_code=400)
        if request.method not in ("GET", "HEAD") and request.headers.get("x-vb") != "1":
            return JSONResponse({"detail": "missing X-VB header"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-cache"
        return response

    logs_api.register(app)  # outermost: sees every request, also the refused ones

    def need(table, row_id):
        row = db.get(table, row_id)
        if not row or row.get("deleted"):
            raise HTTPException(404, f"no such {table}")
        return row

    def stored(sha, ext, media, download_name=None):
        path = store.path(sha, ext)
        if not path.exists():
            raise HTTPException(404, "file is missing from the data folder")
        return FileResponse(path, media_type=media, filename=download_name)

    # ---- health and settings --------------------------------------------------------------------

    @app.get("/api/health")
    def health():
        return {"app": APP_ID, "version": VERSION, "engine": engine}

    def public_settings():
        shown = copy.deepcopy(state["settings"])
        shown["api_keys"] = {k: KEY_MASK if v else "" for k, v in shown["api_keys"].items()}
        restart = [k for k in ("port", "data_folder") if state["settings"][k] != boot[k]]
        return {"settings": shown, "restart_needed": restart, "data_path": str(data),
                "rembg_models": config.REMBG_MODELS, "octree_choices": config.OCTREE_CHOICES,
                "decoder_choices": config.DECODER_CHOICES}

    @app.get("/api/settings")
    def get_settings():
        return public_settings()

    @app.put("/api/settings")
    def put_settings(body: dict = Body(...)):
        merged = copy.deepcopy(state["settings"])
        for key, value in body.items():
            if key == "api_keys" and isinstance(value, dict):
                merged[key].update({k: v for k, v in value.items() if v != KEY_MASK})
            elif key in ("sources", "profile") and isinstance(value, dict):
                merged[key].update(value)
            else:
                merged[key] = value
        clean, errors = config.validate(merged)
        if errors:
            raise HTTPException(422, "; ".join(f"{k}: {v}" for k, v in errors.items()))
        if clean["data_folder"] != state["settings"]["data_folder"]:
            try:
                config.data_dir(clean).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(422, f"data_folder: cannot create it ({exc.strerror})")
        config.save_settings(clean, settings_path)
        logs.remember_secrets(clean)
        log.info("settings saved: %s", logs.public_settings(clean))
        state["settings"] = clean
        return public_settings()

    # ---- what is happening (status bar) ----------------------------------------------------------

    @app.get("/api/events")
    async def events(once: bool = False):
        """Server-sent events: running tasks, the model worker and new log lines. once=1 gives one snapshot."""
        if once:
            return hub.snapshot()

        async def stream():
            version, line, quiet = -1, 0, 0.0
            yield "retry: 2000\n\n"
            while not closing.is_set():
                now = hub.snapshot(line)
                if now["version"] != version:
                    version, line, quiet = now["version"], now["line"], 0.0
                    yield f"data: {json.dumps(now)}\n\n"
                elif quiet >= 10:
                    quiet = 0.0
                    yield ": still here\n\n"
                await asyncio.sleep(0.25)
                quiet += 0.25

        return StreamingResponse(stream(), media_type="text/event-stream")

    # ---- vehicles -------------------------------------------------------------------------------

    def vehicle_for(vehicle_id, name):
        if vehicle_id is not None:
            return need("vehicle", vehicle_id)["id"]
        return db.insert("vehicle", name=clean_name(name))

    @app.get("/api/vehicles")
    def vehicles():
        return db.query("""
            SELECT v.id, v.name, v.created_at,
              (SELECT COUNT(*) FROM photo p WHERE p.vehicle_id=v.id AND p.deleted=0) AS photos,
              (SELECT id FROM photo p WHERE p.vehicle_id=v.id AND p.deleted=0 ORDER BY id LIMIT 1) AS cover,
              (SELECT COUNT(*) FROM job j WHERE j.vehicle_id=v.id AND j.state='succeeded') AS meshes,
              (SELECT COUNT(*) FROM job j WHERE j.vehicle_id=v.id AND j.state IN ('queued','running')) AS active
            FROM vehicle v WHERE v.deleted=0 ORDER BY v.id DESC""")

    @app.post("/api/vehicles")
    def add_vehicle(body: dict = Body(...)):
        return {"id": db.insert("vehicle", name=clean_name(body.get("name")))}

    @app.get("/api/vehicles/{vehicle_id}")
    def vehicle(vehicle_id: int):
        item = need("vehicle", vehicle_id)
        item["photos"] = db.query("SELECT * FROM photo WHERE vehicle_id=? AND deleted=0 ORDER BY id", (vehicle_id,))
        for photo in item["photos"]:
            photo["cutouts"] = db.query("SELECT * FROM cutout WHERE photo_id=? ORDER BY id DESC", (photo["id"],))
        item["jobs"] = scoring.ranked(job_rows("j.vehicle_id=?", (vehicle_id,)))
        return item

    @app.patch("/api/vehicles/{vehicle_id}")
    def rename_vehicle(vehicle_id: int, body: dict = Body(...)):
        item = need("vehicle", vehicle_id)
        db.update("vehicle", vehicle_id, name=clean_name(body.get("name"), item["name"]))
        return {"ok": True}

    @app.delete("/api/vehicles/{vehicle_id}")
    def remove_vehicle(vehicle_id: int):
        need("vehicle", vehicle_id)
        if db.one("SELECT id FROM job WHERE vehicle_id=? AND state IN ('queued','running')", (vehicle_id,)):
            raise HTTPException(409, "cancel its queued and running jobs first")
        db.update("vehicle", vehicle_id, deleted=1)  # hidden; files and history stay on disk
        return {"ok": True}

    # ---- photos ---------------------------------------------------------------------------------

    def add_photo(vehicle_id, raw, decoded, **meta):
        ext, image, thumb, notes = decoded
        sha = store.put_bytes(raw, ext)
        existing = db.one("SELECT id FROM photo WHERE vehicle_id=? AND sha256=? AND deleted=0", (vehicle_id, sha))
        if existing:
            return existing["id"], True
        return db.insert("photo", vehicle_id=vehicle_id, sha256=sha, ext=ext,
                         work_sha256=store.put_bytes(png_bytes(image), "png"),
                         thumb_sha256=store.put_bytes(thumb, "jpg"),
                         width=image.width, height=image.height, warnings=notes, **meta), False

    @app.post("/api/upload")
    def upload(files: list[UploadFile] = File(...), vehicle_id: Optional[int] = Form(None),
               name: str = Form(""), source_kind: str = Form("upload"), one_per_image: bool = Form(False)):
        if len(files) > MAX_FILES:
            raise HTTPException(413, f"at most {MAX_FILES} files at once")
        if vehicle_id is not None:
            need("vehicle", vehicle_id)
        added, rejected, shared, touched = [], [], vehicle_id, []
        for upload_file in files:
            filename = PurePosixPath(str(upload_file.filename or "image").replace("\\", "/")).name[:200]
            if not filename.lower().endswith(IMAGE_SUFFIXES) and source_kind == "folder":
                rejected.append({"file": filename, "reason": "not an image file"})
                continue
            raw = upload_file.file.read(MAX_BYTES + 1)
            try:
                decoded = read_image(raw)
            except BadImage as exc:
                rejected.append({"file": filename, "reason": str(exc)})
                continue
            stem = filename.rsplit(".", 1)[0]
            if one_per_image and vehicle_id is None:
                target = db.insert("vehicle", name=clean_name(stem))
            else:
                if shared is None:
                    shared = db.insert("vehicle", name=clean_name(name, clean_name(stem)))
                target = shared
            photo_id, duplicate = add_photo(target, raw, decoded, filename=filename,
                                            source_kind="folder" if source_kind == "folder" else "upload")
            added.append({"photo_id": photo_id, "vehicle_id": target, "file": filename, "duplicate": duplicate})
            if target not in touched:
                touched.append(target)
        log.info("upload of %s file(s): added %s, rejected %s", len(files), added, rejected)
        return {"added": added, "rejected": rejected, "vehicle_ids": touched}

    @app.patch("/api/photos/{photo_id}")
    def edit_photo(photo_id: int, body: dict = Body(...)):
        """Record who made a photo and under which licence. Fetched records stay as fetched."""
        photo = need("photo", photo_id)
        if photo["source_kind"] in ("commons", "openverse"):
            raise HTTPException(409, "the licence record of a downloaded photo cannot be changed")
        values = {}
        for key in ("author", "licence", "source_url"):
            if key in body:
                values[key] = " ".join(str(body[key] or "").split())[:500] or None
        if values.get("source_url") and not sources.web_url(values["source_url"]):
            raise HTTPException(422, "the source address must start with http:// or https://")
        if values:
            db.update("photo", photo_id, **values)
        return {"ok": True}

    @app.delete("/api/photos/{photo_id}")
    def remove_photo(photo_id: int):
        need("photo", photo_id)
        if db.one("SELECT id FROM job WHERE photo_id=? AND state IN ('queued','running')", (photo_id,)):
            raise HTTPException(409, "cancel its queued and running jobs first")
        db.update("photo", photo_id, deleted=1)
        return {"ok": True}

    @app.get("/api/photos/{photo_id}/image")
    def photo_image(photo_id: int, kind: str = "work"):
        photo = need("photo", photo_id)
        if kind == "thumb":
            return stored(photo["thumb_sha256"], "jpg", "image/jpeg")
        return stored(photo["work_sha256"], "png", "image/png")

    # ---- search and import ----------------------------------------------------------------------

    @app.get("/api/search")
    def search(q: str, commons_page: int = 0, openverse_page: int = 0):
        """Each source pages on its own (-1 = nothing more), so one being down never stalls the other."""
        query = " ".join(q.split())[:200]
        if not query:
            raise HTTPException(422, "type a car model to search for")
        pages = {"commons": commons_page, "openverse": openverse_page}
        if not all(-1 <= page <= 500 for page in pages.values()):
            raise HTTPException(422, "bad page")
        settings = state["settings"]
        enabled = [name for name, on in settings["sources"].items() if on]
        if not enabled:
            raise HTTPException(409, "every image source is switched off in Settings")

        def ask(name):
            client = client_factory()
            if name == "commons":
                return sources.search_commons(client, query, pages[name])
            return sources.search_openverse(client, query, pages[name], settings["api_keys"]["openverse_token"])

        lists, errors, skipped, following = [], {}, 0, {name: -1 for name in pages}
        wanted = [name for name in enabled if pages[name] >= 0]
        with ThreadPoolExecutor(max_workers=2) as pool:
            for name, future in [(name, pool.submit(ask, name)) for name in wanted]:
                try:
                    items, has_more, dropped = future.result()
                except sources.SourceError as exc:
                    errors[name] = str(exc)
                    following[name] = pages[name]  # try the same page again next time
                    continue
                lists.append(items)
                skipped += dropped
                following[name] = pages[name] + 1 if has_more else -1
        merged = [items[i] for i in range(max(map(len, lists), default=0)) for items in lists if i < len(items)]
        with found_lock:
            for item in merged:
                found[item["key"]] = item
                found.move_to_end(item["key"])
            while len(found) > 3000:
                found.popitem(last=False)
        log.info("search %r pages %s: %s result(s), %s left out, errors %s", query, pages, len(merged), skipped, errors)
        return {"items": merged, "errors": errors, "skipped": skipped, "next": following,
                "has_more": any(page >= 0 for page in following.values())}

    @app.post("/api/import")
    def import_found(body: dict = Body(...)):
        keys = body.get("keys")
        if not isinstance(keys, list) or not 1 <= len(keys) <= 40:
            raise HTTPException(422, "pick between 1 and 40 photos")
        with found_lock:
            items = [found.get(str(k)) for k in keys]
        if not all(items):
            raise HTTPException(409, "those search results have expired; search again")
        vehicle_id = body.get("vehicle_id")
        if vehicle_id is not None:
            need("vehicle", vehicle_id)
        client = client_factory()
        added, rejected = [], []
        for item in items:
            if not item["licence"]:  # never store a downloaded photo without its licence
                rejected.append({"file": item["title"], "reason": "no licence information"})
                continue
            try:
                url = sources.commons_download_url(client, item) if item["source"] == "commons" else item["file_url"]
                raw = client.download(url)
                decoded = read_image(raw)
            except (sources.SourceError, BadImage) as exc:
                rejected.append({"file": item["title"], "reason": str(exc)})
                continue
            if vehicle_id is None:
                vehicle_id = db.insert("vehicle", name=clean_name(body.get("name")))
            photo_id, duplicate = add_photo(
                vehicle_id, raw, decoded, filename=item["title"][:200], source_kind=item["source"],
                source_url=item["page_url"], file_url=url, title=item["title"], author=item["author"],
                licence=item["licence"], licence_url=item["licence_url"])
            added.append({"photo_id": photo_id, "vehicle_id": vehicle_id, "duplicate": duplicate})
        log.info("import of %s photo(s): added %s, rejected %s", len(items), added, rejected)
        return {"added": added, "rejected": rejected, "vehicle_id": vehicle_id}

    # ---- cutouts --------------------------------------------------------------------------------

    @app.post("/api/photos/{photo_id}/cutout")
    def make_cutout(photo_id: int, body: dict = Body(default={})):
        """Without base_cutout_id: run rembg. With it: apply strokes to that automatic result."""
        photo = need("photo", photo_id)
        started = time.time()
        log.info("cutout of photo %s (sha %s) requested: %s", photo_id, photo["sha256"][:16],
                 {k: v for k, v in body.items() if k != "ops"} | {"ops": len(body.get("ops") or [])})
        hub.update(f"cutout-{photo_id}", f"Cutout of photo {photo_id}",
                   "Removing the background" if body.get("base_cutout_id") is None else "Applying the edits")
        try:
            return cut(photo_id, photo, body, started)
        finally:
            hub.remove(f"cutout-{photo_id}")

    def cut(photo_id, photo, body, started):
        original = Image.open(store.path(photo["work_sha256"], "png"))
        original.load()
        try:
            ops = cutouts.check_ops(body.get("ops") or [])
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        base_id = body.get("base_cutout_id")
        if base_id is not None:
            previous = need("cutout", base_id)
            if previous["photo_id"] != photo_id:
                raise HTTPException(422, "that cutout belongs to another photo")
            base_sha, model, fill = previous["base_sha256"], previous["rembg_model"], bool(previous["fill_holes"])
            base = Image.open(store.path(base_sha, "png"))
            base.load()
            notes = [n for n in previous["warnings"] if "other sizeable" in n]
        else:
            model = body.get("rembg_model") or state["settings"]["rembg_model"]
            if model not in config.REMBG_MODELS:
                raise HTTPException(422, "unknown background removal model")
            fill = bool(body.get("fill_holes", True))
            try:
                base, notes = cutouts.auto_cutout(original, model, remover, fill)
            except Exception as exc:
                log.exception("background removal failed for photo %s", photo_id)
                raise HTTPException(500, f"background removal failed: {type(exc).__name__}: {exc}"[:400])
            base_sha = store.put_bytes(png_bytes(base), "png")
            notes = [n for n in notes if "edge" not in n and "covers only" not in n and "Nothing was" not in n]
        final = cutouts.apply_ops(base, original, ops) if ops else base.convert("RGBA")
        pixels = np.array(final)
        if not (pixels[..., 3] > 127).any():
            raise HTTPException(422, "nothing is left of the subject; use another model or photo")
        cutout_id = db.insert("cutout", photo_id=photo_id, sha256=store.put_bytes(png_bytes(final), "png"),
                              base_sha256=base_sha, rembg_model=model, fill_holes=int(fill), ops=ops,
                              warnings=notes + cutouts.checks(pixels))
        log.info("cutout %s of photo %s done in %.1f s; warnings %s", cutout_id, photo_id, time.time() - started,
                 notes + cutouts.checks(pixels))
        return db.get("cutout", cutout_id)

    @app.get("/api/cutouts/{cutout_id}/image")
    def cutout_image(cutout_id: int):
        return stored(need("cutout", cutout_id)["sha256"], "png", "image/png")

    # ---- jobs -----------------------------------------------------------------------------------

    def job_rows(where="1", args=()):
        rows = db.query(f"""SELECT j.*, v.name AS vehicle_name FROM job j JOIN vehicle v ON v.id=j.vehicle_id
                            WHERE {where} ORDER BY j.id DESC LIMIT 500""", args)
        for row in rows:
            manifest = row.pop("manifest", None)
            row["metrics"] = manifest.get("metrics") if manifest else None
            row.pop("pid", None)
            add_preview(row)
        return rows

    def add_preview(row):
        found = latest_preview(manager.jobs_dir / str(row["id"])) if row["state"] == "running" else None
        row["preview"] = {"number": found[1], "label": found[2]} if found else None

    @app.get("/api/jobs")
    def jobs():
        return job_rows()

    @app.post("/api/jobs")
    def add_job(body: dict = Body(...)):
        cutout = need("cutout", body.get("cutout_id"))
        need("photo", cutout["photo_id"])
        params = {k: body.get(k) for k in config.SHAPE_PARAMS}
        if body.get("random_seed"):
            params["seed"] = random.randrange(2**31)
        try:
            job_id, created = manager.enqueue(cutout["id"], params)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        return {"id": job_id, "created": created}

    @app.post("/api/jobs/{job_id}/vary")
    def vary_job(job_id: int, body: dict = Body(default={})):
        """Another try near this job's settings: new seed, steps and guidance moved within a small range."""
        base = need("job", job_id)
        need("cutout", base["cutout_id"])
        settings = state["settings"]
        try:
            steps_range = int(body.get("steps_range", settings["vary_steps"]))
            guidance_range = float(body.get("guidance_range", settings["vary_guidance"]))
            if not (0 <= steps_range <= 50 and 0 <= guidance_range <= 5):
                raise ValueError("steps range 0 to 50, guidance range 0 to 5")
            params, record = vary_shape(base["params"], steps_range, guidance_range)
            if body.get("decoder"):
                params["decoder"] = body["decoder"]
            new_id, created = manager.enqueue(base["cutout_id"], params,
                                              variation={"of_job": job_id, **record})
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc))
        return {"id": new_id, "created": created, "params": params}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int):
        item = need("job", job_id)
        item.pop("pid", None)
        add_preview(item)
        item["vehicle_name"] = db.get("vehicle", item["vehicle_id"])["name"]
        item["log_tail"] = ""
        log = manager.jobs_dir / str(job_id) / "worker.log"
        if log.exists():
            with open(log, "rb") as handle:
                handle.seek(max(0, log.stat().st_size - 20000))
                text = handle.read().decode("utf-8", "replace")
            lines = [line for line in text.replace("\r", "\n").split("\n") if line.strip()]
            item["log_tail"] = "\n".join(lines[-200:])
        return item

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: int):
        need("job", job_id)
        try:
            manager.cancel(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/retry")
    def retry_job(job_id: int):
        need("job", job_id)
        try:
            manager.retry(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {"ok": True}

    @app.get("/api/jobs/{job_id}/model.glb")
    def job_model(job_id: int):
        item = need("job", job_id)
        if not item["output_sha256"]:
            raise HTTPException(404, "this job has no mesh")
        return stored(item["output_sha256"], "glb", "model/gltf-binary", f"job{job_id}_seed{item['params']['seed']}.glb")

    @app.get("/api/jobs/{job_id}/preview.glb")
    def job_preview(job_id: int):
        need("job", job_id)
        found = latest_preview(manager.jobs_dir / str(job_id))
        try:
            data = found[0].read_bytes() if found else None
        except OSError:  # the job just finished and removed it
            data = None
        if data is None:
            raise HTTPException(404, "no preview")
        return Response(data, media_type="model/gltf-binary")

    @app.get("/api/jobs/{job_id}/manifest.json")
    def job_manifest(job_id: int):
        item = need("job", job_id)
        if not item["manifest"]:
            raise HTTPException(404, "this job has no manifest")
        return JSONResponse(item["manifest"])

    scoring.register(app, scorer, store, need)
    models_api.register(app, db, store, data, state, need, scorer)

    # ---- front end ------------------------------------------------------------------------------

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", media_type="text/html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
