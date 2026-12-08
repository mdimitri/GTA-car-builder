"""Find the camera of a cutout photo relative to a shape mesh by matching silhouettes.

Mesh frame: the shape model's own (+Y up, the camera end of a front 3/4 photo toward +Z). Seven numbers are
searched with Nelder-Mead, starting from a coarse sweep of directions: yaw, pitch, roll, distance, image
scale (with distance this gives the focal length) and the 2D position of the mesh centre in the image.
The score is the overlap (intersection over union) of the rendered silhouette and the cutout's alpha.
"""
import math

import cv2
import numpy as np
from scipy.optimize import minimize

SEARCH_SIDE = 256          # pixels of the long side while searching
FINE_SIDE = 512
YAW_STEP = 15
PITCHES = (0.0, 10.0, 22.0)
STARTS = 4
GOOD = 0.93                # below this overlap a second, much wider search follows
LIMITS = ((-100, 100), (-1.3, 1.3), (-0.5, 0.5), (math.log(1.6), math.log(60)), (-6, 3), (-1, 2), (-1, 2))
STEPS = (0.15, 0.1, 0.06, 0.4, 0.07, 0.025, 0.025)


def basis(yaw, pitch, roll):
    """(toward the camera, right, up) unit vectors in the mesh frame."""
    toward = np.array((math.sin(yaw) * math.cos(pitch), math.sin(pitch), math.cos(yaw) * math.cos(pitch)))
    right = np.array((math.cos(yaw), 0.0, -math.sin(yaw)))
    up = np.cross(toward, right)
    c, s = math.cos(roll), math.sin(roll)
    return toward, c * right + s * up, c * up - s * right


def frame(v):
    """(centre, radius) the camera parameters are measured against."""
    centre = (v.min(0) + v.max(0)) / 2
    return centre, float(np.linalg.norm(v - centre, axis=1).max())


def project(points, params, centre, radius, size):
    """(pixel coordinates, distance along the view) for an image of size (width, height); y points down."""
    yaw, pitch, roll, log_distance, log_scale, cx, cy = params
    width, height = size
    toward, right, up = basis(yaw, pitch, roll)
    distance = math.exp(log_distance)           # in radii
    q = (points - centre) / radius
    depth = np.maximum(distance - q @ toward, 1e-3)
    focal = max(width, height) * math.exp(log_scale) * distance
    pixels = np.column_stack((cx * width + focal * (q @ right) / depth, cy * height - focal * (q @ up) / depth))
    return pixels, depth * radius


def silhouette(v, f, params, centre, radius, size):
    pixels, _ = project(v, params, centre, radius, size)
    corners = np.round(np.clip(pixels, -4 * max(size), 5 * max(size))[f] * 16).astype(np.int32)  # 1/16 pixel
    mask = np.zeros((size[1], size[0]), np.uint8)
    for triangle in corners:
        cv2.fillConvexPoly(mask, triangle, 1, cv2.LINE_8, 4)
    return mask.astype(bool)


def iou(a, b):
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 0.0


def shrink(alpha, side):
    """The alpha channel as a boolean mask with its long side at most `side` pixels."""
    height, width = alpha.shape
    factor = min(1.0, side / max(width, height))
    size = (max(1, round(width * factor)), max(1, round(height * factor)))
    return cv2.resize(alpha.astype(np.uint8), size, interpolation=cv2.INTER_AREA) > 127


def match_box(v, params, centre, radius, mask):
    """Set scale and position so that the projected bounding box matches the mask's."""
    size = (mask.shape[1], mask.shape[0])
    rows, columns = np.nonzero(mask)
    out = np.array(params, float)
    out[4], out[5], out[6] = math.log(0.1), 0.5, 0.5
    for _ in range(2):
        pixels, _ = project(v, out, centre, radius, size)
        low, high = pixels.min(0), pixels.max(0)
        wanted_low = np.array((columns.min(), rows.min()), float)
        wanted_high = np.array((columns.max() + 1, rows.max() + 1), float)
        out[4] += math.log(max(np.mean((wanted_high - wanted_low) / np.maximum(high - low, 1e-6)), 1e-6))
        pixels, _ = project(v, out, centre, radius, size)
        shift = (wanted_low + wanted_high) / 2 - (pixels.min(0) + pixels.max(0)) / 2
        out[5] += shift[0] / size[0]
        out[6] += shift[1] / size[1]
    return out


def fit(v, f, alpha, progress=None):
    """Return the camera: {yaw, pitch, roll (degrees), distance, focal, cx, cy, width, height, iou, ...}.

    alpha: the cutout's alpha channel at full size. progress(text) is called now and then.
    """
    v, f = np.asarray(v, np.float64), np.asarray(f, np.int64)
    if not np.asarray(alpha).any():
        raise ValueError("the cutout is empty")
    centre, radius = frame(v)
    state = {"evaluations": 0, "best": 0.0}

    def score(params, mask):
        size = (mask.shape[1], mask.shape[0])
        value = iou(silhouette(v, f, params, centre, radius, size), mask)
        state["evaluations"] += 1
        state["best"] = max(state["best"], value)
        if progress and state["evaluations"] % 40 == 0:
            progress(f"Camera fit: IoU {state['best']:.3f} after {state['evaluations']} evaluations")
        return value

    def cost(params, mask):
        penalty = sum(max(0.0, low - p) + max(0.0, p - high) for p, (low, high) in zip(params, LIMITS))
        return 1.0 - score(params, mask) + penalty

    coarse = shrink(alpha, SEARCH_SIDE // 2)

    def sweep(yaw_step, pitches, distances, count, apart):
        """The best few starting views of a sweep over directions that are not nearly the same view."""
        starts = []
        for yaw in range(0, 360, yaw_step):
            for pitch in pitches:
                for distance in distances:
                    params = match_box(v, (math.radians(yaw), math.radians(pitch), 0.0, math.log(distance), 0, 0, 0),
                                       centre, radius, coarse)
                    starts.append((score(params, coarse), len(starts), params))
        starts.sort(reverse=True, key=lambda item: item[:2])
        chosen = []
        for _, _, params in starts:
            if all(abs(math.remainder(params[0] - other[0], 2 * math.pi)) > math.radians(apart)
                   or abs(params[1] - other[1]) > math.radians(apart) for other in chosen):
                chosen.append(params)
            if len(chosen) == count:
                break
        return chosen

    def search(start, mask, steps, iterations):
        simplex = np.vstack((start, start + np.diag(steps)))
        found = minimize(cost, start, args=(mask,), method="Nelder-Mead",
                         options={"initial_simplex": simplex, "maxiter": iterations, "xatol": 1e-3, "fatol": 1e-4})
        return found.x, found.fun

    mask = shrink(alpha, SEARCH_SIDE)
    chosen = sweep(YAW_STEP, PITCHES, (6.0,), STARTS, 20)
    state["best"] = 0.0
    best, lowest = min((search(start, mask, STEPS, 350) for start in chosen), key=lambda item: item[1])
    passes = 1
    if 1.0 - lowest < GOOD:
        passes = 2
        if progress:
            progress(f"Camera fit: only IoU {1.0 - lowest:.3f} so far, searching much wider")
        starts = sweep(5, (-10.0, 0.0, 10.0, 22.0, 35.0), (3.0, 8.0, 20.0), 12, 12) + [best]
        found = min((search(start, mask, STEPS, 450) for start in starts), key=lambda item: item[1])
        if found[1] < lowest:
            best, lowest = found
        for _ in range(4):  # Nelder-Mead stalls: start again around the best until it stops improving
            found = search(best, mask, STEPS, 450)
            if found[1] > lowest - 0.002:
                break
            best, lowest = found
    fine = shrink(alpha, FINE_SIDE)
    state["best"] = 0.0
    best = search(best, fine, np.array(STEPS) / 4, 250)[0]
    out = describe(v, f, alpha, best, state["evaluations"], passes)
    if progress:
        progress(f"Camera fit: IoU {out['iou']:.3f} after {state['evaluations']} evaluations (finished)")
    return out


def describe(v, f, alpha, params, evaluations=0, passes=1):
    """The stored form of a camera, with its overlap with the cutout."""
    v, f = np.asarray(v, np.float64), np.asarray(f, np.int64)
    centre, radius = frame(v)
    fine = shrink(alpha, FINE_SIDE)
    final = iou(silhouette(v, f, params, centre, radius, (fine.shape[1], fine.shape[0])), fine)
    yaw, pitch, roll, log_distance, log_scale, cx, cy = (float(x) for x in params)
    height, width = np.asarray(alpha).shape
    return {"yaw": round(math.degrees(yaw) % 360, 3), "pitch": round(math.degrees(pitch), 3),
            "roll": round(math.degrees(roll), 3), "distance": round(math.exp(log_distance) * radius, 5),
            "focal": round(max(width, height) * math.exp(log_scale + log_distance), 2),  # pixels of the photo
            "cx": round(cx, 5), "cy": round(cy, 5), "width": int(width), "height": int(height),
            "centre": [round(float(x), 5) for x in centre], "radius": round(radius, 5),
            "params": [float(x) for x in params], "iou": round(final, 4), "evaluations": evaluations, "passes": passes}


def clip(params):
    return np.array([min(max(float(p), low), high) for p, (low, high) in zip(params, LIMITS)])


def refine(v, f, alpha, start, progress=None):
    """Improve a camera set by hand. Only its neighbourhood is searched, so it stays the same view."""
    v, f = np.asarray(v, np.float64), np.asarray(f, np.int64)
    centre, radius = frame(v)
    best, count = clip(start), 0
    for side, steps in ((SEARCH_SIDE, np.array(STEPS) / 2), (SEARCH_SIDE, np.array(STEPS) / 3),
                        (FINE_SIDE, np.array(STEPS) / 4)):
        mask = shrink(alpha, side)
        size = (mask.shape[1], mask.shape[0])

        def cost(params):
            return 1.0 - iou(silhouette(v, f, clip(params), centre, radius, size), mask)

        found = minimize(cost, best, method="Nelder-Mead",
                         options={"initial_simplex": np.vstack((best, best + np.diag(steps))), "maxiter": 300,
                                  "xatol": 1e-3, "fatol": 1e-4})
        count += found.nfev
        if found.fun <= cost(best):
            best = clip(found.x)
        if progress:
            progress(f"Refining the camera: IoU {1.0 - cost(best):.3f} after {count} evaluations")
    return describe(v, f, alpha, best, count)


def apply(camera, points, size=None):
    """Project mesh-frame points with a stored camera, for the photo or a resized copy of it."""
    size = size or (camera["width"], camera["height"])
    return project(points, camera["params"], np.array(camera["centre"]), camera["radius"], size)


def overlay(photo_rgb, mask):
    """The photo with the fitted silhouette tinted and outlined. photo_rgb and mask have the same size."""
    out = photo_rgb.astype(np.float32).copy()
    out[mask] = out[mask] * 0.6 + np.array((31, 111, 235), np.float32) * 0.4
    out = out.astype(np.uint8)
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(out, contours, -1, (230, 30, 30), max(1, round(max(mask.shape) / 600)))
    return out
