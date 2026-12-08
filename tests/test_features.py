"""Tests of the preload worker, live events, variations, smoothing, error map, camera fit, ranking, colours
and the detail brush. No GPU, no model and no network."""
import os
import random
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import psutil
import trimesh

from tests.test_app import HEADERS, AppCase  # sets VB_LOG_DIR before the app is imported

from app import config, events, jobs, scoring, shape, variation
from app.lowpoly import align, camera, clean, creases, error, params, photocolour, score, smooth, spec as specs
from app.lowpoly.simplify import Simplifier


def box(extents, subdivisions=0, at=(0, 0, 0)):
    mesh = trimesh.creation.box(extents=extents)
    for _ in range(subdivisions):
        mesh = mesh.subdivide()
    return np.asarray(mesh.vertices, np.float64) + at, np.asarray(mesh.faces, np.int64)


def grid(columns, rows, height):
    """A half-body sheet: x in -1..1, z in 0..1 (z = 0 is the mirror plane), y = height(x, z)."""
    x, z = np.meshgrid(np.linspace(-1, 1, columns), np.linspace(0, 1, rows))
    v = np.column_stack((x.ravel(), height(x, z).ravel(), z.ravel()))
    index = np.arange(columns * rows).reshape(rows, columns)
    a, b = index[:-1, :-1].ravel(), index[:-1, 1:].ravel()
    c, d = index[1:, 1:].ravel(), index[1:, :-1].ravel()
    return v, np.concatenate((np.column_stack((a, c, b)), np.column_stack((a, d, c))))


def car_on_plate(plate=None):
    """A body with mirrors and four wheels (+Y up, length along Z); plate = (width, length, height of its middle)."""
    pieces = [box((0.8, 0.35, 2.0), 5, (0, 0.325, 0)), box((1.0, 0.05, 0.1), 3, (0, 0.4, 0.5))]
    pieces += [box((0.15, 0.2, 0.3), 3, (x, 0.1, z)) for x in (-0.33, 0.33) for z in (-0.65, 0.65)]
    if plate:
        pieces.append(box((plate[0], 0.01, plate[1]), 6, (0, plate[2], 0)))
    v, f, offset = [], [], 0
    for points, faces in pieces:
        v.append(points)
        f.append(faces + offset)
        offset += len(points)
    return np.concatenate(v), np.concatenate(f)


class UndersideTests(unittest.TestCase):
    def test_the_floor_is_pressed_flat_and_the_rest_stays(self):
        from app.lowpoly.build import flatten_underside

        v, f = box((4.0, 1.0, 1.8), 5, (0, 0.8, 0))
        keep = v[f].mean(1)[:, 2] >= 0
        used, faces = np.unique(f[keep], return_inverse=True)
        v, f = v[used], faces.reshape(-1, 3)
        floor = np.isclose(v[:, 1], 0.3) & (np.abs(v[:, 0]) < 1.5) & (v[:, 2] < 0.6)
        bumpy = v.copy()
        bumpy[floor, 1] += np.random.default_rng(1).uniform(-0.03, 0.03, int(floor.sum()))
        out, count = flatten_underside(bumpy, f)
        self.assertGreater(count, 0)
        self.assertLess(np.ptp(out[floor, 1]), 1e-9)
        np.testing.assert_array_equal(out[:, [0, 2]], bumpy[:, [0, 2]])
        np.testing.assert_array_equal(out[bumpy[:, 1] > 0.6], bumpy[bumpy[:, 1] > 0.6])


class PlateTests(unittest.TestCase):
    def test_a_plate_under_the_car_is_removed(self):
        _, bare = car_on_plate()
        for plate in ((1.4, 1.8, 0.03), (0.8, 1.9, 0.016)):  # sticking out at the sides, and hidden under the car
            v, f = car_on_plate(plate)
            out_v, out_f, removed = clean.without_plate(v, f)
            self.assertGreater(removed, 0, plate)
            self.assertAlmostEqual(np.ptp(out_v[:, 0]), 1.0, places=6)   # the mirrors, not the plate, are widest
            self.assertAlmostEqual(out_v[:, 1].min(), 0.0, places=6)     # the tyres still reach the ground
            self.assertAlmostEqual(out_v[:, 1].max(), 0.5, places=6)
            self.assertGreater(len(out_f), 0.9 * len(bare))

    def test_a_car_without_a_plate_is_left_alone(self):
        v, f = car_on_plate()
        self.assertIsNone(clean.plate_levels(v, f))
        self.assertEqual(clean.without_plate(v, f)[2], 0)


class SettingsTests(unittest.TestCase):
    def test_build_settings_table(self):
        values = params.defaults(config.DEFAULTS["profile"])
        self.assertEqual(set(values), set(params.BY_NAME))
        self.assertEqual(params.check(values), values)
        self.assertEqual((values["smooth_strength"], values["panel_strength"]), (0.1, 0))  # a light denoise by default
        self.assertEqual(params.check({"target": "1200.4"}), {"target": 1200})
        for bad in ({"nope": 1}, {"target": 5}, {"crease_deg": float("nan")}, {"min_quality": "x"}):
            with self.assertRaises(ValueError):
                params.check(bad)

    def test_shape_variation_stays_in_range(self):
        base = {"seed": 1, "steps": 50, "guidance": 5.0, "octree": 384, "decoder": "flashvdm"}
        for n in range(50):
            out, record = variation.vary_shape(base, 8, 1.0, random.Random(n))
            self.assertTrue(42 <= out["steps"] <= 58 and 4.0 <= out["guidance"] <= 6.0)
            self.assertEqual((out["octree"], out["decoder"], record["base"]["seed"]), (384, "flashvdm", 1))
        same, _ = variation.vary_shape(base, 0, 0.0, random.Random(0))
        self.assertEqual((same["steps"], same["guidance"]), (50, 5.0))

    def test_build_variation_is_repeatable_and_leaves_budget_and_off_settings(self):
        values = params.defaults(config.DEFAULTS["profile"])
        first, record = variation.vary_build(values, 0.2, seed=5)
        self.assertEqual(variation.vary_build(values, 0.2, seed=5)[0], first)
        self.assertTrue(record["changed"])
        self.assertEqual(params.check(first), first)
        for name in ("target", "limit", "wheel_segments", "panel_strength"):
            self.assertEqual(first[name], values[name], name)


class EventTests(unittest.TestCase):
    def test_hub_tasks_and_lines(self):
        hub = events.Hub()
        hub.update("a", "Task A", "working", 1.7)
        hub.line("one\ntwo")
        shot = hub.snapshot()
        self.assertEqual((shot["tasks"][0]["fraction"], shot["lines"]), (1.0, ["one", "two"]))
        self.assertEqual(hub.snapshot(shot["line"])["lines"], [])
        for n in range(80):
            hub.line(f"line {n}")
        self.assertEqual(len(hub.snapshot()["lines"]), events.MAX_LINES)
        hub.finish("a", "done")
        self.assertEqual(hub.snapshot()["tasks"][0]["state"], "done")
        with mock.patch("app.events.time.time", return_value=time.time() + 60):
            self.assertEqual(hub.snapshot()["tasks"], [])

    def test_progress_lines_of_the_pipeline(self):
        stage, percent, text = jobs.parse_progress("Diffusion Sampling:  46%|####      | 23/50 [00:10<00:12]")
        self.assertEqual((stage, percent, text), ("diffusion", 46, "Diffusion step 23/50"))
        text = jobs.parse_progress("FlashVDM Volume Decoding:  30%|###       | 12/40 [00:01<00:02]")[2]
        self.assertEqual(text, "Decoding volume (FlashVDM, coarse level) chunk 12/40")
        self.assertIn("standard", jobs.parse_progress("Volume Decoding: 50%|#| 200/400 [x]")[2])
        self.assertIsNone(jobs.parse_progress("loading weights"))

    @unittest.skipUnless((config.ROOT / "repo" / "hy3dshape").exists(), "the model repository is not installed")
    def test_decoder_is_switched_on_the_vae(self):
        vae = mock.Mock()
        # importing the model library must not touch the user's own caches
        keep = mock.patch.dict(os.environ, config.cache_env())
        keep.start()
        self.addCleanup(keep.stop)
        shape.set_decoder(vae, "flashvdm")
        self.assertTrue(vae.enable_flashvdm_decoder.call_args.kwargs["enabled"])
        self.assertEqual(vae.enable_flashvdm_decoder.call_args.kwargs["mc_algo"], "mc")
        shape.set_decoder(vae, "standard")
        self.assertFalse(vae.enable_flashvdm_decoder.call_args.kwargs["enabled"])
        processor = vae.geo_decoder.set_cross_attention_processor.call_args.args[0]
        self.assertNotIsInstance(processor, type)  # an instance, not the class


class SmoothingTests(unittest.TestCase):
    def noisy_sheet(self):
        rng = np.random.default_rng(1)
        v, f = grid(31, 16, lambda x, z: np.ones_like(x))
        v[:, 1] += rng.normal(0, 0.004, len(v))
        return v, f, np.zeros(len(f), np.int64)

    def check(self, before, after, f, labels):
        pinned = smooth.pinned_vertices(before, f, labels, plane_is_open=True)
        np.testing.assert_allclose(after[pinned], before[pinned])
        np.testing.assert_array_equal(after[before[:, 2] == 0, 2], 0.0)
        self.assertGreaterEqual(after[:, 2].min(), 0.0)
        self.assertLess(after[~pinned, 1].std(), 0.6 * before[~pinned, 1].std())

    def test_denoise_keeps_openings_and_the_mirror_plane(self):
        v, f, labels = self.noisy_sheet()
        np.testing.assert_array_equal(smooth.denoise(v, f, labels, strength=0), v)
        self.check(v, smooth.denoise(v, f, labels, iterations=5, angle_deg=40, strength=1), f, labels)

    def test_panels_are_pulled_flat(self):
        v, f, labels = self.noisy_sheet()
        np.testing.assert_array_equal(smooth.flatten_panels(v, f, labels, strength=0)[0], v)
        after, panels = smooth.flatten_panels(v, f, labels, angle_deg=25, strength=1)
        self.assertTrue(panels)
        self.check(v, after, f, labels)

    def test_label_borders_do_not_move(self):
        v, f, _ = self.noisy_sheet()
        labels = (v[f].mean(1)[:, 0] > 0).astype(np.int64)
        pinned = smooth.pinned_vertices(v, f, labels, plane_is_open=True)
        after = smooth.denoise(v, f, labels, strength=1)
        np.testing.assert_allclose(after[pinned], v[pinned])


class MeasureTests(unittest.TestCase):
    def test_loose_slivers_are_removed_from_a_shape_mesh(self):
        body = trimesh.creation.box(extents=(1.0, 0.7, 2.0))
        v, f = np.asarray(body.vertices), np.asarray(body.faces)
        # what the FlashVDM decoder leaves behind: many separate triangles of no area, far outnumbering the body
        junk = np.repeat(np.random.default_rng(1).uniform(-1, 1, (200, 1, 3)), 3, axis=1).reshape(-1, 3)
        junk_faces = np.arange(len(junk)).reshape(-1, 3) + len(v)
        clean_v, clean_f, removed = clean.main_parts(np.concatenate((v, junk)), np.concatenate((f, junk_faces)))
        self.assertEqual((removed, len(clean_f)), (200, len(f)))
        np.testing.assert_allclose(np.ptp(clean_v, axis=0), (1.0, 0.7, 2.0))
        self.assertEqual(clean.main_parts(v, f)[2], 0)

    def test_orientation_is_found_from_the_camera_or_the_shape(self):
        # a car lying along x with the low hood at -x, like the mesh that came out sideways
        v = np.array([(x, y, z) for x, y in ((-1, 0), (-1, .4), (1, 0), (1, .8)) for z in (-.5, .5)], float)
        # photographed from the front (-x) and the car's left, which is +z here
        found = align.orientation(v, {"yaw": 316.0, "pitch": 4.0})
        self.assertEqual((found["turn"], found["side"]), (90, -1))
        np.testing.assert_allclose(align.to_game(np.array(((-1.0, 0, 0),)), turn=90), [(1, 0, 0)], atol=1e-12)
        self.assertEqual(align.orientation(v)["turn"], 90)                  # no camera: the lower end
        self.assertEqual(align.orientation(v * (-1, 1, 1))["turn"], 270)
        along_z = v[:, [2, 1, 0]]
        self.assertEqual(align.orientation(along_z)["turn"], 180)
        self.assertEqual(align.orientation(along_z * (1, 1, -1))["turn"], 0)

    def test_poor_fits_of_the_earlier_search_are_queued_again(self):
        rows = [{"id": 1, "camera": {"iou": 0.6}}, {"id": 2, "camera": {"iou": 0.97}},
                {"id": 3, "camera": {"iou": 0.6, "passes": 2}}]
        scorer = scoring.Scorer(mock.Mock(query=lambda sql: rows), None, Path("."), None)
        with mock.patch.object(scorer, "later") as later, mock.patch("app.scoring.logs.event"):
            self.assertEqual(scorer.refresh_poor(), [1])
        later.assert_called_once_with(1)

    def test_tyres_are_found_and_cut_off_where_they_are_set(self):
        # half a car: a tread ring per axle (outward normals) and a flat floor plate above them
        rings = []
        for x, radius in ((1.2, 0.35), (-1.1, 0.30)):
            ring = trimesh.creation.cylinder(radius=radius, height=0.2, sections=64)
            ring.apply_translation((x, radius, 0.7))
            rings.append(ring)
        plate = trimesh.creation.box(extents=(4.0, 0.05, 0.1))
        plate.apply_translation((0, 0.9, 0.2))
        mesh = trimesh.util.concatenate(rings + [plate])
        v, f = np.asarray(mesh.vertices), np.asarray(mesh.faces)
        guess = {"front_x": 1.1, "rear_x": -1.2, "radius": 0.31, "width": 0.2, "z": 0.7}
        found = align.complete(align.find_wheels(v, f, guess))
        np.testing.assert_allclose((found["front_x"], found["front_y"], found["radius"]), (1.2, 0.35, 0.35), atol=0.025)
        np.testing.assert_allclose((found["rear_x"], found["rear_y"], found["rear_radius"]), (-1.1, 0.30, 0.30),
                                   atol=0.025)
        left_v, left_f = align.cut_wheels(v, f, found)
        self.assertTrue((left_v[left_f].mean(1)[:, 1] > 0.85).all())            # only the plate is left
        raised = {**found, "front_y": 1.2, "rear_y": 1.2}                       # cut set too high: tyres stay
        self.assertGreater(len(align.cut_wheels(v, f, raised)[1]), len(plate.faces))
        old = {"front_x": 1.2, "rear_x": -1.1, "radius": 0.3, "width": 0.2, "z": 0.7}
        self.assertEqual((align.complete(old)["rear_y"], align.complete(old)["cut_scale"]), (0.3, align.CUT_SCALE))

    def test_mesh_can_be_turned_a_quarter(self):
        v = np.array(((0.0, 0.0, 2.0), (-1.0, 0.0, 0.0)))   # nose along +z, one point on the car's right
        np.testing.assert_allclose(align.to_game(v), ((2, 0, 0), (0, 0, 1)))
        np.testing.assert_allclose(align.to_game(v, turn=90)[1], (1, 0, 0))     # the right goes to the front
        np.testing.assert_allclose(align.to_game(v, turn=180), align.to_game(v, front_flip=True))
        np.testing.assert_allclose(align.to_game(v, turn=360), align.to_game(v))

    def test_point_triangle(self):
        a, b, c = (np.array([x] * 3, float) for x in ((0, 0, 0), (1, 0, 0), (0, 1, 0)))
        points = np.array(((0.2, 0.2, 0.5), (2, 0, 0), (-1, -1, 0)), float)
        np.testing.assert_allclose(error.point_triangle(points, a, b, c), (0.5, 1.0, np.sqrt(2)))

    def test_error_between_meshes(self):
        v, f = box((2.0, 1.0, 1.0), 2)
        same = error.compare(v, f, v, f, samples=3000)[0]
        self.assertLess(same["max_mm"], 0.01)
        report, corners, values = error.compare(v, f, v + (0, 0.02, 0), f, samples=3000)
        self.assertAlmostEqual(report["max_mm"], 20.0, delta=0.5)
        self.assertEqual(corners.shape[:2], values.shape)
        np.testing.assert_allclose(error.colours(np.array((0.0, 1.0)), 10)[[0, 1]], (error.STOPS[0], error.STOPS[-1]))

    def test_creases_of_a_box(self):
        v, f = box((2.0, 1.0, 1.0), 4, at=(0, 0.5, 0))
        points = np.array(creases.edge_points(v, f, "side", (-1.2, -0.2, 1.2, 1.2), 0.01))
        self.assertTrue(len(points))
        for corner in ((-1, 0), (1, 1)):
            self.assertLess(np.linalg.norm(points - corner, axis=1).min(), 0.03)
        self.assertGreater(np.linalg.norm(points - (0, 0.5), axis=1).min(), 0.3)  # nothing inside a flat face

    def test_weights_move_the_triangle_budget(self):
        v, f = grid(41, 21, lambda x, z: 0.1 * np.sin(6 * x) * np.cos(6 * z))
        weights = np.where(v[:, 0] > 0, 8.0, 1 / 8.0)
        simplifier = Simplifier(v, f, weights=weights)
        simplifier.run(400)
        out = simplifier.indexed()[0]
        self.assertGreater((out[:, 0] > 0.05).sum(), 2 * (out[:, 0] < -0.05).sum())

    def test_shape_limits_are_kept(self):
        v, f = grid(41, 21, lambda x, z: np.zeros_like(x))   # 5 cm cells

        def longest_and_sharpest(max_edge=0.0, min_angle=0.0):
            simplifier = Simplifier(v, f, max_edge=max_edge, min_angle=min_angle)
            simplifier.run(20)
            t = simplifier.triangles()
            sides = np.linalg.norm(t - np.roll(t, 1, axis=1), axis=2)
            a, b, c = np.sort(sides, axis=1).T
            return sides.max(), np.degrees(np.arccos(np.clip((b * b + c * c - a * a) / (2 * b * c), -1, 1))).min(), len(t)

        free = longest_and_sharpest()
        self.assertLessEqual(longest_and_sharpest(max_edge=0.3)[0], 0.3 + 1e-9)
        self.assertGreater(longest_and_sharpest(max_edge=0.3)[2], free[2])
        self.assertGreaterEqual(longest_and_sharpest(min_angle=20)[1], 20 - 1e-6)


def stepped_body():
    """Not symmetric front to back, so that a camera fit has one answer."""
    low_v, low_f = box((2.0, 0.5, 0.9), 3, at=(0, 0.25, 0))
    top_v, top_f = box((0.8, 0.4, 0.9), 3, at=(-0.4, 0.7, 0))
    return np.concatenate((low_v, top_v)), np.concatenate((low_f, top_f + len(low_v)))


def known_camera(v, size):
    centre, radius = camera.frame(v)
    start = (np.radians(35), np.radians(18), 0.0, np.log(6.0), 0.0, 0.5, 0.5)
    wanted = np.zeros((size[1], size[0]), bool)
    wanted[60:240, 60:340] = True
    values = camera.match_box(v, start, centre, radius, wanted)
    return {"params": values.tolist(), "centre": centre.tolist(), "radius": radius,
            "width": size[0], "height": size[1]}


class PhotoTests(unittest.TestCase):
    def test_a_camera_set_by_hand_is_measured_and_refined(self):
        v, f = stepped_body()
        truth = known_camera(v, (400, 300))
        alpha = camera.silhouette(v, f, truth["params"], np.array(truth["centre"]), truth["radius"], (400, 300))
        alpha = alpha.astype(np.uint8) * 255
        self.assertGreater(camera.describe(v, f, alpha, truth["params"])["iou"], 0.97)
        rough = np.array(truth["params"]) + (0.12, 0.06, 0.03, 0.2, 0.05, 0.02, -0.02)
        before = camera.describe(v, f, alpha, rough)["iou"]
        better = camera.refine(v, f, alpha, rough)
        self.assertGreater(better["iou"], max(before, 0.93))
        self.assertEqual(camera.clip((0, 9, 0, -9, 0, 0, 0))[1], camera.LIMITS[1][1])

    def test_camera_fit_finds_the_silhouette(self):
        v, f = stepped_body()
        truth = known_camera(v, (400, 300))
        alpha = camera.silhouette(v, f, truth["params"], np.array(truth["centre"]), truth["radius"], (400, 300))
        found = camera.fit(v, f, alpha.astype(np.uint8) * 255)
        self.assertGreater(found["iou"], 0.93)
        drawn = camera.silhouette(v, f, found["params"], np.array(found["centre"]), found["radius"], (400, 300))
        self.assertGreater(camera.iou(drawn, alpha), 0.93)
        with self.assertRaises(ValueError):
            camera.fit(v, f, np.zeros((10, 10), np.uint8))

    def test_colours_are_taken_from_paint_roof_and_lower_band(self):
        v, f = stepped_body()
        view = known_camera(v, (400, 300))
        index = photocolour.visible_faces(v, f, view, (400, 300))
        height, upward = photocolour.region_of_faces(v, f)
        per_face = np.tile(np.array((200, 30, 30), np.uint8), (len(f), 1))
        per_face[(upward > 0.6) & (height > 0.8)] = (235, 235, 235)
        per_face[height < 0.28] = (25, 25, 25)
        photo = per_face[np.maximum(index, 0)]
        alpha = np.where(index >= 0, 255, 0).astype(np.uint8)
        found = photocolour.detect(v, f, np.full(len(f), specs.PAINT), v, view, photo, alpha)
        self.assertEqual((found["paint"], found["roof"], found["trim"]), ("#c81e1e", "#ebebeb", "#191919"))

    def test_wheel_residual_and_ranking(self):
        angle = np.linspace(0, 2 * np.pi, 720)
        circle = lambda axle: np.column_stack((axle + 0.3 * np.cos(angle), 0.3 + 0.3 * np.sin(angle),
                                               np.full(720, 0.7)))
        wheels = {"front_x": 1.3, "rear_x": -1.3, "radius": 0.3, "width": 0.2, "z": 0.7}
        round_wheels = score.wheel_residual(np.concatenate((circle(1.3), circle(-1.3))), wheels)
        missing = score.wheel_residual(np.array(((0.0, 1.0, 0.7),)), wheels)
        self.assertLess(round_wheels, 15)
        self.assertGreater(missing, 10 * round_wheels)
        self.assertGreater(score.total(0.95, 2, 5), score.total(0.95, 20, 5))

        job = lambda number, state, total=None: {"id": number, "state": state, "photo_id": 1,
                                                 "score": None if total is None else {"total": total}}
        order = scoring.ranked([job(1, "succeeded", 80), job(2, "failed"), job(3, "succeeded", 90),
                                job(4, "succeeded"), job(5, "queued")])
        self.assertEqual([j["id"] for j in order], [5, 3, 1, 4, 2])
        self.assertEqual([j["best"] for j in order], [False, True, False, False, False])


class PreloadTests(AppCase):
    def tearDown(self):
        os.environ.pop("VB_FAKE_LOAD", None)
        super().tearDown()

    def state(self, wanted, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            model = self.client.get("/api/events", params={"once": 1}).json()["model"]
            if model["state"] == wanted:
                return model
            time.sleep(0.1)
        self.fail(f"model stayed {model}")

    def test_loaded_at_start_kept_between_jobs_and_replaced_when_it_dies(self):
        self.state("ready")
        first = self.app.state.manager.worker.pid
        job = self.wait(self.queue(self.cutout_id())["id"])
        self.assertEqual(job["state"], "succeeded", job["log_tail"])
        self.assertEqual(self.app.state.manager.worker.pid, first)
        psutil.Process(first).kill()
        end = time.time() + 60
        while time.time() < end:
            worker = self.app.state.manager.worker
            if worker and worker.pid != first and worker.ready:
                break
            time.sleep(0.1)
        self.assertNotEqual(self.app.state.manager.worker.pid, first)
        self.state("ready")

    def test_load_failure_is_reported_and_fails_the_job(self):
        self.close()
        os.environ["VB_FAKE_LOAD"] = "fail"
        self.open()
        self.assertIn("weights are missing", self.state("failed")["text"])
        job = self.wait(self.queue(self.cutout_id())["id"])
        self.assertEqual((job["state"], job["error_class"], job["attempts"]), ("failed", "environment", 1))
        self.assertEqual(self.client.get("/api/health").status_code, 200)


class FeatureApiTests(AppCase):
    def send(self, method, path, body=None, status=200):
        response = self.client.request(method, path, json=body, headers=HEADERS)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_variation_and_decoder_of_a_shape_job(self):
        first = self.queue(self.cutout_id(), decoder="flashvdm", guidance=6.5)["id"]
        self.wait(first)
        made = self.send("POST", f"/api/jobs/{first}/vary", {"steps_range": 4, "guidance_range": 0.5})
        job = self.wait(made["id"])
        record = self.client.get(f"/api/jobs/{made['id']}/manifest.json").json()
        self.assertEqual((job["state"], record["decoder"]), ("succeeded", "flashvdm"))
        self.assertEqual(record["parameters"]["variation"]["of_job"], first)
        self.assertTrue(6.0 <= record["parameters"]["guidance"] <= 7.0)
        self.send("POST", f"/api/jobs/{first}/vary", {"steps_range": 99}, status=422)
        self.send("POST", "/api/jobs", {"cutout_id": 1, "decoder": "turbo"}, status=422)

    def test_score_and_events(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id)
        scored = self.send("POST", f"/api/jobs/{job_id}/score", {})
        self.assertGreater(scored["score"]["iou"], 0.5)
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/overlay.jpg").content[:2], b"\xff\xd8")
        snapshot = self.client.get("/api/events", params={"once": 1}).json()
        self.assertTrue(any("Camera fit" in line for line in snapshot["lines"]) or snapshot["lines"])
        self.assertIn(f"job-{job_id}-score", [t["key"] for t in snapshot["tasks"]])

    def test_sliders_brush_creases_variation_and_heat_map(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id)
        dims = {"length": 4.0, "width": 1.6, "height": 1.4, "wheel_radius": 0.3, "wheel_width": 0.2}
        model_id = self.send("POST", "/api/models", {"job_id": job_id, "dims": dims})["id"]
        url = f"/api/models/{model_id}"

        turned = self.send("PUT", url + "/align", {"turn": 90})
        self.assertEqual(turned["align"]["turn"], 90)
        self.send("PUT", url + "/align", {"turn": 45}, status=422)
        self.send("PUT", url + "/align", {"turn": 0})

        saved = self.send("PUT", url + "/settings", {"build": {"target": 2000, "smooth_strength": 0.5,
                                                              "panel_strength": 0.5},
                                                    "colours": {"roof": "#101010"}})
        self.assertEqual((saved["build_values"]["target"], saved["colours"]["roof"]), (2000, "#101010"))
        self.send("PUT", url + "/settings", {"build": {"target": 1}}, status=422)
        self.assertEqual(len(saved["build_params"]), len(params.PARAMS))

        paint = self.client.get(url + "/paintmesh").json()
        count = len(paint["vertices"]) // 3
        weights = [1 if paint["vertices"][3 * i] > 0 else -1 for i in range(count)]
        answer = self.send("PUT", url + "/weights", {"half": paint["half"], "weights": weights})
        self.assertEqual(answer["more"] + answer["less"], count)
        self.send("PUT", url + "/weights", {"half": "old", "weights": weights}, status=409)
        self.send("PUT", url + "/weights", {"half": paint["half"], "weights": [1]}, status=422)

        for view in ("side", "front", "rear"):
            self.assertTrue(self.client.get(f"{url}/edges/{view}").json(), view)

        plain = self.send("POST", url + "/build", {})
        mapped = self.send("GET", url + "/errormap")
        self.assertEqual((len(mapped["mm"]), mapped["half"]), (count, paint["half"]))
        self.assertTrue(any(mm < 0 for mm in mapped["mm"]) and any(mm >= 0 for mm in mapped["mm"]))
        self.assertGreater(plain["report"]["painted_vertices"], 0)
        self.assertIn("mean_mm", plain["report"]["error"])
        other = self.send("POST", url + "/build", {"variation": {"amount": 0.2, "seed": 3}})
        self.assertEqual(other["options"]["variation"]["seed"], 3)
        self.assertTrue(other["options"]["variation"]["changed"])
        self.assertEqual(self.client.get(f"/api/builds/{plain['id']}/heat.glb").content[:4], b"glTF")
        model = self.client.get(url).json()
        self.assertEqual(len(model["builds"]), 2)
        self.assertEqual(model["build_values"]["target"], 2000)  # a variation does not change the sliders
        reset = self.send("PUT", url + "/settings", {"reset_build": True})
        self.assertEqual(reset["build_values"], reset["build_defaults"])

    def test_what_the_newest_build_does_not_include(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id)
        dims = {"length": 4.0, "width": 1.6, "height": 1.4, "wheel_radius": 0.3, "wheel_width": 0.2}
        url = f"/api/models/{self.send('POST', '/api/models', {'job_id': job_id, 'dims': dims})['id']}"
        changes = lambda: self.send("GET", url + "/changes")["changes"]
        self.assertEqual(changes(), [])  # never built: nothing to rebuild
        self.send("POST", url + "/build", {})
        self.assertEqual(changes(), [])
        self.send("POST", url + "/build", {"variation": {"amount": 0.2, "seed": 3}})
        self.assertEqual(changes(), [])  # a variation's own values are not a change of the sliders

        window = {"kind": "window", "view": "side", "points": [[-0.3, 0.9], [0.3, 0.9], [0.2, 1.2]]}
        self.send("PUT", url + "/spec", {"schema": 1, "shapes": [window]})
        paint = self.client.get(url + "/paintmesh").json()
        count = len(paint["vertices"]) // 3
        self.send("PUT", url + "/weights", {"half": paint["half"], "weights": [1] * count})
        self.send("PUT", url + "/settings", {"build": {"target": 2000}, "colours": {"paint": "#102030"}})
        wheels = self.send("GET", url)["wheels"]
        saved = self.send("PUT", url + "/wheels", {"cut_depth": wheels["cut_depth"] + 0.01})
        self.assertEqual(saved["changes"], ["wheels", "parts", "painted detail", "build settings", "colours"])
        self.send("POST", url + "/build", {})
        self.assertEqual(changes(), [])
        self.send("PUT", url + "/weights", {"half": paint["half"], "weights": [0] * count})
        self.assertEqual(changes(), ["painted detail"])
        self.send("POST", url + "/build", {})
        self.assertEqual(changes(), [])
        self.send("PUT", url + "/align", {"turn": 90})
        self.assertIn("size or orientation", changes())


class DeleteTests(AppCase):
    def finished_job(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.assertEqual(self.wait(job_id)["state"], "succeeded")
        return self.app.state.db.get("job", job_id)

    def test_deleting_a_mesh_removes_what_only_it_used(self):
        db, store = self.app.state.db, self.app.state.store
        job = self.finished_job()
        mesh = store.path(job["output_sha256"], "glb")
        twin = db.insert("job", vehicle_id=job["vehicle_id"], photo_id=job["photo_id"], cutout_id=job["cutout_id"],
                         params=job["params"], state="succeeded", output_sha256=job["output_sha256"])
        model_id = db.insert("model", vehicle_id=job["vehicle_id"], job_id=job["id"], align={})
        built = store.put_bytes(b"a build", "glb")
        picture_sha = store.put_bytes(b"its picture", "jpg")
        build_id = db.insert("build", model_id=model_id, options={}, report={}, output_sha256=built,
                             preview_sha256=picture_sha, manifest={})
        folder = Path(db.path).parent / "models" / str(model_id)
        folder.mkdir(parents=True)
        (folder / "half.npz").write_bytes(b"x")

        self.assertEqual(self.client.delete(f"/api/jobs/{job['id']}").status_code, 200)
        self.assertIsNone(db.get("job", job["id"]))
        self.assertIsNone(db.get("model", model_id))
        self.assertIsNone(db.get("build", build_id))
        self.assertFalse(folder.exists() or store.path(built, "glb").exists())
        self.assertTrue(mesh.exists())                      # the other job still points to the same mesh
        self.assertEqual(self.client.delete(f"/api/jobs/{twin}").status_code, 200)
        self.assertFalse(mesh.exists())
        self.assertEqual(self.client.delete(f"/api/jobs/{twin}").status_code, 404)

    def test_cutout_photo_and_vehicle(self):
        db, store = self.app.state.db, self.app.state.store
        job = self.finished_job()
        photo, cutout = db.get("photo", job["photo_id"]), db.get("cutout", job["cutout_id"])
        image = store.path(cutout["sha256"], "png")
        self.client.delete(f"/api/photos/{photo['id']}/cutouts")
        self.assertTrue(image.exists())                     # a mesh was made from it: only hidden
        shown = self.client.get(f"/api/vehicles/{job['vehicle_id']}").json()
        self.assertEqual(shown["photos"][0]["cutouts"], [])
        self.client.delete(f"/api/photos/{photo['id']}")    # hidden too, for the same reason
        self.assertIsNotNone(db.get("job", job["id"]))
        self.assertEqual(self.client.get(f"/api/vehicles/{job['vehicle_id']}").json()["photos"], [])
        self.assertEqual(self.client.delete(f"/api/vehicles/{job['vehicle_id']}").status_code, 200)
        for table in ("vehicle", "photo", "cutout", "job", "model", "build"):
            self.assertEqual(db.query(f"SELECT * FROM {table}"), [], table)
        self.assertEqual([p for p in store.root.rglob("*") if p.is_file()], [])

    def test_waiting_jobs_are_not_deleted(self):
        self.close()
        self.open(start_worker=False)
        job_id = self.queue(self.cutout_id())["id"]
        job = self.app.state.db.get("job", job_id)
        for path in (f"/api/jobs/{job_id}", f"/api/vehicles/{job['vehicle_id']}",
                     f"/api/photos/{job['photo_id']}?with_meshes=true"):
            self.assertEqual(self.client.delete(path).status_code, 409, path)
        self.assertIsNotNone(self.app.state.db.get("job", job_id))


if __name__ == "__main__":
    unittest.main()
