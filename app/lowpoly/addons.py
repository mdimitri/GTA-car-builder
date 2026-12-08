"""Small parts as clean shapes of their own: door handles, door mirrors, wipers and the exhaust tip.

The generated mesh only has blobs there. Each part is placed on the low-poly body from its outline's bounding box and
costs a handful of triangles. Faces are (3, 3) corner arrays in game axes, wound to face outward.
"""
import numpy as np

from .render import view_raster

PAINT_SHADE = {"handle": 0.55, "door_line": 0.48}     # darker paint, as on the game's own cars
MIRROR_GLASS = (150, 162, 175)
DARK = (22, 23, 26)
PIPE = (96, 98, 102)


class Surface:
    """Depth of the body seen from the side, front or rear, for placing parts on it."""

    def __init__(self, v, f, pixel=0.01):
        self.pixel = pixel
        self.views = {view: view_raster(v, f, view, pixel) for view in ("side", "front", "rear")}

    def depth(self, view, u, v):
        """Nearest surface to the viewer at (u, v): z for the side, x for the front, -x for the rear."""
        index, depth, bounds = self.views[view]
        column = int(np.clip((u - bounds[0]) / self.pixel, 0, index.shape[1] - 1))
        row = int(np.clip((v - bounds[1]) / self.pixel, 0, index.shape[0] - 1))
        for reach in (1, 3, 8, 20, 60):
            window = depth[max(0, row - reach):row + reach + 1, max(0, column - reach):column + reach + 1]
            if np.isfinite(window).any():
                return float(window[np.isfinite(window)].max())
        return 0.0


def box_of(shape):
    u = [p[0] for p in shape["points"]]
    v = [p[1] for p in shape["points"]]
    return min(u), min(v), max(u), max(v)


def quad(a, b, c, d, outward):
    """Two triangles of a quad, turned so that they face along `outward`."""
    points = np.array((a, b, c, d), float)
    if np.cross(points[1] - points[0], points[2] - points[0]) @ np.asarray(outward, float) < 0:
        points = points[::-1]
    return [points[[0, 1, 2]], points[[0, 2, 3]]]


def slab(base, top):
    """Faces of the solid between two quads of four matching corners, without the base: top and four sides."""
    base, top = np.array(base, float), np.array(top, float)
    centre = (base.mean(0) + top.mean(0)) / 2
    faces = quad(*top, top.mean(0) - centre)
    for i in range(4):
        j = (i + 1) % 4
        corners = (base[i], base[j], top[j], top[i])
        faces += quad(*corners, np.mean(corners, axis=0) - centre)
    return faces


def handle(shape, surface):
    """On the right-hand side (z > 0); the body is mirrored afterwards."""
    u0, v0, u1, v1 = box_of(shape)
    z = [surface.depth("side", u, v) for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
    base = [(u0, v0, z[0] - 0.004), (u1, v0, z[1] - 0.004), (u1, v1, z[2] - 0.004), (u0, v1, z[3] - 0.004)]
    top = [(u0, v0, z[0] + 0.014), (u1, v0, z[1] + 0.014), (u1, v1, z[2] + 0.014), (u0, v1, z[3] + 0.014)]
    faces = slab(base, top)
    anchor = {"part": "handle", "at": [round((u0 + u1) / 2, 4), round((v0 + v1) / 2, 4), round(max(z) + 0.014, 4)]}
    return [("handle", "paint", (255 * PAINT_SHADE["handle"],) * 3, faces)], anchor


def mirror(shape, surface):
    """A housing standing out from the body side with a mirror face looking back. Right-hand side."""
    u0, v0, u1, v1 = box_of(shape)
    cx, wide, high = (u0 + u1) / 2, float(np.clip(u1 - u0, 0.1, 0.3)), float(np.clip(v1 - v0, 0.06, 0.2))
    deep = 0.4 * wide
    z = surface.depth("side", cx, v0)
    z0, z1 = z + 0.03, z + 0.03 + wide
    x0, x1 = cx - deep / 2, cx + deep / 2
    y0, y1 = v0 + (v1 - v0 - high) / 2, v0 + (v1 - v0 + high) / 2
    centre = np.array((cx, (y0 + y1) / 2, (z0 + z1) / 2))
    corners = {(i, j, k): np.array((x1 if i else x0, y1 if j else y0, z1 if k else z0))
               for i in (0, 1) for j in (0, 1) for k in (0, 1)}
    body, glass = [], []
    for axis in range(3):
        for end in (0, 1):
            picks = []
            for a, b in ((0, 0), (1, 0), (1, 1), (0, 1)):
                key = [a, b]
                key.insert(axis, end)
                picks.append(corners[tuple(key)])
            faces = quad(*picks, np.mean(picks, axis=0) - centre)
            (glass if axis == 0 and end == 0 else body).extend(faces)
    stem = [(cx - 0.02, y0 + 0.005, z - 0.01), (cx + 0.02, y0 + 0.005, z - 0.01),
            (cx + 0.02, y0 + 0.03, z - 0.01), (cx - 0.02, y0 + 0.03, z - 0.01)]
    body += slab(stem, [(x, y, z0 + 0.004) for x, y, _ in stem])
    anchor = {"part": "mirror", "at": [round(float(x), 4) for x in centre]}
    return [("mirror", "paint", (255,) * 3, body), ("mirror_glass", "trim", MIRROR_GLASS, glass)], anchor


def wipers(shape, surface):
    """Arms lying on the glass, both parked the same way (so they are not mirror images of each other)."""
    view = shape["view"]
    ahead = 1.0 if view == "front" else -1.0
    _, v0, u1, v1 = box_of(shape)
    arms = [(0.78 * u1, 0.02 * u1), (-0.04 * u1, -0.8 * u1)] if view == "front" else [(0.05 * u1, -0.7 * u1)]
    out, anchors = [], []
    for number, (pivot_z, tip_z) in enumerate(arms):
        ends = []
        for z, y in ((pivot_z, v0), (tip_z, v1)):
            x = ahead * (surface.depth(view, abs(z), y) + 0.014)
            ends.append(np.array((x, y, z)))
        a, b = ends
        along = (b - a) / max(np.linalg.norm(b - a), 1e-9)
        normal = np.array((ahead, 0.55, 0.0))
        normal -= along * (normal @ along)
        normal /= max(np.linalg.norm(normal), 1e-9)
        side = np.cross(normal, along) * 0.01
        out.append(("wiper", "trim", DARK, quad(a - side, a + side, b + side * 0.6, b - side * 0.6, normal)))
        anchors.append({"part": "wiper", "end": view, "index": number, "pivot": [round(float(x), 4) for x in a],
                        "tip": [round(float(x), 4) for x in b], "axis": [round(float(x), 4) for x in normal]})
    return out, anchors


def exhaust(shape, surface, sides=6):
    """A short pipe under the rear, on the right-hand side only."""
    u0, v0, u1, v1 = box_of(shape)
    z, y = (u0 + u1) / 2, (v0 + v1) / 2
    radius = float(np.clip(min(u1 - u0, v1 - v0) / 2, 0.02, 0.07))
    back = -surface.depth("rear", abs(z), y)             # x of the body's rear there
    tip, root = back - 0.035, back + 0.12
    angles = np.linspace(0, 2 * np.pi, sides, endpoint=False)
    ring = lambda x, r: [np.array((x, y + r * np.sin(a), z + r * np.cos(a))) for a in angles]
    outer, inner, base = ring(tip, radius), ring(tip, radius * 0.68), ring(root, radius)
    pipe, hole = [], []
    for i in range(sides):
        j = (i + 1) % sides
        away = (outer[i] + outer[j]) / 2 - np.array((tip, y, z))
        pipe += quad(base[i], base[j], outer[j], outer[i], away)
        pipe += quad(outer[i], outer[j], inner[j], inner[i], (-1, 0, 0))
        hole.append(np.array((inner[i], inner[j], (tip + 0.004, y, z)), float))
        if np.cross(hole[-1][1] - hole[-1][0], hole[-1][2] - hole[-1][0])[0] > 0:
            hole[-1] = hole[-1][::-1]
    anchor = {"part": "exhaust", "at": [round(float(tip), 4), round(float(y), 4), round(float(z), 4)], "axis": [-1, 0, 0]}
    return [("exhaust", "trim", PIPE, pipe), ("exhaust", "trim", DARK, hole)], anchor


def make(shapes, surface):
    """(mirrored, single, anchors): face groups [(part, material, rgb, [corners (3, 3)])] for the added shapes.

    "mirrored" belong to the right-hand half and are mirrored with the body; "single" appear once, as drawn.
    """
    mirrored, single, anchors = [], [], []
    for shape in shapes:
        kind = shape["kind"]
        if kind in ("handle", "mirror"):
            groups, anchor = (handle if kind == "handle" else mirror)(shape, surface)
            mirrored += groups
            at = anchor["at"]
            anchors += [{**anchor, "side": "right"}, {**anchor, "side": "left", "at": [at[0], at[1], -at[2]]}]
        elif kind == "wiper":
            groups, found = wipers(shape, surface)
            single += groups
            anchors += found
        elif kind == "exhaust":
            groups, anchor = exhaust(shape, surface)
            single += groups
            anchors.append(anchor)
    return mirrored, single, anchors


def triangles(mirrored, single):
    """Triangles these groups add to the finished model."""
    return 2 * sum(len(g[3]) for g in mirrored) + sum(len(g[3]) for g in single)


def estimate(shapes):
    """The triangle cost before the body exists, to leave room in the budget."""
    each = {"handle": 20, "mirror": 44, "wiper": 4, "exhaust": 30}
    return sum(each.get(s["kind"], 0) for s in shapes)
