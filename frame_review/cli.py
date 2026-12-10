#!/usr/bin/env python3
"""Frame Review tools for local agents. Run as a CLI or as a stdio MCP server."""

import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from . import live

BASE_URL = os.environ.get("FRAME_REVIEW_URL", "http://127.0.0.1:8080").rstrip("/")


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(ProxyHandler({}), NoRedirects)


def request(path, body=None, origin=None):
    origin = origin or BASE_URL
    address = urlsplit(origin)
    local = address.scheme == "http" and address.hostname in {"127.0.0.1", "localhost", "::1"}
    if (not (local or address.scheme == "https" and address.hostname)
            or address.path or address.username or address.password or address.query or address.fragment):
        raise ValueError("Use a loopback HTTP or hosted HTTPS origin for Frame Review.")
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        with OPENER.open(Request(origin + path, data=data, headers=headers), timeout=60) as response:
            return json.load(response)
    except HTTPError as error:
        with error:
            try:
                message = json.load(error)["error"]
            except (ValueError, KeyError):
                message = error.reason
        raise RuntimeError(f"Frame Review returned {error.code}: {message}") from None


def list_versions() -> dict[str, Any]:
    """List available Frame Review drafts and the version open by default."""
    versions = request("/api/versions")
    for version in versions["versions"]:
        version["reviewUrl"] = f"{BASE_URL}/frame-review.html?version={quote(version['id'], safe='')}"
    return versions


def list_projects() -> dict[str, Any]:
    """List bits with links to their latest revision."""
    result = request("/api/bits")
    for project in result["projects"]:
        project["url"] = BASE_URL + project["path"]
    return result


def create_project(project_id: str, title: str) -> dict[str, Any]:
    """Create a bit with a unique ID and display title."""
    result = request("/api/bits", {"id": project_id, "title": title})
    result["project"]["url"] = BASE_URL + result["project"]["path"]
    return result


def list_revisions(project_id: str) -> dict[str, Any]:
    """List a bit's immutable revisions and their review links."""
    result = request(f"/api/bits/{quote(project_id, safe='')}")
    for version in result["versions"]:
        version["reviewUrl"] = BASE_URL + version["reviewPath"]
    return result


def notes_path(version_id):
    return f"/api/versions/{quote(version_id, safe='')}/notes"


def get_notes(version_id: str | None = None) -> dict[str, Any]:
    """Read a review version's pinned notes. Includes canvas anchors, frame rate, and source path."""
    version_id = version_id or list_versions()["default"]
    if not version_id:
        raise ValueError("Specify the revision ID to read its notes.")
    result = request(notes_path(version_id))
    result["version"]["reviewUrl"] = BASE_URL + result["version"]["reviewPath"]
    return result


def add_note(version_id: str, frame: int, x: float, y: float, text: str,
             note_id: str | None = None, width: float | None = None, height: float | None = None) -> dict[str, Any]:
    """Pin a comment to a version and frame. x and y range from 0 to 1, measured from the canvas top left. To box an area, also pass its width and height; x and y are then its top left corner. Reuse note_id when retrying."""
    note = {"id": note_id or str(uuid4()), "frame": frame, "x": x, "y": y, "text": text,
            "width": width, "height": height}
    return request(notes_path(version_id), {"operation": "create", "note": note})["note"]


def edit_note(version_id: str, note_id: str, revision: int, text: str) -> dict[str, Any]:
    """Edit an existing note's text using its latest revision number from get_notes."""
    return request(notes_path(version_id),
                   {"operation": "edit", "id": note_id, "revision": revision, "text": text})["note"]


def push_draft(html_path: str, manifest_path: str, asset_paths: list[str] | None = None,
               activate: bool = True, project_id: str | None = None, request_id: str | None = None,
               upload_url: str | None = None) -> dict[str, Any]:
    """Upload an HTML file from this machine. For a bit, include project_id and the draft's frame rate and duration in the manifest. Reuse request_id to retry the same upload. For a hosted bit, pass the upload_url from the hosted start_upload tool instead of project_id."""
    source = Path(html_path).expanduser().resolve(strict=True)
    manifest = json.loads(Path(manifest_path).expanduser().read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("The draft manifest must be a JSON object.")
    if source.suffix.lower() not in {".html", ".htm"}:
        raise ValueError("The draft must be an HTML file.")
    manifest.setdefault("sourcePath", source.name)
    assets = {}
    for path in asset_paths or []:
        asset = Path(path).expanduser()
        if asset.name in assets:
            raise ValueError(f"Asset filenames must be unique: {asset.name}")
        assets[asset.name] = base64.b64encode(asset.read_bytes()).decode()
    return send_revision({
        "manifest": manifest,
        "animation": source.read_text(encoding="utf-8"),
        "assets": assets,
        "activate": activate,
        "requestId": request_id,
    }, project_id, upload_url)


def push_capture(directory: str, project_id: str | None = None, upload_url: str | None = None,
                 request_id: str | None = None) -> dict[str, Any]:
    """Upload the recorder's manifest and MP4 as an immutable review revision."""
    if not (project_id or upload_url):
        raise ValueError("Set --project for local review or --upload-url for hosted review.")
    folder = Path(directory).expanduser()
    manifest_bytes = (folder / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    if not isinstance(manifest, dict):
        raise ValueError("The capture manifest must be a JSON object.")
    video = (folder / "capture.mp4").read_bytes()
    fingerprint = sha256(manifest_bytes)
    fingerprint.update(video)
    return send_revision({"manifest": manifest, "capture": base64.b64encode(video).decode(),
                          "requestId": request_id or fingerprint.hexdigest()}, project_id, upload_url)


def push_live(content: str, companion: str, project_id: str | None = None,
              upload_url: str | None = None, request_id: str | None = None) -> dict[str, Any]:
    """Upload an unchanged bit bundle with the companion generated for it."""
    files = live.read_bundle(Path(content).expanduser().resolve(strict=True))
    walkthrough = json.loads(Path(companion).expanduser().read_text(encoding="utf-8"))
    if not isinstance(walkthrough, dict) or walkthrough.get("sourceDigest") != live.source_digest(files):
        raise ValueError("The walkthrough was generated for a different bundle. Regenerate it from these exact draft files.")
    manifest = {key: walkthrough.get(key) for key in ("sourcePath", "fps", "duration", "width", "height", "chapters")}
    fingerprint = sha256(json.dumps(walkthrough, sort_keys=True).encode()).hexdigest()
    body = {"manifest": manifest, "requestId": request_id or fingerprint,
            "live": {"bundle": {path: base64.b64encode(data).decode() for path, data in files.items()},
                     "companion": walkthrough}}
    return send_revision(body, project_id, upload_url)


def send_revision(body, project_id, upload_url):
    origin = BASE_URL
    path = f"/api/bits/{quote(project_id, safe='')}/revisions" if project_id else "/api/versions"
    if upload_url:
        link = urlsplit(upload_url)
        if (not link.path.startswith("/api/uploads/") or link.query or link.fragment
                or link.username or link.password):
            raise ValueError("Use the uploadUrl returned by start_upload.")
        origin, path = f"{link.scheme}://{link.netloc}", link.path
    result = request(path, body, origin)
    result["reviewUrl"] = origin + result["reviewPath"]
    result["projectUrl"] = origin + result["projectPath"]
    return result


def serve():
    from fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    mcp = FastMCP("Frame Review", instructions=(
        "Create a bit with create_project and upload it with push_draft. Use get_notes to read pinned review content."
    ))
    for function in (list_versions, list_projects, list_revisions, get_notes):
        mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))(function)
    for function in (create_project, add_note, edit_note, push_draft):
        mcp.tool()(function)
    mcp.run(transport="stdio")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("serve", help="Start the MCP server over stdio")
    commands.add_parser("list-versions")
    commands.add_parser("list-projects")
    create = commands.add_parser("create-project")
    create.add_argument("project_id")
    create.add_argument("title")
    revisions = commands.add_parser("list-revisions")
    revisions.add_argument("project_id")
    notes = commands.add_parser("get-notes")
    notes.add_argument("version_id", nargs="?")
    note = commands.add_parser("add-note")
    note.add_argument("version_id")
    note.add_argument("frame", type=int)
    note.add_argument("x", type=float)
    note.add_argument("y", type=float)
    note.add_argument("text")
    note.add_argument("--note-id")
    note.add_argument("--width", type=float)
    note.add_argument("--height", type=float)
    edit = commands.add_parser("edit-note")
    edit.add_argument("version_id")
    edit.add_argument("note_id")
    edit.add_argument("revision", type=int)
    edit.add_argument("text")
    push = commands.add_parser("push-draft")
    push.add_argument("html_path")
    push.add_argument("manifest_path")
    push.add_argument("--asset", dest="asset_paths", action="append")
    push.add_argument("--keep-current", dest="activate", action="store_false")
    push.add_argument("--project", dest="project_id")
    push.add_argument("--request-id")
    push.add_argument("--upload-url", help="Single-use link from the hosted start_upload tool")
    capture = commands.add_parser("push-capture", help="Upload a recorded walkthrough from disk")
    capture.add_argument("directory")
    destination = capture.add_mutually_exclusive_group(required=True)
    destination.add_argument("--project", dest="project_id")
    destination.add_argument("--upload-url", help="Single-use link from the hosted start_upload tool")
    capture.add_argument("--request-id")
    walkthrough = commands.add_parser("push-live", help="Upload a bit bundle and its live walkthrough companion")
    walkthrough.add_argument("content")
    walkthrough.add_argument("companion")
    destination = walkthrough.add_mutually_exclusive_group(required=True)
    destination.add_argument("--project", dest="project_id")
    destination.add_argument("--upload-url", help="Single-use link from the hosted start_upload tool")
    walkthrough.add_argument("--request-id")
    args = vars(parser.parse_args())
    action = args.pop("action")
    if action == "serve":
        serve()
        return
    handlers = {"list-versions": list_versions, "get-notes": get_notes, "add-note": add_note,
                "edit-note": edit_note, "push-draft": push_draft, "push-capture": push_capture, "list-projects": list_projects,
                "create-project": create_project, "list-revisions": list_revisions, "push-live": push_live}
    try:
        print(json.dumps(handlers[action](**args), indent=2))
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
