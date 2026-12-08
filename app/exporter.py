"""Write a finished model into the export folder: GLB, preview, provenance, index and credits."""
import json
import os
import re
import shutil
import time
from pathlib import Path

# The game folder is read-only for this tool, whatever the settings say.
PROTECTED = (Path("D:/GTA"),)


def check_folder(path):
    """Return the resolved folder, or raise ValueError if it must not be written to."""
    resolved = Path(path).resolve()
    for root in PROTECTED:
        root = root.resolve()
        here, there = os.path.normcase(str(resolved)), os.path.normcase(str(root))
        if here == there or here.startswith(there + os.sep):
            raise ValueError(f"{root} is protected: nothing is ever written there")
    return resolved


def slug(name):
    text = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:60]
    if not text:
        raise ValueError("give the model a name with letters or digits (a-z, 0-9)")
    if text in ("con", "prn", "aux", "nul") or re.fullmatch(r"(com|lpt)\d", text):
        text += "_model"
    return text


def read_index(folder):
    path = folder / "index.json"
    if not path.exists():
        return {"vehicles": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data["vehicles"], list)
    except (ValueError, KeyError, TypeError, AssertionError):
        raise ValueError(f"{path} is damaged; repair or remove it before exporting")
    return data


def _replace(path, data):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def credits_text(entries):
    lines = ["# Credits", "", "Reference photos of the exported models.", ""]
    for entry in entries:
        photo = entry["photo"]
        lines.append(f"## {entry['name']} (`{entry['id']}`)")
        lines.append(f"- Photo: {photo.get('title') or 'untitled'}")
        lines.append(f"- Author: {photo.get('author') or 'unknown'}")
        lines.append(f"- Licence: {photo.get('licence') or 'unknown - check before publishing'}"
                     + (f" ({photo['licence_url']})" if photo.get("licence_url") else ""))
        if photo.get("source_url"):
            lines.append(f"- Source: {photo['source_url']}")
        lines.append("")
    return "\n".join(lines)


def export(folder, name, model_id, glb_path, preview_path, report, photo, provenance, replace=False):
    """Returns {id, folder, files}. Raises FileExistsError if the name belongs to another model."""
    folder = check_folder(folder)
    ident = slug(name)
    folder.mkdir(parents=True, exist_ok=True)
    index = read_index(folder)
    existing = next((e for e in index["vehicles"] if e["id"] == ident), None)
    if existing and existing.get("model_id") != model_id and not replace:
        raise FileExistsError(f"'{ident}' was already exported from another model")
    target = check_folder(folder / ident)
    target.mkdir(exist_ok=True)
    files = [f"{ident}/{ident}.glb", f"{ident}/preview.jpg", f"{ident}/provenance.json"]
    for source, relative in ((glb_path, files[0]), (preview_path, files[1])):
        temporary = folder / (relative + ".tmp")
        shutil.copyfile(source, temporary)
        os.replace(temporary, folder / relative)
    _replace(folder / files[2], json.dumps(provenance, indent=2).encode())
    entry = {"id": ident, "name": name, "model_id": model_id, "glb": files[0], "preview": files[1],
             "triangles": report["triangles_total"], "extents": report["extents"], "checks_passed": report["passed"],
             "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "photo": {k: photo.get(k) for k in ("title", "author", "licence", "licence_url", "source_url")}}
    index["vehicles"] = sorted([e for e in index["vehicles"] if e["id"] != ident] + [entry], key=lambda e: e["id"])
    _replace(folder / "index.json", json.dumps(index, indent=2).encode())
    _replace(folder / "CREDITS.md", credits_text(index["vehicles"]).encode("utf-8"))
    return {"id": ident, "folder": str(folder), "files": files + ["index.json", "CREDITS.md"]}
