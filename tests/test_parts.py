"""The part detector, the added small parts and the part tags of a built model."""
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import trimesh

from tests.test_app import HEADERS, AppCase  # sets VB_LOG_DIR before the app is imported

from app.lowpoly import align, build, detect, game, rectify, spec as specs
from app.lowpoly.glb import read_glb

WHEELS = {"front_x": 1.25, "rear_x": -1.25, "radius": 0.31, "width": 0.2, "z": 0.7}


def prism(profile, half_width, top_inset=0.0):
    """A closed half body: a side profile (x, y) given depth from z = 0 to the side, leaning in towards the top."""
    n = len(profile)  # convex, counter-clockwise: two caps as fans, one quad per edge
    corners = [(x, y, z) for z in (0.0, 1.0) for x, y in profile]
    faces = [(n, n + i, n + i + 1) for i in range(1, n - 1)] + [(0, i + 1, i) for i in range(1, n - 1)]
    for i in range(n):
        j = (i + 1) % n
        faces += [(i, j, j + n), (i, j + n, i + n)]
    mesh = trimesh.Trimesh(corners, faces, process=False)
    for _ in range(4):
        mesh = mesh.subdivide()
    mesh.merge_vertices()
    v = np.array(mesh.vertices, np.float64)
    low, high = v[:, 1].min(), v[:, 1].max()
    v[:, 2] *= half_width - top_inset * (v[:, 1] - low) / (high - low)
    return v, np.array(mesh.faces, np.int64)


def small_box(extents, at):
    mesh = trimesh.creation.box(extents=extents)
    for _ in range(2):
        mesh = mesh.subdivide()
    return np.array(mesh.vertices, np.float64) + at, np.array(mesh.faces, np.int64)


def joined(*meshes):
    vertices, faces, count = [], [], 0
    for v, f in meshes:
        vertices.append(v)
        faces.append(f + count)
        count += len(v)
    return np.concatenate(vertices), np.concatenate(faces)


def car_half(extras=True):
    """A made-up saloon: 4 m long, 1.45 m high, with a mirror and two handles standing proud of the side."""
    body = prism([(-2.0, 0.25), (2.0, 0.25), (2.0, 0.75), (1.0, 0.92), (-2.0, 0.92)], 0.82)
    cabin = prism([(-1.35, 0.9), (1.0, 0.9), (0.45, 1.45), (-0.9, 1.45)], 0.80, 0.14)
    meshes = [body, cabin]
    if extras:
        meshes += [small_box((0.12, 0.11, 0.18), (0.68, 1.02, 0.88)),
                   small_box((0.14, 0.035, 0.03), (0.0, 0.78, 0.825)),
                   small_box((0.14, 0.035, 0.03), (-0.85, 0.78, 0.825))]
    return joined(*meshes)


def views_of(half_v, half_f):
    v, f = align.mirrored(half_v, half_f)
    low, high = v.min(0) - 0.1, v.max(0) + 0.1
    bounds = {"side": (low[0], 0.0, high[0], high[1]), "front": (low[2], 0.0, high[2], high[1]),
              "rear": (low[2], 0.0, high[2], high[1])}
    return rectify.shape_views(v, f, bounds)


def painted(views, colour=(40, 90, 180)):
    """A photo that sees everything and shows plain paint."""
    for view in views.values():
        view["rgb"] = np.where(view["surface"][..., None], np.array(colour, np.uint8), 0).astype(np.uint8)
        view["weight"] = view["surface"] * 0.9
    return views


def paint_box(view, u0, v0, u1, v1, colour):
    px, (x0, y0) = view["pixel"], view["bounds"][:2]
    view["rgb"][int((v0 - y0) / px):int((v1 - y0) / px), int((u0 - x0) / px):int((u1 - x0) / px)] = colour


def find(parts, kind, view=None):
    return [p for p in parts if p["kind"] == kind and (view is None or p["view"] == view)]


def middle(shape):
    points = np.array(shape["points"])
    return (points.min(0) + points.max(0)) / 2


class DetectorTests(unittest.TestCase):
    def check(self, answer):
        """Whatever was found is a valid spec with a source and a confidence."""
        clean = specs.validate({"schema": specs.SCHEMA, "shapes": answer["parts"]})
        self.assertEqual(len(clean["shapes"]), len(answer["parts"]))
        for item in clean["shapes"]:
            self.assertIn(item["source"], specs.SOURCES)
            self.assertTrue(0 <= item["confidence"] <= 1)
        json.dumps(answer)

    def test_shape_alone_gives_parts_and_finds_what_stands_proud(self):
        answer = detect.detect(views_of(*car_half()), WHEELS, log=lambda text: None)
        self.check(answer)
        parts = answer["parts"]
        for kind in ("window", "screen", "lamp", "plate", "bumper", "mirror", "handle", "wiper", "exhaust"):
            self.assertTrue(find(parts, kind), kind)
        self.assertFalse([p for p in parts if p["source"] == "photo"])
        self.assertFalse(find(parts, "skirt"))
        mirror = find(parts, "mirror")[0]
        self.assertEqual(mirror["source"], "shape")
        np.testing.assert_allclose(middle(mirror), (0.68, 1.02), atol=0.05)
        self.assertEqual(len(find(parts, "screen")), 2)
        self.assertTrue(any("front" in p for p in answer["problems"]))

    def test_a_plate_in_the_photo_is_found_there(self):
        views = painted(views_of(*car_half()))
        paint_box(views["front"], -0.26, 0.40, 0.26, 0.51, (235, 235, 235))
        answer = detect.detect(views, WHEELS, log=lambda text: None)
        self.check(answer)
        plate = find(answer["parts"], "plate", "front")[0]
        self.assertEqual(plate["source"], "photo")
        self.assertAlmostEqual(middle(plate)[1], 0.455, delta=0.03)
        self.assertEqual(find(answer["parts"], "plate", "rear")[0]["source"], "typical")

    def test_body_trim_is_proposed_only_where_the_photo_shows_it(self):
        plain = detect.detect(painted(views_of(*car_half()), (190, 190, 200)), WHEELS, log=lambda text: None)
        self.assertFalse(find(plain["parts"], "arch_trim") or find(plain["parts"], "window_trim"))
        views = painted(views_of(*car_half()), (90, 130, 200))
        side = views["side"]
        for x in (WHEELS["front_x"], WHEELS["rear_x"]):
            distance = np.hypot(side["point"][..., 0] - x, side["point"][..., 1] - WHEELS["radius"])
            side["rgb"][side["surface"] & (distance < WHEELS["radius"] * detect.GAP_SCALE + 0.065)] = (20, 20, 22)
        lowest = min(v for w in find(plain["parts"], "window") for _, v in w["points"])
        paint_box(side, -1.2, lowest - 0.035, 0.9, lowest - 0.01, (245, 245, 245))
        answer = detect.detect(views, WHEELS, log=lambda text: None)
        self.check(answer)
        arches = find(answer["parts"], "arch_trim")
        self.assertEqual(len(arches), 2)
        np.testing.assert_allclose(sorted(middle(a)[0] for a in arches), (WHEELS["rear_x"], WHEELS["front_x"]), atol=0.03)
        self.assertEqual(len(find(answer["parts"], "window_trim")), 1)

    def test_noise_and_odd_shapes_never_break_it(self):
        random = np.random.default_rng(3)
        noisy = views_of(*car_half())
        for view in noisy.values():
            view["rgb"] = random.integers(0, 255, (*view["surface"].shape, 3), dtype=np.uint8)
            view["weight"] = random.random(view["surface"].shape) * view["surface"]
        unseen = painted(views_of(*car_half()))
        for view in unseen.values():
            view["weight"] = view["weight"] * 0
        slab = views_of(*prism([(-2.0, 0.2), (2.0, 0.2), (2.0, 1.2), (-2.0, 1.2)], 0.8))
        wedge = views_of(*prism([(-1.2, 0.2), (1.2, 0.2), (-1.2, 2.4)], 0.5))
        for views in (noisy, unseen, slab, wedge):
            self.check(detect.detect(views, WHEELS, log=lambda text: None))
        tiny_v, tiny_f = car_half()
        with self.assertRaises(ValueError):
            detect.detect(views_of(tiny_v * 0.1, tiny_f), WHEELS, log=lambda text: None)

    def test_one_failing_detector_costs_only_its_own_parts(self):
        lines = []
        with mock.patch.object(detect, "side_windows", side_effect=KeyError("boom")):
            answer = detect.detect(views_of(*car_half()), WHEELS, log=lines.append)
        self.check(answer)
        self.assertFalse(find(answer["parts"], "window"))
        self.assertTrue(find(answer["parts"], "screen") and find(answer["parts"], "plate"))
        self.assertTrue(any("side windows" in p for p in answer["problems"]))
        self.assertTrue(any("Traceback" in line for line in lines))

    def test_proposals_never_replace_what_was_drawn(self):
        def shape(kind, view, u0, v0, u1, v1, **extra):
            return {"kind": kind, "view": view, "points": detect.rect(u0, v0, u1, v1), **extra}

        drawn = shape("plate", "front", -0.2, 0.3, 0.2, 0.4)
        trim = shape("trim", "front", 0.0, 0.55, 0.4, 0.65)
        window = shape("window", "side", 0.0, 1.0, 0.6, 1.3)
        old = shape("mirror", "side", 0.5, 1.0, 0.6, 1.1, source="typical", confidence=0.4)
        proposals = [shape("plate", "front", 0.0, 0.5, 0.25, 0.6, source="photo", confidence=0.8),
                     shape("grille", "front", 0.0, 0.56, 0.35, 0.64, source="typical", confidence=0.2),
                     shape("window", "side", 0.05, 1.02, 0.6, 1.3, source="shape", confidence=0.5),
                     shape("window", "side", -0.9, 1.0, -0.2, 1.3, source="shape", confidence=0.5),
                     shape("mirror", "side", 0.7, 1.0, 0.86, 1.1, source="shape", confidence=0.9)]
        current = {"schema": 1, "shapes": [drawn, trim, window, old]}
        merged, added, skipped, replaced = detect.merge(current, proposals)
        self.assertEqual((added, skipped, replaced), (2, 3, 1))
        self.assertEqual(merged["shapes"][:3], [drawn, trim, window])
        self.assertEqual([s["kind"] for s in merged["shapes"][3:]], ["window", "mirror"])
        again = detect.merge(merged, proposals)
        self.assertEqual(again[0], merged)
        full = {"schema": 1, "shapes": [drawn] * specs.MAX_SHAPES}
        self.assertEqual(len(detect.merge(full, proposals)[0]["shapes"]), specs.MAX_SHAPES)

    def test_a_spec_keeps_where_a_shape_came_from(self):
        item = {"kind": "mirror", "view": "side", "points": detect.rect(0, 1, 0.1, 1.1), "source": "shape",
                "confidence": 7}
        self.assertEqual(specs.validate({"schema": 1, "shapes": [item]})["shapes"][0]["confidence"], 1.0)
        for bad in ({"confidence": "x"}, {"view": "front"}):
            with self.assertRaises(ValueError):
                specs.validate({"schema": 1, "shapes": [{**item, **bad}]})
        self.assertNotIn("source", specs.validate({"schema": 1, "shapes": [{**item, "source": "me"}]})["shapes"][0])


def header(path):
    data = Path(path).read_bytes()
    return json.loads(data[20:20 + struct.unpack_from("<I", data, 12)[0]])


class TaggedBuildTests(unittest.TestCase):
    def build(self, shapes, name, **options):
        half_v, half_f = car_half(extras=False)
        half_v = half_v.copy()
        half_v[half_v[:, 2] <= align.SEAM, 2] = 0.0
        path = Path(self.folder.name) / name
        report = build.build(half_v, half_f, WHEELS, specs.validate({"schema": 1, "shapes": shapes}),
                             {"target": 3000, "limit": 6000, "wheel_segments": 12, "paint": [150, 40, 40], **options}, path)
        return report, path

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def test_parts_are_tagged_and_small_parts_added(self):
        parts = detect.detect(views_of(*car_half()), WHEELS, log=lambda text: None)["parts"]
        parts += [{"kind": "arch_trim", "view": "side", "points": detect.arch_points(1.25, 0.31, 0.37, 0.43)},
                  {"kind": "window_trim", "view": "side", "points": detect.rect(-1.0, 0.86, 0.7, 0.9)}]
        _, plain = self.build(parts, "default.glb")  # mirrors are added only on request
        self.assertNotIn("mirror", {a["part"] for a in header(plain)["asset"]["extras"]["anchors"]})
        report, path = self.build(parts, "car.glb", add_mirrors=1)
        nodes = read_glb(path)
        document = header(path)
        self.assertIn("body", nodes)
        seen, materials = set(), set()
        for name, node in nodes.items():
            for primitive in node["primitives"]:
                tag = primitive["extras"]
                self.assertIn(tag["part"], game.PARTS)
                self.assertIn(tag.get("side", "left"), ("left", "right"))
                self.assertIn(tag.get("end", "front"), ("front", "rear"))
                materials.add(primitive["material"])
                seen.add(tag["part"])
        self.assertLessEqual(materials, set(game.MATERIALS))
        for part in ("arch_trim", "window_trim", "body", "windscreen", "side_window", "handle", "mirror", "wiper", "exhaust", "tyre", "rim"):
            self.assertIn(part, seen)
        extras = document["asset"]["extras"]
        self.assertEqual(extras["parts_version"], game.PARTS_VERSION)
        self.assertEqual({a["part"] for a in extras["anchors"]}, {"handle", "mirror", "wiper", "exhaust"})
        self.assertEqual(len([a for a in extras["anchors"] if a["part"] == "mirror"]), 2)
        self.assertEqual(len(extras["door"]), 6)
        self.assertTrue(report["parts"])
        # the game draws every node but "body" as a wheel
        self.assertTrue(all("wheel" in name for name in nodes if name != "body"), list(nodes))

    def test_without_added_parts_nothing_extra_is_made(self):
        _, path = self.build([], "plain.glb")
        seen = {p["extras"]["part"] for n in read_glb(path).values() for p in n["primitives"]}
        self.assertFalse(seen & {"handle", "mirror", "wiper", "exhaust"})
        self.assertEqual(header(path)["asset"]["extras"]["anchors"], [])


class DetectApiTests(AppCase):
    def send(self, method, path, body=None, status=200):
        response = self.client.request(method, path, json=body, headers=HEADERS)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_find_parts_of_a_model_keeps_drawn_shapes_and_saves_nothing(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id)
        dims = {"length": 4.0, "width": 1.6, "height": 1.4, "wheel_radius": 0.3, "wheel_width": 0.2}
        url = f"/api/models/{self.send('POST', '/api/models', {'job_id': job_id, 'dims': dims})['id']}"
        drawn = {"kind": "plate", "view": "front", "points": detect.rect(0, 0.4, 0.25, 0.5)}
        found = self.send("POST", url + "/parts/detect", {"spec": {"schema": 1, "shapes": [drawn]}})
        self.assertEqual(found["spec"]["shapes"][0]["points"], drawn["points"])
        self.assertGreater(found["added"], 3)
        self.assertEqual(len([s for s in found["spec"]["shapes"] if s["kind"] == "plate" and s["view"] == "front"]), 1)
        self.assertEqual(self.client.get(url).json()["spec"]["shapes"], [])
        self.send("PUT", url + "/spec", found["spec"])
        saved = self.client.get(url).json()["spec"]
        self.assertEqual(saved, specs.validate(found["spec"]))
        self.send("POST", url + "/parts/detect", {"spec": {"schema": 9}}, status=422)
        self.send("POST", "/api/models/999/parts/detect", {}, status=404)
        built = self.send("POST", url + "/build", {})
        self.assertTrue(built["report"]["parts"])


if __name__ == "__main__":
    unittest.main()
