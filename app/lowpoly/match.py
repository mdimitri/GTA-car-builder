"""Match the unnamed pieces of a segmented low-poly car to the elements the car should have.

The segmentation (partseg.py) gives many overlapping pieces, each a set of points on the low-poly surface, with no
names. The names come from the outline finder (detect.py), which says what should be roughly where. For every element
it proposes, the piece (or the few pieces together) that covers the same area of the same view is looked for. Where one
fits well enough, the element takes its outline from the pieces, so that it follows the triangles that are really
there; where none does, the finder's outline stays. A lamp made of several separate pieces becomes several elements of
one group.
"""
import cv2
import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from . import spec as specs

# Kinds whose outline can follow a piece of the surface. Door lines are lines; added parts are placed shapes.
SURFACE_KINDS = ("window", "screen", "lamp", "indicator", "plate", "bumper", "grille", "skirt", "trim", "arch_trim",
                 "window_trim")
SEVERAL = ("lamp", "indicator")   # may consist of separate pieces
# how well pieces must agree with the finder's outline: the surer the finder was, the more they must agree
NEEDED = {"photo": 0.50, "shape": 0.42, "typical": 0.34}
LARGEST = 2.2              # a piece more than this much larger than the outline is something else
INSIDE = 0.72              # a piece added to others must lie this much inside the outline
MOST_PIECES = 6
NEAR = 0.035               # metres: how far a view pixel may be from the sample point that stands for it
MOST_POINTS = 24


def _knob(name, label, unit, low, high, step, default, help_text, segment=True):
    return {"name": name, "label": label, "unit": unit, "min": low, "max": high, "step": step, "default": default,
            "help": help_text, "segment": segment}


# What can be tuned when finding parts. The editor draws its sliders and tooltips from this table.
TUNING = (
    _knob("min_confidence", "Least certainty", "0 to 1", 0, 0.9, 0.05, 0,
          "Proposals the finder is less sure of than this are left out. Raise it to get fewer, surer parts; "
          "above about 0.5 most guesses at the usual place go.", segment=False),
    _knob("strictness", "Match strictness", "x", 0.5, 1.6, 0.05, 1.0,
          "How well segmented pieces must agree with a proposed part before the part takes their shape. Lower "
          "catches more parts but takes more wrong pieces; higher keeps the finder's outline more often."),
    _knob("grow_mm", "Grow or shrink", "mm", -40, 60, 5, 0,
          "Widens (+) or tightens (-) every outline taken from the pieces, so it catches more or fewer triangles."),
    _knob("largest", "Largest piece", "x the part", 1.1, 4.0, 0.1, LARGEST,
          "A piece larger than this many times the proposed part is taken to be something else. Raise it if big "
          "pieces are being missed; lower it if a part swallows its surroundings."),
    _knob("inside", "Extra pieces inside", "share", 0.4, 0.95, 0.01, INSIDE,
          "A second or further piece is added only if this share of it lies inside the proposed part. Lower "
          "gathers more pieces, higher stays tidier."),
    _knob("pieces", "Most pieces per part", "pieces", 1, 12, 1, MOST_PIECES,
          "How many segmented pieces may be put together to make one part."),
    _knob("detail_mm", "Outline simplification", "mm", 5, 50, 1, 14,
          "How far a taken outline may stray from its pieces. Smaller follows them closely with more points."),
)


def check_tuning(values):
    """All knobs, with the given ones converted and range checked. Raises ValueError naming the knob."""
    out = {k["name"]: k["default"] for k in TUNING}
    known = {k["name"]: k for k in TUNING}
    if values is not None and not isinstance(values, dict):
        raise ValueError("tuning must be an object")
    for name, value in (values or {}).items():
        knob = known.get(name)
        if not knob:
            raise ValueError(f"unknown part setting {name}")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name}: must be a number")
        if not np.isfinite(number) or not knob["min"] <= number <= knob["max"]:
            raise ValueError(f"{name}: must be from {knob['min']} to {knob['max']}")
        out[name] = int(round(number)) if name == "pieces" else number
    return out


def pixel_points(view, points, normals, mirrored):
    """For every pixel of a drawing view, the index of the sample point seen there, or -1.

    view: one entry of rectify.shape_views. mirrored: look at the other half of the car instead (z -> -z).
    """
    out = np.full(view["surface"].shape, -1, np.int64)
    rows, columns = np.nonzero(view["surface"])
    if not len(rows):
        return out
    at = view["point"][rows, columns].astype(np.float64)
    facing = view["normal"][rows, columns].astype(np.float64)
    if mirrored:
        at = at * (1, 1, -1)
        facing = facing * (1, 1, -1)
    tree = cKDTree(points)
    distance, index = tree.query(at, k=6, distance_upper_bound=NEAR)
    found = np.isfinite(distance)
    agrees = np.zeros_like(found)
    for k in range(6):
        use = found[:, k]
        agrees[use, k] = (normals[index[use, k]] * facing[use]).sum(1) > 0.2
    first = np.argmax(agrees, axis=1)
    good = agrees[np.arange(len(rows)), first]
    out[rows[good], columns[good]] = index[np.arange(len(rows)), first][good]
    return out


class Sheet:
    """One drawing view with every piece's footprint on it."""

    def __init__(self, name, view, pieces, points, normals):
        self.name = name
        self.u0, self.v0 = view["bounds"][0], view["bounds"][1]
        self.px = view["pixel"]
        self.shape = view["surface"].shape
        columns = self.u0 + (np.arange(self.shape[1]) + 0.5) * self.px
        half = np.ones(self.shape, bool) if name == "side" else np.broadcast_to(columns >= -1e-9, self.shape)
        maps = [pixel_points(view, points, normals, mirrored) for mirrored in (False, True)]
        self.surface = view["surface"] & half & ((maps[0] >= 0) | (maps[1] >= 0))
        self.pixels = np.nonzero(self.surface.ravel())[0]
        footprints = []
        for index in maps:  # each half of the car is tried on its own
            at = index.ravel()[self.pixels]
            footprints.append(pieces[:, np.maximum(at, 0)] & (at >= 0))
        self.footprints = np.concatenate(footprints)
        self.areas = self.footprints.sum(1)

    def fill(self, polygons):
        """The pixels of this view inside any of the polygons."""
        mask = np.zeros(self.shape, np.uint8)
        for polygon in polygons:
            at = [((u - self.u0) / self.px - 0.5, (v - self.v0) / self.px - 0.5) for u, v in polygon]
            cv2.fillPoly(mask, [np.round(np.array(at)).astype(np.int32)], 1)
        return mask.astype(bool)

    def image(self, selected):
        mask = np.zeros(self.shape[0] * self.shape[1], bool)
        mask[self.pixels[selected]] = True
        return mask.reshape(self.shape)

    def outline(self, mask, tolerance=0.014):
        """The outline of one connected area as a polygon that does not cross itself, or None."""
        grown = np.pad(mask.astype(np.uint8), 2)
        grown = cv2.resize(grown, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        contours, _ = cv2.findContours(grown, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None
        contour = max(contours, key=cv2.contourArea)

        def to_view(found):
            return [[round(float(self.u0 + ((c + 0.5) / 2 - 2) * self.px), 3),
                     round(float(self.v0 + ((r + 0.5) / 2 - 2) * self.px), 3)] for c, r in found[:, 0, :]]

        for candidate in (contour, cv2.convexHull(contour)):
            for factor in (1, 1.5, 2.2, 3.2, 4.5):
                simple = cv2.approxPolyDP(candidate, tolerance * factor / self.px * 2, True)
                if len(simple) < 3:
                    break
                points = to_view(simple)
                if len(points) <= MOST_POINTS and not specs.self_intersects(points):
                    return points
        return None


def best_pieces(sheet, target, largest=LARGEST, inside_share=INSIDE, most=MOST_PIECES):
    """(selected pixels, agreement, number of pieces) of the pieces that together cover `target` best, or None."""
    inside = target.ravel()[sheet.pixels]
    wanted = int(inside.sum())
    if wanted < 12 or not len(sheet.areas):
        return None
    shared = sheet.footprints[:, inside].sum(1)
    fits = (sheet.areas >= 6) & (sheet.areas <= largest * wanted) & (shared > 0)
    if not fits.any():
        return None
    agreement = shared / np.maximum(sheet.areas + wanted - shared, 1)
    first = int(np.argmax(np.where(fits, agreement, -1)))
    chosen = sheet.footprints[first].copy()
    score, count = float(agreement[first]), 1
    precise = np.nonzero(fits & (shared >= inside_share * sheet.areas))[0]
    while count < most and len(precise):
        union = sheet.footprints[precise] | chosen
        grown = (union & inside).sum(1) / np.maximum((union | inside).sum(1), 1)
        k = int(np.argmax(grown))
        if grown[k] < score + 0.03:
            break
        chosen, score, count = union[k], float(grown[k]), count + 1
        precise = np.delete(precise, k)
    return chosen, score, count


def grown(sheet, mask, metres):
    """The area made wider (or, if negative, narrower) by this much, kept on the car."""
    steps = int(round(abs(metres) / sheet.px))
    if not steps:
        return mask
    change = ndimage.binary_dilation if metres > 0 else ndimage.binary_erosion
    out = change(np.pad(mask, steps + 1), iterations=steps)[steps + 1:-steps - 1, steps + 1:-steps - 1]
    out = out & sheet.surface
    return out if out.any() else mask


def split(sheet, selected, several):
    """The connected areas of a selection that are worth an element each (the largest only unless `several`)."""
    mask = ndimage.binary_closing(np.pad(sheet.image(selected), 3), iterations=2)[3:-3, 3:-3]
    labels, count = ndimage.label(mask)
    if not count:
        return []
    sizes = ndimage.sum_labels(np.ones_like(labels), labels, np.arange(1, count + 1))
    order = np.argsort(-sizes)
    keep = [int(i) + 1 for i in order if sizes[i] >= max(12, 0.15 * sizes.sum())]
    return [ndimage.binary_fill_holes(labels == i) for i in (keep[:4] if several else keep[:1])]


def match(parts, views, points, normals, pieces, log=print, tuning=None):
    """(parts, summary): the finder's parts, with outlines taken from the segmentation wherever it agrees.

    parts: from detect.detect. views: rectify.shape_views of the low-poly car. points, normals: (N, 3) samples on it.
    pieces: (K, N) booleans, which samples each piece has. A matched part has source "segment".
    tuning: values of TUNING; the defaults where not given.
    """
    knobs = check_tuning(tuning)
    pieces = np.asarray(pieces, bool)
    points, normals = np.asarray(points, np.float64), np.asarray(normals, np.float64)
    sheets, out, group, matched, tried = {}, [], 0, 0, 0
    for item in parts:
        kind, name = item["kind"], item["view"]
        if kind not in SURFACE_KINDS:
            out.append(item)
            continue
        if name not in sheets:
            sheets[name] = Sheet(name, views[name], pieces, points, normals)
        sheet = sheets[name]
        tried += 1
        target = sheet.fill(specs.polygons(item)) & sheet.surface
        found = best_pieces(sheet, target, knobs["largest"], knobs["inside"], knobs["pieces"])
        needed = min(0.95, NEEDED.get(item.get("source"), NEEDED["typical"]) * knobs["strictness"])
        if found is None or found[1] < needed:
            log(f"match: {kind:11s} {name:5s} stays as found (best agreement "
                f"{0 if found is None else found[1]:.2f}, needed {needed})")
            out.append(item)
            continue
        selected, score, count = found
        shapes = []
        for area in split(sheet, selected, kind in SEVERAL):
            outline = sheet.outline(grown(sheet, area, knobs["grow_mm"] / 1000), knobs["detail_mm"] / 1000)
            if outline:
                shapes.append({"kind": kind, "view": name, "points": outline, "source": "segment",
                               "confidence": round(float(min(0.95, 0.35 + 0.65 * score)), 2)})
        # the outline has to keep the agreement: a ragged selection can simplify into something else
        if shapes:
            drawn = sheet.fill([s["points"] for s in shapes]) & sheet.surface
            wanted = grown(sheet, target, knobs["grow_mm"] / 1000)  # growing must not count against the match
            kept = float((drawn & wanted).sum() / max(1, (drawn | wanted).sum()))
        if not shapes or kept < 0.8 * needed:
            log(f"match: {kind:11s} {name:5s} stays as found (the pieces give no usable outline)")
            out.append(item)
            continue
        if len(shapes) > 1:
            group += 1
            for shape in shapes:
                shape["group"] = group
        matched += 1
        log(f"match: {kind:11s} {name:5s} from {count} piece(s), agreement {score:.2f}, {len(shapes)} element(s)")
        out.extend(shapes)
    return out, {"matched": matched, "of": tried, "pieces": int(len(pieces))}
