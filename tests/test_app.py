"""Tests that need no GPU, no model and no network (the shape engine, rembg and HTTP are faked).

    venv\\Scripts\\python.exe -m unittest discover -s tests -t .
"""
import io
import struct
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

os.environ["VB_LOG_DIR"] = tempfile.mkdtemp(prefix="vb-test-logs-")

from fastapi.testclient import TestClient
from PIL import Image

from app import config, cutout, exporter, logs, previews, sources
from app.lowpoly import align, game, spec as specs
from app.images import BadImage, read_image
from app.server import create_app

HEADERS = {"X-VB": "1"}


def picture(size=(800, 600), colour=(30, 60, 200), fmt="JPEG", exif_rotate=False):
    image = Image.new("RGB", size, "white")
    image.paste(colour, (size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4))
    out = io.BytesIO()
    if exif_rotate:
        exif = Image.Exif()
        exif[274] = 6  # rotate 90 degrees
        image.save(out, fmt, exif=exif)
    else:
        image.save(out, fmt)
    return out.getvalue()


def fake_remover(image, model):
    """Everything that is not white is the subject."""
    rgb = np.array(image.convert("RGB"))
    alpha = np.where(rgb.sum(axis=2) < 700, 255, 0).astype(np.uint8)
    return np.dstack([rgb, alpha])


class FakeResponse:
    def __init__(self, status=200, payload=None, content=b"", headers=None, url=None):
        self.status_code, self.payload, self.content = status, payload, content
        self.headers, self.url = headers or {}, url

    def json(self):
        if self.payload is None:
            raise ValueError("no json")
        return self.payload

    def iter_content(self, size):
        for i in range(0, len(self.content), size):
            yield self.content[i:i + size]


class FakeSession:
    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def get(self, url, params=None, headers=None, timeout=None, stream=False):
        self.calls.append((url, params or {}, headers or {}))
        return self.handler(url, params or {})


def commons_page(pageid, licence, code, author="<a href='x'>Ana &amp; Co</a>"):
    meta = {}
    if licence:
        meta = {"LicenseShortName": {"value": licence}, "License": {"value": code},
                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"}}
    if author:
        meta["Artist"] = {"value": author}
    return {"pageid": pageid, "index": pageid, "title": f"File:Car {pageid}.jpg", "imageinfo": [{
        "url": f"https://upload.example.org/{pageid}.jpg", "thumburl": f"https://upload.example.org/{pageid}_t.jpg",
        "descriptionurl": f"https://commons.example.org/wiki/File:{pageid}", "width": 800, "height": 600,
        "extmetadata": meta}]}


def web(url, params):
    if "commons.wikimedia.org" in url:
        if "titles" in params:
            return FakeResponse(payload={"query": {"pages": [{"imageinfo": [{"thumburl": "https://upload.example.org/big.jpg"}]}]}})
        return FakeResponse(payload={"continue": {}, "query": {"pages": [
            commons_page(1, "CC BY-SA 4.0", "cc-by-sa-4.0"),
            commons_page(2, "CC BY-NC 2.0", "cc-by-nc-2.0"),
            commons_page(3, None, None),
            commons_page(4, "Public domain", "pd", author=None)]}})
    if "openverse" in url:
        return FakeResponse(payload={"page_count": 3, "results": [
            {"id": "abc", "title": "Old car", "url": "https://img.example.org/a.jpg", "license": "by",
             "license_version": "2.0", "creator": "Bo", "foreign_landing_url": "https://example.org/a"},
            {"id": "def", "title": "No", "url": "https://img.example.org/b.jpg", "license": "by-nc"}]})
    return FakeResponse(content=picture(), url=url)


class UnitTests(unittest.TestCase):
    def test_settings_created_validated_and_defaults_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            self.assertEqual(config.load_settings(path), config.DEFAULTS)
            self.assertTrue(path.exists())
        clean, errors = config.validate({"port": 80, "steps": "40", "octree": 300, "vram_cap": 2,
                                         "sources": {"openverse": False}, "contact": "a\nb"})
        self.assertEqual(set(errors), {"port", "octree", "vram_cap", "contact"})
        self.assertEqual((clean["steps"], clean["octree"], clean["sources"]),
                         (40, 384, {"commons": True, "openverse": False}))

    def test_free_licences_only(self):
        for good in ("CC0", "cc0", "Public domain", "pd", "CC BY 4.0", "CC BY-SA 3.0", "cc-by-sa-2.5-mk", "CC BY 2.0"):
            self.assertTrue(sources.is_free(good), good)
        for bad in (None, "", "CC BY-NC 2.0", "CC BY-ND 4.0", "cc-by-nc-sa-4.0", "GFDL", "Fair use", "All rights reserved"):
            self.assertFalse(sources.is_free(bad), bad)

    def test_commons_parsing_keeps_attribution_and_counts_skipped(self):
        client = sources.Client(session=FakeSession(web))
        items, more, skipped = sources.search_commons(client, "sample")
        self.assertEqual([i["key"] for i in items], ["commons:1", "commons:4"])
        self.assertEqual((items[0]["author"], items[0]["licence"], skipped, more), ("Ana & Co", "CC BY-SA 4.0", 2, True))
        self.assertIsNone(items[1]["author"])
        agent = client.session.calls[0][2]["User-Agent"]
        self.assertTrue(agent.startswith("VehicleBuilderLocal/"))
        self.assertNotIn("github", agent)

    def test_openverse_paging_and_filter(self):
        client = sources.Client(session=FakeSession(web))
        items, more, skipped = sources.search_openverse(client, "sample", page=1, token="t")
        url, params, headers = client.session.calls[0]
        self.assertEqual((params["page"], params["license"], headers["Authorization"]), ("2", "cc0,pdm,by,by-sa", "Bearer t"))
        self.assertEqual((items[0]["licence"], len(items), skipped, more), ("CC BY 2.0", 1, 1, True))

    def test_back_off_on_429(self):
        answers = [FakeResponse(429, headers={"Retry-After": "3"}), FakeResponse(429), FakeResponse(payload={"a": 1})]
        waits = []
        client = sources.Client(session=FakeSession(lambda u, p: answers.pop(0)), sleep=waits.append)
        self.assertEqual(client.get_json("https://x.example.org"), {"a": 1})
        self.assertEqual(waits, [3.0, 2.0])
        client = sources.Client(session=FakeSession(lambda u, p: FakeResponse(429)), sleep=waits.append, retries=1)
        with self.assertRaisesRegex(sources.SourceError, "429"):
            client.get_json("https://x.example.org")

    def test_download_refuses_local_addresses(self):
        for url in ("http://example.org/a", "https://127.0.0.1/a", "https://localhost/a", "https://[::1]/a", "file:///c:/x"):
            with self.assertRaises(sources.SourceError):
                sources.check_url(url)

    def test_image_intake(self):
        ext, image, thumb, notes = read_image(picture((400, 300), exif_rotate=True))
        self.assertEqual((ext, image.size), ("jpg", (300, 400)))
        self.assertTrue(notes and thumb)
        for junk in (b"not an image", picture()[:100]):
            with self.assertRaises(BadImage):
                read_image(junk)
        with mock.patch("app.images.MAX_PIXELS", 1000), self.assertRaisesRegex(BadImage, "pixels"):
            read_image(picture())

    def test_cutout_largest_object_holes_and_strokes(self):
        image = Image.new("RGB", (200, 100), "white")
        image.paste((0, 0, 0), (20, 20, 120, 80))
        image.paste((255, 255, 255), (50, 40, 70, 60))   # a see-through window
        image.paste((0, 0, 0), (160, 40, 190, 70))       # a neighbour
        result, notes = cutout.auto_cutout(image, "u2net", fake_remover, fill_holes=True)
        alpha = np.array(result)[..., 3]
        self.assertEqual((alpha[50, 60], alpha[55, 175], alpha[30, 30]), (255, 0, 255))
        self.assertTrue(any("other sizeable" in n for n in notes))
        ops = cutout.check_ops([
            {"mode": "erase", "type": "polygon", "points": [[0, 0], [100, 0], [100, 100], [0, 100]]},
            {"mode": "restore", "type": "brush", "points": [[175, 55]], "radius": 5}])
        edited = np.array(cutout.apply_ops(result, image, ops))
        self.assertEqual((edited[30, 30, 3], edited[55, 175, 3], edited[30, 110, 3]), (0, 255, 255))
        for bad in ([{"mode": "x"}], [{"mode": "erase", "type": "brush", "points": [], "radius": 3}],
                    [{"mode": "erase", "type": "polygon", "points": [[0, 0], [1, 1]]}],
                    [{"mode": "erase", "type": "brush", "points": [[float("nan"), 0]], "radius": 3}]):
            with self.assertRaises(ValueError):
                cutout.check_ops(bad)


class PreviewTests(unittest.TestCase):
    def test_which_steps(self):
        self.assertEqual(sorted(previews.diffusion_steps(50)), [15, 20, 25, 30, 35, 40, 45])
        self.assertEqual(previews.diffusion_steps(5), set())

    def test_growing_volume_matches_the_decoder_order(self):
        octree = 16
        side = octree + 1
        axis = np.linspace(-previews.BOUNDS, previews.BOUNDS, side)
        x, y, z = np.meshgrid(axis, axis, axis, indexing="ij")
        field = (0.7 - np.sqrt(x**2 + y**2 + z**2)).astype(np.float32).ravel()
        with tempfile.TemporaryDirectory() as tmp:
            collector = previews.VolumeCollector(octree, previews.Previews(tmp, 50, lambda text: None))
            for start in range(0, field.size, 700):  # chunks, as the decoder produces them
                where, cx, cy, cz = collector.indices(start, min(700, field.size - start))
                collector.volume[cx, cy, cz] = field[start + where]
            coarse = field.reshape(side, side, side)[::4, ::4, ::4]
            np.testing.assert_array_equal(collector.volume, coarse)
            self.assertEqual(collector.mesh()[:4], b"glTF")

            import torch  # CPU only: the same values must arrive through the decoder hook
            shown = []
            hooked = previews.VolumeCollector(octree, previews.Previews(tmp, 50, shown.append))
            for start in range(0, field.size, 700):
                hooked(None, None, torch.from_numpy(field[start:start + 700])[None, :, None])
            hooked.fetch()
            np.testing.assert_array_equal(hooked.volume, coarse)
            self.assertTrue(shown and hooked.previews.enabled)


class ModelUnitTests(unittest.TestCase):
    def test_spec_validation(self):
        square = [[0, 0], [1, 0], [1, 1], [0, 1]]
        good = {"schema": 1, "shapes": [{"kind": "window", "view": "side", "points": square}]}
        self.assertEqual(specs.validate(good)["shapes"][0]["points"][2], [1.0, 1.0])
        for bad in ([{"kind": "window", "view": "front", "points": square}],
                    [{"kind": "lamp", "view": "side", "points": [[0, 0], [1, 1], [1, 0], [0, 1]]}],
                    [{"kind": "trim", "view": "side", "points": [[0, 0], [1, 1]]}],
                    [{"kind": "trim", "view": "side", "points": [[0, 0], [float("nan"), 1], [1, 0]]}],
                    [{"kind": "roof", "view": "side", "points": square}]):
            with self.assertRaises(ValueError):
                specs.validate({"schema": 1, "shapes": bad})

    def test_half_and_mirror(self):
        import trimesh
        box = trimesh.creation.box(extents=(4.0, 1.4, 1.6)).subdivide().subdivide()
        v, f = align.half_mesh(np.asarray(box.vertices), np.asarray(box.faces), -1)
        self.assertGreaterEqual(v[:, 2].min(), 0.0)
        full_v, full_f = align.mirrored(v, f)
        whole = trimesh.Trimesh(full_v, full_f, process=False)
        self.assertTrue(whole.is_watertight)
        self.assertAlmostEqual(float(whole.volume), 4.0 * 1.4 * 1.6, places=3)

    def test_export_folder_guard_and_credits(self):
        for bad in ("D:/GTA", "D:/GTA/assets", "d:/gta/x", "D:/GTA-car-builder/../GTA"):
            with self.assertRaises(ValueError, msg=bad):
                exporter.check_folder(bad)
            _, errors = config.validate({"export_folder": bad})
            self.assertIn("export_folder", errors)
        exporter.check_folder("D:/GTA-car-builder/data/exports")
        self.assertEqual(exporter.slug("Con"), "con_model")
        with tempfile.TemporaryDirectory() as tmp:
            glb, jpg = Path(tmp, "a.glb"), Path(tmp, "a.jpg")
            glb.write_bytes(b"glTF"), jpg.write_bytes(b"jpg")
            report = {"triangles_total": 10, "extents": [1, 1, 1], "passed": True}
            out = Path(tmp, "out")
            photo = {"author": "Somebody", "licence": "CC BY 4.0", "title": "A photo"}
            exporter.export(out, "My Car!", 1, glb, jpg, report, photo, {"x": 1})
            self.assertTrue((out / "my_car" / "my_car.glb").exists())
            self.assertIn("Somebody", (out / "CREDITS.md").read_text(encoding="utf-8"))
            with self.assertRaises(FileExistsError):
                exporter.export(out, "my car", 2, glb, jpg, report, photo, {})
            exporter.export(out, "my car", 2, glb, jpg, report, {}, {}, replace=True)
            self.assertEqual(len(json.loads((out / "index.json").read_text())["vehicles"]), 1)

    def test_logs_hide_secrets(self):
        logs.hide(["s3cret-value"])
        text = logs.clean("sent s3cret-value; Authorization: Bearer abcdef123 token=zzzz9999")
        for secret in ("s3cret-value", "abcdef123", "zzzz9999"):
            self.assertNotIn(secret, text)
        shown = logs.public_settings({"api_keys": {"openverse_token": "abc123"}, "contact": "me@example.org"})
        self.assertNotIn("abc123", json.dumps(shown))
        self.assertNotIn("example.org", json.dumps(shown))


class AppCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.settings = self.tmp / "settings.json"
        config.save_settings({**config.DEFAULTS, "data_folder": str(self.tmp / "data")}, self.settings)
        os.environ.pop("VB_FAKE_MODE", None)
        self.session = web
        self.open()

    def open(self, start_worker=True):
        app = create_app(self.settings, engine="fake", remover=fake_remover, start_worker=start_worker,
                         client_factory=lambda: sources.Client(session=FakeSession(self.session)),
                         allowed_hosts={"testserver"})
        self.app = app
        self.client = TestClient(app, headers=HEADERS)
        self.client.__enter__()

    def close(self):
        self.client.__exit__(None, None, None)

    def tearDown(self):
        self.close()
        os.environ.pop("VB_FAKE_MODE", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def upload(self, *files, **data):
        response = self.client.post("/api/upload", files=[("files", (n, c, "image/jpeg")) for n, c in files], data=data)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def cutout_id(self):
        photo = self.upload(("car.jpg", picture()))["added"][0]["photo_id"]
        response = self.client.post(f"/api/photos/{photo}/cutout", json={})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["id"]

    def queue(self, cutout_id, **params):
        response = self.client.post("/api/jobs", json={"cutout_id": cutout_id, **params})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def wait(self, job_id, states=("succeeded", "failed", "cancelled"), seconds=90):
        end = time.time() + seconds
        while time.time() < end:
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["state"] in states:
                return job
            time.sleep(0.2)
        self.fail(f"job stayed {job['state']}: {job['log_tail']}")


class ApiTests(AppCase):
    def test_front_end_is_served(self):
        self.assertIn("Vehicle Builder", self.client.get("/").text)
        for name in ("app.js", "viewer.js", "editor.js", "util.js", "status.js", "model.js", "outlines.js", "vendor/three/three.module.min.js",
                     "vendor/three/addons/loaders/GLTFLoader.js", "vendor/three/addons/controls/OrbitControls.js"):
            response = self.client.get("/static/" + name)
            self.assertEqual(response.status_code, 200, name)
            self.assertIn("javascript", response.headers["content-type"], name)

    def test_other_web_pages_cannot_drive_the_app(self):
        plain = TestClient(self.app)
        self.assertEqual(plain.post("/api/vehicles", json={"name": "x"}).status_code, 403)
        self.assertEqual(plain.get("/api/health", headers={"host": "evil.example.org"}).status_code, 400)

    def test_settings_round_trip_masks_keys(self):
        saved = self.client.put("/api/settings", json={"steps": 30, "api_keys": {"openverse_token": "secret"}}).json()
        self.assertEqual(saved["settings"]["api_keys"]["openverse_token"], "********")
        self.client.put("/api/settings", json={"api_keys": {"openverse_token": "********"}, "port": 9000})
        stored = json.loads(self.settings.read_text())
        self.assertEqual((stored["steps"], stored["api_keys"]["openverse_token"], stored["port"]), (30, "secret", 9000))
        self.assertEqual(self.client.get("/api/settings").json()["restart_needed"], ["port"])
        self.assertEqual(self.client.put("/api/settings", json={"steps": 0}).status_code, 422)

    def test_folder_upload_rejects_non_images_and_has_no_invented_licence(self):
        result = self.upload(("a.jpg", picture()), ("b.png", picture(colour=(200, 0, 0), fmt="PNG")),
                             ("notes.txt", b"hello"), ("broken.jpg", b"xx"), source_kind="folder", name="Sample")
        self.assertEqual((len(result["added"]), len(result["rejected"]), len(result["vehicle_ids"])), (2, 2, 1))
        vehicle = self.client.get(f"/api/vehicles/{result['vehicle_ids'][0]}").json()
        photo = vehicle["photos"][0]
        self.assertEqual((vehicle["name"], photo["licence"], photo["author"], photo["source_kind"]),
                         ("Sample", None, None, "folder"))
        self.client.patch(f"/api/photos/{photo['id']}", json={"author": "Me", "licence": "CC0"})
        self.assertEqual(self.client.get(f"/api/vehicles/{vehicle['id']}").json()["photos"][0]["licence"], "CC0")

    def test_one_vehicle_per_image_and_duplicates(self):
        result = self.upload(("a.jpg", picture()), ("b.jpg", picture(colour=(0, 0, 0))), one_per_image="true")
        self.assertEqual(len(result["vehicle_ids"]), 2)
        again = self.upload(("a.jpg", picture()), vehicle_id=str(result["vehicle_ids"][0]))
        self.assertTrue(again["added"][0]["duplicate"])

    def test_search_then_import_records_source_author_licence(self):
        found = self.client.get("/api/search", params={"q": "sample"}).json()
        self.assertEqual([i["key"] for i in found["items"]], ["commons:1", "openverse:abc", "commons:4"])
        self.assertEqual(found["skipped"], 3)
        self.assertEqual(self.client.post("/api/import", json={"keys": ["commons:99"]}).status_code, 409)
        result = self.client.post("/api/import", json={"keys": ["commons:1"], "name": "Sample"}).json()
        photo = self.client.get(f"/api/vehicles/{result['vehicle_id']}").json()["photos"][0]
        self.assertEqual((photo["author"], photo["licence"], photo["source_url"], photo["file_url"]),
                         ("Ana & Co", "CC BY-SA 4.0", "https://commons.example.org/wiki/File:1",
                          "https://upload.example.org/big.jpg"))
        self.assertEqual(self.client.patch(f"/api/photos/{photo['id']}", json={"licence": "CC0"}).status_code, 409)

    def test_each_source_pages_on_its_own(self):
        first = self.client.get("/api/search", params={"q": "sample"}).json()
        self.assertEqual(first["next"], {"commons": 1, "openverse": 1})

        def half_down(url, params):
            return FakeResponse(504) if "openverse" in url else web(url, params)

        self.close()
        self.session = half_down
        self.open()
        answer = self.client.get("/api/search", params={"q": "sample", "commons_page": 1, "openverse_page": 1}).json()
        self.assertEqual(answer["next"], {"commons": 2, "openverse": 1})
        self.assertIn("504", answer["errors"]["openverse"])
        self.assertTrue(answer["items"])

    def test_sources_can_be_switched_off(self):
        self.client.put("/api/settings", json={"sources": {"commons": False}})
        found = self.client.get("/api/search", params={"q": "sample"}).json()
        self.assertEqual([i["source"] for i in found["items"]], ["openverse"])

    def test_cutout_edits_make_a_new_version(self):
        first = self.cutout_id()
        photo = self.app.state.db.get("cutout", first)["photo_id"]
        edited = self.client.post(f"/api/photos/{photo}/cutout", json={"base_cutout_id": first, "ops": [
            {"mode": "erase", "type": "brush", "points": [[400, 300]], "radius": 20}]}).json()
        self.assertEqual(len(edited["ops"]), 1)
        image = Image.open(io.BytesIO(self.client.get(f"/api/cutouts/{edited['id']}/image").content))
        self.assertEqual(image.getpixel((400, 300))[3], 0)
        everything = {"mode": "erase", "type": "polygon", "points": [[0, 0], [800, 0], [800, 600], [0, 600]]}
        response = self.client.post(f"/api/photos/{photo}/cutout", json={"base_cutout_id": first, "ops": [everything]})
        self.assertEqual(response.status_code, 422)


class ModelAndLogTests(AppCase):
    """Game model and Logs routes on the fake engine's box: CPU only, no model, no network."""

    def test_game_model_from_mesh_to_export(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.assertEqual(self.wait(job_id)["state"], "succeeded")
        send = lambda method, path, body: self.client.request(method, path, json=body, headers=HEADERS)
        dims = {"length": 4.0, "width": 1.6, "height": 1.4, "wheel_radius": 0.3, "wheel_width": 0.2}
        made = send("POST", "/api/models", {"job_id": job_id, "dims": dims})
        self.assertEqual(made.status_code, 200, made.text)
        model_id = made.json()["id"]
        model = self.client.get(f"/api/models/{model_id}").json()
        np.testing.assert_allclose(model["info"]["extents"], [4.0, 1.4, 1.6], atol=0.02)
        for name in ("view.glb", "views/side.png", "views/front.png", "views/rear.png"):
            self.assertEqual(self.client.get(f"/api/models/{model_id}/{name}").status_code, 200, name)

        wheels = {**model["wheels"], "front_x": 1.3, "rear_x": -1.3}
        self.assertEqual(send("PUT", f"/api/models/{model_id}/wheels", wheels).status_code, 200)
        self.assertEqual(send("PUT", f"/api/models/{model_id}/wheels", {"front_x": -2}).status_code, 422)
        spec = {"schema": 1, "shapes": [{"kind": "window", "view": "side",
                                          "points": [[-0.8, 0.8], [0.8, 0.8], [0.8, 1.2], [-0.8, 1.2]]}]}
        first = send("PUT", f"/api/models/{model_id}/spec", spec).json()["spec_id"]
        self.assertEqual(send("PUT", f"/api/models/{model_id}/spec", spec).json()["spec_id"], first)

        def patch(kind, view, u0, v0, u1, v1):
            return {"kind": kind, "view": view, "points": [[u0, v0], [u1, v0], [u1, v1], [u0, v1]]}

        spec["shapes"] += [patch("plate", "front", 0.0, 0.55, 0.24, 0.67), patch("lamp", "front", 0.4, 0.6, 0.6, 0.75),
                           patch("lamp", "rear", 0.4, 0.6, 0.6, 0.75), patch("indicator", "rear", 0.4, 0.4, 0.6, 0.52)]
        self.assertEqual(send("PUT", f"/api/models/{model_id}/spec", spec).status_code, 200)

        built = send("POST", f"/api/models/{model_id}/build", {"paint": "#336699"})
        self.assertEqual(built.status_code, 200, built.text)
        build = built.json()
        report = build["report"]
        self.assertTrue(report["passed"], report)
        self.assertTrue(report["nodes_ok"])
        self.assertEqual((report["mirror_mismatches"], report["stray_glass"]), (0, 0))
        self.assertLessEqual(report["triangles_total"], 5000)
        for material in ("paint", "glass", "trim", "headlight", "taillight", "indicator"):
            self.assertIn(material, report["materials"])
        self.assertEqual(sorted(report["game"]["lamps"]), ["front", "rear"])
        self.assertAlmostEqual(report["game"]["plates"]["front"][3], 0.48, delta=0.03)
        self.assertGreater(report["game"]["indicators"]["rear"][0] * -1, 1.9)
        self.check_game_file(self.client.get(f"/api/builds/{build['id']}/model.glb").content)

        exported = send("POST", f"/api/builds/{build['id']}/export", {"name": "Test box"})
        self.assertEqual(exported.status_code, 200, exported.text)
        folder = Path(exported.json()["folder"])
        for name in exported.json()["files"]:
            self.assertTrue((folder / name).exists(), name)
        log = self.client.get("/api/logs/tail", params={"file": f"jobs/model-{model_id}.log"}).json()["lines"]
        self.assertTrue(any("exported as test_box" in line for line in log))
        self.assertTrue(any("build: simplified" in line for line in log))

    def check_game_file(self, data):
        """The layout the game reads: its materials, no indices, float colours that are the colours on screen."""
        length = struct.unpack_from("<I", data, 12)[0]
        document = json.loads(data[20:20 + length])
        blob = data[28 + length:]
        self.assertEqual([m["name"] for m in document["materials"]], list(game.MATERIALS))
        self.assertEqual(document["asset"]["extras"]["format"], "game")
        self.assertEqual([n["name"] for n in document["nodes"]], ["body", "wheel_fl", "wheel_fr", "wheel_rl", "wheel_rr"])

        def read(index):
            accessor = document["accessors"][index]
            view = document["bufferViews"][accessor["bufferView"]]
            self.assertEqual((accessor["componentType"], accessor["type"]), (5126, "VEC3"))
            return np.frombuffer(blob, "<f4", accessor["count"] * 3, view["byteOffset"]).reshape(-1, 3)

        found = {}
        for part in document["meshes"][0]["primitives"]:
            self.assertNotIn("indices", part)
            self.assertEqual(len(read(part["attributes"]["POSITION"])) % 3, 0)
            found[game.MATERIALS[part["material"]]] = read(part["attributes"]["COLOR_0"]) * 255
        np.testing.assert_allclose(found["headlight"][0], game.LAMPS["headlight"], atol=0.6)
        np.testing.assert_allclose(found["glass"][0], np.array(game.GLASS) * 0.9, atol=0.6)
        self.assertTrue(np.allclose(found["paint"][:, :1], found["paint"]))  # only the shade; the game adds the colour

    def test_logs_page_and_browser_reports(self):
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id)
        sent = self.client.post("/api/clientlog", headers=HEADERS,
                                json={"message": "boom\nfake line", "level": "error", "page": "#/x"})
        self.assertEqual(sent.status_code, 200)
        names = [f["name"] for f in self.client.get("/api/logs").json()["files"]]
        self.assertIn("app.log", names)
        self.assertIn(f"jobs/job-{job_id}.log", names)
        app_log = "\n".join(self.client.get("/api/logs/tail", params={"lines": 5000}).json()["lines"])
        self.assertIn("boom | fake line", app_log)
        self.assertIn("POST /api/jobs -> 200", app_log)
        job_log = "\n".join(self.client.get("/api/logs/tail", params={"file": f"jobs/job-{job_id}.log"}).json()["lines"])
        for expected in ("queued", "command", "worker started", "SUCCEEDED"):
            self.assertIn(expected, job_log)
        for bad in ("../settings.json", "jobs/../../x.log", "C:/Windows/win.ini"):
            self.assertEqual(self.client.get("/api/logs/tail", params={"file": bad}).status_code, 404, bad)
        archive = self.client.get("/api/logs.zip", params={"job": job_id})
        self.assertEqual(archive.content[:2], b"PK")


class JobTests(AppCase):
    def test_success_writes_manifest_and_mesh(self):
        job_id = self.queue(self.cutout_id(), seed=7, steps=5, octree=256)["id"]
        job = self.wait(job_id)
        self.assertEqual(job["state"], "succeeded", job["log_tail"])
        manifest = self.client.get(f"/api/jobs/{job_id}/manifest.json").json()
        self.assertEqual(manifest["parameters"], {"seed": 7, "steps": 5, "octree": 256, "guidance": 5.0,
                                                  "decoder": "standard", "vram_cap": 0.95})
        for key in ("photo", "cutout"):
            self.assertEqual(len(manifest["inputs"][key]["sha256"]), 64)
        self.assertEqual(manifest["metrics"]["triangles"], 3072)
        for key in ("environment", "execution", "outputs", "app", "engine"):
            self.assertIn(key, manifest)
        mesh = self.client.get(f"/api/jobs/{job_id}/model.glb")
        self.assertEqual(mesh.content[:4], b"glTF")
        on_disk = self.tmp / "data" / "jobs" / str(job_id) / "manifest.json"
        self.assertEqual(json.loads(on_disk.read_text())["job_id"], job_id)

    def test_previews_are_served_while_running_and_removed_after(self):
        os.environ["VB_FAKE_MODE"] = "preview-hang"
        job_id = self.queue(self.cutout_id())["id"]
        end = time.time() + 60
        while time.time() < end:
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["preview"]:
                break
            time.sleep(0.2)
        self.assertEqual(job["preview"], {"number": 1, "label": "diffusion step 1 of 2"})
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/preview.glb").content[:4], b"glTF")
        self.client.post(f"/api/jobs/{job_id}/cancel")
        self.wait(job_id, seconds=30)
        os.environ.pop("VB_FAKE_MODE")
        self.client.post(f"/api/jobs/{job_id}/retry")
        self.assertIsNone(self.wait(job_id)["preview"])
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/preview.glb").status_code, 404)

    def test_bad_parameters(self):
        cutout_id = self.cutout_id()
        self.assertEqual(self.client.post("/api/jobs", json={"cutout_id": cutout_id, "octree": 1000}).status_code, 422)
        self.assertEqual(self.client.post("/api/jobs", json={"cutout_id": 999}).status_code, 404)

    def test_double_click_queues_once_and_queued_job_can_be_cancelled(self):
        self.close()
        self.open(start_worker=False)
        cutout_id = self.cutout_id()
        first, second = self.queue(cutout_id), self.queue(cutout_id)
        self.assertEqual((second["id"], second["created"]), (first["id"], False))
        self.assertTrue(self.queue(cutout_id, random_seed=True)["created"])
        self.client.post(f"/api/jobs/{first['id']}/cancel")
        self.assertEqual(self.client.get(f"/api/jobs/{first['id']}").json()["state"], "cancelled")

    def test_out_of_memory_fails_once_and_server_stays_up(self):
        os.environ["VB_FAKE_MODE"] = "oom"
        job = self.wait(self.queue(self.cutout_id())["id"])
        self.assertEqual((job["state"], job["error_class"], job["attempts"]), ("failed", "oom", 1))
        os.environ.pop("VB_FAKE_MODE")
        self.client.post(f"/api/jobs/{job['id']}/retry")
        self.assertEqual(self.wait(job["id"])["state"], "succeeded")

    def test_crash_is_retried_with_the_same_seed(self):
        os.environ["VB_FAKE_MODE"] = "crash-once"
        job = self.wait(self.queue(self.cutout_id(), seed=5)["id"])
        self.assertEqual((job["state"], job["attempts"], job["params"]["seed"]), ("succeeded", 2, 5))

    def test_repeated_crash_gives_up(self):
        os.environ["VB_FAKE_MODE"] = "crash"
        job = self.wait(self.queue(self.cutout_id())["id"])
        self.assertEqual((job["state"], job["error_class"], job["attempts"]), ("failed", "crash", 3))

    def test_running_job_can_be_cancelled(self):
        os.environ["VB_FAKE_MODE"] = "hang"
        job_id = self.queue(self.cutout_id())["id"]
        self.wait(job_id, states=("running",))
        self.client.post(f"/api/jobs/{job_id}/cancel")
        self.assertEqual(self.wait(job_id, seconds=30)["state"], "cancelled")

    def test_job_resumes_after_restart(self):
        os.environ["VB_FAKE_MODE"] = "hang-once"
        job_id = self.queue(self.cutout_id())["id"]
        marker = self.tmp / "data" / "jobs" / str(job_id) / "fake_attempted"
        end = time.time() + 60
        while not marker.exists() and time.time() < end:
            time.sleep(0.1)
        self.assertTrue(marker.exists())
        self.close()  # orderly stop: back to the queue
        self.assertEqual(self.app.state.db.get("job", job_id)["state"], "queued")
        self.open()
        self.assertEqual(self.wait(job_id)["state"], "succeeded")

    def test_job_left_running_by_a_dead_server_is_recovered(self):
        self.close()
        self.open(start_worker=False)
        job_id = self.queue(self.cutout_id())["id"]
        self.app.state.db.update("job", job_id, state="running", attempts=1, pid=None)
        self.close()
        self.open()
        job = self.wait(job_id)
        self.assertEqual((job["state"], job["attempts"]), ("succeeded", 2))


if __name__ == "__main__":
    unittest.main()
