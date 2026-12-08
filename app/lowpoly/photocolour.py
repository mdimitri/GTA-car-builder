"""Paint, roof and trim colours taken from the photo, through the fitted camera.

The labelled body is drawn into the photo with a depth buffer, so each photo pixel knows which visible face
it shows. The colours are medians of the pixels on paint faces: the middle band of the body, the roof, and
the lowest band.
"""
import cv2
import numpy as np

from . import camera as cameras, spec as specs
from .render import raster

SIDE = 600                 # long side of the image the faces are drawn into
MIN_PIXELS = 60
ROOF_DIFFERENCE = 18.0     # CIE Lab distance from which the roof counts as another colour
DARK_DIFFERENCE = 22.0     # how much darker (L of 0..100) the lower band must be to count as dark trim


def hex_colour(rgb):
    return "#" + "".join(f"{int(round(float(c))):02x}" for c in rgb)


def lab(rgb):
    pixel = np.array([[rgb]], np.float32) / 255
    return cv2.cvtColor(pixel, cv2.COLOR_RGB2LAB)[0, 0]


def visible_faces(raw_v, f, camera, size):
    """Per pixel of an image of size (width, height): the nearest face turned to the camera, or -1."""
    pixels, depth = cameras.apply(camera, raw_v, size)
    index, _ = raster(pixels[f], 1.0 / depth[f], (0, 0, size[0], size[1]), 1.0)
    return index[:size[1], :size[0]]


def region_of_faces(v, f):
    """Height (0 at the ground, 1 at the top) and upward part of the normal of each face of the body."""
    corners = v[f]
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-20)[:, None]
    height = (corners.mean(1)[:, 1] - v[:, 1].min()) / max(v[:, 1].max() - v[:, 1].min(), 1e-9)
    return height, normal[:, 1]


def detect(v, f, labels, raw_v, camera, photo_rgb, alpha):
    """v, f, labels: the body in game axes. raw_v: the same vertices in the shape mesh's frame.

    Returns {paint, roof, trim (hex or None), pixels, delta_e}.
    """
    height_px, width_px = alpha.shape
    factor = min(1.0, SIDE / max(width_px, height_px))
    size = (max(1, round(width_px * factor)), max(1, round(height_px * factor)))
    photo = cv2.resize(photo_rgb, size, interpolation=cv2.INTER_AREA)
    inside = cv2.resize(alpha.astype(np.uint8), size, interpolation=cv2.INTER_AREA) > 200
    inside = cv2.erode(inside.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    index = visible_faces(raw_v, f, camera, size)
    shown = (index >= 0) & inside
    faces = index[shown]
    colours = photo[shown]
    height, upward = region_of_faces(v, f)
    paint = labels[faces] == specs.PAINT
    roof = paint & (upward[faces] > 0.6) & (height[faces] > 0.8)
    body = paint & (height[faces] > 0.35) & (height[faces] < 0.72) & ~roof
    lower = paint & (height[faces] < 0.28)
    if body.sum() < MIN_PIXELS:
        body = paint & ~roof
    if body.sum() < MIN_PIXELS:
        raise ValueError("too little of the paint is visible in the photo; check the camera fit")
    main = np.median(colours[body], axis=0)
    out = {"paint": hex_colour(main), "roof": None, "trim": None,
           "pixels": {"paint": int(body.sum()), "roof": int(roof.sum()), "lower": int(lower.sum())}, "delta_e": {}}
    if roof.sum() >= MIN_PIXELS:
        top = np.median(colours[roof], axis=0)
        distance = float(np.linalg.norm(lab(top) - lab(main)))
        out["delta_e"]["roof"] = round(distance, 1)
        if distance > ROOF_DIFFERENCE:
            out["roof"] = hex_colour(top)
    if lower.sum() >= MIN_PIXELS:
        low = np.median(colours[lower], axis=0)
        darker = float(lab(main)[0] - lab(low)[0])
        out["delta_e"]["lower_darker_by"] = round(darker, 1)
        if darker > DARK_DIFFERENCE:
            out["trim"] = hex_colour(low)
    return out
