"""How far the low-poly body is from the prepared mesh, in both directions, and the heat map of it."""
import numpy as np
from scipy.spatial import cKDTree

HEAT_EDGE = 0.04           # m; the shown copy is subdivided to this so colour varies across big triangles
# colour stops of the heat map, from no error to the top of the scale (also drawn by the legend in model.js)
STOPS = ((44, 82, 190), (30, 170, 200), (80, 190, 80), (240, 210, 50), (210, 40, 40))


def sample_surface(v, f, count, rng):
    """(points spread evenly over the surface, the face each lies on)."""
    corners = v[f]
    area = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
    face = rng.choice(len(f), count, p=area / area.sum())
    a, b = rng.random(count), rng.random(count)
    flip = a + b > 1
    a[flip], b[flip] = 1 - a[flip], 1 - b[flip]
    chosen = corners[face]
    points = chosen[:, 0] + a[:, None] * (chosen[:, 1] - chosen[:, 0]) + b[:, None] * (chosen[:, 2] - chosen[:, 0])
    return points, face


def point_triangle(p, a, b, c):
    """Distance from each point p[i] to the triangle a[i], b[i], c[i] (closest point after Ericson)."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = p - b
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = p - c
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2

    def over(x, y):
        return np.divide(x, y, out=np.zeros_like(x), where=np.abs(y) > 1e-30)

    total = va + vb + vc
    closest = a + over(vb, total)[:, None] * ab + over(vc, total)[:, None] * ac   # inside the face
    done = np.zeros(len(p), bool)

    def put(mask, value):
        nonlocal done
        mask = mask & ~done
        closest[mask] = value[mask]
        done = done | mask

    put((d1 <= 0) & (d2 <= 0), a)
    put((d3 >= 0) & (d4 <= d3), b)
    put((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + over(d1, d1 - d3)[:, None] * ab)
    put((d6 >= 0) & (d5 <= d6), c)
    put((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + over(d2, d2 - d6)[:, None] * ac)
    put((va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0), b + over(d4 - d3, (d4 - d3) + (d5 - d6))[:, None] * (c - b))
    return np.linalg.norm(p - closest, axis=1)


class Surface:
    """Nearest distance to a triangle mesh: dense samples find candidate faces, the distance to them is exact."""

    def __init__(self, v, f, rng, samples=120000, neighbours=12):
        self.corners = v[f]
        points, self.face = sample_surface(v, f, samples, rng)
        # every face centre too, so that a small face is never missed
        points = np.concatenate((points, self.corners.mean(1)))
        self.face = np.concatenate((self.face, np.arange(len(f))))
        self.tree = cKDTree(points)
        self.neighbours = neighbours

    def distance(self, points, chunk=20000):
        out = np.empty(len(points))
        for start in range(0, len(points), chunk):
            part = points[start:start + chunk]
            _, index = self.tree.query(part, self.neighbours)
            faces = self.face[index].reshape(-1)
            repeated = np.repeat(part, self.neighbours, axis=0)
            tri = self.corners[faces]
            out[start:start + chunk] = point_triangle(repeated, tri[:, 0], tri[:, 1], tri[:, 2]) \
                .reshape(-1, self.neighbours).min(1)
        return out


def subdivide(v, f, max_edge):
    """Split triangles in four until their edges are short (cracks do not matter for colouring)."""
    corners = v[f]
    for _ in range(8):
        longest = np.max([np.linalg.norm(corners[:, i] - corners[:, (i + 1) % 3], axis=1) for i in range(3)], axis=0)
        big = longest > max_edge
        if not big.any():
            break
        a, b, c = corners[big, 0], corners[big, 1], corners[big, 2]
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        parts = [np.stack(t, axis=1) for t in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))]
        corners = np.concatenate([corners[~big], *parts])
    return corners  # (faces, 3, 3)


def statistics(distance):
    mm = np.asarray(distance) * 1000
    return {"mean_mm": round(float(mm.mean()), 2), "p95_mm": round(float(np.percentile(mm, 95)), 2),
            "max_mm": round(float(mm.max()), 2)}


def nice_scale(value_mm):
    for step in (5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200, 300, 500):
        if value_mm <= step:
            return step
    return 1000


def colours(distance, scale_mm):
    """sRGB 0..255 for distances in metres."""
    t = np.clip(np.asarray(distance) * 1000 / scale_mm, 0, 1) * (len(STOPS) - 1)
    stops = np.array(STOPS, float)
    low = np.minimum(t.astype(int), len(STOPS) - 2)
    return stops[low] + (stops[low + 1] - stops[low]) * (t - low)[:, None]


def at_vertices(vertices, low_v, low_f, wheels, seed=7):
    """Distance in mm from each vertex of the prepared half mesh to a built body; -1 where the build cuts it away."""
    from .align import axles, complete

    distance = Surface(low_v, low_f, np.random.default_rng(seed)).distance(vertices) * 1000
    w = complete(wheels)
    inner = w["z"] - w["width"] / 2 - w["cut_depth"]
    for x, y, radius in axles(w):
        reach = radius * w["cut_scale"] + 0.02
        dy = vertices[:, 1] - y
        if w["cut_below"]:
            dy = np.maximum(dy, 0)
        distance[(np.hypot(vertices[:, 0] - x, dy) < reach) & (vertices[:, 2] > inner - 0.02)] = -1
    return distance


def compare(ref_v, ref_f, low_v, low_f, seed=7, samples=60000):
    """(report, corners of the subdivided low mesh (n, 3, 3), distance at each of those corners (n, 3)).

    The value at a corner is the larger of: its distance to the reference, and the distance of the
    reference points that are nearest to it from the low mesh (so lost detail shows too).
    """
    rng = np.random.default_rng(seed)
    reference = Surface(ref_v, ref_f, rng)
    low = Surface(low_v, low_f, rng)
    from_low = reference.distance(sample_surface(low_v, low_f, samples, rng)[0])
    ref_points = sample_surface(ref_v, ref_f, samples, rng)[0]
    from_ref = low.distance(ref_points)

    corners = subdivide(low_v, low_f, HEAT_EDGE)
    flat = corners.reshape(-1, 3)
    unique, inverse = np.unique(np.round(flat, 6), axis=0, return_inverse=True)
    value = reference.distance(unique)
    _, nearest = cKDTree(unique).query(ref_points)
    np.maximum.at(value, nearest, from_ref)

    both = np.concatenate((from_low, from_ref))
    report = {"low_to_high": statistics(from_low), "high_to_low": statistics(from_ref),
              "mean_mm": statistics(both)["mean_mm"], "max_mm": statistics(both)["max_mm"],
              "scale_mm": nice_scale(float(np.percentile(value, 98)) * 1000), "samples": samples}
    return report, corners, value[inverse.reshape(-1)].reshape(-1, 3)
