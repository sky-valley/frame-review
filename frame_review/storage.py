"""Frame Review storage and editor rendering."""

import base64
from contextlib import closing
from hashlib import sha256
from html import escape
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from . import live

STATIC = Path(__file__).with_name("static")
DATA = Path(os.environ.get("FRAME_REVIEW_DATA", ".frame-review"))
DATABASE = DATA / "frame-review.sqlite3"
DEFAULT_PROJECT = os.environ.get("FRAME_REVIEW_DEFAULT_PROJECT", "imported")
PROJECT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")
VERSION_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}\Z")
PROJECT_VERSION_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\.v[1-9][0-9]{0,17}\Z")
REVISION_LABEL = re.compile(r"v[1-9][0-9]{0,17}\Z")
NOTE_ID = re.compile(r"[a-zA-Z0-9/_-]{1,100}\Z")
MAX_BODY = 2_000_000
MAX_DRAFT_BODY = 16_000_000
ASSET_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\Z")
ASSET_TYPES = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".svg": "image/svg+xml", ".woff2": "font/woff2", ".mp3": "audio/mpeg"}
VERSION_FIELDS = ("id", "revision", "fps", "duration", "sourcePath")

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    version_id TEXT NOT NULL,
    id TEXT NOT NULL,
    number INTEGER NOT NULL,
    frame INTEGER NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    text TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    deleted INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0, 1)),
    author_id TEXT,
    width REAL,
    height REAL,
    PRIMARY KEY (version_id, id),
    UNIQUE (version_id, number)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    owner_id TEXT
);
CREATE TABLE IF NOT EXISTS revisions (
    sequence INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL REFERENCES projects(id),
    number INTEGER NOT NULL,
    fps INTEGER NOT NULL,
    duration INTEGER NOT NULL,
    source_path TEXT NOT NULL,
    storage_key TEXT NOT NULL UNIQUE,
    fingerprint TEXT,
    request_id TEXT,
    UNIQUE (project_id, number),
    UNIQUE (project_id, request_id)
);
CREATE INDEX IF NOT EXISTS revisions_latest ON revisions (project_id, sequence DESC);
"""


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def connect():
    connection = sqlite3.connect(DATABASE, timeout=8)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def version_info(manifest):
    return {key: manifest[key] for key in VERSION_FIELDS}


def initialize():
    versions = DATA / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as db, db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if not any(row["name"] == "owner_id" for row in db.execute("PRAGMA table_info(projects)")):
            db.execute("ALTER TABLE projects ADD COLUMN owner_id TEXT")
        if not any(row["name"] == "author_id" for row in db.execute("PRAGMA table_info(notes)")):
            db.execute("ALTER TABLE notes ADD COLUMN author_id TEXT")
        if not any(row["name"] == "width" for row in db.execute("PRAGMA table_info(notes)")):
            db.execute("ALTER TABLE notes ADD COLUMN width REAL")
            db.execute("ALTER TABLE notes ADD COLUMN height REAL")
        if db.execute("SELECT 1 FROM settings WHERE key = 'projects_migrated'").fetchone():
            return
        legacy = []
        for path in versions.glob("*/manifest.json"):
            if not VERSION_ID.fullmatch(path.parent.name):
                continue
            manifest = json.loads(path.read_text(encoding="utf-8"))
            if manifest["id"] != path.parent.name or not (path.parent / "animation.html").is_file():
                raise RuntimeError(f"Incomplete review version in {path.parent.name}")
            legacy.append(manifest)
        if legacy:
            db.execute("INSERT INTO projects (id, title) VALUES (?, ?)", (DEFAULT_PROJECT, "Imported reviews"))
            for manifest in sorted(legacy, key=lambda item: int(item['revision'][1:])):
                insert_revision(db, DEFAULT_PROJECT, manifest, manifest['id'])
        db.execute("INSERT INTO settings (key, value) VALUES ('projects_migrated', '1')")


def insert_revision(db, project_id, manifest, storage_key, fingerprint=None, request_id=None):
    db.execute("""INSERT INTO revisions
                (id, project_id, number, fps, duration, source_path, storage_key, fingerprint, request_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
               (manifest["id"], project_id, int(manifest["revision"][1:]), manifest["fps"],
                manifest["duration"], manifest["sourcePath"], storage_key, fingerprint, request_id))


def project_path(project_id):
    return f"/bits/{project_id}"


def revision_path(project_id, version_id):
    return f"{project_path(project_id)}/revisions/{version_id}"


def revision_info(row):
    source = row["source_path"].replace("\\", "/")
    if source.startswith(("/", "~/")) or ":" in source or ".." in source.split("/"):
        source = source.rsplit("/", 1)[-1]
    return {"id": row["id"], "revision": f"v{row['number']}", "fps": row["fps"],
            "duration": row["duration"], "sourcePath": source, "projectId": row["project_id"],
            "reviewPath": revision_path(row["project_id"], row["id"])}


def project_info(project, latest=None):
    return {"id": project["id"], "title": project["title"], "path": project_path(project["id"]),
            "latestRevision": revision_info(latest) if latest else None}


def get_project(db, project_id):
    project = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if project is None:
        raise RequestError(404, "Bit was not found.")
    return project


def require_owner(project_id, actor=None):
    with closing(connect()) as db:
        project = get_project(db, project_id)
    if actor and project["owner_id"] != actor:
        raise RequestError(403, "Only the bit owner can publish its revisions.")


def list_projects():
    with closing(connect()) as db:
        projects = db.execute("SELECT * FROM projects ORDER BY rowid DESC").fetchall()
        return {"projects": [project_info(project, latest_revision(db, project["id"])) for project in projects]}


def create_project(project_id, title, actor=None):
    if not isinstance(project_id, str) or not PROJECT_ID.fullmatch(project_id):
        raise RequestError(400, "Use up to 48 lowercase letters, numbers, or hyphens for the bit ID.")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
        raise RequestError(400, "Give the bit a title of 1 to 120 characters.")
    title = title.strip()
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        result = db.execute("INSERT OR IGNORE INTO projects (id, title, owner_id) VALUES (?, ?, ?)",
                            (project_id, title, actor))
        project = get_project(db, project_id)
        if project["title"] != title or (actor and project["owner_id"] != actor):
            raise RequestError(409, "That bit ID is already taken. Choose another ID.")
        return {"created": bool(result.rowcount), "project": project_info(project, latest_revision(db, project_id))}


def latest_revision(db, project_id):
    return db.execute("SELECT * FROM revisions WHERE project_id = ? ORDER BY sequence DESC LIMIT 1",
                      (project_id,)).fetchone()


def list_revisions(project_id):
    with closing(connect()) as db:
        project = get_project(db, project_id)
        rows = db.execute("SELECT * FROM revisions WHERE project_id = ? ORDER BY sequence DESC", (project_id,)).fetchall()
        return {"project": project_info(project, rows[0] if rows else None),
                "versions": [revision_info(row) for row in rows]}


def legacy_catalog():
    with closing(connect()) as db:
        rows = db.execute("SELECT * FROM revisions WHERE project_id = ? ORDER BY sequence DESC",
                          (DEFAULT_PROJECT,)).fetchall()
        active = db.execute("SELECT value FROM settings WHERE key = 'active_version'").fetchone()
        default = active[0] if active and any(row["id"] == active[0] for row in rows) else (rows[0]["id"] if rows else None)
        return {"default": default, "versions": [revision_info(row) for row in rows]}


def load_version(version_id, project_id=None):
    with closing(connect()) as db:
        row = db.execute("SELECT * FROM revisions WHERE id = ?", (version_id,)).fetchone()
        if row is None or (project_id is not None and row["project_id"] != project_id):
            raise RequestError(404, "Review revision was not found.")
        project = get_project(db, row["project_id"])
    folder = DATA / "versions" / row["storage_key"]
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    return dict(manifest, **revision_info(row), projectTitle=project["title"],
                projectPath=project_path(project["id"])), folder


def get_version(version_id):
    with closing(connect()) as db:
        row = db.execute("SELECT * FROM revisions WHERE id = ?", (version_id,)).fetchone()
        if row is None:
            raise RequestError(404, "Review revision was not found.")
        return revision_info(row)


def capture_files(encoded):
    try:
        video = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise RequestError(400, "Invalid encoding for the MP4 capture.") from None
    offset = 0
    boxes = set()
    while offset + 8 <= len(video):
        size = int.from_bytes(video[offset:offset + 4])
        if size < 8 or offset + size > len(video):
            break
        boxes.add(video[offset + 4:offset + 8])
        offset += size
    if (offset != len(video) or video[4:8] != b"ftyp"
            or not {b"moov", b"mdat"}.issubset(boxes)):
        raise RequestError(400, "The capture must be a complete MP4 file from the recorder.")
    return {"capture.mp4": video}


def make_draft(body, id_pattern):
    manifest = body.get("manifest")
    animation = body.get("animation")
    capture = body.get("capture")
    walkthrough = body.get("live")
    encoded_assets = body.get("assets", {})
    activate = body.get("activate", False)
    if not isinstance(manifest, dict) or not isinstance(encoded_assets, dict):
        raise RequestError(400, "A draft requires a manifest and named assets.")
    if walkthrough is not None:
        if id_pattern is VERSION_ID:
            raise RequestError(400, "Upload a live walkthrough to a bit project.")
        if capture is not None or animation is not None or encoded_assets:
            raise RequestError(400, "Send the live bundle and companion as a single draft.")
        files = {}
    elif capture is not None:
        if animation is not None or encoded_assets or not isinstance(capture, str):
            raise RequestError(400, "Send a base64 MP4 capture or animation HTML with its assets.")
        files = capture_files(capture)
    else:
        if not isinstance(animation, str) or not re.search(r"\bwindow\.renderReviewFrame\s*=", animation) or not re.search(r"</body>", animation, re.I):
            raise RequestError(400, "The HTML needs window.renderReviewFrame(seconds) and a closing body tag.")
        files = {"animation.html": animation.encode()}
    if not all(isinstance(manifest.get(key), str) for key in ("id", "revision", "sourcePath")):
        raise RequestError(400, "The manifest must include the version ID, revision label, and source path.")
    if not id_pattern.fullmatch(manifest["id"]) or not REVISION_LABEL.fullmatch(manifest["revision"]):
        raise RequestError(400, "Invalid draft identifier or revision label.")
    if (type(manifest.get("fps")) is not int or not 1 <= manifest["fps"] <= 240
            or type(manifest.get("duration")) is not int or not 1 <= manifest["duration"] <= 10_000_000):
        raise RequestError(400, "Set the frame rate and duration as positive integers.")
    start = manifest.get("start", 0)
    if type(start) is not int or not 0 <= start < manifest["duration"]:
        raise RequestError(400, "The starting frame is outside this draft.")
    # The canvas shape, such as 9 by 16, or its design size in pixels, such as 390 by 693, which the
    # editor draws at that size and scales to fit. The editor shows 2 by 3 without one.
    shape = {key: manifest[key] for key in ("width", "height") if manifest.get(key) is not None}
    if shape and (len(shape) != 2 or not all(type(side) is int and 1 <= side <= 10_000 for side in shape.values())
                  or not 1 / 4 <= shape["width"] / shape["height"] <= 4):
        raise RequestError(400, "Set the canvas width and height as whole numbers, no more than four to one.")
    if walkthrough is not None and (not shape or manifest["duration"] > live.MAX_FRAMES):
        raise RequestError(400, f"A live walkthrough needs its viewport and up to {live.MAX_FRAMES} frames.")
    source_digest = manifest.get("sourceDigest")
    if capture is not None and (not shape or not isinstance(source_digest, str)
                                or not re.fullmatch(r"[0-9a-f]{64}", source_digest)):
        raise RequestError(400, "A capture requires its viewport size and draft SHA-256 digest.")
    chapters = manifest.get("chapters", [{"frame": 0, "title": "Draft"}])
    if not isinstance(chapters, list) or not 1 <= len(chapters) <= 120:
        raise RequestError(400, "Chapters must be a list of 1 to 120 entries.")
    last = -1
    for chapter in chapters:
        if (not isinstance(chapter, dict) or type(chapter.get("frame")) is not int
                or not last < chapter["frame"] < manifest["duration"]
                or not isinstance(chapter.get("title"), str) or not 1 <= len(chapter["title"]) <= 120):
            raise RequestError(400, "Chapters need titles and increasing frame numbers within the draft.")
        image = chapter.get("image")
        if image is not None and (not isinstance(image, str) or not re.fullmatch(r"data:image/(?:webp|png|jpeg);base64,[A-Za-z0-9+/=]+", image)):
            raise RequestError(400, "Chapter pictures must be embedded WebP, PNG or JPEG images.")
        crop = chapter.get("crop")
        if crop is not None and (not isinstance(crop, str) or not re.fullmatch(r"\d{1,3}% \d{1,3}%", crop)):
            raise RequestError(400, "Chapter crops must use two percentage positions.")
        last = chapter["frame"]
    if chapters[0]["frame"] != 0 or type(activate) is not bool:
        raise RequestError(400, "The first chapter must start at frame zero and activate must be true or false.")
    if len(encoded_assets) > 50:
        raise RequestError(400, "A draft can have up to 50 companion assets.")
    for name, encoded in encoded_assets.items():
        if not ASSET_NAME.fullmatch(name) or Path(name).suffix.lower() not in ASSET_TYPES or not isinstance(encoded, str):
            raise RequestError(400, "Use a plain filename and a supported image, font or audio type for each asset.")
        try:
            files[f"assets/{name}"] = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise RequestError(400, f"Invalid encoding for {name}.") from None
    metadata = dict(version_info(manifest), start=start, chapters=chapters, assets=sorted(encoded_assets), **shape)
    if capture is not None:
        metadata.update(capture=True, sourceDigest=source_digest)
    if walkthrough is not None:
        try:
            files = live.package_live(walkthrough, metadata)
        except ValueError as error:
            raise RequestError(400, str(error)) from None
        metadata.update(live=True, sourceDigest=walkthrough["companion"]["sourceDigest"])
    files["manifest.json"] = json.dumps(metadata, sort_keys=True).encode()
    return metadata, files, activate


def push_draft(project_id, body, legacy=False, actor=None):
    submitted = body.get("manifest")
    if not isinstance(submitted, dict):
        raise RequestError(400, "A draft requires a manifest.")
    request_id = body.get("requestId")
    if request_id is not None and (not isinstance(request_id, str) or not VERSION_ID.fullmatch(request_id)):
        raise RequestError(400, "The request ID must use lowercase letters, numbers, or hyphens.")
    if not legacy and submitted.get("revision") is not None and (
        not isinstance(submitted["revision"], str) or not REVISION_LABEL.fullmatch(submitted["revision"])
    ):
        raise RequestError(400, "Use a revision label like v3, or leave it out for automatic numbering.")

    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        project = get_project(db, project_id)
        if actor and project["owner_id"] != actor:
            raise RequestError(403, "Only the bit owner can publish its revisions.")
        prior = db.execute("SELECT * FROM revisions WHERE project_id = ? AND request_id = ?",
                           (project_id, request_id)).fetchone() if request_id else None
        if not legacy:
            number = submitted.get("revision")
            if number is None:
                if prior:
                    number = f"v{prior['number']}"
                else:
                    last = db.execute("SELECT MAX(number) FROM revisions WHERE project_id = ?", (project_id,)).fetchone()[0]
                    number = f"v{(last or 0) + 1}"
            submitted = dict(submitted, id=f"{project_id}.{number}", revision=number)
            submitted.setdefault("sourcePath", "index.html")
        manifest, files, activate = make_draft(dict(body, manifest=submitted),
                                               VERSION_ID if legacy else PROJECT_VERSION_ID)
        version_id = manifest["id"]
        fingerprint = sha256(json.dumps({name: sha256(contents).hexdigest()
                                         for name, contents in files.items()}, sort_keys=True).encode()).hexdigest()
        existing = db.execute("SELECT * FROM revisions WHERE id = ?", (version_id,)).fetchone()
        numbered = db.execute("SELECT * FROM revisions WHERE project_id = ? AND number = ?",
                              (project_id, int(manifest["revision"][1:]))).fetchone()
        if existing and existing["project_id"] != project_id:
            raise RequestError(409, "That revision ID is already taken.")
        existing = prior or existing or numbered
        created = existing is None
        if created:
            storage_key = f"{version_id}-{fingerprint}"
            versions = DATA / "versions"
            target = versions / storage_key
            if not target.exists():
                with TemporaryDirectory(prefix=".draft-", dir=versions) as staging:
                    package = Path(staging) / "package"
                    (package / "assets").mkdir(parents=True)
                    for name, contents in files.items():
                        path = package / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(contents)
                    package.rename(target)
            insert_revision(db, project_id, manifest, storage_key, fingerprint, request_id)
        else:
            matches = existing["id"] == version_id and existing["fingerprint"] == fingerprint
            if legacy and existing["id"] == version_id and existing["fingerprint"] is None:
                target = DATA / "versions" / existing["storage_key"]
                matches = all((target / name).is_file() and (target / name).read_bytes() == contents
                              for name, contents in files.items())
            if not matches:
                raise RequestError(409, "That revision or request ID already exists with different content.")
            if request_id and not existing["request_id"]:
                db.execute("UPDATE revisions SET request_id = ? WHERE id = ?", (request_id, version_id))
            elif request_id and request_id != existing["request_id"]:
                raise RequestError(409, "That revision already has a different request ID.")
        if legacy and activate:
            db.execute("INSERT INTO settings (key, value) VALUES ('active_version', ?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (version_id,))
        row = db.execute("SELECT * FROM revisions WHERE id = ?", (version_id,)).fetchone()
        version = revision_info(row)
        result = {"created": created, "version": version, "projectPath": project_path(project_id),
                  "reviewPath": version["reviewPath"], "isLatest": latest_revision(db, project_id)["id"] == version_id}
        if legacy:
            result.update(active=activate, reviewPath=f"/frame-review.html?version={version_id}")
        return result


def visible_notes(db, version_id, actor=None, owner=None):
    rows = db.execute(
        "SELECT id, number, frame, x, y, width, height, text, revision, author_id FROM notes "
        "WHERE version_id = ? AND deleted = 0 ORDER BY frame, number",
        (version_id,),
    )
    return [public_note(dict(row), actor, owner) for row in rows]


def public_note(note, actor, owner):
    if note is None:
        return None
    author = note.pop("author_id")
    note["canEdit"] = actor is None or actor == (author if author else owner)
    return note


def note_by_id(db, version_id, note_id):
    row = db.execute(
        "SELECT id, number, frame, x, y, width, height, text, revision, deleted, author_id FROM notes "
        "WHERE version_id = ? AND id = ?",
        (version_id, note_id),
    ).fetchone()
    return dict(row) if row else None


def clean_id(value):
    if not isinstance(value, str) or not NOTE_ID.fullmatch(value):
        raise RequestError(400, "Invalid note ID.")
    return value


def clean_text(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 2000:
        raise RequestError(400, "A note must contain 1 to 2,000 characters.")
    return value.strip()


def clean_creation(note, manifest):
    if not isinstance(note, dict):
        raise RequestError(400, "Invalid note.")
    frame = note.get("frame")
    x, y = note.get("x"), note.get("y")
    last_frame = manifest["duration"] - int(bool(manifest.get("capture") or manifest.get("live")))
    if type(frame) is not int or not 0 <= frame <= last_frame:
        raise RequestError(400, "The note is outside this version's timeline.")
    if not all(type(value) in (int, float) and 0 <= value <= 1 and math.isfinite(value)
               for value in (x, y)):
        raise RequestError(400, "Invalid canvas position.")
    # A box starts at the pin and extends right and down. Both sizes are omitted for a point.
    width, height = note.get("width"), note.get("height")
    if (width, height) != (None, None) and not all(
            type(size) in (int, float) and math.isfinite(size) and 0 < size and start + size <= 1 + 1e-9
            for start, size in ((x, width), (y, height))):
        raise RequestError(400, "Invalid canvas box.")
    return clean_id(note.get("id")), frame, x, y, clean_text(note.get("text")), width, height


def insert_note(db, version_id, values, preferred_number=None, actor=None):
    used = db.execute(
        "SELECT number FROM notes WHERE version_id = ? ORDER BY number DESC",
        (version_id,),
    ).fetchall()
    taken = {row["number"] for row in used}
    number = preferred_number if preferred_number and preferred_number not in taken else max(taken, default=0) + 1
    note_id, frame, x, y, text, width, height = values
    db.execute(
        "INSERT INTO notes (version_id, id, number, frame, x, y, text, author_id, width, height) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (version_id, note_id, number, frame, x, y, text, actor, width, height),
    )


def import_notes(db, manifest, notes, actor):
    if not isinstance(notes, list) or len(notes) > 1000:
        raise RequestError(400, "Invalid notes import.")
    version_id = manifest["id"]
    prepared = []
    for note in notes:
        values = clean_creation(note, manifest)
        preferred = note.get("number")
        preferred = preferred if type(preferred) is int and 0 < preferred < 2**31 else None
        prepared.append((preferred, values))
    for preferred, values in sorted(prepared, key=lambda item: item[0] or 2**31):
        if note_by_id(db, version_id, values[0]) is None:
            insert_note(db, version_id, values, preferred, actor)


def mutate_note(db, manifest, body, actor, owner):
    version_id = manifest["id"]
    operation = body.get("operation")
    if not isinstance(operation, str):
        raise RequestError(400, "Unknown note operation.")
    if operation == "import":
        import_notes(db, manifest, body.get("notes"), actor)
        return None
    if operation == "create":
        values = clean_creation(body.get("note"), manifest)
        existing = note_by_id(db, version_id, values[0])
        if existing is None:
            insert_note(db, version_id, values, actor=actor)
        elif ((actor and existing["author_id"] != actor) or existing["deleted"]
              or tuple(existing[key] for key in ("id", "frame", "x", "y", "text", "width", "height")) != values):
            raise RequestError(409, "That note already exists with different content.")
        return note_by_id(db, version_id, values[0])

    if operation not in {"edit", "delete", "restore"}:
        raise RequestError(400, "Unknown note operation.")
    note_id = clean_id(body.get("id"))
    note = note_by_id(db, version_id, note_id)
    if note is None:
        raise RequestError(404, "That note could not be found.")
    if actor and actor != (note["author_id"] or owner):
        raise RequestError(403, "Only the note author can change this note.")
    text = clean_text(body.get("text")) if operation == "edit" else note["text"]
    deleted = operation == "delete"
    if operation == "edit" and note["deleted"]:
        raise RequestError(409, "That note was deleted in another tab.")
    if note["deleted"] == deleted and note["text"] == text:
        return note
    if type(body.get("revision")) is not int or body["revision"] != note["revision"]:
        raise RequestError(409, "That note changed in another tab. Reopen it before making changes.")
    db.execute(
        "UPDATE notes SET text = ?, deleted = ?, revision = revision + 1 WHERE version_id = ? AND id = ?",
        (text, deleted, version_id, note_id),
    )
    return note_by_id(db, version_id, note_id)


def read_notes(version_id, actor=None):
    version = get_version(version_id)
    with closing(connect()) as db:
        owner = get_project(db, version["projectId"])["owner_id"]
        notes = visible_notes(db, version_id, actor, owner)
    for note in notes:
        note["timeSeconds"] = note["frame"] / version["fps"]
    return {"version": version, "notes": notes}


def write_notes(version_id, body, actor=None):
    version, _ = load_version(version_id)
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        owner = get_project(db, version["projectId"])["owner_id"]
        note = mutate_note(db, version, body, actor, owner)
        return {"notes": visible_notes(db, version_id, actor, owner), "note": public_note(note, actor, owner)}


def animation_document(manifest, folder, *, preview=False):
    preview_file = folder / "preview.html"
    source = preview_file if preview and preview_file.is_file() else folder / "animation.html"
    animation = source.read_text(encoding="utf-8")
    for name in manifest.get("assets", []):
        mime = ASSET_TYPES[Path(name).suffix.lower()]
        encoded = base64.b64encode((folder / "assets" / name).read_bytes()).decode()
        uri = f"data:{mime};base64,{encoded}"
        for relative in (name, './' + name, 'assets/' + name, './assets/' + name):
            pattern = r"((?:\bhref|\bsrc)\s*=\s*|\burl\(\s*)([\"'])(" + re.escape(relative) + r")\2"
            animation = re.sub(pattern, lambda match: match[1] + match[2] + uri + match[2], animation)
    return animation.encode()


def editor_page(manifest):
    template = (STATIC / "editor.html").read_text(encoding="utf-8")
    embedded = json.dumps(manifest, separators=(",", ":")).replace("<", "\\u003c")
    css = (STATIC / "editor.css").read_text(encoding="utf-8")
    code = (STATIC / "editor.js").read_text(encoding="utf-8")
    revision = manifest["revision"]
    if not re.fullmatch(r"v[0-9]+", revision):
        raise RuntimeError("Invalid revision label.")
    return (template.replace("@revision", revision)
            .replace("/* @styles */", css)
            .replace("/* @project */", embedded)
            .replace("/* @editor */", code)
            .replace("<!-- project title -->", escape(manifest["projectTitle"]))).encode()
