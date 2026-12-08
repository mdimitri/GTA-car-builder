"""How the game (mdimitri/Skopje-242) reads and draws a car, as far as a model file has to follow it.

From its src/carmesh.py, src/gl3d.py and the exporter in Hunyuan3D/lowpoly2: materials "paint", "glass", "trim",
"headlight", "taillight" and "indicator"; plain triangle lists (the game does not read indices); vertex colours are the
colours on screen, with the sun's shade already in them; paint vertices hold only the shade, and the game multiplies
the car's colour into it. The game draws its own number plates where it finds a grey plate, and places its lamp glows
and blinkers from the lamp materials.
"""
import numpy as np

MATERIALS = ("paint", "glass", "trim", "headlight", "taillight", "indicator")
SUN = np.array((-0.45, 0.80, -0.40)) / np.linalg.norm((-0.45, 0.80, -0.40))
SHADE_MAX = 1.07                      # a paint vertex colour of 1.0 stands for this much of the car's colour
CREASE_DEG = 34.9                     # corners are shaded together while their faces differ by less (cos 0.82)
GLASS = (36, 48, 62)                  # the game tells glass from trim by this hue
GLASS_SHADE = 0.9
LAMPS = {"headlight": (255, 250, 214), "taillight": (222, 22, 34), "indicator": (255, 150, 20)}
PLATE_GREY = (205, 208, 212)          # stays inside the game's "light grey plate" range after shading, front and rear
PARTS_VERSION = 1                     # of the part tags in a model file; docs/CAR_PARTS.md
PARTS = ("body", "roof", "door_line", "handle", "mirror", "mirror_glass", "windscreen", "rear_window", "side_window",
         "bumper", "skirt", "arch_trim", "window_trim",
         "plate", "grille", "trim", "underside", "wiper", "exhaust", "headlight", "taillight", "indicator",
         "side_indicator", "tyre", "rim")


def shade(normals):
    """The game's baked daylight for unit normals (N, 3)."""
    return 0.52 + 0.55 * np.clip(normals @ SUN, 0, None)


def vertex_colours(material, base, normals):
    """Corner colours 0..1 as the game expects them. base: RGB 0..255 per corner (N, 3); normals: (N, 3)."""
    if material == "paint":  # base 255 is the car's colour itself, less is a darker shade of it (door lines, handles)
        return np.minimum(shade(normals)[:, None] * base / 255 / SHADE_MAX, 1.0)
    if material == "glass":
        return np.tile(np.array(GLASS) * GLASS_SHADE / 255, (len(normals), 1))
    if material in LAMPS:                                             # lamps keep their full colour
        return np.tile(np.array(LAMPS[material]) / 255, (len(normals), 1))
    return np.clip(base * shade(normals)[:, None] / 255, 0, 1)


def _joined(triangles):
    """Groups of triangle numbers that share corners."""
    parent = list(range(len(triangles)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen = {}
    for i, triangle in enumerate(triangles):
        for point in triangle:
            key = tuple(np.round(point, 3))
            if key in seen:
                parent[root(seen[key])] = root(i)
            else:
                seen[key] = i
    groups = {}
    for i in range(len(triangles)):
        groups.setdefault(root(i), []).append(i)
    return list(groups.values())


def plate_mounts(body):
    """{"front"/"rear": (x, y, z, width, height)} where the game will put its plates (carmesh.plate_mounts).

    body: {material: (positions (T, 3, 3), colours 0..1 (T, 3, 3))}.
    """
    every = np.concatenate([p.reshape(-1, 3) for p, _ in body.values()])
    ends = {1: float(every[:, 0].max()), -1: float(every[:, 0].min())}
    if "trim" not in body:
        return {}
    tri, rgb = body["trim"][0], body["trim"][1].mean(1)
    spans = tri.max(1) - tri.min(1)
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-9)
    centre = tri.mean(1)
    grey = (rgb.min(1) > 0.38) & ((rgb.max(1) - rgb.min(1)) < 0.10) & (rgb.mean(1) < 0.86)
    flat = (np.abs(normal[:, 0]) > 0.88) & (spans[:, 0] < 0.14) & (spans[:, 1] < 0.24) & (spans[:, 2] < 0.62)
    out = {}
    for side, name in ((1, "front"), (-1, "rear")):
        end = ends[side]
        near = tri.min(1)[:, 0] > end - 0.4 if side > 0 else tri.max(1)[:, 0] < end + 0.4
        found = tri[grey & flat & near & (centre[:, 1] > 0.25) & (centre[:, 1] < 1.8) & (np.abs(centre[:, 2]) < 0.35)]
        best = None
        for members in _joined(found):
            points = found[members].reshape(-1, 3)
            low, high = points.min(0), points.max(0)
            width, height = high[2] - low[2], high[1] - low[1]
            across, up = (high[2] + low[2]) / 2, (high[1] + low[1]) / 2
            if (len(members) >= 2 and 0.28 <= width <= 0.62 and 0.05 <= height <= 0.20 and high[0] - low[0] <= 0.14
                    and abs(across) < 0.25 and 0.25 <= up <= 1.8):
                x = high[0] if side > 0 else low[0]
                score = (end - x if side > 0 else x - end) + abs(across) * 0.2 + abs(width - 0.48) * 0.15 \
                    + abs(height - 0.12) * 0.1
                if best is None or score < best[0]:
                    best = (score, [x, up, across, width, height])
        if best:
            out[name] = [round(float(value), 4) for value in best[1]]
    return out


def lamp_box(body, material, end):
    """(low, high) of one kind of lamp on one end (+1 front, -1 rear), right-hand side; None if there is none."""
    if material not in body:
        return None
    points = body[material][0].reshape(-1, 3)
    points = points[(points[:, 0] * end > 0) & (points[:, 2] >= 0)]
    return (points.min(0), points.max(0)) if len(points) else None


def indicator_mounts(body):
    """{"front"/"rear": (x, y, z, width, height)} of the blinkers (carmesh.indicator_mounts): the amber lens if there is
    one, else the outer part of the head or tail lamp."""
    out = {}
    for end, name, lamp in ((1, "front", "headlight"), (-1, "rear", "taillight")):
        own = lamp_box(body, "indicator", end)
        box = own or lamp_box(body, lamp, end)
        if box is None:
            continue
        low, high = box
        span = float(high[2] - low[2])
        width = max(0.06, span if own else span * 0.4)
        x = float(high[0] if end == 1 else low[0]) + end * 0.012
        out[name] = [round(value, 4) for value in
                     (x, float(low[1] + high[1]) / 2, float(high[2]) - width / 2, width,
                      min(0.12, max(0.045, float(high[1] - low[1]))))]
    return out


def mounts(body):
    """Everything the game places by itself: plates, blinkers and the centre of each lamp glow."""
    lamps = {}
    for end, name, material in ((1, "front", "headlight"), (-1, "rear", "taillight")):
        box = lamp_box(body, material, end)
        if box is not None:
            x = float(box[1][0] if end == 1 else box[0][0])
            lamps[name] = [round(x, 4), round(float(box[0][1] + box[1][1]) / 2, 4),
                           round(float(box[0][2] + box[1][2]) / 2, 4)]
    return {"plates": plate_mounts(body), "indicators": indicator_mounts(body), "lamps": lamps}


def warnings(found):
    notes = []
    for name, what in (("front", "headlights (a lamp in the front view)"), ("rear", "tail lights (a lamp in the rear view)")):
        if name not in found["lamps"]:
            notes.append(f"Game: no {what}, so its lights and blinkers at the {name} use default places.")
    missing = [name for name in ("front", "rear") if name not in found["plates"]]
    if missing:
        notes.append(f"Game: no number plate found at the {' and '.join(missing)}; it will put its plate at a default "
                     "place. Draw a number plate in that view, 0.28 to 0.62 m wide and 5 to 20 cm high.")
    return notes
