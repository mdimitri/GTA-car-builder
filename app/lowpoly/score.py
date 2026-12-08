"""How good is a generated mesh: silhouette match with the photo, mirror symmetry and wheel shape."""
import numpy as np

from . import align

# score = 100 * IoU - MIRROR_PER_MM * mirror residual - WHEEL_PER_MM * wheel residual
MIRROR_PER_MM = 0.5
WHEEL_PER_MM = 0.15


def wheel_residual(v, wheels):
    """RMS (mm) between the lowest outline of each wheel and a circle of the wheel radius.

    v: a body of real size with the ground at y = 0; both sides are folded onto z >= 0.
    """
    radius = wheels["radius"]
    outer = v[np.abs(v[:, 2]) > wheels["z"] - wheels["width"] / 2]
    errors = []
    for axle in (wheels["front_x"], wheels["rear_x"]):
        dx = outer[:, 0] - axle
        near = (np.abs(dx) < 0.75 * radius) & (outer[:, 1] < 1.5 * radius)
        edges = np.linspace(-0.75 * radius, 0.75 * radius, 13)
        for low, high in zip(edges, edges[1:]):
            part = outer[near & (dx >= low) & (dx < high), 1]
            middle = (low + high) / 2
            expected = radius - np.sqrt(radius ** 2 - middle ** 2)
            found = part.min() if len(part) else 1.5 * radius
            errors.append(found - expected)
    return float(np.sqrt(np.mean(np.square(errors))) * 1000)


def residuals(vertices, dims, turn=0):
    """Mirror and wheel residuals (mm at the given real size) of a shape mesh in the model's own frame."""
    v = align.scale_to(align.to_game(vertices, turn=turn), dims["length"], dims["width"], dims["height"], "box")
    yaw, dz, mirror = align.mirror_fit(v, with_error=True)
    v = align.turn(v, yaw, dz)
    v[:, 0] -= (v[:, 0].min() + v[:, 0].max()) / 2
    v[:, 1] -= v[:, 1].min()
    folded = v.copy()
    folded[:, 2] = np.abs(folded[:, 2])
    wheels = align.fit_wheels(folded, dims["wheel_radius"], dims["wheel_width"])
    return {"mirror_mm": round(mirror * 1000, 2), "wheel_mm": round(wheel_residual(folded, wheels), 2)}


def total(iou, mirror_mm, wheel_mm):
    return round(100 * iou - MIRROR_PER_MM * mirror_mm - WHEEL_PER_MM * wheel_mm, 2)
