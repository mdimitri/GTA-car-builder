"""Camera fit and ranking of the generated meshes, run on the CPU after a shape job or on request."""
import logging
import queue
import shutil
import threading

from fastapi import HTTPException
from fastapi.responses import FileResponse

from . import logs
from .lowpoly.run import TaskError, run_task

log = logging.getLogger("vb.scoring")
DIMENSIONS = ("length", "width", "height", "wheel_radius", "wheel_width")


def ranked(jobs):
    """The order of a vehicle's jobs: waiting and running first, then meshes best first, then the rest.

    Marks the best scored mesh of each photo with "best" (only where a photo has two or more scored ones).
    """
    best, count = {}, {}
    for job in jobs:
        job["best"] = False
        if job["state"] == "succeeded" and job.get("score"):
            photo = job["photo_id"]
            count[photo] = count.get(photo, 0) + 1
            if photo not in best or job["score"]["total"] > best[photo]["score"]["total"]:
                best[photo] = job
    for photo, job in best.items():
        job["best"] = count[photo] > 1

    def key(job):
        if job["state"] in ("queued", "running"):
            return 0, 0, -job["id"]
        if job["state"] == "succeeded":
            score = job.get("score")
            return 1, -score["total"] if score else float("inf"), -job["id"]
        return 2, 0, -job["id"]

    return sorted(jobs, key=key)


class Scorer:
    def __init__(self, db, store, data, settings):
        self.db, self.store, self.settings = db, store, settings
        self.root = data / "scoring"
        self.lock = threading.Lock()
        self.waiting = queue.Queue()
        self.thread = None

    def later(self, job_id):
        """Score in the background, one after the other."""
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._loop, name="scoring", daemon=True)
            self.thread.start()
        self.waiting.put(job_id)

    def refresh_poor(self):
        """Queue again every poor fit made by the earlier search (its cameras have no "passes").

        Those were often caused by debris in the mesh, and a stored score is otherwise shown for ever.
        """
        stale = [job["id"] for job in self.db.query("SELECT * FROM job WHERE state='succeeded' AND camera IS NOT NULL")
                 if job["camera"]["iou"] < 0.9 and "passes" not in job["camera"]]
        for job_id in stale:
            logs.event(f"job-{job_id}", "poor camera fit from the earlier search; fitting again")
            self.later(job_id)
        return stale

    def _loop(self):
        while True:
            job_id = self.waiting.get()
            try:
                self.score(job_id)
            except Exception:  # the mesh itself is fine; the user can ask again
                log.exception("scoring job %s failed", job_id)

    def score(self, job_id):
        """Fit the camera and rank one mesh; stores both with the job and returns it."""
        with self.lock:
            job = self.db.get("job", job_id)
            if not job or job["state"] != "succeeded":
                raise ValueError("only a finished mesh can be scored")
            cutout = self.db.get("cutout", job["cutout_id"])
            mesh, image = self.store.path(job["output_sha256"], "glb"), self.store.path(cutout["sha256"], "png")
            if not mesh.exists() or not image.exists():
                raise ValueError("the mesh or the cutout is missing from the data folder")
            model = self.db.one("SELECT align FROM model WHERE job_id=? AND deleted=0 ORDER BY id DESC LIMIT 1",
                                (job_id,))
            profile = self.settings()["profile"]
            dims = model["align"]["dims"] if model else {k: profile[k] for k in DIMENSIONS}
            # the mesh faces the way its game model says it does
            turn = (model["align"].get("turn", 0) + (180 if model["align"].get("front_flip") else 0)) % 360 if model else None
            folder = self.root / str(job_id)
            shutil.rmtree(folder, ignore_errors=True)
            result = run_task(folder, {"task": "score", "mesh": str(mesh), "cutout": str(image), "dims": dims,
                                       "turn": turn},
                              name=f"job-{job_id}", title=f"Camera fit and score, job #{job_id}")
            score = {**result["score"], "overlay": self.store.put_file(folder / "overlay.jpg", "jpg")}
            self.db.update("job", job_id, camera=result["camera"], score=score)
            shutil.rmtree(folder, ignore_errors=True)
            logs.event(f"job-{job_id}", "camera %s", {k: v for k, v in result["camera"].items() if k != "params"})
            logs.event(f"job-{job_id}", "score %s (IoU %s, mirror %s mm, wheels %s mm)", score["total"], score["iou"],
                       score["mirror_mm"], score["wheel_mm"])
            return self.db.get("job", job_id)


def register(app, scorer, store, need):
    @app.post("/api/jobs/{job_id}/score")
    def score_job(job_id: int):
        need("job", job_id)
        try:
            job = scorer.score(job_id)
        except (ValueError, TaskError) as exc:
            raise HTTPException(422, str(exc))
        return {"camera": job["camera"], "score": job["score"]}

    @app.get("/api/jobs/{job_id}/overlay.jpg")
    def overlay(job_id: int):
        job = need("job", job_id)
        if not job["score"]:
            raise HTTPException(404, "this mesh has not been scored")
        path = store.path(job["score"]["overlay"], "jpg")
        if not path.exists():
            raise HTTPException(404, "file is missing from the data folder")
        return FileResponse(path, media_type="image/jpeg")
