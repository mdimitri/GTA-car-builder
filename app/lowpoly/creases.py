"""Edge map of a drawing view, for snapping outline points to creases.

The mesh is rendered as a normal image; a pixel is a crease where the normal turns sharply to a neighbouring
pixel, where the depth jumps, or on the silhouette.
"""
import numpy as np
from scipy import ndimage

from .render import project, raster

ANGLE_DEG = 14.0
DEPTH_JUMP = 0.03          # m


def smooth_face_normals(v, f):
    """Per face: the average of its corners' vertex normals, which hides the mesh's own facets."""
    corners = v[f]
    face = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    vertex = np.zeros_like(v)
    for k in range(3):
        np.add.at(vertex, f[:, k], face)
    vertex /= np.maximum(np.linalg.norm(vertex, axis=1), 1e-20)[:, None]
    out = vertex[f].sum(1)
    return out / np.maximum(np.linalg.norm(out, axis=1), 1e-20)[:, None]


def edge_strength(index, depth, normals):
    """Per pixel: the largest normal turn (degrees) to the right or upper neighbour; 90 for jumps and outlines."""
    visible = index >= 0
    image = normals[np.where(visible, index, 0)]
    depth = np.where(visible, depth, 0.0)
    strength = np.zeros(index.shape)
    for axis in (0, 1):
        here = [slice(None), slice(None)]
        there = [slice(None), slice(None)]
        here[axis], there[axis] = slice(None, -1), slice(1, None)
        here, there = tuple(here), tuple(there)
        both = visible[here] & visible[there]
        turn = np.degrees(np.arccos(np.clip((image[here] * image[there]).sum(-1), -1, 1)))
        value = np.where(both, turn, 0.0)
        value[both & (np.abs(depth[here] - depth[there]) > DEPTH_JUMP)] = 90.0
        value[visible[here] != visible[there]] = 90.0
        strength[here] = np.maximum(strength[here], value)
    return strength


def edge_points(v, f, view, bounds, pixel, angle_deg=ANGLE_DEG):
    """[[u, v], ...] in metres of the crease pixels of one view."""
    corners = v[f]
    u, vv, depth = project(corners, view)
    index, buffer = raster(np.stack((u, vv), axis=-1), depth, bounds, pixel)
    strength = edge_strength(index, buffer, smooth_face_normals(v, f))
    ridge = (strength >= angle_deg) & (strength >= ndimage.maximum_filter(strength, 3) - 1e-9)
    rows, columns = np.nonzero(ridge)
    return np.round(np.column_stack((bounds[0] + (columns + 0.5) * pixel, bounds[1] + (rows + 0.5) * pixel)), 4).tolist()
