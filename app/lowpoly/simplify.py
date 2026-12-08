"""Own quadric-error edge-collapse simplifier (Garland-Heckbert) in plain Python + numpy.

Boundary edges get a perpendicular constraint plane so openings keep their outline, and so do the seams between
faces with different labels, so paint edges stay straight. A collapse is rejected if it would flip or squash a
face, or pinch the surface (link condition). Surviving faces keep their label.

A weight per vertex (from the detail brush) multiplies that vertex's quadric and its share of the length term:
above 1 makes collapses there dearer, below 1 cheaper, so the triangle budget moves to the heavier areas.
"""
import heapq
import math

import numpy as np

BOUNDARY_WEIGHT = 40.0
SEAM_WEIGHT = 12.0
FLIP_LIMIT = 0.04          # squared cosine of the largest turn a face may make
SLIVER_WEIGHT = 2e-7


class Simplifier:
    def __init__(self, verts, faces, labels=None, mirror_plane=False, boundary_weight=BOUNDARY_WEIGHT,
                 seam_weight=SEAM_WEIGHT, flip_limit=FLIP_LIMIT, sliver_weight=SLIVER_WEIGHT, weights=None,
                 max_edge=0.0, min_angle=0.0):
        self.mirror_plane = mirror_plane          # z = 0 is a symmetry plane: nothing crosses or leaves it
        self.flip_limit, self.sliver_weight = float(flip_limit), float(sliver_weight)
        self.max_edge2 = float(max_edge) ** 2                 # 0 = no limit
        self.min_cos = math.cos(math.radians(min_angle)) if min_angle > 0 else None
        v = np.asarray(verts, np.float64)
        f = np.asarray(faces, np.int64)
        a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
        n = np.cross(b - a, c - a)
        area = np.linalg.norm(n, axis=1)
        n /= np.maximum(area, 1e-20)[:, None]
        plane = np.column_stack((n, -(n * a).sum(1)))
        i, j = np.triu_indices(4)
        fq = plane[:, i] * plane[:, j] * area[:, None]           # 10 unique terms of the symmetric 4x4
        q = np.zeros((len(v), 10))
        for k in range(3):
            np.add.at(q, f[:, k], fq)
        # boundary edges: a plane through the edge, at right angles to its face
        e = np.sort(np.concatenate((f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]])), axis=1)
        owner = np.tile(np.arange(len(f)), 3)
        _, first, count = np.unique(e[:, 0] * len(v) + e[:, 1], return_index=True, return_counts=True)
        edges = e[first]
        b_idx = first[count == 1]
        if len(b_idx):
            p0, p1 = v[e[b_idx, 0]], v[e[b_idx, 1]]
            d = p1 - p0
            m = np.cross(d, n[owner[b_idx]])
            length = np.linalg.norm(d, axis=1)
            m /= np.maximum(np.linalg.norm(m, axis=1), 1e-20)[:, None]
            bp = np.column_stack((m, -(m * p0).sum(1)))
            bq = bp[:, i] * bp[:, j] * (boundary_weight * length ** 2)[:, None]
            for k in range(2):
                np.add.at(q, e[b_idx, k], bq)
        self.labels = np.zeros(len(f), np.int64) if labels is None else np.asarray(labels)
        # seams: edges shared by two faces of different labels, constrained from both sides
        order = np.argsort(e[:, 0] * len(v) + e[:, 1], kind="stable")
        start = np.cumsum(count) - count
        two = start[count == 2]
        s0, s1 = order[two], order[two + 1]
        seam = self.labels[owner[s0]] != self.labels[owner[s1]]
        for side in (s0[seam], s1[seam]):
            if len(side) == 0:
                continue
            p0, p1 = v[e[side, 0]], v[e[side, 1]]
            d = p1 - p0
            m = np.cross(d, n[owner[side]])
            length = np.linalg.norm(d, axis=1)
            m /= np.maximum(np.linalg.norm(m, axis=1), 1e-20)[:, None]
            sp = np.column_stack((m, -(m * p0).sum(1)))
            sq = sp[:, i] * sp[:, j] * (seam_weight * length ** 2)[:, None]
            for k in range(2):
                np.add.at(q, e[side, k], sq)
        weights = np.ones(len(v)) if weights is None else np.asarray(weights, np.float64)
        q *= weights[:, None]
        self.w = weights.tolist()
        self.p = [tuple(x) for x in v.tolist()]
        self.q = q.tolist()
        self.faces = f.tolist()
        self.vf = [set() for _ in range(len(v))]
        for idx, face in enumerate(self.faces):
            for vi in face:
                self.vf[vi].add(idx)
        self.count = len(f)
        self.stamp = [0] * len(v)
        self.heap = []
        for u, w in edges.tolist():
            self._push(u, w)

    def _push(self, u, v):
        a, b = self.q[u], self.q[v]
        xx, xy, xz, xw, yy, yz, yw, zz, zw, ww = [s + t for s, t in zip(a, b)]
        pu, pv = self.p[u], self.p[v]

        def cost(x, y, z):
            return (xx*x*x + yy*y*y + zz*z*z + 2*(xy*x*y + xz*x*z + yz*y*z + xw*x + yw*y + zw*z) + ww)

        mid = ((pu[0] + pv[0]) / 2, (pu[1] + pv[1]) / 2, (pu[2] + pv[2]) / 2)
        best = min((cost(*c), c) for c in (pu, pv, mid))
        c00, c01, c02 = yy*zz - yz*yz, xz*yz - xy*zz, xy*yz - xz*yy
        det = xx*c00 + xy*c01 + xz*c02
        tr = xx + yy + zz
        if abs(det) > 1e-6 * tr * tr * tr and det:
            c11, c12, c22 = xx*zz - xz*xz, xy*xz - xx*yz, xx*yy - xy*xy
            x = -(c00*xw + c01*yw + c02*zw) / det
            y = -(c01*xw + c11*yw + c12*zw) / det
            z = -(c02*xw + c12*yw + c22*zw) / det
            reach = (pu[0]-pv[0])**2 + (pu[1]-pv[1])**2 + (pu[2]-pv[2])**2
            if (x-mid[0])**2 + (y-mid[1])**2 + (z-mid[2])**2 <= 4 * reach:
                opt = (cost(x, y, z), (x, y, z))
                if opt[0] < best[0]:
                    best = opt
        if self.mirror_plane:
            if pu[2] == 0 or pv[2] == 0:
                ends = [c for c in (pu, pv) if c[2] == 0] + [(mid[0], mid[1], 0.0)]
                d2 = xx*yy - xy*xy
                if abs(d2) > 1e-6 * (xx + yy) ** 2 and d2:
                    x, y = -(yy*xw - xy*yw) / d2, -(xx*yw - xy*xw) / d2
                    if (x-mid[0])**2 + (y-mid[1])**2 <= 4 * ((pu[0]-pv[0])**2 + (pu[1]-pv[1])**2):
                        ends.append((x, y, 0.0))
                best = min((cost(*c), c) for c in ends)
            elif best[1][2] < 0:
                c = (best[1][0], best[1][1], 0.0)
                best = (cost(*c), c)
        # a tiny length term makes flat areas collapse evenly instead of into long slivers
        length2 = (pu[0]-pv[0])**2 + (pu[1]-pv[1])**2 + (pu[2]-pv[2])**2
        length_term = self.sliver_weight * length2 * length2 ** 0.5 * (self.w[u] + self.w[v]) / 2
        heapq.heappush(self.heap, (best[0] + length_term, u, v, self.stamp[u], self.stamp[v], best[1]))

    def _flips(self, face, moved, new):
        a, b, c = (self.p[i] for i in face)
        d, e, f = (new if i in moved else self.p[i] for i in face)

        def normal(a, b, c):
            ux, uy, uz = b[0]-a[0], b[1]-a[1], b[2]-a[2]
            vx, vy, vz = c[0]-a[0], c[1]-a[1], c[2]-a[2]
            return uy*vz - uz*vy, uz*vx - ux*vz, ux*vy - uy*vx

        n0, n1 = normal(a, b, c), normal(d, e, f)
        dot = n0[0]*n1[0] + n0[1]*n1[1] + n0[2]*n1[2]
        l0 = n0[0]**2 + n0[1]**2 + n0[2]**2
        l1 = n1[0]**2 + n1[1]**2 + n1[2]**2
        return dot <= 0 or dot * dot < self.flip_limit * l0 * l1

    def _breaks(self, face, moved, new):
        """True if the moved face passes a shape limit by more than it did before."""
        old = [self.p[i] for i in face]
        now = [new if i in moved else self.p[i] for i in face]

        def measure(t):
            sides = [sum((a - b) ** 2 for a, b in zip(t[i], t[i - 2])) for i in range(3)]   # squared
            a, b, c = sorted(sides)
            # cosine of the smallest corner, which is opposite the shortest side
            cos = (b + c - a) / (2 * math.sqrt(b * c)) if b * c > 0 else 1.0
            return c, cos

        (long0, cos0), (long1, cos1) = measure(old), measure(now)
        if self.max_edge2 and long1 > self.max_edge2 and long1 > long0 * (1 + 1e-9):
            return True
        return self.min_cos is not None and cos1 > self.min_cos and cos1 > cos0 + 1e-12

    def run(self, target, progress=None):
        """Collapse until at most `target` faces remain. Can be called again with a lower target.

        progress(faces now) is called every few hundred collapses.
        """
        heap, faces, vf, stamp = self.heap, self.faces, self.vf, self.stamp
        report_at = self.count - 500
        while self.count > target and heap:
            _, u, v, su, sv, new = heapq.heappop(heap)
            if stamp[u] != su or stamp[v] != sv:
                continue
            shared = vf[u] & vf[v]
            if not shared or len(shared) > 2:
                continue
            nu = {i for f in vf[u] for i in faces[f]}
            nv = {i for f in vf[v] for i in faces[f]}
            if len((nu & nv) - {u, v}) != len(shared):
                continue
            moved = (u, v)
            if any(self._flips(faces[f], moved, new) for f in (vf[u] ^ vf[v])):
                continue
            if ((self.max_edge2 or self.min_cos is not None)
                    and any(self._breaks(faces[f], moved, new) for f in (vf[u] ^ vf[v]))):
                continue
            for f in shared:
                for i in faces[f]:
                    vf[i].discard(f)
                faces[f] = None
                self.count -= 1
            for f in vf[v]:
                faces[f] = [u if i == v else i for i in faces[f]]
                vf[u].add(f)
            vf[v] = set()
            self.p[u] = new
            self.w[u] = (self.w[u] + self.w[v]) / 2
            if progress and self.count <= report_at:
                report_at = self.count - 500
                progress(self.count)
            self.q[u] = [s + t for s, t in zip(self.q[u], self.q[v])]
            stamp[u] += 1
            stamp[v] += 1
            for w in {i for f in vf[u] for i in faces[f]} - {u}:
                self._push(u, w)
        return self.triangles()

    def indexed(self):
        """(vertices, faces, labels) of the remaining mesh, unused vertices dropped."""
        keep = [i for i, f in enumerate(self.faces) if f is not None]
        faces = np.array([self.faces[i] for i in keep])
        used, faces = np.unique(faces, return_inverse=True)
        return np.array(self.p)[used], faces.reshape(-1, 3), self.labels[keep]

    def triangles(self):
        """(N,3,3) array of the remaining faces."""
        v, f, _ = self.indexed()
        return v[f]
