"""Find the parts of a car on its three drawing views: windows, screens, lamps, plates, bumpers, body trim and the small parts.

Evidence:
  "photo"   found in the photo laid onto the view (rectify.py)
  "shape"   follows from the form of the mesh: glass areas, belt line, and what stands proud of the surface around it
            (mirrors, handles, window pillars, rubbing strips)
  "typical" where cars usually have it, scaled to this one; nothing was seen
Every part comes with its source and a confidence from 0 to 1. Nothing here is certain: the outlines are proposals
that the user checks and moves.

View coordinates: side (u = x forward, v = y up); front and rear (u = |z|, v = y). Array row 0 is the lowest v.
"""
import math
import traceback

import cv2
import numpy as np
from scipy import ndimage

from . import spec as specs
from .priors import PRIORS

RELIEF_WINDOW = 0.14       # metres: the surroundings a bump on the side is measured against
GAP_SCALE = 1.27           # wheel radii: the shadowed gap around a tyre ends inside this
FRAME_PIXELS = 1           # the glass sits this far (in view pixels) inside the opening's edge: seals and frames


# ---------------------------------------------------------------- the views as pictures

class View:
    def __init__(self, data):
        self.u0, self.v0, self.u1, self.v1 = data["bounds"]
        self.px = data["pixel"]
        self.surface = data["surface"]
        self.point = data["point"]
        self.normal = data["normal"]
        self.rgb = data.get("rgb")
        self.seen = (data["weight"] > 0) if data.get("weight") is not None else np.zeros_like(self.surface)
        self.weight = data.get("weight") if data.get("weight") is not None else np.zeros(self.surface.shape)
        rows, columns = np.mgrid[0:self.surface.shape[0], 0:self.surface.shape[1]]
        self.u = self.u0 + (columns + 0.5) * self.px
        self.v = self.v0 + (rows + 0.5) * self.px
        if self.rgb is not None:
            self.lab = cv2.cvtColor(self.rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
            self.hsv = cv2.cvtColor(self.rgb, cv2.COLOR_RGB2HSV).astype(np.float32)

    def column(self, u):
        return int(np.clip((u - self.u0) / self.px, 0, self.surface.shape[1] - 1))

    def row(self, v):
        return int(np.clip((v - self.v0) / self.px, 0, self.surface.shape[0] - 1))

    def box(self, u0, v0, u1, v1):
        mask = np.zeros(self.surface.shape, bool)
        mask[self.row(v0):self.row(v1) + 1, self.column(u0):self.column(u1) + 1] = True
        return mask

    def seen_share(self, mask):
        area = int((mask & self.surface).sum())
        return float((mask & self.seen).sum() / area) if area else 0.0

    def facing(self, mask):
        """How squarely the camera looked at what it saw there (0 = not at all, 1 = straight on)."""
        values = self.weight[mask & self.seen]
        return float(np.median(values)) if len(values) else 0.0


def rect(u0, v0, u1, v1):
    return [[u0, v0], [u1, v0], [u1, v1], [u0, v1]]


def part(kind, view, points, source, confidence, **extra):
    return {"kind": kind, "view": view, "points": [[round(float(u), 3), round(float(v), 3)] for u, v in points],
            "source": source, "confidence": round(float(min(max(confidence, 0.0), 1.0)), 2), **extra}


def clean_mask(mask, close=2, open_=1):
    kernel = np.ones((3, 3), np.uint8)
    out = mask.astype(np.uint8)
    if close:
        out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, kernel, iterations=close)
    if open_:
        out = cv2.morphologyEx(out, cv2.MORPH_OPEN, kernel, iterations=open_)
    return out > 0


def blobs(mask, view, least_area):
    """Connected areas of a mask: [{mask, area (m2), u0, u1, v0, v1, fill}]."""
    labels, count = ndimage.label(mask)
    out = []
    for number, window in enumerate(ndimage.find_objects(labels), 1):
        if window is None:
            continue
        inside = labels[window] == number
        area = inside.sum() * view.px ** 2
        if area < least_area:
            continue
        rows, columns = window
        u0, u1 = view.u0 + columns.start * view.px, view.u0 + columns.stop * view.px
        v0, v1 = view.v0 + rows.start * view.px, view.v0 + rows.stop * view.px
        whole = np.zeros(mask.shape, bool)
        whole[window] = inside
        out.append({"mask": whole, "area": float(area), "u0": u0, "u1": u1, "v0": v0, "v1": v1,
                    "fill": float(area / max((u1 - u0) * (v1 - v0), 1e-9))})
    return out


def outline_of(mask, view, tolerance=0.022, most=10):
    """The convex outline of a mask as a few points."""
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    hull = cv2.convexHull(max(contours, key=cv2.contourArea))
    for factor in (1, 1.6, 2.4, 3.5, 5):
        simple = cv2.approxPolyDP(hull, tolerance * factor / view.px, True)[:, 0, :]
        if len(simple) <= most:
            break
    if len(simple) < 3:
        return None
    return [(view.u0 + (c + 0.5) * view.px, view.v0 + (r + 0.5) * view.px) for c, r in simple]


def side_relief(side):
    """How far each pixel of the side stands out from the surface around it (metres, negative = sunk in)."""
    depth = np.where(side.surface, side.point[..., 2], 0.0).astype(np.float32)
    size = max(3, int(round(RELIEF_WINDOW / side.px)) | 1)
    relief = depth - ndimage.median_filter(depth, size)
    inner = cv2.erode(side.surface.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=4) > 0
    return np.where(inner, relief, 0.0)


def bumps(side, relief, region, least, size, near, reach):
    """The bump in `region` standing at least `least` proud that fits size limits and lies closest to `near`."""
    best, best_score = None, 0.0
    for blob in blobs((relief > least) & region, side, 0.0008):
        width, height = blob["u1"] - blob["u0"], blob["v1"] - blob["v0"]
        if not (size[0] <= width <= size[1] and size[2] <= height <= size[3]):
            continue
        away = math.hypot(((blob["u0"] + blob["u1"]) / 2 - near[0]) / reach[0],
                          ((blob["v0"] + blob["v1"]) / 2 - near[1]) / reach[1])
        score = math.exp(-away * away / 2) * min(1.0, blob["fill"] / 0.6)
        if score > best_score:
            best, best_score = blob, score
    return best, best_score


# ---------------------------------------------------------------- facts of the shape

def measure(views):
    side = views["side"]
    surface = side.surface
    rows = np.where(surface.any(0), surface.shape[0] - 1 - np.argmax(surface[::-1], axis=0), -1)
    top = np.where(rows >= 0, side.v0 + (rows + 1) * side.px, np.nan)       # roof line per column
    height = float(np.nanpercentile(top, 99.5))
    used = np.nonzero(surface.any(0))[0]
    x0, x1 = side.u0 + used[0] * side.px, side.u0 + (used[-1] + 1) * side.px
    half_width = float(np.percentile(np.abs(views["front"].point[..., 2][views["front"].surface]), 98))
    return {"top": top, "height": height, "x0": float(x0), "x1": float(x1), "length": float(x1 - x0),
            "half_width": half_width}


def width_at(view, v, band=0.04):
    """Half width of the body at a height, from a front or rear view."""
    mask = view.surface & (np.abs(view.v - v) < band) & (view.u >= 0)
    return float(np.percentile(view.u[mask], 99)) if mask.any() else 0.0


def belt_line(views, facts):
    """Height of the lower edge of the side windows: where the side starts to lean in, sharpened by the photo."""
    side = views["side"]
    height = facts["height"]
    cabin = np.nonzero(np.nan_to_num(facts["top"]) > 0.9 * height)[0]
    estimates = []
    depth = side.point[..., 2]
    for column in cabin[::3]:
        rows = np.arange(side.row(0.35 * height), side.row(height - 0.05))
        z = np.where(side.surface[rows, column], depth[rows, column], np.nan)
        if np.isfinite(z).sum() < 10:
            continue
        widest = np.nanpercentile(z, 92)
        near = np.nonzero(z > widest - 0.055)[0]
        if len(near):
            estimates.append(side.v0 + (rows[near[-1]] + 0.5) * side.px)
    typical = PRIORS["belt"] * height
    shape = float(np.median(estimates)) if estimates else typical
    shape = float(np.clip(shape, typical - 0.09 * height, typical + 0.09 * height))
    belt, source = 0.5 * shape + 0.5 * typical, "shape"
    if side.rgb is not None and len(cabin):
        change = np.linalg.norm(side.lab[2:] - side.lab[:-2], axis=2)         # change across two rows
        both = side.seen[2:] & side.seen[:-2]
        columns = np.zeros(side.surface.shape[1], bool)
        columns[cabin] = True
        strength, at = [], []
        for row in range(side.row(belt - 0.12), side.row(belt + 0.12)):
            use = both[row - 1] & columns
            if use.sum() > 0.4 * len(cabin):
                strength.append(float((change[row - 1][use] > 22).mean()) - 0.8 * abs(side.v0 + row * side.px - belt))
                at.append(side.v0 + (row + 0.5) * side.px)
        if strength and max(strength) > 0.3:
            belt, source = float(at[int(np.argmax(strength))]), "photo"
    return belt, source


def paint_colour(views, facts, belt):
    side = views["side"]
    if side.rgb is None:
        return None
    mask = side.seen & (side.v > belt - 0.3) & (side.v < belt - 0.07) & (np.abs(side.normal[..., 2]) > 0.6)
    if mask.sum() < 150:
        return None
    return np.median(side.lab[mask], axis=0)


def unlike(view, paint):
    """How far each pixel is from the paint colour; brightness counts less, as paint is lit unevenly."""
    return np.linalg.norm((view.lab - paint) * np.array((0.5, 1.0, 1.0), np.float32), axis=2)


# ---------------------------------------------------------------- glass

def greenhouse(views, facts, belt):
    """(mask, x of its rear end, x of its front end): where side glass is on a car of this shape."""
    side = views["side"]
    top = ndimage.median_filter(np.nan_to_num(facts["top"]), 7)
    cabin = (top > belt + 0.2).astype(np.uint8)
    cabin = cv2.morphologyEx(cabin[None, :], cv2.MORPH_CLOSE, np.ones((1, 9), np.uint8))[0] > 0
    labels, count = ndimage.label(cabin)
    if not count:
        return None, 0.0, 0.0
    longest = max(range(1, count + 1), key=lambda i: int((labels == i).sum()))
    columns = np.nonzero(labels == longest)[0]
    rear = side.u0 + columns[0] * side.px + PRIORS["glass_rear_in"]
    front = side.u0 + (columns[-1] + 1) * side.px - PRIORS["glass_front_in"]
    area = side.surface & (side.v > belt + 0.018) & (side.v < top[None, :] - PRIORS["glass_under_roof"])
    area &= (side.u >= rear) & (side.u <= front) & (np.abs(side.normal[..., 2]) > 0.3)
    return clean_mask(area, close=3, open_=1), float(rear), float(front)


def side_windows(views, facts, belt, paint, relief):
    """The glass area of the shape, cut at the pillars the shape or the photo shows (or at the usual places)."""
    side = views["side"]
    area, rear, front = greenhouse(views, facts, belt)
    if area is None or area.sum() * side.px ** 2 < 0.08 or front - rear < 0.3:
        return []
    seen = side.seen_share(area)
    use_photo = paint is not None and seen > 0.5
    columns = np.zeros(side.surface.shape[1])
    paintlike = np.zeros_like(columns)
    if use_photo:
        difference = unlike(side, paint)
        gray = side.lab[..., 0]
        upright = np.abs(ndimage.sobel(gray, axis=1)) > 60
        for column in range(side.column(rear), side.column(front) + 1):
            use = area[:, column] & side.seen[:, column]
            if use.sum() > 8:
                paintlike[column] = float((difference[use, column] < 15).mean())
                columns[column] = 0.6 * paintlike[column] + 0.8 * float(upright[use, column].mean())
        columns = ndimage.uniform_filter1d(columns, 7)

    # a pillar stands proud of the glass over most of the window height
    ridge = np.zeros(side.surface.shape[1])
    for column in range(side.column(rear), side.column(front) + 1):
        use = area[:, column]
        if use.sum() > 8:
            ridge[column] = float((relief[use, column] > 0.004).mean())
    ridge = ndimage.uniform_filter1d(ridge, 5)

    span = front - rear
    expected = [PRIORS["pillar"]] if 1.05 < span <= 2.15 else ([0.36, 0.68] if span > 2.15 else [])
    pillars, evident = [], []
    for share in expected:
        usual = rear + share * span
        best, found = usual, False
        low, high = side.column(usual - 0.24), side.column(usual + 0.24)
        places = side.u0 + (np.arange(low, high + 1) + 0.5) * side.px
        proud = ridge[low:high + 1] - 0.7 * np.abs(places - usual)
        if len(proud) and ridge[low + int(np.argmax(proud))] > 0.5 and proud.max() > 0.32:
            best, found = float(places[int(np.argmax(proud))]), True
        elif use_photo:
            low, high = side.column(usual - 0.2), side.column(usual + 0.2)
            places = side.u0 + (np.arange(low, high + 1) + 0.5) * side.px
            score = columns[low:high + 1] - 1.1 * np.abs(places - usual)
            if len(score) and columns[low + int(np.argmax(score))] > 0.28:
                best, found = float(places[int(np.argmax(score))]), True
        pillars.append(best)
        evident.append(found)

    cuts = [rear] + [x for p in pillars for x in (p - 0.055, p + 0.055)] + [front]
    out = []
    for number, (u0, u1) in enumerate(zip(cuts[0::2], cuts[1::2])):
        if use_photo:  # pull the ends in over columns that are plainly paint
            low, high = side.column(u0), side.column(u1)
            while high - low > 20 and paintlike[low] > 0.75:
                low += 1
            while high - low > 20 and paintlike[high] > 0.75:
                high -= 1
            u0, u1 = max(u0, side.u0 + low * side.px), min(u1, side.u0 + (high + 1) * side.px)
        piece = clean_mask(area & (side.u >= u0) & (side.u <= u1), close=0, open_=1)
        found = blobs(piece, side, 0.025)
        if not found:
            continue
        blob = max(found, key=lambda b: b["area"])
        framed = cv2.erode(blob["mask"].astype(np.uint8), np.ones((3, 3), np.uint8), iterations=FRAME_PIXELS) > 0
        points = outline_of(framed if framed.sum() > 0.5 * blob["mask"].sum() else blob["mask"], side, 0.018)
        if not points:
            continue
        glassy = float(((difference > 15) & side.seen)[blob["mask"]].sum() / max((side.seen & blob["mask"]).sum(), 1)) \
            if use_photo else 0.0
        next_to = [evident[i] for i in (number - 1, number) if 0 <= i < len(evident)]
        if use_photo and glassy > 0.5 and (not next_to or any(next_to)):
            out.append(part("window", "side", points, "photo", 0.55 + 0.35 * glassy * min(1.0, seen / 0.85)))
        else:
            out.append(part("window", "side", points, "shape", 0.55))
    return out


def screen(views, facts, belt, end):
    """Windscreen or rear glass: the sloped surface above the belt, seen from that end."""
    view = views[end]
    forward = 1 if end == "front" else -1
    nx, ny = view.normal[..., 0] * forward, view.normal[..., 1]
    area = view.surface & (view.u >= 0) & (view.v > belt - 0.02) & (view.v < facts["height"] - 0.045) & (nx > 0.25) & (ny < 0.93)
    area = clean_mask(area, close=2, open_=2)
    found = blobs(area | (area & (view.u < 0.05)), view, 0.04)
    if not found:
        return []
    blob = max(found, key=lambda b: b["area"])
    rows = np.nonzero(blob["mask"].any(1))[0]
    low = view.v0 + rows[0] * view.px
    high = view.v0 + (rows[-1] + 1) * view.px
    low = max(low, belt + PRIORS["screen_low"][end])
    high = min(high, facts["height"] - PRIORS["screen_high"][end])
    if high - low < 0.12:
        return []
    widths = [min(width_at(view, v), facts["half_width"]) - PRIORS["screen_margin"] for v in (low + 0.03, high - 0.03)]
    if min(widths) < 0.15:
        return []
    points = [(0.0, low), (widths[0], low), (widths[1], high), (0.0, high)]
    return [part("screen", end, points, "shape", 0.75 if blob["area"] > 0.12 else 0.5)]


# ---------------------------------------------------------------- the two ends

def typical_box(facts, belt, view, name):
    """(u0, v0, u1, v1) of a typical part, scaled to this car's belt height and half width at that height."""
    v_low, v_high, u_low, u_high = PRIORS[name]
    v0, v1 = v_low * belt, v_high * belt
    half = max(width_at(view, (v0 + v1) / 2), 0.75 * facts["half_width"])
    return u_low * half, v0, u_high * half, v1


def search(view, wanted, region, prior, size, least_area=0.004):
    """The blob of `wanted` pixels inside `region` that fits size limits and lies closest to the typical place.

    size: (min width, max width, min height, max height). Returns (blob, score) or (None, 0).
    """
    mask = clean_mask(wanted & region & view.seen, close=2, open_=1)
    cu, cv = (prior[0] + prior[2]) / 2, (prior[1] + prior[3]) / 2
    expected = max((prior[2] - prior[0]) * (prior[3] - prior[1]), 1e-4)
    best, best_score = None, 0.0
    for blob in blobs(mask, view, least_area):
        width, height = blob["u1"] - blob["u0"], blob["v1"] - blob["v0"]
        if not (size[0] <= width <= size[1] and size[2] <= height <= size[3]):
            continue
        away = math.hypot(((blob["u0"] + blob["u1"]) / 2 - cu) / 0.28, ((blob["v0"] + blob["v1"]) / 2 - cv) / 0.16)
        likeness = min(blob["area"] / expected, expected / blob["area"])
        score = math.exp(-away * away / 2) * (0.35 + 0.65 * likeness) * min(1.0, blob["fill"] / 0.65)
        if score > best_score:
            best, best_score = blob, score
    return best, best_score


def colour_classes(view, paint):
    hue, saturation, value = view.hsv[..., 0], view.hsv[..., 1], view.hsv[..., 2]
    different = unlike(view, paint) > 16 if paint is not None else np.ones(hue.shape, bool)
    local = ndimage.uniform_filter(value, 9)
    contrast = ndimage.uniform_filter(np.abs(value - local), 9) > 18
    return {
        "red": ((hue < 9) | (hue > 166)) & (saturation > 120) & (value > 55),
        "amber": (hue >= 9) & (hue < 28) & (saturation > 130) & (value > 110),
        "lens": (((value > 135) & (saturation < 95)) | (contrast & (value > 90))) & different,
        "dark": (value < 75) & (np.abs(view.lab[..., 0] - (paint[0] if paint is not None else 200)) > 20),
        "bright": (value > 145) & (saturation < 70),
        "different": different,
    }


def end_parts(views, facts, belt, paint, end):
    """Lamps, indicators, plate, grille and bumper of one end."""
    view = views[end]
    lamp_colour = "lens" if end == "front" else "red"
    lamp_box = typical_box(facts, belt, view, f"lamp_{end}")
    plate_box = typical_box(facts, belt, view, f"plate_{end}")
    out = []
    colours = colour_classes(view, paint) if view.rgb is not None else None
    reach = view.box(0.0, 0.2 * facts["height"], facts["half_width"] + 0.05, 0.75 * facts["height"]) & view.surface
    visible = view.seen_share(reach) if colours is not None else 0.0
    squarely = view.facing(reach) if colours is not None else 0.0
    trust = min(1.0, visible / 0.6) * min(1.0, squarely / 0.55)

    def around(box, du, dv):
        return view.box(max(0.0, box[0] - du), box[1] - dv, min(facts["half_width"] + 0.04, box[2] + du), box[3] + dv)

    # bumper first: lamps and plates are searched above its lower edge
    low, high = PRIORS[f"bumper_{end}"]
    low, high = low * belt, high * belt
    bumper_source, bumper_trust = "typical", 0.35
    if colours is not None and trust > 0.25:
        edge = np.linalg.norm(view.lab[2:] - view.lab[:-2], axis=2) > 20
        strip = (view.u[1:-1] >= 0.05) & (view.u[1:-1] <= 0.8 * facts["half_width"]) & view.seen[2:] & view.seen[:-2]

        def snap(at):
            rows = range(max(1, view.row(at - 0.07)), min(view.surface.shape[0] - 1, view.row(at + 0.07)))
            scored = [(float(edge[r - 1][strip[r - 1]].mean()) - 1.5 * abs(view.v0 + r * view.px - at), r)
                      for r in rows if strip[r - 1].sum() > 25]
            best = max(scored, default=(0, None))
            return (view.v0 + (best[1] + 0.5) * view.px, True) if best[0] > 0.35 else (at, False)

        (new_high, a), (new_low, b) = snap(high), snap(low)
        if new_high - new_low > 0.07:
            high, low = new_high, new_low
            if a or b:
                bumper_source, bumper_trust = "photo", 0.35 + 0.25 * (a + b) * trust
    half = max(width_at(view, (low + high) / 2), 0.8 * facts["half_width"]) + 0.03
    out.append(part("bumper", end, rect(0.0, low, half, high), bumper_source, bumper_trust))

    # lamps
    found = None
    if colours is not None and trust > 0.15:
        region = around(lamp_box, 0.16, 0.13) & (view.v > high - 0.02) & (view.v < belt + (0.12 if end == "rear" else -0.06))
        found, score = search(view, colours[lamp_colour] | (colours["red"] if end == "rear" else False), region, lamp_box,
                              (0.07, 0.52, 0.05, 0.40))
        usual = (lamp_box[2] - lamp_box[0]) * (lamp_box[3] - lamp_box[1])
        if found is not None and score * trust > 0.15 and 0.5 * usual < found["area"] < 2.2 * usual:
            points = outline_of(found["mask"], view, 0.018, 8)
            if points:
                out.append(part("lamp", end, points, "photo", 0.35 + 0.6 * score * trust))
            else:
                found = None
        else:
            found = None
    if found is None:
        u0, v0, u1, v1 = lamp_box
        v0 = max(v0, high + 0.015)
        out.append(part("lamp", end, rect(u0, v0, u1, max(v1, v0 + 0.07)), "typical", 0.3))
        lamp = (u0, v0, u1, max(v1, v0 + 0.07))
    else:
        lamp = (found["u0"], found["v0"], found["u1"], found["v1"])

    # indicator: an amber patch near the lamp, else the usual place beside or under it
    amber = None
    if colours is not None and trust > 0.15:
        region = view.box(max(0.0, lamp[0] - 0.12), lamp[1] - 0.16, lamp[2] + 0.12, lamp[3] + 0.1)
        amber, score = search(view, colours["amber"], region, lamp, (0.035, 0.3, 0.025, 0.18), 0.0015)
    if amber is not None:
        out.append(part("indicator", end, rect(amber["u0"], amber["v0"], amber["u1"], amber["v1"]), "photo",
                        0.45 + 0.4 * trust))
    else:
        if end == "front":
            width = max(0.07, 0.3 * (lamp[2] - lamp[0]))
            u1 = min(lamp[2] + 0.005 + width, facts["half_width"] - 0.015)
            box = (u1 - width, lamp[1], u1, lamp[3])
        else:
            tall = lamp[3] - lamp[1]
            box = (lamp[0], lamp[1], lamp[2], lamp[1] + max(0.045, 0.3 * tall))
        out.append(part("indicator", end, rect(*box), "typical", 0.3))

    # plate: a bright level rectangle across the middle line (the two halves of the view mirror each other)
    found, score = None, 0.0
    if colours is not None and trust > 0.2:
        region = view.box(-0.4, plate_box[1] - 0.2, 0.4, plate_box[3] + 0.2)
        whole = (-plate_box[2], plate_box[1], plate_box[2], plate_box[3])
        for wanted in (colours["bright"], colours["bright"] & colours["different"],
                       (view.hsv[..., 2] > 105) & (view.hsv[..., 1] < 80) & colours["different"]):
            candidate, value = search(view, wanted, region, whole, (0.3, 0.64, 0.06, 0.18), 0.015)
            if candidate is not None and value > score and candidate["fill"] > 0.6 \
                    and abs(candidate["u0"] + candidate["u1"]) < 0.08:
                found, score = candidate, value
        if score * trust <= 0.12:
            found = None
    if found is not None:
        middle = (found["v0"] + found["v1"]) / 2
        out.append(part("plate", end, rect(0.0, middle - 0.058, 0.25, middle + 0.058), "photo", 0.45 + 0.5 * score * trust))
    else:
        middle = (plate_box[1] + plate_box[3]) / 2
        out.append(part("plate", end, rect(0.0, middle - 0.055, 0.25, middle + 0.055), "typical", 0.35))

    if end == "front":
        grille_box = typical_box(facts, belt, view, "grille")
        found = None
        if colours is not None and trust > 0.3:
            region = view.box(0.0, lamp[1] - 0.06, max(0.12, lamp[0] + 0.02), lamp[3] + 0.06)
            found, score = search(view, colours["dark"], region, grille_box, (0.1, 0.7, 0.04, 0.3), 0.006)
        if found is not None and found["u0"] < 0.06:
            out.append(part("grille", end, rect(0.0, found["v0"], found["u1"], found["v1"]), "photo", 0.4 + 0.4 * trust))
        else:
            u1 = max(0.15, lamp[0] - 0.02)
            out.append(part("grille", end, rect(0.0, lamp[1], u1, lamp[3]), "typical", 0.25))
    return out


# ---------------------------------------------------------------- the side

def side_parts(views, facts, belt, paint, windows, wheels, relief):
    """Door lines, handles, mirror, side indicator, protective strip, side lamps' bumper ends."""
    side = views["side"]
    out = []
    boxes = sorted(((min(p[0] for p in w["points"]), max(p[0] for p in w["points"])) for w in windows), key=lambda b: -b[1])
    if not boxes:
        return out
    front_x, rear_x = boxes[0][1], boxes[-1][0]
    splits = [(boxes[i][0] + boxes[i + 1][1]) / 2 for i in range(len(boxes) - 1)]
    sill = PRIORS["sill"] * belt
    front_seam = front_x + PRIORS["front_seam"]
    seams = [front_seam] + splits[:1]
    if len(splits) >= 1:
        seams.append(max(rear_x + 0.1, splits[0] - (front_seam - splits[0])))
    else:
        seams.append(rear_x - 0.02)

    gray = side.lab[..., 0] if side.rgb is not None else None

    def seam_at(x):
        """A thin vertical line near x on the doors, if the photo has one."""
        if gray is None:
            return x, False
        rows = slice(side.row(sill + 0.12), side.row(belt - 0.05))
        best = (0.0, x)
        for column in range(side.column(x - 0.11), side.column(x + 0.11)):
            if column < 3 or column > gray.shape[1] - 4:
                continue
            use = side.seen[rows, column] & side.seen[rows, column - 3] & side.seen[rows, column + 3]
            if use.sum() < 0.5 * len(use):
                continue
            line = (gray[rows, column] + 8 < np.minimum(gray[rows, column - 3], gray[rows, column + 3]))[use].mean()
            score = float(line) - 0.9 * abs(side.u0 + column * side.px - x)
            if score > best[0]:
                best = (score, side.u0 + (column + 0.5) * side.px)
        return (best[1], True) if best[0] > 0.4 else (x, False)

    doors = []
    for x in seams:
        at, found = seam_at(x)
        top = belt + 0.005
        out.append(part("door_line", "side", [(at, sill), (at, top)], "photo" if found else "typical", 0.75 if found else 0.4))
        doors.append(at)

    # handles: a flat bump near the rear edge of each door, a little under the belt. (Looking for them in the photo
    # placed them worse than the usual place: reflections look more like handles than handles do.)
    for front, rear in zip(doors, doors[1:]):
        if front - rear < 0.45:
            continue
        cu, cv = rear + PRIORS["handle_in"], belt - PRIORS["handle_down"]
        region = side.box(max(rear - 0.04, cu - 0.22), cv - 0.12, min(front, cu + 0.22), min(cv + 0.12, belt - 0.03))
        blob, score = bumps(side, relief, region, 0.0045, (0.06, 0.26, 0.012, 0.075), (cu, cv), (0.14, 0.08))
        if blob is not None and score > 0.2 and blob["u1"] - blob["u0"] > 1.5 * (blob["v1"] - blob["v0"]):
            mu, mv = (blob["u0"] + blob["u1"]) / 2, (blob["v0"] + blob["v1"]) / 2
            out.append(part("handle", "side", rect(mu - 0.075, mv - 0.018, mu + 0.075, mv + 0.018), "shape",
                            0.55 + 0.4 * score))
        else:
            out.append(part("handle", "side", rect(cu - 0.075, cv - 0.018, cu + 0.075, cv + 0.018), "typical", 0.45))

    mx, my = front_x + PRIORS["mirror_x"], belt + PRIORS["mirror_up"]
    region = side.box(mx - 0.4, my - 0.15, mx + 0.3, my + 0.22)
    blob, score = bumps(side, relief, region, 0.035, (0.06, 0.3, 0.05, 0.24), (mx, my + 0.02), (0.22, 0.14))
    if blob is not None and score > 0.1:
        mu, mv = (blob["u0"] + blob["u1"]) / 2, (blob["v0"] + blob["v1"]) / 2
        out.append(part("mirror", "side", rect(mu - 0.08, mv - 0.055, mu + 0.08, mv + 0.055), "shape", 0.65 + 0.3 * score))
    else:
        out.append(part("mirror", "side", rect(mx - 0.08, my - 0.055, mx + 0.08, my + 0.055), "typical", 0.45))

    front_axle, rear_axle = wheels["front_x"], wheels["rear_x"]
    between = (side.u > rear_axle + wheels["radius"] + 0.1) & (side.u < front_axle - wheels["radius"] - 0.1)
    proud = np.zeros(side.surface.shape[0])
    for row in range(side.row(sill + 0.08), side.row(belt - 0.12)):
        if between[row].sum() > 60:
            proud[row] = float((relief[row][between[row]] > 0.004).mean())
    ridges = [r[0] for r in ndimage.find_objects(ndimage.label(proud > 0.75)[0])
              if 0.016 <= (r[0].stop - r[0].start) * side.px <= 0.14]
    strip = None
    if ridges:
        best = max(ridges, key=lambda r: proud[r].mean())
        v0, v1 = side.v0 + best.start * side.px, side.v0 + best.stop * side.px
        strip = part("trim", "side", rect(rear_axle + wheels["radius"] + 0.07, v0, front_axle - wheels["radius"] - 0.07,
                                          v1), "shape", 0.5)
        out.append(strip)
    if gray is not None and paint is not None:
        # a dark or contrasting strip along the doors
        marked = (unlike(side, paint) > 20) | (side.lab[..., 0] < paint[0] - 28)
        low_row, high_row = side.row(sill + 0.09), side.row(belt - 0.1)
        share = np.zeros(side.surface.shape[0])
        for row in range(low_row, high_row):
            use = between[row] & side.seen[row]
            if use.sum() > 60:
                share[row] = marked[row][use].mean()
        runs = ndimage.find_objects(ndimage.label(share > 0.7)[0])
        runs = [r[0] for r in runs if 0.025 <= (r[0].stop - r[0].start) * side.px <= 0.17]

        def painted(row):  # a strip has paint above and below it; a shaded sill or a reflection edge does not
            use = between[row] & side.seen[row]
            return use.sum() > 60 and marked[row][use].mean() < 0.3

        runs = [r for r in runs if any(painted(r.start - k) for k in (3, 5, 8))
                and any(painted(min(r.stop + k, side.surface.shape[0] - 1)) for k in (2, 4, 7))]
        if runs and strip is None:
            best = max(runs, key=lambda r: share[r].mean())
            v0, v1 = side.v0 + best.start * side.px, side.v0 + best.stop * side.px
            out.append(part("trim", "side", rect(rear_axle + wheels["radius"] + 0.07, v0,
                                                 front_axle - wheels["radius"] - 0.07, v1), "photo",
                            0.4 + 0.45 * float(share[best].mean())))
        # a side indicator: a small amber lens behind or ahead of the front wheel
        colours = colour_classes(side, paint)
        region = side.box(front_axle - 0.75, sill, facts["x1"] - 0.05, belt)
        region &= ~(np.hypot(side.u - front_axle, side.v - wheels["front_y"]) < wheels["radius"] * 1.12)
        found, score = search(side, colours["amber"], region,
                              (front_axle + 0.22, belt - 0.24, front_axle + 0.34, belt - 0.18),
                              (0.035, 0.2, 0.016, 0.09), 0.0007)
        if found is not None and score > 0.08 and paint is not None:
            out.append(part("indicator", "side", rect(found["u0"], found["v0"], found["u1"], found["v1"]), "photo",
                            0.45 + 0.4 * score))
    return out


def small_parts(facts, belt, found):
    """Wipers and exhaust: too small to be seen reliably; placed where they belong."""
    out = []
    glass = next((p for p in found if p["kind"] == "screen" and p["view"] == "front"), None)
    if glass:
        low = min(v for _, v in glass["points"])
        wide = max(u for u, _ in glass["points"])
        out.append(part("wiper", "front", rect(0.05, low + 0.012, 0.8 * wide, low + 0.075), "typical", 0.6))
    v = PRIORS["exhaust_v"] * belt
    u = 0.55 * facts["half_width"]
    out.append(part("exhaust", "rear", rect(u - 0.04, v - 0.035, u + 0.04, v + 0.035), "typical", 0.35))
    return out


def skirt_part(views, belt, paint, wheels):
    """A dark panel along the bottom of the doors. Only proposed when the photo shows one: many cars have none."""
    side = views["side"]
    if side.rgb is None or paint is None or paint[0] < 90:     # on a dark car it cannot be told from shadow
        return []
    sill = PRIORS["sill"] * belt
    u0 = wheels["rear_x"] + wheels["radius"] + 0.06
    u1 = wheels["front_x"] - wheels["radius"] - 0.06
    between = (side.u > u0) & (side.u < u1)
    dark = side.lab[..., 0] < min(80.0, paint[0] - 45)

    def share(row):
        use = between[row] & side.seen[row]
        return float(dark[row][use].mean()) if use.sum() > 60 else None

    bottom, top = side.row(sill - 0.07), side.row(sill + 0.2)
    rows = [r for r in range(bottom, top) if (share(r) or 0) > 0.75]
    if not rows:
        return []
    start, stop = rows[0], rows[0]
    while stop + 1 in rows:
        stop += 1
    high = side.v0 + (stop + 1) * side.px
    low = min(side.v0 + start * side.px, sill - 0.02)
    above = [share(min(stop + k, side.surface.shape[0] - 1)) for k in (3, 6, 10)]
    tall = high - (side.v0 + start * side.px)
    if not (0.04 <= tall and high - sill <= 0.17) or not any(a is not None and a < 0.3 for a in above):
        return []
    return [part("skirt", "side", rect(u0, low, u1, high), "photo", 0.45)]


def arch_points(x, y, inner, outer, steps=9):
    """A band over a wheel opening, as one outline."""
    angles = [math.radians(8 + i * 164 / (steps - 1)) for i in range(steps)]
    out = [(x + outer * math.cos(a), y + outer * math.sin(a)) for a in angles]
    return out + [(x + inner * math.cos(a), y + inner * math.sin(a)) for a in reversed(angles)]


def arch_trim(views, paint, wheels):
    """Dark mouldings around the wheel openings. Only proposed when the photo shows one at both wheels: the shadowed
    gap between a tyre and its arch looks much the same at a single wheel, so the band looked at starts outside it."""
    side = views["side"]
    if side.rgb is None or paint is None or paint[0] < 90:     # on a dark car it cannot be told from the paint
        return []
    dark = side.lab[..., 0] < min(80.0, paint[0] - 45)
    depth = side.point[..., 2]
    flank = float(np.percentile(depth[side.surface], 90))
    outside = side.surface & (depth > flank - 0.09)             # not the inside of the wheel housing
    out = []
    for end in ("front", "rear"):
        x = wheels[f"{end}_x"]
        y = wheels.get(f"{end}_y", wheels["radius"])
        radius = wheels["radius"] if end == "front" else wheels.get("rear_radius", wheels["radius"])
        inner = radius * wheels.get("cut_scale", 1.18) + 0.005
        clear = max(inner, radius * GAP_SCALE)                  # past the gap around the tyre
        distance = np.hypot(side.u - x, side.v - y)
        upper = (side.v > y + 0.35 * radius) & outside & side.seen

        def share(low, high):
            ring = upper & (distance >= clear + low) & (distance < clear + high)
            return float(dark[ring].mean()) if ring.sum() > 60 else None

        band, beyond = share(0.0, 0.05), share(0.09, 0.15)
        if band is not None and beyond is not None and band > 0.7 and beyond < 0.3:
            out.append(part("arch_trim", "side", arch_points(x, y, inner, clear + 0.05), "photo",
                            0.3 + 0.4 * band * (1 - beyond)))
    return out if len(out) == 2 else []


def window_trim(views, paint, windows):
    """A bright strip under the side windows (chrome or a light moulding), if the photo shows one."""
    side = views["side"]
    if side.rgb is None or paint is None or not windows:
        return []
    points = [p for w in windows for p in w["points"]]
    u0, u1 = min(p[0] for p in points), max(p[0] for p in points)
    low = min(p[1] for p in points)
    bright = (side.lab[..., 0] > paint[0] + 40) & (side.hsv[..., 1] < 70)
    across = (side.u >= u0 + 0.05) & (side.u <= u1 - 0.05) & side.seen

    def share(row):
        use = across[row]
        return float(bright[row][use].mean()) if use.sum() > 60 else 0.0

    rows = [r for r in range(side.row(low - 0.07), side.row(low + 0.03)) if share(r) > 0.65]
    if not rows:
        return []
    best = max(rows, key=share)
    below = share(max(0, best - 7))
    if below > 0.3:                                            # a light surface, not a strip
        return []
    v = side.v0 + (best + 0.5) * side.px
    return [part("window_trim", "side", rect(u0, v - 0.014, u1, v + 0.014), "photo", 0.3 + 0.4 * share(best))]


# ---------------------------------------------------------------- merging with what is drawn already

ONE_PER_VIEW = ("window_trim", "screen", "bumper", "plate", "grille", "mirror", "wiper", "exhaust", "skirt")
SAME_PLACE = {("grille", "trim"), ("skirt", "trim"), ("arch_trim", "trim"), ("window_trim", "trim")}        # (proposed, drawn): the same thing under another name


def _extent(shape):
    u = [abs(p[0]) if shape["view"] != "side" else p[0] for p in shape["points"]]
    v = [p[1] for p in shape["points"]]
    return min(u), min(v), max(u), max(v)


def _clashes(proposed, drawn):
    if proposed["view"] != drawn["view"]:
        return False
    same = proposed["kind"] == drawn["kind"]
    if same and proposed["kind"] in ONE_PER_VIEW and not (proposed["kind"] == "bumper" and proposed["view"] == "side"):
        return True
    if not same and (proposed["kind"], drawn["kind"]) not in SAME_PLACE:
        return False
    a, b = _extent(proposed), _extent(drawn)
    if proposed["kind"] == "door_line":
        return abs((a[0] + a[2]) - (b[0] + b[2])) / 2 < 0.18
    wide = min(a[2], b[2]) - max(a[0], b[0])
    high = min(a[3], b[3]) - max(a[1], b[1])
    if wide <= 0 or high <= 0:
        return False
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return wide * high > 0.2 * smaller


def merge(spec, parts):
    """(spec, added, skipped, replaced): the proposals added to a spec without touching anything drawn by hand.

    Hand-drawn shapes (no "source") stay as they are and win over a proposal in the same place. Earlier proposals that
    the user never changed or accepted are replaced.
    """
    kept = [s for s in spec["shapes"] if "source" not in s]
    replaced = len(spec["shapes"]) - len(kept)
    added, skipped = [], 0
    for item in parts:
        if any(_clashes(item, drawn) for drawn in kept) or len(kept) + len(added) >= specs.MAX_SHAPES:
            skipped += 1
        else:
            added.append(item)
    # group numbers of what is added must not run into those already drawn
    offset = max((s.get("group", 0) for s in kept), default=0)
    added = [{**s, "group": min(specs.MAX_GROUP, s["group"] + offset)} if s.get("group") else s for s in added]
    return {"schema": specs.SCHEMA, "shapes": kept + added}, len(added), skipped, replaced


# ---------------------------------------------------------------- everything

def detect(raw_views, wheels, log=print):
    """Returns {"parts": [shape with source and confidence], "facts": {...}, "problems": [text]}.

    raw_views: from rectify.shape_views, with or without add_photo. A detector that fails costs only its own parts.
    """
    views = {name: View(data) for name, data in raw_views.items()}
    side = views["side"]
    if not side.surface.any() or not views["front"].surface.any() or not views["rear"].surface.any():
        raise ValueError("the prepared mesh shows nothing in one of the views; prepare the model again")
    facts = measure(views)
    if not (0.4 < facts["height"] < 6 and 0.8 < facts["length"] < 20):
        raise ValueError(f"the car measures {facts['length']:.1f} m long and {facts['height']:.1f} m high; "
                         "check its size under Mesh")
    problems = []

    def attempt(name, fallback, work):
        try:
            return work()
        except Exception as exc:  # noqa: BLE001  one broken detector must not cost the others
            log(f"detect: {name} failed: {exc}\n{traceback.format_exc()}")
            problems.append(f"{name} could not be detected ({type(exc).__name__}); see the log")
            return fallback

    belt, belt_source = attempt("belt line", (PRIORS["belt"] * facts["height"], "typical"), lambda: belt_line(views, facts))
    paint = attempt("paint colour", None, lambda: paint_colour(views, facts, belt))
    log(f"detect: height {facts['height']:.3f}, length {facts['length']:.3f}, half width {facts['half_width']:.3f}, "
        f"belt {belt:.3f} ({belt_source}), paint {None if paint is None else paint.round().tolist()}")
    relief = attempt("surface relief", np.zeros(views["side"].surface.shape), lambda: side_relief(views["side"]))
    windows = attempt("side windows", [], lambda: side_windows(views, facts, belt, paint, relief))
    found = list(windows)
    for end in ("front", "rear"):
        found += attempt(f"{end} glass", [], lambda end=end: screen(views, facts, belt, end))
        found += attempt(f"{end} lamps, plate and bumper", [], lambda end=end: end_parts(views, facts, belt, paint, end))
    found += attempt("doors, handles and mirror", [], lambda: side_parts(views, facts, belt, paint, windows, wheels, relief))
    found += attempt("side skirt", [], lambda: skirt_part(views, belt, paint, wheels))
    found += attempt("wheel arch trim", [], lambda: arch_trim(views, paint, wheels))
    found += attempt("window strip", [], lambda: window_trim(views, paint, windows))
    found += attempt("wipers and exhaust", [], lambda: small_parts(facts, belt, found))

    kept = []
    for item in found:
        try:
            specs.validate({"schema": specs.SCHEMA, "shapes": [item]})
            kept.append(item)
        except ValueError as exc:
            log(f"detect: dropped a {item['kind']} in the {item['view']} view: {exc}; {item['points']}")
    for item in kept:
        log(f"detect: {item['kind']:9s} {item['view']:5s} {item['source']:7s} {item['confidence']:.2f} {item['points']}")
    if not windows:
        problems.append("No side windows were found; draw them by hand.")
    for end in ("front", "rear"):
        if not any(p["view"] == end and p["source"] == "photo" for p in kept):
            problems.append(f"The photo shows too little of the {end}: its parts are at typical places. Check them.")
    return {"parts": kept, "facts": {"belt": round(belt, 3), "belt_from": belt_source, "height": round(facts["height"], 3)},
            "problems": problems}
