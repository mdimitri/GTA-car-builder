"""Noise removal before simplification, for a half body (z >= 0, mirror plane z = 0).

denoise: bilateral filtering of the face normals, then the vertices are moved to fit them (Sun et al. 2007).
flatten_panels: faces of similar direction are grown into panels, each pulled toward a fitted plane or,
where it is curved, a quadric surface.

Vertices on open edges and on edges between differently labelled faces (the drawn outlines) never move, and
vertices on the mirror plane stay exactly on it.
"""
from collections import deque

import numpy as np
from scipy import sparse

from .align import mirrored

MIN_PANEL_AREA = 0.04      # m2; smaller regions are left alone
MAX_PANEL_MOVE = 0.03      # m
PLANE_RMS = 0.004          # m; a panel this flat is fitted with a plane, else with a quadric


def face_data(v, f):
    """(unit normals, areas, centres) of the faces."""
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    cross = np.cross(b - a, c - a)
    length = np.linalg.norm(cross, axis=1)
    return cross / np.maximum(length, 1e-20)[:, None], length / 2, (a + b + c) / 3


def _edge_uses(f):
    """(unique edges, how many faces use each, edge number of every face side)."""
    edges = np.sort(f[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1)
    unique, inverse, count = np.unique(edges, axis=0, return_inverse=True, return_counts=True)
    return unique, count, inverse.reshape(-1)


def pinned_vertices(v, f, labels, plane_is_open=False):
    """True for vertices on open edges and on borders between labels.

    plane_is_open: v is a half mesh whose edges on z = 0 are the mirror seam, not an opening.
    """
    unique, count, inverse = _edge_uses(f)
    face_of_use = np.repeat(np.arange(len(f)), 3)
    low = np.full(len(unique), np.iinfo(np.int64).max)
    high = np.full(len(unique), np.iinfo(np.int64).min)
    np.minimum.at(low, inverse, labels[face_of_use])
    np.maximum.at(high, inverse, labels[face_of_use])
    opening = count == 1
    if plane_is_open:
        opening &= ~((v[unique[:, 0], 2] == 0) & (v[unique[:, 1], 2] == 0))
    pinned = np.zeros(len(v), bool)
    pinned[unique[opening | (low != high)].reshape(-1)] = True
    return pinned


def _neighbours(f, labels, vertex_count):
    """Pairs (i, j) of faces that share a vertex and have the same label (including i == j)."""
    incidence = sparse.csr_matrix((np.ones(f.size), (np.repeat(np.arange(len(f)), 3), f.reshape(-1))),
                                  shape=(len(f), vertex_count))
    pairs = (incidence @ incidence.T).tocoo()
    same = labels[pairs.row] == labels[pairs.col]
    return pairs.row[same], pairs.col[same]


def denoise(v, f, labels, iterations=5, angle_deg=25.0, strength=1.0, vertex_passes=10, progress=None):
    """Return smoothed vertices of the half mesh. strength 0 returns them unchanged."""
    v = np.asarray(v, np.float64)
    if strength <= 0 or iterations <= 0 or not len(f):
        return v.copy()
    # filter the whole mirrored body, so that the mirror plane is not treated as an edge
    full_v, full_f = mirrored(v, f)
    full_labels = np.concatenate((labels, labels))
    pinned = pinned_vertices(full_v, full_f, full_labels)
    pinned[:len(v)] |= pinned_vertices(v, f, labels, plane_is_open=True)
    normals, area, centre = face_data(full_v, full_f)
    i, j = _neighbours(full_f, full_labels, len(full_v))
    spread = max(float(np.linalg.norm(centre[i] - centre[j], axis=1).mean()), 1e-9)
    spatial = np.exp(-((centre[i] - centre[j]) ** 2).sum(1) / (2 * spread ** 2)) * area[j]
    sharp = 2 * np.sin(np.radians(angle_deg) / 2)
    filtered = normals.copy()
    for step in range(int(iterations)):
        if progress:
            progress(step, int(iterations))
        weight = spatial * np.exp(-((filtered[i] - filtered[j]) ** 2).sum(1) / (2 * sharp ** 2))
        total = np.column_stack([np.bincount(i, weight * filtered[j, k], len(full_f)) for k in range(3)])
        filtered = total / np.maximum(np.linalg.norm(total, axis=1), 1e-20)[:, None]

    corners = full_f.reshape(-1)
    uses = np.maximum(np.bincount(corners, minlength=len(full_v)), 1)
    moved = full_v.copy()
    for _ in range(vertex_passes):
        centre = moved[full_f].mean(1)
        per_corner = np.repeat(np.arange(len(full_f)), 3)
        n = filtered[per_corner]
        delta = n * ((centre[per_corner] - moved[corners]) * n).sum(1)[:, None]
        change = np.column_stack([np.bincount(corners, delta[:, k], len(full_v)) for k in range(3)]) / uses[:, None]
        change[pinned] = 0.0
        moved += change
    out = v + strength * (moved[:len(v)] - v)
    return _keep_half(v, out)


def _keep_half(before, after):
    """Plane vertices stay at z = 0 exactly; the others stay on their side of it."""
    on_plane = before[:, 2] == 0
    after[on_plane, 2] = 0.0
    after[~on_plane, 2] = np.maximum(after[~on_plane, 2], 1e-5)
    return after


def grow_panels(v, f, labels, angle_deg, min_area=MIN_PANEL_AREA):
    """Lists of face numbers: connected faces of one label whose normals stay close to the panel's."""
    normals, area, _ = face_data(v, f)
    unique, count, inverse = _edge_uses(f)
    neighbours = [[] for _ in range(len(f))]
    order = np.argsort(inverse, kind="stable")
    start = np.cumsum(count) - count
    for first in start[count == 2]:
        a, b = order[first] // 3, order[first + 1] // 3
        neighbours[a].append(b)
        neighbours[b].append(a)
    limit = np.cos(np.radians(angle_deg))
    loose = np.cos(np.radians(min(80.0, 2.5 * angle_deg)))  # from the first face: stops a slow turn round a corner
    # start in the calmest places: a face is calm if its neighbours point the same way
    calm = np.array([min((normals[i] @ normals[j] for j in neighbours[i]), default=-1.0) for i in range(len(f))])
    taken = np.zeros(len(f), bool)
    panels = []
    for seed in np.argsort(-calm, kind="stable"):
        if taken[seed]:
            continue
        taken[seed] = True
        members, total = [int(seed)], normals[seed] * area[seed]
        queue = deque(members)
        while queue:
            face = queue.popleft()
            mean = total / max(np.linalg.norm(total), 1e-20)
            for other in neighbours[face]:
                if (not taken[other] and labels[other] == labels[seed] and normals[other] @ mean > limit
                        and normals[other] @ normals[seed] > loose):
                    taken[other] = True
                    total = total + normals[other] * area[other]
                    mean = total / max(np.linalg.norm(total), 1e-20)
                    members.append(int(other))
                    queue.append(other)
        if area[members].sum() >= min_area:
            panels.append(members)
    return panels


def fit_surface(points, weights, direction):
    """Plane or quadric height field over the plane across `direction`.

    Returns (function giving the move of points onto the surface, "plane" or "quadric", rms of the data).
    """
    w = direction / np.linalg.norm(direction)
    helper = np.array((1.0, 0, 0)) if abs(w[0]) < 0.9 else np.array((0, 1.0, 0))
    u = np.cross(helper, w)
    u /= np.linalg.norm(u)
    side = np.cross(w, u)
    origin = (points * weights[:, None]).sum(0) / weights.sum()
    local = (points - origin) @ np.column_stack((u, side, w))
    x, y, h = local[:, 0], local[:, 1], local[:, 2]
    root = np.sqrt(weights)

    def solve(terms):
        design = terms(x, y)
        coefficients = np.linalg.lstsq(design * root[:, None], h * root, rcond=None)[0]
        rms = float(np.sqrt((weights * (design @ coefficients - h) ** 2).sum() / weights.sum()))
        return coefficients, rms

    def plane(a, b):
        return np.column_stack((np.ones_like(a), a, b))

    def quadric(a, b):
        return np.column_stack((np.ones_like(a), a, b, a * a, a * b, b * b))

    coefficients, rms = solve(plane)
    terms, kind = plane, "plane"
    if rms > PLANE_RMS and len(points) >= 12:
        coefficients, rms = solve(quadric)
        terms, kind = quadric, "quadric"

    def move(query):
        at = (query - origin) @ np.column_stack((u, side, w))
        return (terms(at[:, 0], at[:, 1]) @ coefficients - at[:, 2])[:, None] * w

    return move, kind, rms


def flatten_panels(v, f, labels, angle_deg=8.0, strength=1.0, min_area=MIN_PANEL_AREA):
    """Return (vertices, list of panel summaries). strength 0 returns the vertices unchanged."""
    v = np.asarray(v, np.float64)
    if strength <= 0 or not len(f):
        return v.copy(), []
    normals, area, centre = face_data(v, f)
    pinned = pinned_vertices(v, f, labels, plane_is_open=True)
    uses = np.bincount(f.reshape(-1), minlength=len(v))
    out = v.copy()
    summaries = []
    for members in grow_panels(v, f, labels, angle_deg, min_area):
        inside = f[members].reshape(-1)
        counts = np.bincount(inside, minlength=len(v))
        free = np.nonzero((counts > 0) & (counts == uses) & ~pinned)[0]  # all their faces are in this panel
        if not len(free):
            continue
        points, weights = centre[members], area[members]
        direction = (normals[members] * area[members][:, None]).sum(0)
        if (v[inside, 2] == 0).any():  # it reaches the mirror plane: fit both sides, so no ridge appears there
            flip = np.array((1.0, 1.0, -1.0))
            points = np.concatenate((points, points * flip))
            weights = np.concatenate((weights, weights))
            direction = direction + direction * flip
        move, kind, rms = fit_surface(points, weights, direction)
        step = move(v[free])
        length = np.linalg.norm(step, axis=1)
        step *= np.minimum(1.0, MAX_PANEL_MOVE / np.maximum(length, 1e-12))[:, None]
        out[free] = v[free] + strength * step
        summaries.append({"faces": len(members), "area_m2": round(float(area[members].sum()), 3), "fit": kind,
                          "rms_mm": round(rms * 1000, 2), "moved_vertices": int(len(free)),
                          "max_move_mm": round(float(np.linalg.norm(out[free] - v[free], axis=1).max()) * 1000, 2)})
    return _keep_half(v, out), summaries
