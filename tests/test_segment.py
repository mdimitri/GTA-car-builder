"""Matching segmented pieces to parts, parts made of several elements, and borrowing the graphics card.

The segmentation network itself is not run here: its pieces are made up.
"""
import unittest
from unittest import mock

import numpy as np
import trimesh

from tests.test_app import HEADERS, AppCase  # sets VB_LOG_DIR before the app is imported
from tests.test_parts import car_half, views_of

from app import models_api
from app.lowpoly import align, build, detect, match, partseg, spec as specs


def shape(kind, view, u0, v0, u1, v1, **extra):
    return {"kind": kind, "view": view, "points": detect.rect(u0, v0, u1, v1), **extra}


def proposal(kind, view, u0, v0, u1, v1, source="typical"):
    return shape(kind, view, u0, v0, u1, v1, source=source, confidence=0.3)


class MatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        half = car_half(extras=False)
        v, f = align.mirrored(*half)
        mesh = trimesh.Trimesh(v, f, process=False)
        points, face = trimesh.sample.sample_surface(mesh, 60000, seed=1)
        cls.points = np.asarray(points)
        cls.normals = np.asarray(mesh.face_normals[face])
        cls.views = views_of(*half)

    def piece(self, z0, z1, y0, y1):
        """The points of the front face inside a rectangle."""
        p = self.points
        return (p[:, 0] > 1.98) & (p[:, 2] >= z0) & (p[:, 2] <= z1) & (p[:, 1] >= y0) & (p[:, 1] <= y1)

    def run_match(self, parts, pieces, **tuning):
        found, summary = match.match(parts, self.views, self.points, self.normals, np.array(pieces), log=lambda t: None,
                                     tuning=tuning)
        specs.validate({"schema": 1, "shapes": found})
        return found, summary

    def test_a_part_takes_the_outline_of_the_piece_that_covers_it(self):
        lamp = self.piece(0.40, 0.70, 0.50, 0.66)
        body = np.ones(len(self.points), bool)
        found, summary = self.run_match([proposal("lamp", "front", 0.44, 0.52, 0.76, 0.70)], [body, lamp])
        self.assertEqual((summary["matched"], summary["of"]), (1, 1))
        self.assertEqual([s["source"] for s in found], ["segment"])
        corners = np.array(found[0]["points"])
        np.testing.assert_allclose((*corners.min(0), *corners.max(0)), (0.40, 0.50, 0.70, 0.66), atol=0.03)

    def test_the_knobs_change_what_is_caught(self):
        proposals = [proposal("lamp", "front", 0.44, 0.52, 0.76, 0.70)]
        pieces = [self.piece(0.40, 0.70, 0.50, 0.66)]
        loose = [proposal("lamp", "front", 0.49, 0.52, 0.81, 0.70)]  # only partly over the piece
        self.assertEqual(self.run_match(loose, pieces, strictness=0.5)[1]["matched"], 1)
        self.assertEqual(self.run_match(loose, pieces, strictness=1.6)[1]["matched"], 0)

        def width(found):
            return np.ptp(np.array(found[0]["points"])[:, 0])

        plain, _ = self.run_match(proposals, pieces)
        wider, _ = self.run_match(proposals, pieces, grow_mm=40)
        self.assertEqual(wider[0]["source"], "segment")
        self.assertGreater(width(wider), width(plain) + 0.04)

    def test_a_piece_on_the_left_half_counts_too(self):
        found, _ = self.run_match([proposal("lamp", "front", 0.42, 0.50, 0.72, 0.68)],
                                  [self.piece(-0.70, -0.40, 0.50, 0.66)])
        self.assertEqual(found[0]["source"], "segment")
        self.assertGreater(min(u for u, _ in found[0]["points"]), 0.3)

    def test_a_lamp_of_two_pieces_becomes_two_elements_of_one_part(self):
        parts = [proposal("lamp", "front", 0.30, 0.50, 0.70, 0.66)]
        found, _ = self.run_match(parts, [self.piece(0.30, 0.45, 0.50, 0.66), self.piece(0.53, 0.70, 0.50, 0.66)])
        self.assertEqual([s["kind"] for s in found], ["lamp", "lamp"])
        self.assertEqual({s.get("group") for s in found}, {1})

    def test_what_nothing_agrees_with_stays_where_the_finder_put_it(self):
        parts = [proposal("lamp", "front", 0.40, 0.50, 0.70, 0.66, source="photo"),
                 proposal("door_line", "side", 0.0, 0.3, 0.1, 0.9)]
        found, summary = self.run_match(parts, [np.ones(len(self.points), bool), self.piece(0.0, 0.1, 0.3, 0.4)])
        self.assertEqual(found, parts)
        self.assertEqual((summary["matched"], summary["of"]), (0, 1))
        self.assertEqual(self.run_match(parts, np.zeros((0, len(self.points)), bool))[0], parts)

    def test_pieces_worth_keeping(self):
        masks = np.zeros((5, 1000), bool)
        masks[0, :900] = True      # most of the car
        masks[1, :10] = True       # tiny
        masks[2, 100:300] = True
        masks[3, 101:300] = True   # near copy of the better one above
        masks[4, 500:600] = True
        self.assertEqual(match.check_tuning({"pieces": "3"})["pieces"], 3)
        self.assertEqual(match.check_tuning(None)["strictness"], 1.0)
        for bad in ({"strictness": 9}, {"nope": 1}, {"grow_mm": "x"}, [1]):
            with self.assertRaises(ValueError):
                match.check_tuning(bad)
        self.assertEqual(sorted(partseg.pieces_from(masks, np.array([0.9, 0.9, 0.8, 0.7, 0.6]))), [2, 4])


class GroupTests(unittest.TestCase):
    def test_inside_a_part_the_later_element_covers(self):
        shapes = [shape("lamp", "front", 0.3, 0.5, 0.7, 0.66, group=1), shape("indicator", "front", 0.6, 0.5, 0.7, 0.66, group=1),
                  shape("trim", "front", 0.4, 0.54, 0.5, 0.62, group=1), shape("trim", "front", 0.3, 0.5, 0.7, 0.66),
                  shape("window", "side", 0, 1.0, 0.5, 1.3)]
        order = specs.paint_order(shapes)
        self.assertEqual(order, [3, 0, 1, 2, 4])  # the lone trim first; the part where its indicator belongs
        clean = specs.validate({"schema": 1, "shapes": shapes})
        self.assertEqual([s.get("group") for s in clean["shapes"]], [1, 1, 1, None, None])
        for bad in (0, 1.5, "1", specs.MAX_GROUP + 1, True):
            with self.assertRaises(ValueError):
                specs.validate({"schema": 1, "shapes": [{**shapes[0], "group": bad}]})

    def test_a_dark_insert_in_a_headlight_is_built(self):
        half_v, half_f = car_half(extras=False)
        half_v = half_v.copy()
        half_v[half_v[:, 2] <= align.SEAM, 2] = 0.0
        shapes = [shape("lamp", "front", 0.25, 0.45, 0.75, 0.70, group=1), shape("trim", "front", 0.4, 0.52, 0.6, 0.62, group=1)]
        v, f = build.cut_shapes(half_v, half_f, shapes)
        labels, untouched = build.paint_faces(v, f, shapes)
        self.assertEqual(untouched, [])
        self.assertTrue((labels == specs.TRIM).any() and (labels == specs.LAMP_FRONT).any())
        loose = [{k: x for k, x in s.items() if k != "group"} for s in shapes]
        self.assertFalse((build.paint_faces(v, f, loose)[0] == specs.TRIM).any())  # without a part the lamp wins

    def test_new_proposals_get_group_numbers_of_their_own(self):
        drawn = [shape("lamp", "front", 0.1, 0.1, 0.2, 0.2, group=1), shape("indicator", "front", 0.2, 0.1, 0.3, 0.2, group=1)]
        new = [proposal("lamp", "rear", 0.1, 0.5, 0.3, 0.6), proposal("lamp", "rear", 0.4, 0.5, 0.6, 0.6)]
        for item in new:
            item["group"] = 1
        merged = detect.merge({"schema": 1, "shapes": drawn}, new)[0]
        self.assertEqual([s["group"] for s in merged["shapes"]], [1, 1, 2, 2])


class SegmentApiTests(AppCase):
    def send(self, method, path, body=None, status=200):
        response = self.client.request(method, path, json=body, headers=HEADERS)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_segmenting_needs_the_install_and_a_build_and_never_loses_the_finder(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id)
        dims = {"length": 4.0, "width": 1.6, "height": 1.4, "wheel_radius": 0.3, "wheel_width": 0.2}
        url = f"/api/models/{self.send('POST', '/api/models', {'job_id': job_id, 'dims': dims})['id']}"
        with mock.patch.object(partseg, "missing", return_value="the weights sonata.pth"):
            answer = self.send("POST", url + "/parts/detect", {"segment": True}, status=422)
            self.assertIn("setup.ps1 -Parts", answer["detail"])
        with mock.patch.object(partseg, "missing", return_value=""):
            self.assertIn("build the model first", self.send("POST", url + "/parts/detect", {"segment": True}, status=422)["detail"])
            self.send("POST", url + "/build", {})
            original, seen = models_api.run_task, []

            def fake(folder, request, **kwargs):
                if request["task"] != "segment":
                    return original(folder, request, **kwargs)
                seen.append(request)
                if len(seen) == 1:
                    raise models_api.TaskError("no graphics card here")
                return {"parts": request["parts"][:2], "matched": 2, "of": 2, "pieces": 5}

            with mock.patch.object(models_api, "run_task", side_effect=fake):
                failed = self.send("POST", url + "/parts/detect", {"segment": True})
                self.assertIsNone(failed["segmented"])
                self.assertIn("no graphics card here", failed["problems"][0])
                self.assertGreater(failed["added"], 3)
                done = self.send("POST", url + "/parts/detect", {"segment": True})
                self.assertEqual((done["segmented"]["matched"], done["added"]), (2, 2))

    def test_the_card_is_borrowed_only_when_no_shape_job_wants_it(self):
        manager = self.client.app.state.manager
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id)
        with manager.borrow_gpu():
            self.assertIsNone(manager.worker)
            queued = self.queue(self.cutout_id())["id"]
            with self.assertRaises(ValueError):
                with manager.borrow_gpu():
                    pass
        self.wait(queued)  # the queue goes on afterwards


if __name__ == "__main__":
    unittest.main()
