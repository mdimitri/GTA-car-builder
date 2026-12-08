"""Deleting things for good: rows, working folders and stored files that nothing else uses.

Stored files are named by their content, so one file can belong to several things; it goes only when no row of any
table points to it any more. Only files of the deleted rows are ever considered. Exports and logs are never touched.
"""
import logging
import shutil

from fastapi import HTTPException

log = logging.getLogger("vb.cleanup")

ACTIVE = ("queued", "running")


class Cleaner:
    def __init__(self, db, store, data, model_lock, score_lock):
        self.db, self.store, self.data = db, store, data
        # always in this order: preparing a model holds the first and then takes the second
        self.locks = (model_lock, score_lock)
        self.files = set()    # (sha, ext) of deleted rows, to be removed if now unused
        self.folders = []

    def run(self, what, delete, *args):
        """Delete under the locks, then remove the files. Returns what was freed."""
        with self.locks[0], self.locks[1]:
            self.files, self.folders = set(), []
            delete(*args)
            removed, freed = self._remove_files()
            for folder in self.folders:
                freed += self._remove_folder(folder)
        log.info("deleted %s: %s stored file(s), %.1f MB freed", what, removed, freed / 1e6)
        return {"ok": True, "files_removed": removed, "bytes_freed": freed}

    def idle(self, where, args):
        marks = ",".join("?" * len(ACTIVE))
        if self.db.one(f"SELECT id FROM job WHERE {where} AND state IN ({marks})", (*args, *ACTIVE)):
            raise HTTPException(409, "cancel its queued and running jobs first")

    def _rows(self, table, where, args):
        return self.db.query(f"SELECT * FROM {table} WHERE {where}", args)

    def _drop(self, table, row_id):
        with self.db.connect() as con:
            con.execute(f"DELETE FROM {table} WHERE id=?", (row_id,))

    def _keep_for_later(self, sha, ext):
        if sha:
            self.files.add((sha, ext))

    # ---- one kind each; every caller holds the locks --------------------------------------------

    def build(self, row):
        self._keep_for_later(row["output_sha256"], "glb")
        self._keep_for_later(row["preview_sha256"], "jpg")
        self._keep_for_later(row.get("heat_sha256"), "glb")
        self._drop("build", row["id"])

    def builds(self, model_id):
        for row in self._rows("build", "model_id=?", (model_id,)):
            self.build(row)

    def model(self, model_id):
        self.builds(model_id)
        for row in self._rows("spec", "model_id=?", (model_id,)):
            self._drop("spec", row["id"])
        self.folders.append(self.data / "models" / str(int(model_id)))
        self._drop("model", model_id)

    def job(self, job_id):
        self.idle("id=?", (job_id,))
        row = self.db.get("job", job_id)
        for model in self._rows("model", "job_id=?", (job_id,)):
            self.model(model["id"])
        self._keep_for_later(row["output_sha256"], "glb")
        self._keep_for_later((row.get("score") or {}).get("overlay"), "jpg")
        self.folders += [self.data / "jobs" / str(int(job_id)), self.data / "scoring" / str(int(job_id))]
        self._drop("job", job_id)

    def cutouts(self, photo_id):
        """A cutout that a mesh was made from is only hidden: scoring and colours still read it."""
        for row in self._rows("cutout", "photo_id=?", (photo_id,)):
            if self.db.one("SELECT id FROM job WHERE cutout_id=?", (row["id"],)):
                self.db.update("cutout", row["id"], deleted=1)
                continue
            self._keep_for_later(row["sha256"], "png")
            self._keep_for_later(row["base_sha256"], "png")
            self._drop("cutout", row["id"])

    def photo(self, photo_id, with_meshes):
        """Without with_meshes a photo that meshes were made from is only hidden."""
        self.idle("photo_id=?", (photo_id,))
        row = self.db.get("photo", photo_id)
        jobs = self._rows("job", "photo_id=?", (photo_id,))
        if jobs and not with_meshes:
            self.db.update("photo", photo_id, deleted=1)
            return
        for job in jobs:
            self.job(job["id"])
        self.cutouts(photo_id)
        self._keep_for_later(row["sha256"], row["ext"])
        self._keep_for_later(row["work_sha256"], "png")
        self._keep_for_later(row["thumb_sha256"], "jpg")
        self._drop("photo", photo_id)

    def vehicle(self, vehicle_id):
        self.idle("vehicle_id=?", (vehicle_id,))
        for photo in self._rows("photo", "vehicle_id=?", (vehicle_id,)):
            self.photo(photo["id"], True)
        for job in self._rows("job", "vehicle_id=?", (vehicle_id,)):
            self.job(job["id"])
        for model in self._rows("model", "vehicle_id=?", (vehicle_id,)):
            self.model(model["id"])
        self._drop("vehicle", vehicle_id)

    # ---- files ----------------------------------------------------------------------------------

    def _used(self):
        """(sha, ext) of every stored file that a remaining row points to."""
        used = set()
        for row in self.db.query("SELECT sha256, ext, work_sha256, thumb_sha256 FROM photo"):
            used |= {(row["sha256"], row["ext"]), (row["work_sha256"], "png"), (row["thumb_sha256"], "jpg")}
        for row in self.db.query("SELECT sha256, base_sha256 FROM cutout"):
            used |= {(row["sha256"], "png"), (row["base_sha256"], "png")}
        for row in self.db.query("SELECT output_sha256, score FROM job"):
            used |= {(row["output_sha256"], "glb"), ((row["score"] or {}).get("overlay"), "jpg")}
        for row in self.db.query("SELECT output_sha256, preview_sha256, heat_sha256 FROM build"):
            used |= {(row["output_sha256"], "glb"), (row["preview_sha256"], "jpg"), (row["heat_sha256"], "glb")}
        return used

    def _remove_files(self):
        removed, freed = 0, 0
        for sha, ext in sorted(self.files - self._used()):
            path = self.store.path(sha, ext)
            try:
                size = path.stat().st_size
                path.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:  # open in another program; the rows are gone all the same
                log.warning("could not delete %s: %s", path, exc)
                continue
            removed, freed = removed + 1, freed + size
        return removed, freed

    def _remove_folder(self, folder):
        if not folder.is_dir():
            return 0
        size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            log.warning("could not delete all of %s", folder)
            return 0
        return size


def register(app, cleaner, need):
    @app.delete("/api/vehicles/{vehicle_id}")
    def delete_vehicle(vehicle_id: int):
        """The vehicle with its photos, meshes, game models and builds."""
        need("vehicle", vehicle_id)
        return cleaner.run(f"vehicle {vehicle_id}", cleaner.vehicle, vehicle_id)

    @app.delete("/api/photos/{photo_id}")
    def delete_photo(photo_id: int, with_meshes: bool = False):
        need("photo", photo_id)
        return cleaner.run(f"photo {photo_id} (with its meshes: {with_meshes})", cleaner.photo, photo_id, with_meshes)

    @app.delete("/api/photos/{photo_id}/cutouts")
    def delete_cutouts(photo_id: int):
        need("photo", photo_id)
        return cleaner.run(f"cutouts of photo {photo_id}", cleaner.cutouts, photo_id)

    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: int):
        """The shape mesh with its game model and builds."""
        need("job", job_id)
        return cleaner.run(f"job {job_id}", cleaner.job, job_id)

    @app.delete("/api/models/{model_id}")
    def delete_model(model_id: int):
        need("model", model_id)
        return cleaner.run(f"game model {model_id}", cleaner.model, model_id)

    @app.delete("/api/models/{model_id}/builds")
    def delete_builds(model_id: int):
        need("model", model_id)
        return cleaner.run(f"all builds of model {model_id}", cleaner.builds, model_id)

    @app.delete("/api/builds/{build_id}")
    def delete_build(build_id: int):
        row = need("build", build_id)
        return cleaner.run(f"build {build_id} of model {row['model_id']}", cleaner.build, row)
