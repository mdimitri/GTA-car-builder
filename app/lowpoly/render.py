"""A small z-buffer rasteriser (no OpenGL): visibility, view coverage checks and preview pictures."""
import numpy as np

# view: (u axis, u sign, v axis, depth axis, depth sign); larger depth is nearer to the viewer
VIEWS = {
    "side": (0, 1, 1, 2, 1),
    "front": (2, 1, 1, 0, 1),
    "rear": (2, 1, 1, 0, -1),
}


def project(points, view):
    """(u, v, depth) of points for a view. u is the model coordinate itself, never flipped."""
    u_axis, u_sign, v_axis, d_axis, d_sign = VIEWS[view]
    return points[..., u_axis] * u_sign, points[..., v_axis], points[..., d_axis] * d_sign


def raster(tri_uv, tri_depth, bounds, pixel):
    """Return (index of the nearest triangle per pixel or -1, depth per pixel). Row 0 is the lowest v."""
    u0, v0, u1, v1 = bounds
    width, height = max(1, int(np.ceil((u1 - u0) / pixel))), max(1, int(np.ceil((v1 - v0) / pixel)))
    index = np.full((height, width), -1, np.int64)
    depth = np.full((height, width), -np.inf)
    xy = (tri_uv - (u0, v0)) / pixel - 0.5
    for i in range(len(xy)):
        (ax, ay), (bx, by), (cx, cy) = xy[i]
        x_low, x_high = max(0, int(np.ceil(min(ax, bx, cx)))), min(width - 1, int(np.floor(max(ax, bx, cx))))
        y_low, y_high = max(0, int(np.ceil(min(ay, by, cy)))), min(height - 1, int(np.floor(max(ay, by, cy))))
        if x_low > x_high or y_low > y_high:
            continue
        area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(area) < 1e-12:
            continue
        x = np.arange(x_low, x_high + 1)[None, :]
        y = np.arange(y_low, y_high + 1)[:, None]
        w_a = ((bx - x) * (cy - y) - (by - y) * (cx - x)) / area
        w_b = ((cx - x) * (ay - y) - (cy - y) * (ax - x)) / area
        w_c = 1 - w_a - w_b
        inside = (w_a >= -1e-9) & (w_b >= -1e-9) & (w_c >= -1e-9)
        if not inside.any():
            continue
        z = w_a * tri_depth[i, 0] + w_b * tri_depth[i, 1] + w_c * tri_depth[i, 2]
        window = (slice(y_low, y_high + 1), slice(x_low, x_high + 1))
        nearer = inside & (z > depth[window])
        depth[window] = np.where(nearer, z, depth[window])
        index[window] = np.where(nearer, i, index[window])
    return index, depth


def view_raster(v, f, view, pixel, pad=0.05):
    u, vv, d = project(v[f], view)
    uv = np.stack((u, vv), axis=-1)
    bounds = (u.min() - pad, vv.min() - pad, u.max() + pad, vv.max() + pad)
    index, depth = raster(uv, d, bounds, pixel)
    return index, depth, bounds


def backdrop(v, f, view, bounds, pixel, background=(255, 255, 255)):
    """Shaded orthographic view with exact bounds, to draw outlines on. Top row is the highest v."""
    points = v[f]
    u, vv, depth = project(points, view)
    index, _ = raster(np.stack((u, vv), axis=-1), depth, bounds, pixel)
    normals = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-12)[:, None]
    axis = VIEWS[view][3]
    shade = 0.30 + 0.55 * np.abs(normals[:, axis]) + 0.15 * np.clip(normals[:, 1], 0, 1)
    grey = np.clip(215 * shade, 0, 255).astype(np.uint8)
    image = np.empty((*index.shape, 3), np.uint8)
    image[:] = background
    image[index >= 0] = grey[index[index >= 0]][:, None]
    return image[::-1]


def picture(v, f, colours, yaw_deg, pitch_deg, size=(640, 420), background=(238, 241, 245)):
    """Flat-shaded orthographic picture. colours: one RGB per face."""
    yaw, pitch = np.radians(yaw_deg), np.radians(pitch_deg)
    # camera basis: yaw 0 looks at the right side, positive yaw moves the camera toward the front
    toward = np.array((np.sin(yaw) * np.cos(pitch), np.sin(pitch), np.cos(yaw) * np.cos(pitch)))
    right = np.array((np.cos(yaw), 0.0, -np.sin(yaw)))
    up = np.cross(toward, right)
    points = v[f]
    uv = np.stack((points @ right, points @ up), axis=-1)
    low, high = uv.reshape(-1, 2).min(0), uv.reshape(-1, 2).max(0)
    pixel = max((high[0] - low[0]) / (size[0] - 40), (high[1] - low[1]) / (size[1] - 40))
    centre = (low + high) / 2
    half = np.array(size) / 2 * pixel
    index, _ = raster(uv, points @ toward, (*(centre - half), *(centre + half)), pixel)
    normals = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-12)[:, None]
    light = toward + 0.6 * up - 0.4 * right
    light /= np.linalg.norm(light)
    shade = 0.45 + 0.55 * np.abs(normals @ light)
    face_rgb = np.clip(np.asarray(colours, float) * shade[:, None], 0, 255).astype(np.uint8)
    image = np.empty((*index.shape, 3), np.uint8)
    image[:] = background
    image[index >= 0] = face_rgb[index[index >= 0]]
    return image[::-1][:size[1], :size[0]]
