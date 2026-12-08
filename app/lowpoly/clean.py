"""Remove what a shape model adds that is not the car: loose debris and a plate under the wheels.

The FlashVDM decoder writes hundreds of thousands of loose triangles of (nearly) no area next to the body.
They are invisible, but they mislead mesh reduction: it once kept the debris and dropped the car.

The shape model also sometimes stands the car on a thin slab, as if the shadow in the photo were solid. The slab
is joined to the tyres, so it is not a loose piece. It spoils the size, the camera fit and the build.
"""
import numpy as np
import trimesh

MIN_SHARE = 0.001      # a loose piece with less than this share of the whole surface is debris

# the plate, with heights as shares of the mesh height (+Y up) and areas as shares of the car's footprint
PLATE_BAND = 0.15      # a plate lies this low
SLICE = 0.005          # step of the search; a level is judged with the slice below and above it
BODY_FROM = 0.2        # the footprint is that of everything above this height
BEYOND = 0.08          # flat area outside the footprint that only a plate has
FLUSH = 0.05           # below this height only the tyres touch down, so ...
COVER = 0.6            # ... this much flat area inside the footprint is a plate that does not stick out


def main_parts(v, f, share=MIN_SHARE):
    """(vertices, faces, removed face count) with only the pieces that have a real share of the surface.

    The vertices must be merged, so that triangles which touch count as one piece.
    """
    mesh = trimesh.Trimesh(v, f, process=False)
    labels = trimesh.graph.connected_component_labels(mesh.face_adjacency, node_count=len(f))
    area = np.bincount(labels, weights=mesh.area_faces)
    keep = (area >= share * area.sum())[labels]
    if keep.all():
        return v, f, 0
    used, faces = np.unique(f[keep], return_inverse=True)
    return v[used], faces.reshape(-1, 3), int((~keep).sum())


def plate_levels(v, f):
    """(bottom, top) heights of a plate under the car, or None.

    A level belongs to a plate when its flat surfaces reach outside the footprint of the car above, or when
    they fill the footprint right at the bottom, where a car has nothing but tyres.
    """
    low, high = v[:, 1].min(), v[:, 1].max()
    height = high - low
    body = v[v[:, 1] > low + BODY_FROM * height][:, [0, 2]]
    if height <= 0 or not len(body):
        return None
    start, end = body.min(0), body.max(0)
    footprint = float(np.prod(end - start))
    margin = 0.02 * (end - start)

    corners = v[f]
    centre = corners.mean(1)
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    flat = np.abs(cross[:, 1]) / 2                      # area as seen from above
    level = (np.abs(cross[:, 1]) > 0.9 * np.linalg.norm(cross, axis=1)) & (centre[:, 1] < low + PLATE_BAND * height)
    if not level.any() or footprint <= 0:
        return None
    outside = np.any((centre[:, [0, 2]] < start - margin) | (centre[:, [0, 2]] > end + margin), axis=1)
    index = ((centre[:, 1] - low) / (SLICE * height)).astype(int)
    slices = int(round(PLATE_BAND / SLICE)) + 1

    def per_slice(which):
        picked = level & which
        area = np.bincount(index[picked], weights=flat[picked], minlength=slices)[:slices]
        return np.convolve(area, np.ones(3), mode="same") / footprint

    near_bottom = np.arange(slices) * SLICE < FLUSH
    found = (per_slice(outside) > BEYOND) | (near_bottom & (per_slice(~outside) > COVER))
    if not found.any():
        return None
    # the surfaces themselves, not the whole slices around them, give the plate's two heights
    near = np.convolve(found, np.ones(3), mode="same") > 0
    picked = level & near[np.minimum(index, slices - 1)] & (index < slices)
    heights, weights = centre[picked, 1], flat[picked]
    order = np.argsort(heights)
    share = np.cumsum(weights[order]) / weights.sum()
    bottom, top = (float(heights[order][np.searchsorted(share, q)]) for q in (0.005, 0.995))
    return bottom, top


def without_plate(v, f):
    """(vertices, faces, removed face count) without a plate under the car.

    Everything at the plate's heights goes, which leaves a narrow gap in the tyres; the build replaces the
    wheels anyway. What reaches below the plate (the bottoms of the tyres) stays, so the ground stays put.
    """
    found = plate_levels(v, f)
    if found is None:
        return v, f, 0
    pad = 0.006 * np.ptp(v[:, 1])
    heights = v[f][:, :, 1]
    keep = (heights.max(1) < found[0] - pad) | (heights.min(1) > found[1] + pad)
    if not keep.any():
        return v, f, 0
    used, faces = np.unique(f[keep], return_inverse=True)
    v2, f2, _ = main_parts(v[used], faces.reshape(-1, 3))    # crumbs of the plate's rim
    return v2, f2, len(f) - len(f2)


def car_only(v, f):
    """(vertices, faces, debris faces removed, plate faces removed). The vertices must be merged."""
    v, f, debris = main_parts(v, f)
    v, f, plate = without_plate(v, f)
    return v, f, debris, plate
