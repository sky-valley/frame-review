import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from frame_review import cli, live, storage, webapp
from frame_review.webapp import app


DRAFT = {
    "manifest": {"fps": 30, "duration": 120},
    "animation": "<html><body><script>window.renderReviewFrame = seconds => {};</script></body></html>",
}


class ReviewTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.data = Path(directory)
        self.enterContext(patch.multiple(storage, DATA=self.data, DATABASE=self.data / "review.sqlite3"))
        storage.initialize()

    def test_live_revision_verifies_the_bundle_and_keeps_its_companion_and_pins(self):
        raw = {
            "index.html": b'<!doctype html><html><head><script src="app/main.mjs" type="module"></script></head></html>',
            "app/main.mjs": b"document.body.textContent = 'ready';",
        }
        bundle = {path: base64.b64encode(data).decode() for path, data in raw.items()}
        manifest = {"fps": 30, "duration": 60, "width": 390, "height": 693, "sourcePath": "index.html",
                    "chapters": [{"frame": 0, "title": "Open"}]}
        companion = dict(manifest, schema=1, sourceDigest=live.source_digest(raw),
                         probes=[{"selector": "body", "read": "text"}],
                         events=[[10, [{"type": "click", "selector": "button"}]]],
                         checkpoints=[[0, '[[],[],[["ready"]]]']])
        body = dict(manifest=manifest, live=dict(bundle=bundle, companion=companion), requestId="exact-bundle")
        with TestClient(app, base_url="http://localhost:8080") as client:
            client.post("/api/bits", json={"id": "live", "title": "Live draft"})
            uploads = "/api/bits/live/revisions"
            mismatch = dict(bundle, **{"app/main.mjs": base64.b64encode(b"changed").decode()})
            rejected = client.post(uploads, json=dict(body, live=dict(body["live"], bundle=mismatch)))
            self.assertEqual(rejected.status_code, 400)
            self.assertIn("different bundle", rejected.json()["error"])
            for bad_bundle in (dict(bundle, **{"../outside": ""}), dict(bundle, app="")):
                self.assertEqual(client.post(uploads, json=dict(body, live=dict(body["live"], bundle=bad_bundle))).status_code, 400)
            self.assertEqual(client.post(uploads, json=dict(body, manifest=dict(manifest, duration=61))).status_code, 400)
            self.assertEqual(client.post(uploads, json=body).status_code, 201)
            retry = client.post(uploads, json=body)
            self.assertFalse(retry.json()["created"])
            first = "/api/versions/live.v1"
            self.assertEqual(client.get(first + "/companion.json").json(), companion)
            entry = client.get(first + "/live/index.html")
            self.assertIn("sandbox allow-scripts", entry.headers["Content-Security-Policy"])
            self.assertTrue(entry.content.startswith(b"<!doctype html>"))
            self.assertLess(entry.text.index(live.RUNTIME), entry.text.index("app/main.mjs"))
            module = client.get(first + "/live/app/main.mjs", headers={"Origin": "null"})
            self.assertEqual(module.content, raw["app/main.mjs"])
            self.assertEqual(module.headers["Access-Control-Allow-Origin"], "null")
            self.assertEqual(client.get(first + "/animation").status_code, 404)
            self.assertEqual(client.get(first + "/capture.mp4").status_code, 404)
            self.assertEqual(client.get(first + "/live/%2e%2e/manifest.json").status_code, 404)
            note = {"operation": "create", "note": {"id": "pin", "frame": 59, "x": .5, "y": .5, "text": "Final state"}}
            self.assertEqual(client.post(first + "/notes", json=note, headers={"Origin": "null"}).status_code, 403)
            self.assertEqual(client.post(first + "/notes", json=note).json()["note"]["frame"], 59)
            note["note"].update(id="outside", frame=60)
            self.assertEqual(client.post(first + "/notes", json=note).status_code, 400)
            self.assertEqual(client.post(uploads, json=DRAFT).status_code, 201)
            self.assertIn('"live":true', client.get(retry.json()["reviewPath"]).text)
            self.assertEqual(client.get(first + "/notes").json()["notes"][0]["text"], "Final state")
            self.assertEqual(client.get("/api/versions/live.v2/companion.json").status_code, 404)

    def test_capture_revisions_support_ranges_and_keep_pins_on_their_frames(self):
        # Minimal top-level MP4 boxes. Actual encoded frames are exercised in the browser check.
        def box(kind, data):
            return (8 + len(data)).to_bytes(4) + kind + data

        header = box(b"ftyp", b"isom\0\0\0\0isom") + box(b"moov", b"metadata")
        video = header + box(b"mdat", b"samples")
        manifest = dict(DRAFT["manifest"], width=390, height=693, sourceDigest="a" * 64,
                        chapters=[{"frame": 0, "title": "Open"}, {"frame": 15, "title": "Drag"}])
        body = {"manifest": manifest, "capture": base64.b64encode(video).decode(), "requestId": "first"}
        with TestClient(app, base_url="http://localhost:8080") as client:
            client.post("/api/bits", json={"id": "moon", "title": "Moon"})
            uploads = "/api/bits/moon/revisions"
            self.assertEqual(client.post(uploads, json=dict(body, capture="!!!!")).status_code, 400)
            self.assertEqual(client.post(uploads, json=dict(body, capture=base64.b64encode(video[:-1]).decode())).status_code, 400)
            self.assertEqual(client.post(uploads, json=dict(body, animation=DRAFT["animation"])).status_code, 400)
            self.assertEqual(client.post(uploads, json=dict(body, manifest=DRAFT["manifest"])).status_code, 400)
            self.assertEqual(client.post(uploads, json=body).status_code, 201)
            retry = client.post(uploads, json=body)
            self.assertFalse(retry.json()["created"])
            first = "/api/versions/moon.v1"
            partial = client.get(first + "/capture.mp4", headers={"Range": "bytes=4-7", "Accept-Encoding": "gzip"})
            self.assertEqual((partial.status_code, partial.content), (206, b"ftyp"))
            self.assertEqual(partial.headers["Content-Range"], f"bytes 4-7/{len(video)}")
            self.assertEqual(partial.headers["Content-Type"], "video/mp4")
            self.assertEqual(client.head(first + "/capture.mp4").headers["Accept-Ranges"], "bytes")
            playback_url = first + "/capture.mp4?playback=1"
            self.assertEqual(client.get(playback_url).content, video)
            _, folder = storage.load_version("moon.v1")
            playback = header + box(b"mdat", b"different samples")
            (folder / "playback.mp4").write_bytes(playback)
            partial = client.get(playback_url, headers={"Range": "bytes=-7"})
            self.assertEqual((partial.status_code, partial.content), (206, b"samples"))
            self.assertEqual(partial.headers["Content-Range"], f"bytes {len(playback) - 7}-{len(playback) - 1}/{len(playback)}")
            self.assertEqual(client.get(playback_url).content, playback)
            self.assertEqual(client.get(first + "/capture.mp4").content, video)
            self.assertEqual(client.get(first + "/animation").status_code, 404)
            note = {"operation": "create", "note": {"id": "pin", "frame": 119, "x": .5, "y": .5, "text": "Last frame"}}
            saved = client.post(first + "/notes", json=note)
            self.assertEqual(saved.json()["note"]["frame"], 119)
            note["note"].update(id="outside", frame=120)
            self.assertEqual(client.post(first + "/notes", json=note).status_code, 400)
            self.assertEqual(client.post(uploads, json=DRAFT).status_code, 201)
            self.assertEqual(client.get("/api/versions/moon.v2/capture.mp4").status_code, 404)
            self.assertIn('"id":"moon.v2"', client.get("/bits/moon").text)
            self.assertIn('"capture":true', client.get("/bits/moon/revisions/moon.v1").text)
            self.assertEqual(client.get(first + "/notes").json()["notes"][0]["text"], "Last frame")

    def test_capture_cli_uses_manifest_and_retries_the_same_files(self):
        take = self.data / "take"
        take.mkdir()
        (take / "manifest.json").write_text('{"fps": 30}')
        (take / "capture.mp4").write_bytes(b"recorded media")
        response = {"reviewPath": "/bits/moon/revisions/moon.v1", "projectPath": "/bits/moon"}
        with patch.object(cli, "request", side_effect=lambda *args: dict(response)) as request:
            result = cli.push_capture(str(take), upload_url="https://review.example/api/uploads/token")
            cli.push_capture(str(take), project_id="moon")
        first, second = (call.args for call in request.call_args_list)
        self.assertEqual(first[0], "/api/uploads/token")
        self.assertEqual(first[2], "https://review.example")
        self.assertEqual(first[1], second[1])
        self.assertEqual(base64.b64decode(first[1]["capture"]), b"recorded media")
        self.assertEqual(result["reviewUrl"], "https://review.example/bits/moon/revisions/moon.v1")

    def test_only_the_bit_owner_can_publish_and_retry(self):
        storage.create_project("orbit", "Orbit", "owner")
        first = storage.push_draft("orbit", dict(DRAFT, requestId="first"), actor="owner")
        with self.assertRaises(storage.RequestError) as blocked:
            storage.push_draft("orbit", DRAFT, actor="reviewer")
        self.assertEqual(blocked.exception.status, 403)
        second = storage.push_draft("orbit", DRAFT, actor="owner")
        retry = storage.push_draft("orbit", dict(DRAFT, requestId="first"), actor="owner")
        self.assertEqual(first["version"]["id"], "orbit.v1")
        self.assertEqual(second["version"]["id"], "orbit.v2")
        self.assertFalse(retry["created"])
        self.assertEqual(retry["version"]["id"], "orbit.v1")
        self.assertEqual(storage.list_revisions("orbit")["project"]["latestRevision"]["id"], "orbit.v2")

    def test_pin_stays_on_its_revision_and_only_its_author_can_edit(self):
        storage.create_project("orbit", "Orbit", "owner")
        storage.push_draft("orbit", DRAFT, actor="owner")
        creation = {"operation": "create", "note": {"id": "pin", "frame": 60, "x": .25, "y": .6, "text": "Pause here"}}
        storage.write_notes("orbit.v1", creation, actor="reviewer")
        edit = {"operation": "edit", "id": "pin", "revision": 1, "text": "Hold for another frame"}
        with self.assertRaises(storage.RequestError) as blocked:
            storage.write_notes("orbit.v1", edit, actor="owner")
        self.assertEqual(blocked.exception.status, 403)
        storage.write_notes("orbit.v1", edit, actor="reviewer")
        storage.push_draft("orbit", DRAFT, actor="owner")
        note = storage.read_notes("orbit.v1", "reviewer")["notes"][0]
        self.assertEqual((note["timeSeconds"], note["x"], note["y"]), (2, .25, .6))
        self.assertEqual(note["text"], "Hold for another frame")
        self.assertEqual(storage.read_notes("orbit.v2")["notes"], [])
        self.assertNotIn("author_id", note)

    def test_latest_and_permanent_links_and_neutral_source_metadata(self):
        with TestClient(app, base_url="http://localhost:8080") as client:
            self.assertEqual(client.get("/healthz").status_code, 204)
            self.assertEqual(client.post("/api/bits", json={"id": "orbit", "title": "Orbit"}).status_code, 201)
            draft = dict(DRAFT, manifest=dict(DRAFT["manifest"], sourcePath="/home/account/private/project/animation.html"))
            first = client.post("/api/bits/orbit/revisions", json=draft).json()
            second = client.post("/api/bits/orbit/revisions", json=DRAFT).json()
            self.assertEqual(first["version"]["sourcePath"], "animation.html")
            self.assertIn('"id":"orbit.v2"', client.get(second["projectPath"]).text)
            self.assertIn('"id":"orbit.v1"', client.get(first["reviewPath"]).text)
            response = client.get("/api/versions/orbit.v1/notes")
            self.assertNotIn("/home/account", json.dumps(response.json()))
            self.assertEqual(client.post("/api/bits", headers={"Origin": "https://elsewhere.example"}, json={}).status_code, 403)

    def test_separate_preview_preserves_original_animation(self):
        storage.create_project("orbit", "Orbit")
        storage.push_draft("orbit", DRAFT)
        _, version_folder = storage.load_version("orbit.v1")
        (version_folder / "preview.html").write_text(DRAFT["animation"].replace("<body>", "<body>Preview run"))
        with TestClient(app, base_url="http://localhost:8080") as client:
            self.assertIn('"hasSeparatePreview":true', client.get("/bits/orbit").text)
            self.assertIn("Preview run", client.get("/api/versions/orbit.v1/animation?preview=1").text)
            self.assertNotIn("Preview run", client.get("/api/versions/orbit.v1/animation").text)

    def test_draft_sets_its_preview_shape_and_older_revisions_keep_theirs(self):
        storage.create_project("orbit", "Orbit")
        storage.push_draft("orbit", DRAFT)
        storage.push_draft("orbit", dict(DRAFT, manifest=dict(DRAFT["manifest"], width=9, height=16)))
        self.assertNotIn("width", storage.load_version("orbit.v1")[0])
        tall = storage.load_version("orbit.v2")[0]
        self.assertEqual((tall["width"], tall["height"]), (9, 16))
        for width, height in [(9, None), (0, 16), (9.5, 16), (50, 9)]:
            with self.subTest(width=width, height=height), self.assertRaises(storage.RequestError) as rejected:
                storage.push_draft("orbit", dict(DRAFT, manifest=dict(DRAFT["manifest"], width=width, height=height)))
            self.assertEqual(rejected.exception.status, 400)

    def test_boxed_note_keeps_its_area_and_rejects_one_outside_the_canvas(self):
        storage.create_project("orbit", "Orbit")
        storage.push_draft("orbit", DRAFT)
        pin = {"id": "area", "frame": 30, "x": .2, "y": .5, "width": .4, "height": .25, "text": "Brighten this"}
        saved = storage.write_notes("orbit.v1", {"operation": "create", "note": pin})["note"]
        self.assertEqual((saved["x"], saved["y"], saved["width"], saved["height"]), (.2, .5, .4, .25))
        self.assertFalse(storage.write_notes("orbit.v1", {"operation": "create", "note": pin})["notes"][1:])
        point = storage.write_notes("orbit.v1", {"operation": "create", "note": dict(
            id="point", frame=30, x=.2, y=.5, text="Here")})["note"]
        self.assertIsNone(point["width"])
        for width, height in [(.9, .25), (.4, None), (0, .25), (.4, .6)]:
            with self.subTest(width=width, height=height), self.assertRaises(storage.RequestError) as rejected:
                storage.write_notes("orbit.v1", {"operation": "create", "note": dict(pin, id="bad", width=width, height=height)})
            self.assertEqual(rejected.exception.status, 400)

    def test_upload_link_publishes_once_as_the_owner_who_asked(self):
        storage.create_project("orbit", "Orbit", "owner")
        with self.assertRaises(storage.RequestError) as blocked:
            storage.require_owner("orbit", "reviewer")
        self.assertEqual(blocked.exception.status, 403)
        self.enterContext(patch.dict(webapp.upload_links, clear=True))
        path = webapp.issue_upload_link("orbit", "owner")
        with TestClient(app, base_url="http://localhost:8080") as client:
            self.assertEqual(client.post(path, json={"manifest": {"fps": 30}, "animation": ""}).status_code, 400)
            uploaded = client.post(path, json=DRAFT)
            self.assertEqual((uploaded.status_code, uploaded.json()["version"]["id"]), (201, "orbit.v1"))
            self.assertEqual(uploaded.json()["reviewUrl"], "/bits/orbit/revisions/orbit.v1")
            self.assertEqual(client.post(path, json=DRAFT).status_code, 404)
            stolen = webapp.issue_upload_link("orbit", "reviewer")
            self.assertEqual(client.post(stolen, json=DRAFT).status_code, 403)
            expired = webapp.issue_upload_link("orbit", "owner")
            token = expired.rsplit("/", 1)[1]
            webapp.upload_links[token] = ("orbit", "owner", 0)
            self.assertEqual(client.post(expired, json=DRAFT).status_code, 404)
        self.assertEqual(len(storage.list_revisions("orbit")["versions"]), 1)

    def test_cli_sends_a_draft_to_its_upload_link(self):
        draft = self.data / "draft.html"
        draft.write_text(DRAFT["animation"])
        manifest = self.data / "draft.json"
        manifest.write_text(json.dumps(DRAFT["manifest"]))
        reply = {"reviewPath": "/bits/orbit/revisions/orbit.v1", "projectPath": "/bits/orbit"}
        with patch.object(cli, "request", return_value=reply) as request:
            result = cli.push_draft(str(draft), str(manifest), upload_url="https://review.example/api/uploads/token")
            self.assertEqual(request.call_args.args[0], "/api/uploads/token")
            self.assertEqual(request.call_args.args[2], "https://review.example")
            self.assertEqual(result["reviewUrl"], "https://review.example/bits/orbit/revisions/orbit.v1")
            with self.assertRaises(ValueError):
                cli.push_draft(str(draft), str(manifest), upload_url="https://review.example/api/bits/orbit/revisions")

    def test_local_connection_guide(self):
        with TestClient(app, base_url="http://localhost:8080") as client:
            guide = client.get("/connect").text
            self.assertIn("http://localhost:8080/mcp", guide)
            self.assertIn("Claude Code (terminal)", guide)
            self.assertIn("Settings → MCP servers", guide)
            self.assertNotIn("Sign in with your work Google account", guide)
