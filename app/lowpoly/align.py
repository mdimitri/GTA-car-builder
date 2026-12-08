"""Prepare a shape mesh: game axes, real size, mirror alignment, photographed half, wheel fit.

Game frame: x forward, y up, z right, metres; the ground is y = 0 and the mirror plane z = 0.
The shape model's frame is +Y up with the length along Z and the camera end of a front 3/4 photo at +Z.
"""
import numpy as np
from scipy.spatial import cKDTree

SEAM = 0.004  # vertices this close to the mirror plane are put on it


def to_game(vertices, front_flip=False, turn=0):
    """Rotate from the model frame; front_flip for meshes whose camera end is the tail.

    turn (0, 90, 180, 270 degrees about the up axis) is for meshes that face another way: with 90 what
    points to the right (+z) is brought to the front.
    """
    v = np.column_stack((vertices[:, 2], vertices[:, 1], -vertices[:, 0])).astype(np.float64)
    for _ in range(int(turn) // 90 % 4):
        v = np.column_stack((v[:, 2], v[:, 1], -v[:, 0]))
    if front_flip:
        v[:, [0, 2]] *= -1
    return v


def orientation(vertices, camera=None):
    """Which way a shape mesh faces: {turn, side, source} for to_game and half_mesh.

    The length is the longer ground axis. Which end is the front comes from the camera fitted to the photo
    (a front 3/4 photo is taken from the front); without a usable camera, from the lower of the two ends.
    The side to keep is the one the camera saw.
    """
    v = np.asarray(vertices, np.float64)
    size = np.ptp(v, axis=0)
    axis = 0 if size[0] > size[2] else 2
    toward = None
    # a poor automatic match says nothing about the direction; a camera set by hand is trusted
    if camera and (camera.get("manual") or camera.get("iou", 1.0) >= 0.85):
        yaw, pitch = np.radians(camera["yaw"]), np.radians(camera["pitch"])
        toward = np.array((np.sin(yaw) * np.cos(pitch), np.sin(pitch), np.cos(yaw) * np.cos(pitch)))
    if toward is not None and abs(toward[axis]) >= 0.25:
        sign, source = np.sign(toward[axis]), "the camera of the photo"
    else:  # hoods are lower than tails
        along = (v[:, axis] - v[:, axis].min()) / size[axis]
        sign = 1.0 if v[along > 0.85, 1].max() <= v[along < 0.15, 1].max() else -1.0
        source = "the shape (the lower end is taken as the front)"
    # which turn brings the model-frame direction of the front to +x
    turn = {(2, 1): 0, (0, -1): 90, (2, -1): 180, (0, 1): 270}[axis, int(sign)]
    side = 1
    if toward is not None:
        seen = to_game(toward[None], turn=turn)[0, 2]
        side = -1 if seen < -0.25 else 1
    return {"turn": turn, "side": side, "source": source}


def scale_to(v, length, width, height, fit="box"):
    """Centre, put on the ground and scale. fit="box" matches all three sizes, "length" keeps proportions."""
    low, high = v.min(0), v.max(0)
    # width: ignore the outermost 0.5 % so that door mirrors do not decide the body width
    z_low, z_high = np.percentile(v[:, 2], (0.5, 99.5))
    size = np.array((high[0] - low[0], high[1] - low[1], z_high - z_low))
    if fit == "length":
        factor = np.full(3, length / size[0])
    else:
        factor = np.array((length, height, width)) / size
    centre = np.array(((low[0] + high[0]) / 2, low[1], (z_low + z_high) / 2))
    return (v - centre) * factor


def mirror_fit(v, samples=5000, with_error=False):
    """Small yaw and sideways shift (radians, metres) that make the mesh match its mirror image best.

    with_error adds the remaining mean distance (metres) between the mesh and its mirror image.
    """
    rng = np.random.default_rng(3)
    p = v[rng.choice(len(v), min(samples, len(v)), replace=False)]
    p = p[p[:, 1] > 0.2 * v[:, 1].max()]
    tree = cKDTree(v[rng.choice(len(v), min(60000, len(v)), replace=False)])

    def error(yaw, dz):
        q = turn(p, yaw, dz)
        q[:, 2] *= -1
        z = q[:, 2] - dz
        c, s = np.cos(yaw), np.sin(yaw)
        back = np.column_stack((c * q[:, 0] - s * z, q[:, 1], s * q[:, 0] + c * z))
        return float(np.mean(np.minimum(tree.query(back)[0], 0.08)))

    best = (error(0.0, 0.0), 0.0, 0.0)
    for span, step, shift in ((np.radians(5), np.radians(0.5), 0.01), (np.radians(0.6), np.radians(0.1), 0.002)):
        _, yaw0, dz0 = best
        for yaw in np.arange(yaw0 - span, yaw0 + span + 1e-9, step):
            for dz in np.arange(dz0 - 5 * shift, dz0 + 5 * shift + 1e-9, shift):
                best = min(best, (error(yaw, dz), float(yaw), float(dz)))
    return (best[1], best[2], best[0]) if with_error else (best[1], best[2])


def turn(v, yaw, dz):
    c, s = np.cos(yaw), np.sin(yaw)
    return np.column_stack((c * v[:, 0] + s * v[:, 2], v[:, 1], -s * v[:, 0] + c * v[:, 2] + dz))


def split_edges(v, f, value, labels=None, where=None):
    """Cut triangles along value == 0 keeping the mesh watertight.

    value: one number per vertex. where(points) -> bool array limits the cut to some crossing points.
    """
    v, f = np.asarray(v, np.float64), np.asarray(f, np.int64)
    labels = np.zeros(len(f), np.int64) if labels is None else np.asarray(labels)
    value = np.asarray(value, np.float64).copy()
    value[np.abs(value) < 1e-9] = 0.0
    edges = np.sort(f[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1)
    unique, inverse = np.unique(edges, axis=0, return_inverse=True)
    a, b = value[unique[:, 0]], value[unique[:, 1]]
    crossing = a * b < 0
    t = np.divide(a, a - b, out=np.zeros_like(a), where=crossing)
    points = v[unique[:, 0]] + (v[unique[:, 1]] - v[unique[:, 0]]) * t[:, None]
    # a crossing very close to a vertex would only make slivers
    crossing &= (t > 0.02) & (t < 0.98)
    if where is not None and crossing.any():
        crossing[crossing] = where(points[crossing])
    if not crossing.any():
        return v, f, labels
    new_index = np.full(len(unique), -1)
    new_index[crossing] = len(v) + np.arange(crossing.sum())
    v = np.concatenate((v, points[crossing]))
    mids = new_index[inverse].reshape(-1, 3)  # new vertex on edge 01, 12, 20 or -1
    count = (mids >= 0).sum(1)
    out_f, out_l = [f[count == 0]], [labels[count == 0]]
    for i in np.nonzero(count)[0]:
        ring = []
        for k in range(3):
            ring.append(int(f[i, k]))
            if mids[i, k] >= 0:
                ring.append(int(mids[i, k]))
        cuts = [j for j, index in enumerate(ring) if index in set(mids[i][mids[i] >= 0])]
        if len(cuts) == 1:  # one split edge: two triangles fanned from the new vertex
            start = cuts[0]
            ring = ring[start:] + ring[:start]
            tris = [(ring[0], ring[1], ring[2]), (ring[0], ring[2], ring[3])]
        else:  # two or three: cut off a corner at every new vertex pair, then fill the middle
            tris, remaining = [], list(ring)
            new = {index for index in mids[i] if index >= 0}
            j = 0
            while len(remaining) > 3 and j < len(remaining):
                prev, here, after = remaining[j - 1], remaining[j], remaining[(j + 1) % len(remaining)]
                if here not in new and prev in new and after in new:
                    tris.append((prev, here, after))
                    del remaining[j]
                    j = 0
                else:
                    j += 1
            tris += [(remaining[0], remaining[k], remaining[k + 1]) for k in range(1, len(remaining) - 1)]
        out_f.append(np.array(tris))
        out_l.append(np.full(len(tris), labels[i]))
    return v, np.concatenate(out_f), np.concatenate(out_l)


def compact(v, f):
    used, f = np.unique(f, return_inverse=True)
    return v[used], f.reshape(-1, 3)


def half_mesh(v, f, side):
    """Keep the half with side * z >= 0 (side: +1 right, -1 left) and return it with z >= 0."""
    v, f, _ = split_edges(v, f, v[:, 2])
    v = v.copy()
    v[np.abs(v[:, 2]) <= SEAM, 2] = 0.0
    f = f[(v[f][:, :, 2].mean(1) * side) > 0]
    v, f = compact(v, f)
    if side < 0:
        v[:, 2] = -v[:, 2]
        f = f[:, ::-1]
    v[:, 2] = np.maximum(v[:, 2], 0.0)
    return v, f


def mirrored(v, f):
    """The whole body from a half: vertices on the mirror plane are shared."""
    on_plane = v[:, 2] == 0
    index = np.arange(len(v))
    index[~on_plane] = len(v) + np.arange((~on_plane).sum())
    other = v[~on_plane] * (1, 1, -1)
    return np.concatenate((v, other)), np.concatenate((f, index[f][:, ::-1]))


def fit_wheels(v, radius, wheel_width):
    """Guess the axles from where the half mesh touches the ground.

    Returns {front_x, rear_x, radius, width, z (centre of the wheel)}.
    """
    length = v[:, 0].max() - v[:, 0].min()
    low = v[v[:, 1] < max(0.06, 0.25 * radius)]
    found = {}
    for name, part, default in (("front_x", low[low[:, 0] > 0.05 * length], 0.30 * length),
                                ("rear_x", low[low[:, 0] < -0.05 * length], -0.30 * length)):
        found[name] = float(np.median(part[:, 0])) if len(part) > 20 else float(default)
    contact = low[low[:, 2] > 0.2 * v[:, 2].max()]
    outer = float(np.percentile(contact[:, 2], 95)) if len(contact) > 20 else float(0.9 * v[:, 2].max())
    return {**found, "radius": float(radius), "width": float(wheel_width),
            "z": round(max(wheel_width / 2, outer - wheel_width / 2), 4)}


CUT_SCALE = 1.12   # opening in the body, as a multiple of the wheel radius
CUT_DEPTH = 0.18   # how far the cut reaches inward past the inner side of the tyre, metres


def axles(wheels):
    """((x, hub height, radius) of the front and of the rear wheels). Heights default to the radius."""
    front = wheels["radius"]
    rear = wheels.get("rear_radius") or front
    return ((wheels["front_x"], wheels.get("front_y") or front, front),
            (wheels["rear_x"], wheels.get("rear_y") or rear, rear))


def complete(wheels):
    """The wheels with every adjustable value present (older models lack the newer ones)."""
    (_, front_y, front), (_, rear_y, rear) = axles(wheels)
    return {"cut_scale": CUT_SCALE, "cut_depth": CUT_DEPTH, "cut_below": 0, **wheels,
            "front_y": front_y, "rear_y": rear_y, "radius": front, "rear_radius": rear}


def cut_wheels(v, f, wheels):
    """Remove the generated wheels from a half mesh, with a clean edge along each opening.

    Around each hub everything within cut_scale radii goes (with cut_below also everything straight under it),
    from the outside inward to cut_depth past the inner side of the tyre.
    """
    w = complete(wheels)
    inner = w["z"] - w["width"] / 2 - w["cut_depth"]
    v, f = np.asarray(v, np.float64), np.asarray(f, np.int64)
    for x, y, radius in axles(w):
        reach = radius * w["cut_scale"]

        def outside(points, x=x, y=y, reach=reach):
            dx, dy = points[:, 0] - x, points[:, 1] - y
            if w["cut_below"]:
                dy = np.maximum(dy, 0.0)
            return np.hypot(dx, dy) - reach

        v, f, _ = split_edges(v, f, outside(v), where=lambda points: points[:, 2] > inner)
        centre = v[f].mean(1)
        f = f[~((outside(centre) < 0) & (centre[:, 2] > inner))]
    return compact(v, f)


def find_wheels(v, f, guess):
    """Find each tyre's tread: position, hub height and radius.

    v, f: the prepared half mesh (z >= 0). guess: fit_wheels' result; it gives the neighbourhood searched.
    Every face near a wheel whose surface turns sideways-out in the side view votes for the hub it would belong to
    at each radius; the wheel is where the votes come from the most directions. The wheel arch cannot win: its
    surface faces the hub, the tread faces away from it.
    Returns the guess with front_x, rear_x, radius, rear_radius, front_y and rear_y replaced where found.
    """
    corners = v[f]
    centre = corners.mean(1)
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-12)[:, None]
    flat = np.linalg.norm(normal[:, :2], axis=1)
    tread = (flat > 0.8) & (centre[:, 2] > guess["z"] - guess["width"] / 2 - 0.05) & (centre[:, 1] < 0.9)
    cell, sectors = 0.01, 32
    out = dict(guess)
    for end, radius_key in (("front", "radius"), ("rear", "rear_radius")):
        start = guess[f"{end}_x"]
        near = tread & (np.abs(centre[:, 0] - start) < 0.75)
        if near.sum() < 50:
            continue
        points, way = centre[near, :2], normal[near, :2] / flat[near, None]
        sector = ((np.arctan2(way[:, 1], way[:, 0]) / (2 * np.pi) + 0.5) * sectors).astype(int) % sectors
        ground = float(np.percentile(points[:, 1], 0.5))
        low_x, columns, rows = start - 0.35, 71, 60
        best = None
        for radius in np.arange(0.22, 0.4601, 0.005):
            hubs = points - radius * way
            i = np.round((hubs[:, 0] - low_x) / cell).astype(int)
            j = np.round(hubs[:, 1] / cell).astype(int)
            seen = np.zeros((columns + 2, rows + 2, sectors), bool)
            ok = (i >= 0) & (i < columns) & (j >= 0) & (j < rows)
            for di in range(3):  # a vote also counts for the neighbouring cells
                for dj in range(3):
                    seen[i[ok] + di, j[ok] + dj, sector[ok]] = True
            cover = seen[1:-1, 1:-1].sum(2).astype(float) / sectors
            x = low_x + cell * np.arange(columns)[:, None]
            y = cell * np.arange(rows)[None, :]
            # the tyre stands on the ground and its hub is about one radius up
            cover -= 2.5 * np.abs(y - radius - ground) + 0.15 * np.abs(x - start)
            k = np.unravel_index(np.argmax(cover), cover.shape)
            value = float(cover[k]) + 0.15 * radius  # of two equal fits the larger wheel
            if best is None or value > best[0]:
                best = (value, float(low_x + cell * k[0]), float(cell * k[1]), float(radius))
        value, x, y, radius = best
        if value > 0.35:
            out[f"{end}_x"], out[f"{end}_y"], out[radius_key] = round(x, 3), round(y, 3), round(radius, 3)
            print(f"wheel fit {end}: support {value:.2f}, x {x:.3f}, hub height {y:.3f}, radius {radius:.3f}")
    return out
