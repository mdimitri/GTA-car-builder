"""The outlined parts of a model: windows, screens, bumpers, lamps, plates, trim and small parts.

Surface parts are cut into the body mesh. Added parts (handle, mirror, wiper, exhaust) become small clean shapes of
their own, placed and sized by the outline's bounding box. A shape found automatically also carries "source"
("photo", "shape", "typical", or "segment" when its outline follows pieces of the segmented mesh) and "confidence";
both are dropped by the editor once the user changes it.

Shapes with the same "group" number in one view are one thing made of several elements, such as a headlight with a lens,
an indicator and a dark insert. Within a group the later element covers the earlier one, whatever its kind.

side view:        u = x (forward), v = y (up), the right-hand side of the vehicle
front, rear view: u = z (right of the vehicle), v = y; only the half u >= 0 is used and then mirrored
"""
import math

SCHEMA = 1
VIEWS = ("side", "front", "rear")
KINDS = {  # kind: views it may be drawn in
    "window": ("side",),
    "screen": ("front", "rear"),
    "lamp": VIEWS,
    "indicator": VIEWS,
    "plate": ("front", "rear"),
    "bumper": VIEWS,
    "trim": VIEWS,
    "door_line": ("side",),
    "grille": ("front", "rear"),
    "handle": ("side",),
    "mirror": ("side",),
    "wiper": ("front", "rear"),
    "exhaust": ("rear",),
    "skirt": ("side",),
    "arch_trim": ("side",),
    "window_trim": ("side",),
}
ADDED_KINDS = ("handle", "mirror", "wiper", "exhaust")
SOURCES = ("photo", "shape", "typical", "segment")
MAX_GROUP = 999
LINE_KINDS = ("door_line",)
LINE_WIDTH = 0.014
MAX_SHAPES, MAX_POINTS = 120, 64

# face labels in the built model
PAINT, GLASS, BUMPER, LAMP_FRONT, LAMP_REAR, PLATE, TRIM, DOOR_LINE, UNDER, LAMP_SIDE, ROOF, GRILLE, SKIRT, ARCH_TRIM, WINDOW_TRIM = range(15)
PRIORITY = ("skirt", "arch_trim", "bumper", "trim", "window_trim", "door_line", "grille", "plate", "lamp", "indicator", "window", "screen")  # later wins


def label_of(shape):
    if shape["kind"] == "lamp":
        return {"front": LAMP_FRONT, "rear": LAMP_REAR, "side": LAMP_SIDE}[shape["view"]]
    return {"indicator": LAMP_SIDE, "window": GLASS, "screen": GLASS, "bumper": BUMPER, "plate": PLATE, "trim": TRIM,
            "door_line": DOOR_LINE, "grille": GRILLE,
            "skirt": SKIRT, "arch_trim": ARCH_TRIM, "window_trim": WINDOW_TRIM}[shape["kind"]]


def empty():
    return {"schema": SCHEMA, "shapes": []}


def _crosses(a, b, c, d):
    def side(p, q, r):
        value = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return (value > 1e-12) - (value < -1e-12)
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def self_intersects(points):
    n = len(points)
    return any(_crosses(points[i], points[(i + 1) % n], points[j], points[(j + 1) % n])
               for i in range(n) for j in range(i + 2, n) if (j + 1) % n != i)


def validate(data):
    """Return the cleaned spec or raise ValueError saying which shape is wrong and why."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("shapes"), list):
        raise ValueError(f'a spec is {{"schema": {SCHEMA}, "shapes": [...]}}')
    if len(data["shapes"]) > MAX_SHAPES:
        raise ValueError(f"at most {MAX_SHAPES} shapes")
    clean = []
    for number, shape in enumerate(data["shapes"], 1):
        where = f"shape {number}"
        if not isinstance(shape, dict) or shape.get("kind") not in KINDS:
            raise ValueError(f"{where}: unknown kind")
        kind, view = shape["kind"], shape.get("view")
        if view not in KINDS[kind]:
            raise ValueError(f"{where}: a {kind} cannot be drawn in the {view} view")
        try:
            points = [[round(float(u), 4), round(float(v), 4)] for u, v in shape["points"]]
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{where}: bad points")
        if not all(math.isfinite(c) and abs(c) <= 30 for p in points for c in p):
            raise ValueError(f"{where}: points out of range")
        least = 2 if kind in LINE_KINDS else 3
        if not least <= len(points) <= MAX_POINTS:
            raise ValueError(f"{where}: a {kind} needs {least} to {MAX_POINTS} points")
        if kind not in LINE_KINDS and self_intersects(points):
            raise ValueError(f"{where}: the {kind} outline crosses itself")
        item = {"kind": kind, "view": view, "points": points}
        if shape.get("source") in SOURCES:
            item["source"] = shape["source"]
            try:
                item["confidence"] = round(min(1.0, max(0.0, float(shape.get("confidence", 0)))), 2)
            except (TypeError, ValueError):
                raise ValueError(f"{where}: bad confidence")
        if shape.get("group") is not None:
            group = shape["group"]
            if type(group) is not int or not 1 <= group <= MAX_GROUP:
                raise ValueError(f"{where}: bad group")
            item["group"] = group
        clean.append(item)
    return {"schema": SCHEMA, "shapes": clean}


def paint_order(shapes):
    """The indices of cut shapes in the order they are painted: a later one covers an earlier one.

    A group is painted as a whole, where its highest kind belongs, and in its own order inside.
    """
    top = {}
    for shape in shapes:
        if shape.get("group"):
            key = (shape["view"], shape["group"])
            top[key] = max(top.get(key, 0), PRIORITY.index(shape["kind"]))

    def place(index):
        shape = shapes[index]
        if shape.get("group"):
            return top[(shape["view"], shape["group"])], shape["group"], index
        return PRIORITY.index(shape["kind"]), 0, index
    return sorted(range(len(shapes)), key=place)


def polygons(shape):
    """The shape as closed polygons; a line becomes one thin strip per segment."""
    if shape["kind"] not in LINE_KINDS:
        return [shape["points"]]
    strips = []
    for (ax, ay), (bx, by) in zip(shape["points"], shape["points"][1:]):
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        if length < 1e-4:
            continue
        nx, ny = -dy / length * LINE_WIDTH / 2, dx / length * LINE_WIDTH / 2
        strips.append([[ax + nx, ay + ny], [bx + nx, by + ny], [bx - nx, by - ny], [ax - nx, ay - ny]])
    return strips


def warnings(data):
    """Things that are allowed but usually a mistake."""
    notes = []
    for view in VIEWS:
        bumpers = [s for s in data["shapes"] if s["view"] == view and s["kind"] == "bumper"]
        for lamp in (s for s in data["shapes"] if s["view"] == view and s["kind"] == "lamp"):
            u = [p[0] for p in lamp["points"]]
            low = min(p[1] for p in lamp["points"])
            for bumper in bumpers:
                bu = [p[0] for p in bumper["points"]]
                if min(u) < max(bu) and max(u) > min(bu) and low < max(p[1] for p in bumper["points"]) - 0.005:
                    notes.append(f"A {view} lamp overlaps the bumper band.")
                    break
    if not any(s["kind"] in ("window", "screen") for s in data["shapes"]):
        notes.append("No windows or screens are drawn yet.")
    return sorted(set(notes))
