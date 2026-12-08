import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from frame_review import storage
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

    def test_local_connection_guide(self):
        with TestClient(app, base_url="http://localhost:8080") as client:
            guide = client.get("/connect").text
            self.assertIn("http://localhost:8080/mcp", guide)
            self.assertIn("Claude Code (terminal)", guide)
            self.assertIn("Settings → MCP servers", guide)
            self.assertNotIn("Sign in with your work Google account", guide)
