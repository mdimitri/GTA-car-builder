"""Half mesh + drawn spec -> low-poly model with paint, glass and trim, four wheels, and its checks."""
import time

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from . import addons, error, game, params, smooth, spec as specs
from .align import SEAM, axles, compact, complete, cut_wheels, mirrored, split_edges
from .progress import say
from .glb import read_glb, write_game_glb, write_glb
from .render import project, raster, view_raster
from .simplify import Simplifier

COARSE_FACES = params.BY_NAME["coarse_faces"]["default"]
ROOF_HEIGHT = 0.82         # paint faces above this share of the height, facing up, can be a second colour
FACING = {"side": (0, 0, 1.0), "front": (1.0, 0, 0), "rear": (-1.0, 0, 0)}
TRIM_COLOURS = {  # before the game's shade is baked in
    specs.BUMPER: (38, 40, 44), specs.PLATE: game.PLATE_GREY, specs.TRIM: (56, 58, 62), specs.GRILLE: (24, 26, 30),
    specs.SKIRT: (44, 46, 50), specs.ARCH_TRIM: (44, 46, 50), specs.WINDOW_TRIM: (30, 32, 36),
    specs.UNDER: (14, 14, 16),
}
LAMP_MATERIALS = {specs.LAMP_FRONT: "headlight", specs.LAMP_REAR: "taillight", specs.LAMP_SIDE: "indicator"}
PART_OF = {specs.PAINT: "body", specs.ROOF: "roof", specs.DOOR_LINE: "door_line", specs.BUMPER: "bumper",
           specs.PLATE: "plate", specs.GRILLE: "grille", specs.SKIRT: "skirt",
           specs.ARCH_TRIM: "arch_trim", specs.WINDOW_TRIM: "window_trim",
           specs.TRIM: "trim", specs.UNDER: "underside",
           specs.LAMP_FRONT: "headlight", specs.LAMP_REAR: "taillight", specs.LAMP_SIDE: "indicator"}
SIDED = ("arch_trim", "window_trim", "side_indicator", "skirt", "side_window", "headlight", "taillight", "indicator", "handle", "mirror", "mirror_glass", "door_line")
ENDED = ("bumper", "plate", "grille", "headlight", "taillight", "indicator", "wiper")
TYRE, RIM = (30, 30, 33), (172, 176, 182)
GLASS_COLOUR = game.GLASS
NODES = ("body", "wheel_fl", "wheel_fr", "wheel_rl", "wheel_rr")
TOLERANCE = 0.008
REPEATER_FROM_END = 0.45   # metres: a side-facing indicator further than this from both ends is a side repeater


# ---------------------------------------------------------------- geometry

def remove_wheels(v, f, wheels):
    """Drop the generated wheels: the game gets separate, clean ones."""
    return cut_wheels(v, f, wheels)


UNDER_SIDE = 0.75      # the floor lies within this share of the half width ...
UNDER_ENDS = 0.08      # ... and this share of the length in from either end, so sills and bumpers keep their shape
UNDER_COST = 0.02      # the simplifier's cost there: its triangles go first


def underside(v, f):
    """(which vertices belong to the underside, the height of the floor). Nobody sees under a car in the game.

    v, f: a half body (z >= 0, y up). The floor is the typical height of what faces down in the middle.
    """
    low, high = v.min(0), v.max(0)
    height, length = high[1] - low[1], high[0] - low[0]
    corners = v[f]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    area = np.linalg.norm(cross, axis=1)
    centre = corners.mean(1)
    middle = ((v[:, 2] < UNDER_SIDE * high[2]) & (v[:, 0] > low[0] + UNDER_ENDS * length)
              & (v[:, 0] < high[0] - UNDER_ENDS * length))
    down = (cross[:, 1] < -0.6 * area) & (centre[:, 1] < low[1] + 0.45 * height) & middle[f].all(1)
    if not down.any() or area[down].sum() <= 0:
        return np.zeros(len(v), bool), None
    order = np.argsort(centre[down, 1])
    share = np.cumsum(area[down][order])
    floor = float(centre[down, 1][order][np.searchsorted(share, 0.5 * share[-1])])
    normal = np.zeros((len(v), 3))
    for k in range(3):
        np.add.at(normal, f[:, k], cross)
    facing_down = normal[:, 1] < -0.5 * np.linalg.norm(normal, axis=1)
    found = middle & ((v[:, 1] <= floor + 0.04 * height) | (facing_down & (v[:, 1] <= floor + 0.12 * height)))
    return found, floor


def flatten_underside(v, f):
    """The half body with everything under it pressed onto one flat floor; only heights change."""
    found, floor = underside(v, f)
    if floor is None:
        return v, 0
    out = np.array(v, np.float64)
    out[found, 1] = floor
    return out, int(found.sum())


def coarsen(v, f, target=COARSE_FACES):
    """Fast first reduction (MeshLab), so the careful pass has thousands of faces, not hundreds of thousands."""
    if len(f) <= target:
        return v, f
    import pymeshlab
    meshes = pymeshlab.MeshSet()
    meshes.add_mesh(pymeshlab.Mesh(np.asarray(v, np.float64), np.asarray(f, np.int32)))
    meshes.meshing_decimation_quadric_edge_collapse(targetfacenum=int(target), preserveboundary=True,
                                                    boundaryweight=2.0, preservenormal=True)
    out = meshes.current_mesh()
    return compact(np.array(out.vertex_matrix(), np.float64), np.array(out.face_matrix(), np.int64))


def snap_seam(v, f):
    v = v.copy()
    v[v[:, 2] <= SEAM, 2] = 0.0
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    flat_on_plane = (v[f][:, :, 2] == 0).all(1)  # would be doubled by mirroring
    return compact(v, f[(area > 1e-10) & ~flat_on_plane])


def in_polygon(points, polygon):
    x, y = points[:, 0], points[:, 1]
    inside = np.zeros(len(points), bool)
    for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1]):
        if ay == by:
            continue
        crosses = (ay > y) != (by > y)
        inside ^= crosses & (x < (bx - ax) * (y - ay) / (by - ay) + ax)
    return inside


def cut_shapes(v, f, shapes, reach=0.004):
    """Add straight mesh edges along every outline."""
    labels = np.zeros(len(f), np.int64)
    for shape in shapes:
        view = shape["view"]
        for polygon in specs.polygons(shape):
            for a, b in zip(polygon, polygon[1:] + polygon[:1]):
                a, b = np.array(a), np.array(b)
                along = b - a
                length = np.linalg.norm(along)
                if length < 1e-4:
                    continue
                u, vv, _ = project(v, view)
                value = (along[0] * (vv - a[1]) - along[1] * (u - a[0])) / length

                def near_segment(points, a=a, along=along, length=length, view=view):
                    pu, pv, depth = project(points, view)
                    t = ((pu - a[0]) * along[0] + (pv - a[1]) * along[1]) / length ** 2
                    margin = reach / length
                    near = (t >= -margin) & (t <= 1 + margin)
                    return near if view == "side" else near & (depth > 0)

                v, f, labels = split_edges(v, f, value, labels, near_segment)
    return v, f


def paint_faces(v, f, shapes):
    """Label the faces that lie inside an outline, face the viewer of that view and are not hidden."""
    labels = np.full(len(f), specs.PAINT)
    corners = v[f]
    centre = corners.mean(1)
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-12)[:, None]
    untouched, cache = [], {}
    for number in specs.paint_order(shapes):
        shape = shapes[number]
        view = shape["view"]
        if view not in cache:
            index, depth, bounds = view_raster(v, f, view, 0.01)
            cu, cv, cd = project(centre, view)
            column = np.clip(((cu - bounds[0]) / 0.01).astype(int), 0, index.shape[1] - 1)
            row = np.clip(((cv - bounds[1]) / 0.01).astype(int), 0, index.shape[0] - 1)
            front_most = ndimage.maximum_filter(depth, 1)[row, column]
            seen = (normal @ FACING[view] > 0.2) & (front_most - cd < 0.07)
            if view != "side":
                seen &= cd > 0
            cache[view] = (np.column_stack((cu, cv)), seen)
        points, seen = cache[view]
        hit = np.zeros(len(f), bool)
        for polygon in specs.polygons(shape):
            hit |= in_polygon(points, polygon)
        hit &= seen
        labels[hit] = specs.label_of(shape)
        if not hit.any():
            untouched.append(number + 1)
    return labels, sorted(untouched)


def wheelhouse(wheels, segments=8):
    """Dark half discs behind the wheels so one cannot see into the body."""
    v, f = [], []
    wheels = complete(wheels)
    z = max(0.01, wheels["z"] - wheels["width"] / 2 - wheels["cut_depth"] + 0.01)
    for axle, height, size in axles(wheels):
        radius = size * (wheels["cut_scale"] + 0.02)
        start = len(v)
        v.append((axle, height, z))
        for i in range(segments + 1):
            angle = np.pi * i / segments
            v.append((axle + radius * np.cos(angle), height + radius * np.sin(angle), z))
        f += [(start, start + 1 + i, start + 2 + i) for i in range(segments)]
    return np.array(v, float), np.array(f)


def wheel_mesh(radius, width, segments, side):
    """A wheel centred on its hub, axle along z; side +1 = outer face toward +z. Returns (v, f, colours)."""
    angle = np.linspace(0, 2 * np.pi, segments, endpoint=False)
    ring = np.column_stack((np.cos(angle), np.sin(angle)))
    outer, inner = width / 2, -width / 2
    rim = radius * 0.62
    v, f, colours = [], [], []

    def add_ring(r, z):
        start = len(v)
        v.extend((r * x, r * y, z) for x, y in ring)
        return start

    def band(a, b, colour):
        for i in range(segments):
            j = (i + 1) % segments
            f.extend(((a + i, b + i, b + j), (a + i, b + j, a + j)))
            colours.extend((colour, colour))

    def disc(a, z, colour, facing):
        hub = len(v)
        v.append((0, 0, z))
        for i in range(segments):
            j = (i + 1) % segments
            f.append((hub, a + i, a + j) if facing > 0 else (hub, a + j, a + i))
            colours.append(colour)

    band(add_ring(radius, outer), add_ring(radius, inner), TYRE)                  # tread
    lip, edge = add_ring(rim, outer), add_ring(radius, outer)
    band(lip, edge, TYRE)                                                          # outer side wall
    disc(add_ring(rim, outer - 0.01), outer - 0.02, RIM, 1)                        # rim face
    disc(add_ring(radius, inner), inner, TYRE, -1)                                 # inner face
    v, f = np.array(v, float), np.array(f)
    if side < 0:
        v[:, 2] *= -1
        f = f[:, ::-1]
    return v, f, np.array(colours)


def smooth_parts(v, f, groups, crease_deg=40.0):
    """Split vertices at creases and material borders. Returns (positions, normals, faces, source face order)."""
    corners = v[f]
    area_normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    unit = area_normal / np.maximum(np.linalg.norm(area_normal, axis=1), 1e-12)[:, None]
    limit = np.cos(np.radians(crease_deg))
    around = {}
    for face, triangle in enumerate(f):
        for corner, vertex in enumerate(triangle):
            around.setdefault((int(vertex), int(groups[face])), []).append((face, corner))
    positions, normals = [], []
    out = np.zeros_like(f)
    for (vertex, _), uses in around.items():
        clusters = []
        for face, corner in uses:
            for cluster in clusters:
                mean = cluster[0] / max(np.linalg.norm(cluster[0]), 1e-12)
                if unit[face] @ mean > limit:
                    cluster[0] = cluster[0] + area_normal[face]
                    cluster[1].append((face, corner))
                    break
            else:
                clusters.append([area_normal[face].copy(), [(face, corner)]])
        for total, members in clusters:
            for face, corner in members:
                out[face, corner] = len(positions)
            positions.append(v[vertex])
            normals.append(total / max(np.linalg.norm(total), 1e-12))
    return np.array(positions), np.array(normals), out


def part_names(v, f, labels):
    """The part name of every body face; glass is told apart by the way it faces."""
    corners = v[f]
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    names = np.full(len(f), "body", dtype="<U16")
    for label, name in PART_OF.items():
        names[labels == label] = name
    glass = labels == specs.GLASS
    endwise = np.abs(normal[:, 0]) > 0.8 * np.abs(normal[:, 2])
    names[glass] = "side_window"
    names[glass & endwise & (normal[:, 0] > 0)] = "windscreen"
    names[glass & endwise & (normal[:, 0] <= 0)] = "rear_window"
    # a repeater on the wing or door, away from both ends of the car, is not one of the corner indicators
    centre_x = corners.mean(1)[:, 0]
    inner = (centre_x < v[:, 0].max() - REPEATER_FROM_END) & (centre_x > v[:, 0].min() + REPEATER_FROM_END)
    names[(labels == specs.LAMP_SIDE) & inner & (np.abs(normal[:, 2]) > np.abs(normal[:, 0]))] = "side_indicator"
    return names


def tags_of(v, f, names):
    """Per face "part|end|side": end for parts that have a front and a rear one, side for left and right ones."""
    centre = v[f].mean(1)
    tags = np.array(names, dtype="<U30")
    for i, name in enumerate(names):
        end = ("front" if centre[i, 0] >= 0 else "rear") if name in ENDED else ""
        side = ("right" if centre[i, 2] >= 0 else "left") if name in SIDED else ""
        tags[i] = f"{name}|{end}|{side}"
    return tags


def glb_node(name, v, f, materials, colours, names, translation=(0, 0, 0), crease_deg=40.0):
    """materials and names: per face; colours: per face RGB 0..255 (for paint a share of the car's colour).

    One primitive per material and part. Normals are worked out per material, so tagging changes nothing visible.
    """
    _, shading, corner = smooth_parts(v, f, np.zeros(len(f), np.int64), game.CREASE_DEG)
    shading = shading[corner]  # (faces, 3, 3): the normals the daylight is baked from
    tags = tags_of(v, f, names)
    primitives = []
    for material in game.MATERIALS:
        chosen = np.nonzero(materials == material)[0]
        if not len(chosen):
            continue
        faces = f[chosen]
        _, normals, indices = smooth_parts(v, faces, np.zeros(len(faces), np.int64), crease_deg)
        base = np.repeat(colours[chosen], 3, axis=0)
        positions = v[faces].reshape(-1, 3, 3)
        normals = normals[indices]
        painted = game.vertex_colours(material, base, shading[chosen].reshape(-1, 3)).reshape(-1, 3, 3)
        for tag in sorted(set(tags[chosen])):
            mine = tags[chosen] == tag
            part, end, side = tag.split("|")
            extras = {"part": part, **({"end": end} if end else {}), **({"side": side} if side else {})}
            primitives.append({"material": material, "extras": extras, "positions": positions[mine].reshape(-1, 3),
                               "normals": normals[mine].reshape(-1, 3), "colours": painted[mine].reshape(-1, 3)})
    return {"name": name, "translation": translation, "primitives": primitives}


def body_arrays(node):
    """{material: (positions (T, 3, 3), colours (T, 3, 3))} of a node made by glb_node."""
    out = {}
    for material in game.MATERIALS:
        mine = [p for p in node["primitives"] if p["material"] == material]
        if mine:
            out[material] = (np.concatenate([p["positions"] for p in mine]).reshape(-1, 3, 3),
                             np.concatenate([p["colours"] for p in mine]).reshape(-1, 3, 3))
    return out


def door_outline(shapes):
    """The driver's door as the game's cardoors.py describes it: (front x, rear x, sill y, window sill y, top y,
    front x at the top), from the front side window and the door lines. None without them."""
    windows = [s["points"] for s in shapes if s["kind"] == "window"]
    lines = sorted((float(np.mean([p[0] for p in s["points"]])), min(p[1] for p in s["points"]))
                   for s in shapes if s["kind"] == "door_line")
    if not windows or len(lines) < 2:
        return None
    glass = np.array(max(windows, key=lambda w: max(p[0] for p in w)))
    front, rear = lines[-1][0], lines[-2][0]
    if front - rear < 0.4:
        return None
    belt, top = float(glass[:, 1].min()), float(glass[:, 1].max())
    high = glass[glass[:, 1] > top - 0.08]
    front_top = float(min(front, high[:, 0].max() + 0.05))
    return [round(float(x), 3) for x in (front, rear, min(lines[-1][1], lines[-2][1]), belt, top + 0.08, front_top)]


# ---------------------------------------------------------------- build

def mark_roof(v, f, labels):
    """Paint faces high up and facing upward get their own label (a roof of another colour)."""
    corners = v[f]
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-12)[:, None]
    top = v[:, 1].min() + ROOF_HEIGHT * (v[:, 1].max() - v[:, 1].min())
    labels = labels.copy()
    labels[(labels == specs.PAINT) & (normal[:, 1] > 0.6) & (corners.mean(1)[:, 1] > top)] = specs.ROOF
    return labels


def vertex_weights(v, source_v, source_weights, factor):
    """Cost multiplier per vertex from the painted weights (-1 less detail .. +1 more) of the prepared mesh."""
    _, nearest = cKDTree(source_v).query(v)
    return float(factor) ** np.clip(np.asarray(source_weights, float)[nearest], -1, 1)


def build(half_v, half_f, wheels, spec, options, out_path, weights=None, heat_path=None):
    """Write the model to out_path and return the check report.

    options: target, limit, wheel_segments, paint [r, g, b]; any other setting of params.PARAMS;
             roof and trim_colour [r, g, b] or None.
    weights: painted detail weight per vertex of half_v, or None. heat_path: where to write the error heat map.
    """
    p = {**params.defaults(), **{k: v for k, v in options.items() if k in params.BY_NAME}}
    added = [s for s in spec["shapes"] if s["kind"] in specs.ADDED_KINDS
             and (s["kind"] != "mirror" or p["add_mirrors"])]  # mirrors only on request
    numbers = [i for i, s in enumerate(spec["shapes"], 1) if s["kind"] not in specs.ADDED_KINDS]
    shapes = [spec["shapes"][i - 1] for i in numbers]  # the ones cut into the body
    segments = int(p["wheel_segments"])
    wheels = complete(wheels)
    front, rear = axles(wheels)
    wheel_parts = {(end, side): wheel_mesh(axle[2], wheels["width"], segments, side)
                   for end, axle in (("front", front), ("rear", rear)) for side in (1, -1)}
    wheel_faces = sum(len(part[1]) for part in wheel_parts.values())
    house_v, house_f = wheelhouse(wheels)
    budget = p["target"] - wheel_faces - 2 * len(house_f) - addons.estimate(added)
    if budget < 400:
        raise ValueError("the triangle target leaves too little for the body; raise it or use fewer wheel segments")

    def trace(stage):
        nonlocal last
        now = time.perf_counter()
        print(f"build: {stage}: {len(f)} faces, {now - started:.2f} s (this step {now - last:.2f} s)", flush=True)
        last = now

    started = last = time.perf_counter()
    print(f"build: options {options}, wheels {wheels}, {len(shapes)} shapes, body budget {budget}", flush=True)
    say("Low-poly: removing the generated wheels", 0.02)
    v, f = remove_wheels(half_v, half_f, wheels)
    if p["flat_underside"]:
        v, flattened = flatten_underside(v, f)
        print(f"build: underside flattened, {flattened} vertices", flush=True)
    reference = (v, f)
    trace("wheels removed")
    say(f"Low-poly: first reduction {len(f):,} -> {int(p['coarse_faces']):,} faces", 0.05)
    v, f = coarsen(v, f, int(p["coarse_faces"]))
    trace("coarsened")
    say("Low-poly: cutting the outlines into the mesh", 0.12)
    v, f = snap_seam(v, f)
    v, f = cut_shapes(v, f, shapes, p["cut_tolerance_mm"] / 1000)
    trace("outlines cut in")
    say("Low-poly: colouring faces from the outlines", 0.2)
    labels, untouched = paint_faces(v, f, shapes)
    untouched = [numbers[n - 1] for n in untouched]
    if options.get("roof"):
        labels = mark_roof(v, f, labels)
    trace(f"faces labelled, untouched shapes {untouched}, roof faces {int((labels == specs.ROOF).sum())}")

    panels = []
    if p["smooth_strength"] > 0:
        say("Low-poly: denoising panels", 0.25)
        before = v
        v = smooth.denoise(v, f, labels, p["smooth_iterations"], p["smooth_angle"], p["smooth_strength"],
                           progress=lambda i, n: say(f"Low-poly: denoising panels, pass {i + 1}/{n}", 0.25 + 0.1 * i / n))
        move = np.linalg.norm(v - before, axis=1) * 1000
        trace(f"denoised (strength {p['smooth_strength']}, {p['smooth_iterations']} passes, edge angle "
              f"{p['smooth_angle']}): vertices moved mean {move.mean():.2f} mm, max {move.max():.2f} mm")
    if p["panel_strength"] > 0:
        say("Low-poly: flattening panels", 0.36)
        v, panels = smooth.flatten_panels(v, f, labels, p["panel_angle"], p["panel_strength"])
        for number, panel in enumerate(panels, 1):
            print(f"build: panel {number}: {panel}", flush=True)
        trace(f"{len(panels)} panels flattened (strength {p['panel_strength']}, threshold {p['panel_angle']} deg)")

    multiplier, painted = None, 0
    if weights is not None and np.any(weights):
        multiplier = vertex_weights(v, half_v, weights, p["detail_factor"])
        painted = int((multiplier != 1).sum())
        trace(f"painted detail weights: {painted} vertices, multipliers {multiplier.min():.3f} to {multiplier.max():.3f}")

    if p["flat_underside"]:
        floor_vertices, floor = underside(v, f)
        if floor is not None:
            multiplier = np.ones(len(v)) if multiplier is None else multiplier
            multiplier = np.where(floor_vertices & (np.abs(v[:, 1] - floor) < 0.02), multiplier * UNDER_COST, multiplier)

    before = len(f)
    goal = budget // 2
    text = f"Simplifying {2 * before:,} -> {2 * goal:,} triangles"
    say(text, 0.4)
    simplifier = Simplifier(v, f, labels, mirror_plane=True, boundary_weight=p["boundary_weight"],
                            seam_weight=p["seam_weight"], flip_limit=p["min_quality"],
                            sliver_weight=p["sliver_weight"] * 1e-7, weights=multiplier,
                            max_edge=p["max_edge_mm"] / 1000, min_angle=p["min_angle_deg"])
    simplifier.run(goal, progress=lambda n: say(f"{text}: now {2 * n:,}",
                                                0.4 + 0.35 * (before - n) / max(1, before - goal)))
    held_back = simplifier.count > goal and (p["max_edge_mm"] or p["min_angle_deg"])
    left = 2 * simplifier.count
    v, f, labels = simplifier.indexed()
    trace("simplified")
    v = np.array(v, float)
    v[:, 2] = np.maximum(v[:, 2], 0.0)
    f, labels = f[~(v[f][:, :, 2] == 0).all(1)], labels[~(v[f][:, :, 2] == 0).all(1)]
    surface = (v.copy(), f.copy(), labels.copy())  # the painted half, for the checks

    say("Low-poly: adding wheels and mirroring", 0.76)
    half = np.concatenate((v, house_v))
    half_faces = np.concatenate((f, house_f + len(v)))
    half_labels = np.concatenate((labels, np.full(len(house_f), specs.UNDER)))
    body_v, body_f = mirrored(half, half_faces)
    body_labels = np.concatenate((half_labels, half_labels))

    materials = np.full(len(body_f), "trim", dtype="<U9")
    materials[(body_labels == specs.PAINT) | (body_labels == specs.DOOR_LINE)] = "paint"
    materials[body_labels == specs.GLASS] = "glass"
    for label, material in LAMP_MATERIALS.items():
        materials[body_labels == label] = material
    colours = np.full((len(body_f), 3), 255.0)
    colours[body_labels == specs.DOOR_LINE] = 255 * addons.PAINT_SHADE["door_line"]
    trim_colours = dict(TRIM_COLOURS)
    if options.get("trim_colour"):
        trim_colours[specs.TRIM] = trim_colours[specs.BUMPER] = tuple(options["trim_colour"])
        trim_colours[specs.ARCH_TRIM] = tuple(options["trim_colour"])
    if options.get("roof"):
        trim_colours[specs.ROOF] = tuple(options["roof"])
    for label, colour in trim_colours.items():
        colours[body_labels == label] = colour
    names = part_names(body_v, body_f, body_labels)
    # as "indicator" material the game would stretch its front blinker over a repeater: amber trim instead
    materials[names == "side_indicator"] = "trim"
    colours[names == "side_indicator"] = game.LAMPS["indicator"]

    # handles, mirrors, wipers and exhaust: placed on the finished surface
    mirrored_parts, single_parts, anchors = addons.make(added, addons.Surface(v, f))
    flip = np.array((1.0, 1.0, -1.0))
    extra = [(g, np.array(g[3])) for g in mirrored_parts]
    extra += [(g, np.array(g[3])[:, ::-1] * flip) for g in mirrored_parts]
    extra += [(g, np.array(g[3])) for g in single_parts]
    all_v, all_f = body_v, body_f
    for (part, material, rgb, _), corners in extra:
        start = len(all_v)
        all_v = np.concatenate((all_v, corners.reshape(-1, 3)))
        all_f = np.concatenate((all_f, np.arange(start, start + 3 * len(corners)).reshape(-1, 3)))
        materials = np.concatenate((materials, np.full(len(corners), material)))
        colours = np.concatenate((colours, np.tile(rgb, (len(corners), 1))))
        names = np.concatenate((names, np.full(len(corners), part)))
    if added:
        trace(f"added parts: {sorted(s['kind'] for s in added)}, {len(all_f) - len(body_f)} triangles")

    nodes = [glb_node("body", all_v, all_f, materials, colours, names, crease_deg=p["crease_deg"])]
    for name, end, side in (("wheel_fl", "front", -1), ("wheel_fr", "front", 1),
                            ("wheel_rl", "rear", -1), ("wheel_rr", "rear", 1)):
        wv, wf, wc = wheel_parts[end, side]
        x, y, _ = front if end == "front" else rear
        rim = np.all(wc == RIM, axis=1)
        nodes.append(glb_node(name, wv, wf, np.full(len(wf), "trim"), wc, np.where(rim, "rim", "tyre"),
                              (x, y, side * wheels["z"]), crease_deg=p["crease_deg"]))
    placed = game.mounts(body_arrays(nodes[0]))  # what the game will place by itself
    present = sorted({part["extras"]["part"] for node in nodes for part in node["primitives"]})
    write_game_glb(out_path, nodes, options["paint"],
                   extras={"axes": "x forward, y up, z right, metres", "mounts": placed,
                           "size": np.round(body_v.max(0) - body_v.min(0), 3).tolist(),
                           "parts_version": game.PARTS_VERSION, "parts": present, "anchors": anchors,
                           "door": door_outline(shapes)})
    say("Low-poly: running the checks", 0.8)
    report = verify(out_path, body_v, body_f, body_labels, surface, shapes, p)
    report["shapes_without_surface"] = untouched
    report["game"] = placed
    report["parts"] = present
    report["warnings"] += game.warnings(placed)
    if untouched:
        report["warnings"].append("Shape(s) " + ", ".join(map(str, untouched)) + " did not touch the visible surface.")
    for end, (_, height, size) in (("front", front), ("rear", rear)):
        if abs(height - size) > 0.04:
            report["warnings"].append(f"The {end} wheels {'sink into' if height < size else 'float above'} the ground "
                                      f"by {abs(height - size) * 100:.0f} cm (hub height against radius).")
    report["panels"] = len(panels)
    report["painted_vertices"] = painted
    if held_back:
        report["warnings"].append(f"The shape limits (longest edge, smallest corner) stopped simplification at about "
                                  f"{left:,} body triangles instead of {2 * goal:,}.")
    trace("checked")

    say("Low-poly: measuring the distance to the prepared mesh", 0.85)
    distances, corners, values = error.compare(reference[0], reference[1], surface[0], surface[1])
    report["error"] = distances
    trace(f"error to the prepared mesh: low to high {distances['low_to_high']}, high to low {distances['high_to_low']}")
    if heat_path:
        write_heat(heat_path, corners, values, distances["scale_mm"])
        trace("heat map written")
    return report


def write_heat(path, corners, values, scale_mm):
    """The mirrored low body, finely divided, coloured by distance. Only for the viewer."""
    flip = np.array((1.0, 1.0, -1.0))
    corners = np.concatenate((corners, corners[:, ::-1] * flip))
    values = np.concatenate((values, values[:, ::-1]))
    flat = corners.reshape(-1, 3)
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-12)[:, None]
    colours = (error.colours(values.reshape(-1), scale_mm) / 255) ** 2.2
    write_glb(path, [{"name": "heat", "primitives": [{
        "material": "trim", "positions": flat, "normals": np.repeat(normals, 3, axis=0), "colours": colours,
        "indices": np.arange(len(flat)).reshape(-1, 3)}]}],
        {"paint": (255, 255, 255), "glass": (255, 255, 255)}, extras={"scale_mm": scale_mm})


# ---------------------------------------------------------------- checks

def mirror_mismatches(v, f, labels):
    """Triangles without a twin of the same label on the other side."""
    centre = v[f].mean(1)
    tree = cKDTree(centre)
    distance, index = tree.query(centre * (1, 1, -1))
    return int(((distance > 0.0005) | (labels[index] != labels)).sum())


def coverage(surface, shapes, pixel=0.005):
    """Per view: glass outside the outlines (spill) and outline not covered by glass (gap), in percent."""
    v, f, labels = surface
    corners = v[f]
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-12)[:, None]
    result = {}
    for view in specs.VIEWS:
        wanted = [s for s in shapes if s["view"] == view and s["kind"] in ("window", "screen")]
        if not wanted:
            continue
        index, _, bounds = view_raster(v, f, view, pixel)
        rows, columns = np.mgrid[0:index.shape[0], 0:index.shape[1]]
        points = np.column_stack((bounds[0] + (columns.ravel() + 0.5) * pixel,
                                  bounds[1] + (rows.ravel() + 0.5) * pixel))
        target = np.zeros(len(points), bool)
        for shape in wanted:
            target |= in_polygon(points, shape["points"])
        target = target.reshape(index.shape)
        covered = target.copy()  # outlines drawn over by a higher priority shape are not gaps
        order = specs.paint_order(shapes)
        first = order.index(next(i for i, s in enumerate(shapes) if s is wanted[0]))
        for shape in (shapes[i] for i in order[first + 1:]):
            if shape["view"] != view or shape["kind"] in ("window", "screen"):
                continue
            for polygon in specs.polygons(shape):
                covered &= ~in_polygon(points, polygon).reshape(index.shape)
        visible = index >= 0
        facing = visible & ((normal @ FACING[view])[np.where(visible, index, 0)] > 0.3)
        glass = visible & (labels[np.where(visible, index, 0)] == specs.GLASS) & facing
        steps = max(1, round(TOLERANCE / pixel))
        spill = glass & ~ndimage.binary_dilation(target, iterations=steps)
        gap = ndimage.binary_erosion(covered, iterations=steps) & facing & ~glass
        area = max(1, int(target.sum()))
        result[view] = {"spill_percent": round(100 * float(spill.sum()) / area, 2),
                        "gap_percent": round(100 * float(gap.sum()) / area, 2)}
    return result


def stray_glass(surface, shapes):
    """Glass triangles that reach further than 8 mm outside every window or screen outline."""
    v, f, labels = surface
    glass = np.nonzero(labels == specs.GLASS)[0]
    if not len(glass):
        return 0
    fine = np.zeros(len(glass), bool)
    for view in specs.VIEWS:
        wanted = [s["points"] for s in shapes if s["view"] == view and s["kind"] in ("window", "screen")]
        if not wanted:
            continue
        u, vv, _ = project(v[f[glass]], view)
        points = np.column_stack((u.ravel(), vv.ravel()))
        near = np.zeros(len(points), bool)
        for polygon in wanted:
            near |= in_polygon(points, polygon)
            for a, b in zip(polygon, polygon[1:] + polygon[:1]):
                a, b = np.array(a), np.array(b)
                t = np.clip((points - a) @ (b - a) / max(float((b - a) @ (b - a)), 1e-12), 0, 1)
                near |= np.linalg.norm(points - a - t[:, None] * (b - a), axis=1) <= TOLERANCE
        fine |= near.reshape(-1, 3).all(1)
    return int((~fine).sum())


def verify(path, body_v, body_f, body_labels, surface, shapes, options):
    nodes = read_glb(path)
    triangles = {name: sum(len(p["indices"]) for p in node["primitives"]) for name, node in nodes.items()}
    total = sum(triangles.values())
    report = {
        "triangles_total": total,
        "triangles": triangles,
        "target": options["target"],
        "limit": options["limit"],
        "nodes_ok": sorted(nodes) == sorted(NODES),
        "materials": sorted({p["material"] for n in nodes.values() for p in n["primitives"]}),
        "mirror_mismatches": mirror_mismatches(body_v, body_f, body_labels),
        "stray_glass": stray_glass(surface, shapes),
        "coverage": coverage(surface, shapes),
        "extents": np.round(body_v.max(0) - body_v.min(0), 3).tolist(),
        "warnings": [],
    }
    failures = []
    if not report["nodes_ok"]:
        failures.append("The node names do not match the game layout.")
    if total > options["limit"]:
        failures.append(f"{total} triangles is over the limit of {options['limit']}.")
    if report["mirror_mismatches"]:
        failures.append(f"{report['mirror_mismatches']} triangles have no mirror twin.")
    if report["stray_glass"]:
        failures.append(f"{report['stray_glass']} glass triangles reach outside their outline.")
    if total > options["target"] * 1.1:
        report["warnings"].append(f"{total} triangles is well above the target of {options['target']} "
                                  "(the drawn outlines need their edges).")
    for view, value in report["coverage"].items():
        if value["spill_percent"] > 3 or value["gap_percent"] > 3:
            report["warnings"].append(f"{view}: glass differs from the outline "
                                      f"(spill {value['spill_percent']} %, gap {value['gap_percent']} %).")
    report["failures"] = failures
    report["passed"] = not failures
    return report


def preview_colours(nodes, paint):
    """Flat face list of a written model for the preview picture: (vertices, faces, RGB per face)."""
    vertices, faces, colours, offset = [], [], [], 0
    for node in nodes.values():
        for part in node["primitives"]:
            vertices.append(part["positions"] + np.array(node["translation"]))
            faces.append(part["indices"].astype(np.int64) + offset)
            material = part["material"]
            if material == "trim":  # its colour is in the vertices
                rgb = 255 * np.clip(part["colours"], 0, 1)
                colours.append(rgb[part["indices"][:, 0]])
            else:
                flat = {"paint": paint, "glass": GLASS_COLOUR, **game.LAMPS}[material]
                colours.append(np.tile(flat, (len(part["indices"]), 1)))
            offset += len(part["positions"])
    return np.concatenate(vertices), np.concatenate(faces), np.concatenate(colours)


__all__ = ["build", "verify", "preview_colours", "raster"]
