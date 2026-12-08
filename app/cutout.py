"""Background removal (rembg, largest object) plus manual erase / restore strokes."""
import threading

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

MAX_OPS = 500
MAX_POINTS = 20000


class Remover:
    """rembg with one cached session per model. Imported lazily: it takes a few seconds."""

    def __init__(self):
        self._sessions = {}
        self._lock = threading.Lock()

    def __call__(self, image, model):
        with self._lock:
            from rembg import new_session, remove
            if model not in self._sessions:
                self._sessions[model] = new_session(model)
            return np.array(remove(image.convert("RGB"), session=self._sessions[model]))


def auto_cutout(image, model, remover, fill_holes=True):
    """Return (RGBA image, warnings). rembg, the largest object, optional hole filling."""
    if image.mode == "RGBA" and image.getextrema()[3][0] < 255:
        rgba = np.array(image)  # already has a transparent background
        return Image.fromarray(rgba), ["The photo already had transparency; it was used as it is."] + checks(rgba)
    rgba = np.array(remover(image, model))
    labels, count = ndimage.label(rgba[..., 3] > 127)
    notes = []
    if count > 1:
        sizes = np.bincount(labels.ravel())[1:]
        largest = 1 + int(np.argmax(sizes))
        others = int((sizes > 0.05 * sizes.max()).sum()) - 1
        if others:
            notes.append(f"{others} other sizeable object(s) were found and removed; check the right one was kept.")
        keep = ndimage.binary_dilation(labels == largest, iterations=3)
        rgba[..., 3] *= keep
    rgba[..., 3][rgba[..., 3] < 8] = 0  # faint haze would widen the recentring box
    if fill_holes:  # see-through windows would otherwise become holes in the shape
        solid = rgba[..., 3] > 127
        holes = ndimage.binary_fill_holes(solid) & ~solid
        if holes.any():
            rgba[..., :3][holes] = np.array(image.convert("RGB"))[holes]
            rgba[..., 3][holes] = 255
    return Image.fromarray(rgba), notes + checks(rgba)


def checks(rgba):
    alpha = rgba[..., 3] > 127
    if not alpha.any():
        return ["Nothing was left after removing the background."]
    notes = []
    share = alpha.mean()
    if share < 0.08:
        notes.append(f"The subject covers only {share:.0%} of the picture.")
    edges = [name for name, line in (("top", alpha[0]), ("bottom", alpha[-1]),
                                     ("left", alpha[:, 0]), ("right", alpha[:, -1])) if line.any()]
    if edges:
        notes.append(f"The subject touches the {', '.join(edges)} edge; part of it may be cut off.")
    return notes


def check_ops(ops):
    """Validate strokes from the editor: [{mode, type, points: [[x, y], ...], radius}]."""
    if not isinstance(ops, list) or len(ops) > MAX_OPS:
        raise ValueError("bad edit list")
    clean, total = [], 0
    for op in ops:
        if not isinstance(op, dict) or op.get("mode") not in ("erase", "restore") \
                or op.get("type") not in ("polygon", "brush"):
            raise ValueError("bad edit")
        try:
            points = [[round(float(x), 1), round(float(y), 1)] for x, y in op["points"]]
            radius = round(float(op.get("radius") or 0), 1)
        except (KeyError, TypeError, ValueError):
            raise ValueError("bad edit points")
        total += len(points)
        if not points or total > MAX_POINTS or not np.isfinite(points).all():
            raise ValueError("bad edit points")
        if op["type"] == "polygon" and len(points) < 3:
            raise ValueError("a polygon needs at least three points")
        if op["type"] == "brush" and not 0 < radius <= 2000:
            raise ValueError("bad brush size")
        clean.append({"mode": op["mode"], "type": op["type"], "points": points, "radius": radius})
    return clean


def apply_ops(base, original, ops):
    """Apply strokes to the automatic cutout. Restore brings back pixels of the original photo."""
    rgba = np.array(base.convert("RGBA"))
    source = np.array(original.convert("RGB"))
    for op in ops:
        mask = Image.new("1", base.size, 0)
        draw = ImageDraw.Draw(mask)
        points = [tuple(p) for p in op["points"]]
        if op["type"] == "polygon":
            draw.polygon(points, fill=1)
        else:
            r = op["radius"]
            if len(points) > 1:
                draw.line(points, fill=1, width=max(1, round(2 * r)))
            for x, y in points:
                draw.ellipse((x - r, y - r, x + r, y + r), fill=1)
        area = np.array(mask, dtype=bool)
        if op["mode"] == "erase":
            rgba[..., 3][area] = 0
        else:
            rgba[..., :3][area] = source[area]
            rgba[..., 3][area] = 255
    return Image.fromarray(rgba)
