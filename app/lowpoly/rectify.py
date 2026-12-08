"""The photo laid onto the three drawing views of the prepared mesh.

For every pixel of a side, front or rear view the surface point is known; the fitted camera says where that point is
in the photo and whether the camera could see it. The result is a picture of the car as seen straight from the side,
front and rear, with holes where the photo shows nothing, plus the shape facts at each pixel. Both halves of the car
are mirror images here, so a point that the camera saw on either side fills the same pixel.

Rows run upwards: row 0 is the lowest v.
"""
import numpy as np

from . import camera as cameras
from .render import project, raster, view_raster

VIEW_AXES = {"side": (0, 1, 2, 1), "front": (2, 1, 0, 1), "rear": (2, 1, 0, -1)}  # u, v, depth axis, depth sign
PHOTO_SIDE = 1400
PIXEL = 0.008              # metres per pixel of the straightened views
MIN_FACING = 0.18          # cosine below which a surface is seen too obliquely to trust its colour


def unit_normals(v, f):
    normal = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    return normal / np.maximum(np.linalg.norm(normal, axis=1), 1e-20)[:, None]


def shape_views(v, f, bounds, pixel=PIXEL):
    """{view: {bounds, pixel, surface (bool), face, point (H, W, 3), normal (H, W, 3)}} of a mirrored mesh in game axes."""
    normals = unit_normals(v, f)
    out = {}
    for view, (u_axis, v_axis, d_axis, d_sign) in VIEW_AXES.items():
        u0, v0, u1, v1 = bounds[view]
        u, vv, depth = project(v[f], view)
        index, buffer = raster(np.stack((u, vv), axis=-1), depth, (u0, v0, u1, v1), pixel)
        surface = index >= 0
        rows, columns = np.mgrid[0:index.shape[0], 0:index.shape[1]]
        point = np.zeros((*index.shape, 3))
        point[..., u_axis] = u0 + (columns + 0.5) * pixel
        point[..., v_axis] = v0 + (rows + 0.5) * pixel
        point[..., d_axis] = np.where(surface, buffer, 0) * d_sign
        normal = np.where(surface[..., None], normals[np.maximum(index, 0)], 0.0)
        out[view] = {"bounds": (u0, v0, u1, v1), "pixel": pixel, "surface": surface, "face": index, "point": point,
                     "normal": normal}
    return out


def add_photo(views, v, f, raw_v, camera, photo_rgb, alpha):
    """Fill "rgb" (H, W, 3 uint8) and "weight" (H, W; 0 = not seen) of every view from the photo.

    v, f: the mirrored mesh in game axes, face i and i + len(f)/2 being twins. raw_v: the same vertices in the
    shape mesh's frame, which is the one the camera belongs to.
    """
    height, width = alpha.shape
    factor = min(1.0, PHOTO_SIDE / max(width, height))
    size = (max(1, round(width * factor)), max(1, round(height * factor)))
    import cv2
    photo = cv2.resize(photo_rgb, size, interpolation=cv2.INTER_AREA)
    inside = cv2.erode((cv2.resize(alpha, size, interpolation=cv2.INTER_AREA) > 200).astype(np.uint8),
                       np.ones((3, 3), np.uint8)) > 0
    pixels, depth = cameras.apply(camera, raw_v, size)
    _, nearest = raster(pixels[f], 1.0 / depth[f], (0, 0, size[0], size[1]), 1.0)  # largest 1/depth = nearest
    nearest = nearest[:size[1], :size[0]]

    yaw, pitch, roll, log_distance = camera["params"][:4]
    toward = cameras.basis(yaw, pitch, roll)[0]
    eye = np.array(camera["centre"]) + toward * np.exp(log_distance) * camera["radius"]
    raw_normals = unit_normals(raw_v, f)
    # whether game and shape axes have opposite handedness, which turns normals around
    sample = f[:: max(1, len(f) // 200)]
    outward = np.sign(np.sum(np.einsum("ij,ij->i", unit_normals(raw_v, sample), raw_v[sample].mean(1) - raw_v.mean(0)))
                      ) or 1.0
    design = np.column_stack((v, np.ones(len(v))))
    affine = np.linalg.lstsq(design, raw_v, rcond=None)[0]  # raw = game @ affine[:3] + affine[3]
    half = len(f) // 2

    for view in views.values():
        rows, columns = np.nonzero(view["surface"])
        face = view["face"][rows, columns]
        rgb = np.zeros((*view["surface"].shape, 3), np.uint8)
        weight = np.zeros(view["surface"].shape)
        for mirror in (False, True):
            point = view["point"][rows, columns] * ((1, 1, -1) if mirror else (1, 1, 1))
            twin = (face + half) % len(f) if mirror else face
            raw = point @ affine[:3] + affine[3]
            where, distance = cameras.apply(camera, raw, size)
            x, y = np.floor(where[:, 0]).astype(int), np.floor(where[:, 1]).astype(int)
            fits = (x >= 0) & (x < size[0]) & (y >= 0) & (y < size[1])
            x, y = np.clip(x, 0, size[0] - 1), np.clip(y, 0, size[1] - 1)
            look = eye - raw
            look /= np.maximum(np.linalg.norm(look, axis=1), 1e-12)[:, None]
            facing = outward * np.einsum("ij,ij->i", raw_normals[twin], look)
            unhidden = 1.0 / np.maximum(distance, 1e-9) >= nearest[y, x] * (1 - 0.012)
            seen = fits & inside[y, x] & unhidden & (facing > MIN_FACING)
            better = seen & (facing > weight[rows, columns])
            rgb[rows[better], columns[better]] = photo[y[better], x[better]]
            weight[rows[better], columns[better]] = facing[better]
        view["rgb"], view["weight"] = rgb, weight
    return views
