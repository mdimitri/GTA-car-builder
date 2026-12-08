"""Request logging, the browser's error reports and the Logs page."""
import io
import logging
import re
import time
import zipfile
from collections import deque

from fastapi import Body, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from . import logs

log = logging.getLogger("vb.http")
client_log = logging.getLogger("vb.browser")
CLIENT_PER_MINUTE = 120
TAIL_BYTES = 2 * 1024 * 1024
NAME = re.compile(r"(app\.log(\.\d+)?|crash\.log|worker\.log(\.1)?|jobs/(job|model)-\d+\.log)")


def files():
    root = logs.folder()
    found = [p for p in [*root.glob("*.log*"), *root.glob("jobs/*.log")] if NAME.fullmatch(p.relative_to(root).as_posix())]
    return sorted(((p.relative_to(root).as_posix(), p) for p in found), key=lambda item: -item[1].stat().st_mtime)


def register(app):
    recent = deque(maxlen=CLIENT_PER_MINUTE)

    @app.middleware("http")
    async def record(request: Request, call_next):
        start = time.perf_counter()
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        try:
            response = await call_next(request)
        except Exception:
            log.exception("%s %s failed after %.0f ms", request.method, target, (time.perf_counter() - start) * 1000)
            return JSONResponse({"detail": "internal error; the log has the details"}, status_code=500)
        level = logging.ERROR if response.status_code >= 500 else \
            logging.WARNING if response.status_code >= 400 else logging.INFO
        log.log(level, "%s %s -> %s in %.0f ms", request.method, target, response.status_code,
                (time.perf_counter() - start) * 1000)
        return response

    @app.post("/api/clientlog")
    def from_browser(body: dict = Body(...)):
        now = time.time()
        if len(recent) == CLIENT_PER_MINUTE and now - recent[0] < 60:
            return {"ok": False}
        recent.append(now)
        flat = lambda value, size: str(value or "")[:size].replace("\r", " ").replace("\n", " | ")
        client_log.log(logging.ERROR if body.get("level") == "error" else logging.INFO, "%s | page %s | %s",
                       flat(body.get("message"), 1000), flat(body.get("page"), 200), flat(body.get("stack"), 3000))
        return {"ok": True}

    @app.get("/api/logs")
    def listing():
        return {"folder": str(logs.folder()),
                "files": [{"name": n, "bytes": p.stat().st_size, "modified": p.stat().st_mtime} for n, p in files()]}

    @app.get("/api/logs/tail")
    def tail(file: str = "app.log", lines: int = 500, q: str = ""):
        path = dict(files()).get(file)
        if path is None:
            raise HTTPException(404, "no such log file")
        with open(path, "rb") as handle:
            handle.seek(max(0, path.stat().st_size - TAIL_BYTES))
            text = handle.read().decode("utf-8", "replace")
        found = [line for line in text.splitlines() if q.lower() in line.lower()] if q else text.splitlines()
        return {"lines": found[-max(1, min(lines, 5000)):]}

    @app.get("/api/logs.zip")
    def archive(job: int = 0):
        """Everything, or the app logs plus the files of one shape job."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zipped:
            for name, path in files():
                if job and name.startswith("jobs/") and name != f"jobs/job-{job}.log":
                    continue
                try:
                    zipped.writestr(name, path.read_bytes())
                except OSError:
                    zipped.writestr(name + ".unreadable", "")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return Response(buffer.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="vehicle-builder-logs-{stamp}.zip"'})
