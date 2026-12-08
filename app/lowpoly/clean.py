"""Remove the debris a shape decoder can leave around the car.

The FlashVDM decoder writes hundreds of thousands of loose triangles of (nearly) no area next to the body.
They are invisible, but they mislead mesh reduction: it once kept the debris and dropped the car.
"""
import numpy as np
import trimesh

MIN_SHARE = 0.001      # a loose piece with less than this share of the whole surface is debris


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
