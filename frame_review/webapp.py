"""HTTP editor, JSON API, and Streamable HTTP MCP for Frame Review."""

from contextlib import asynccontextmanager
from html import escape
import json
import logging
import re
import secrets
import sqlite3
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route

from . import identity, live, storage as review
from .storage import RequestError

ORIGIN = identity.ORIGIN
LOCAL_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?\Z")

mcp = FastMCP("Frame Review", auth=identity.mcp_provider,
              instructions=("Create a bit with create_project and upload it with push_draft. When the draft is too large "
                            "to pass as a tool argument, call start_upload and send it from disk. For an interactive draft, "
                            "follow the Frame Review skill at https://github.com/sky-valley/frame-review#review-a-live-draft. "
                            "Use its bit URL for the "
                            "latest draft and the exact revision for pinned notes. The connected Google account owns the bits it creates."))
UPLOAD_LINK_SECONDS = 600
# Upload links live in memory: they are short-lived and the server runs as one process.
upload_links = {}


def issue_upload_link(project_id, actor):
    now = time.monotonic()
    for token in [token for token, link in upload_links.items() if link[2] <= now]:
        del upload_links[token]
    token = secrets.token_urlsafe(32)
    upload_links[token] = (project_id, actor, now + UPLOAD_LINK_SECONDS)
    return f"/api/uploads/{token}"


async def tool_call(operation, *args, use_actor=False):
    try:
        actor = await identity.mcp_actor()
        return await run_in_threadpool(operation, *args, **({"actor": actor} if use_actor else {}))
    except RequestError as error:
        raise ToolError(str(error)) from None


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_projects() -> dict[str, Any]:
    """List bits and their latest revisions."""
    return await tool_call(review.list_projects)


@mcp.tool()
async def create_project(project_id: str, title: str) -> dict[str, Any]:
    """Create a bit with a unique lowercase ID and a display title. Returns its permanent page."""
    result = await tool_call(review.create_project, project_id, title, use_actor=True)
    return dict(result, projectUrl=ORIGIN + result["project"]["path"])


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_versions(project_id: str) -> dict[str, Any]:
    """List a bit's immutable revisions, newest first."""
    return await tool_call(review.list_revisions, project_id)


@mcp.tool()
async def push_draft(project_id: str, animation: str, fps: int, duration: int,
                     assets: dict[str, str] | None = None, start: int = 0,
                     chapters: list[dict[str, Any]] | None = None, source_path: str = "index.html",
                     revision: str | None = None, request_id: str | None = None,
                     width: int | None = None, height: int | None = None) -> dict[str, Any]:
    """Upload a revision and make it the latest. Pass HTML with window.renderReviewFrame(seconds), a duration in frames, and companion files as filename to base64. Set width and height to the design size in pixels, such as 390 and 693, and the preview is drawn at that size and scaled to fit; smaller numbers such as 9 and 16 only set the shape, and the preview is 2 by 3 without them. Revision numbers are automatic. Reuse request_id when retrying the same upload."""
    manifest = {"fps": fps, "duration": duration, "start": start, "sourcePath": source_path, "revision": revision,
                "width": width, "height": height}
    if chapters is not None:
        manifest["chapters"] = chapters
    body = {"manifest": manifest, "animation": animation, "assets": assets or {}, "requestId": request_id}
    result = await tool_call(review.push_draft, project_id, body, use_actor=True)
    return dict(result, projectUrl=ORIGIN + result["projectPath"], reviewUrl=ORIGIN + result["reviewPath"])


@mcp.tool()
async def start_upload(project_id: str) -> dict[str, Any]:
    """Get a single-use link for uploading from disk. Within ten minutes, run push-draft, push-capture, or push-live with --upload-url. For push-live, pass the unchanged content directory and its generated companion.json. Keep the link private. Reuse requestId across retries."""
    try:
        actor = await identity.mcp_actor()
        await run_in_threadpool(review.require_owner, project_id, actor)
    except RequestError as error:
        raise ToolError(str(error)) from None
    path = issue_upload_link(project_id, actor)
    return {"uploadUrl": ORIGIN + path, "uploadPath": path, "expiresInSeconds": UPLOAD_LINK_SECONDS}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_notes(version_id: str) -> dict[str, Any]:
    """Read a revision's pinned notes, with exact frames, seconds and normalized canvas positions. A note with width and height marks that boxed area, starting at x and y."""
    return await tool_call(review.read_notes, version_id, use_actor=True)


@mcp.tool()
async def add_note(version_id: str, frame: int, x: float, y: float, text: str,
                   note_id: str | None = None, width: float | None = None,
                   height: float | None = None) -> dict[str, Any]:
    """Pin a comment to a revision and frame. Coordinates are measured from the top left and range from 0 to 1. To box an area, also pass its width and height; x and y are then its top left corner. Reuse note_id to retry."""
    note = {"id": note_id or str(uuid4()), "frame": frame, "x": x, "y": y, "text": text,
            "width": width, "height": height}
    result = await tool_call(review.write_notes, version_id, {"operation": "create", "note": note}, use_actor=True)
    return result["note"]


@mcp.tool()
async def edit_note(version_id: str, note_id: str, revision: int, text: str) -> dict[str, Any]:
    """Edit a note using its current edit revision from get_notes."""
    body = {"operation": "edit", "id": note_id, "revision": revision, "text": text}
    result = await tool_call(review.write_notes, version_id, body, use_actor=True)
    return result["note"]


async def json_body(request, limit=review.MAX_BODY):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise RequestError(415, "Use application/json.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise RequestError(413, "The request exceeds the upload limit.")
        data.extend(chunk)
    try:
        body = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise RequestError(400, "Invalid JSON.") from None
    if not isinstance(body, dict):
        raise RequestError(400, "Expected a JSON object.")
    return body


def index_page(title, body):
    safe_title = escape(title)
    return HTMLResponse(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark">
<title>{safe_title} · Frame Review</title><style>
:root {{ color-scheme: dark; font: 16px system-ui, sans-serif; background: #11171e; color: #eceff2 }}
main {{ max-width: 38rem; padding: 2.5rem 1.5rem; margin: auto }}
a {{ color: #9ddcfb; text-underline-offset: .2em }}
h1 {{ margin-top: 1.75rem; font-size: 2rem; line-height: 1.15 }}
ul {{ list-style: none; padding: 0 }}
ul > li {{ border-top: 1px solid #303b49 }}
ul > li > a {{ display: flex; justify-content: space-between; align-items: baseline; gap: 1rem; padding: 1rem 0 }}
small {{ color: #a9bacb; text-align: right }}
ol {{ padding-inline-start: 1.5rem }}
ol > li {{ padding-inline-start: .25rem }}
h2 {{ font-size: 1.1rem; margin: 1.4rem 0 .5rem }}
p {{ line-height: 1.5 }}
pre {{ white-space: pre-wrap; overflow-wrap: anywhere }}
</style><main><nav><a href="/bits">Frame Review</a></nav><h1>{safe_title}</h1>{body}</main></html>""")


def index(request):
    projects = review.list_projects()["projects"]
    entries = []
    for project in projects:
        latest = project["latestRevision"]
        label = latest["revision"] if latest else "Awaiting first revision"
        entries.append(f'<li><a href="{project["path"]}">{escape(project["title"])}<small>{label}</small></a></li>')
    body = "<ul>" + "".join(entries) + "</ul>" if entries else "<p>Ask your agent to create a bit with <code>create_project</code>.</p>"
    return index_page("Bits", '<p><a href="/connect">Connect your agent</a></p>' + body)


def connect_agent(request):
    endpoint = escape((ORIGIN or f"http://{request.headers['host']}") + "/mcp")
    browser_connector = ""
    claude_login = ""
    codex_login = ""
    if ORIGIN:
        browser_connector = """<p><strong>Claude web or desktop.</strong> Go to <strong>Customize → Connectors → Add custom connector</strong>. Paste the URL, choose <strong>OAuth</strong> and <strong>Claude’s published identity</strong> if asked, then select <strong>Connect</strong> and sign in with Google.</p>
<p>On Claude Team, a workspace owner adds the connector once. Teammates select <strong>Connect</strong> to sign in.</p>"""
        claude_login = "\nclaude mcp login frame-review"
        codex_login = " Select <strong>Authenticate</strong> and sign in with Google."
    return index_page("Connect your agent", f"""
<ol>
<li><h2>Connect once</h2>
<p><code>{endpoint}</code> <button type="button" onclick="navigator.clipboard.writeText(this.previousElementSibling.textContent).then(() => this.textContent = 'Copied')">Copy URL</button></p>
{browser_connector}
<p><strong>Codex.</strong> Go to <strong>Settings → MCP servers → Add server</strong>, choose <strong>Streamable HTTP</strong>, and paste the URL.{codex_login}</p>
<details><summary>Claude Code (terminal)</summary><pre><code>claude mcp add --transport http frame-review {endpoint}{claude_login}</code></pre></details>
</li>
<li><h2>Ask your agent</h2><p>“Send this draft to Frame Review so I can scrub and pin notes.” For an interactive draft, point your agent to the <a href="https://github.com/sky-valley/frame-review#record-an-interactive-draft">browser walkthrough guide</a>.</p></li>
<li><h2>Review and repeat</h2><p>Open the link, scrub to a moment, and pin a note. Then ask your agent, “Read my notes and upload a new revision to the same bit.”</p></li>
</ol>""")


def editor(request):
    project_id = request.path_params.get("project_id")
    if project_id is None:
        version_id = request.query_params.get("version") or review.legacy_catalog()["default"]
        if version_id is None:
            return index(request)
    else:
        version_id = request.path_params.get("version_id")
        if version_id is None:
            project = review.list_revisions(project_id)["project"]
            if project["latestRevision"] is None:
                return index_page(project["title"], "<p>Ask your agent to upload the first revision with <code>push_draft</code>, or <code>start_upload</code> for a large draft.</p>")
            version_id = project["latestRevision"]["id"]
    manifest, folder = review.load_version(version_id, project_id)
    manifest["hasSeparatePreview"] = (folder / "preview.html").is_file()
    manifest["signInRequired"] = bool(ORIGIN and not identity.browser_actor(request))
    return HTMLResponse(review.editor_page(manifest))


def health(request):
    return Response(status_code=204)


async def projects_api(request):
    if request.method in {"GET", "HEAD"}:
        return JSONResponse(await run_in_threadpool(review.list_projects))
    actor = identity.browser_actor(request, required=True)
    body = await json_body(request)
    result = await run_in_threadpool(review.create_project, body.get("id"), body.get("title"), actor)
    return JSONResponse(result, status_code=201 if result["created"] else 200)


async def revisions_api(request):
    project_id = request.path_params.get("project_id")
    if request.method in {"GET", "HEAD"}:
        result = await run_in_threadpool(review.list_revisions, project_id) if project_id else await run_in_threadpool(review.legacy_catalog)
        return JSONResponse(result)
    actor = identity.browser_actor(request, required=True)
    body = await json_body(request, review.MAX_DRAFT_BODY)
    result = await run_in_threadpool(review.push_draft, project_id or review.DEFAULT_PROJECT, body,
                                     legacy=project_id is None, actor=actor)
    return JSONResponse(result, status_code=201 if result["created"] else 200)


async def upload_api(request):
    token = request.path_params["token"]
    # Read the draft before answering, so a client that is still sending receives the reply.
    body = await json_body(request, review.MAX_DRAFT_BODY)
    link = upload_links.pop(token, None)
    if link is None or link[2] <= time.monotonic():
        raise RequestError(404, "This upload link has expired or was already used. Get a new one with start_upload.")
    project_id, actor, _ = link
    try:
        result = await run_in_threadpool(review.push_draft, project_id, body, actor=actor)
    except RequestError:
        upload_links[token] = link  # a rejected draft can be corrected and sent again
        raise
    result = dict(result, projectUrl=ORIGIN + result["projectPath"], reviewUrl=ORIGIN + result["reviewPath"])
    return JSONResponse(result, status_code=201 if result["created"] else 200)


def animation(request):
    manifest, folder = review.load_version(request.path_params["version_id"])
    if manifest.get("capture") or manifest.get("live"):
        raise RequestError(404, "This revision has no seekable HTML animation.")
    return PlainTextResponse(review.animation_document(manifest, folder, preview=request.query_params.get("preview") == "1"))


def live_companion(request):
    manifest, folder = review.load_version(request.path_params["version_id"])
    if not manifest.get("live"):
        raise RequestError(404, "This revision has no live walkthrough.")
    return FileResponse(folder / live.COMPANION, media_type="application/json")


def live_bundle(request):
    version_id = request.path_params["version_id"]
    manifest, folder = review.load_version(version_id)
    name = request.path_params["path"]
    if not manifest.get("live"):
        raise RequestError(404, "This revision has no live bundle.")
    prefix = f"/api/versions/{version_id}/live/"
    origin = ORIGIN or f"http://{request.headers['host'].lower()}"
    headers = {"Access-Control-Allow-Origin": "null",
               "Content-Security-Policy": live.bundle_policy(origin + prefix)}
    if name == live.RUNTIME:
        return FileResponse(review.STATIC / live.RUNTIME, media_type="text/javascript", headers=headers)
    if not live.valid_path(name) or not (file := folder / "bundle" / name).is_file():
        raise RequestError(404, "Live draft file was not found.")
    if name == manifest["sourcePath"]:
        return HTMLResponse(live.review_document(file.read_bytes(), prefix + live.RUNTIME), headers=headers)
    return FileResponse(file, media_type=live.MIME.get(file.suffix.lower(), "application/octet-stream"), headers=headers)


def capture(request):
    manifest, folder = review.load_version(request.path_params["version_id"])
    if not manifest.get("capture"):
        raise RequestError(404, "This revision has no captured walkthrough.")
    if request.query_params.get("playback") == "1":
        playback = folder / "playback.mp4"
        if playback.is_file():
            return FileResponse(playback, media_type="video/mp4")
    return FileResponse(folder / "capture.mp4", media_type="video/mp4")


async def notes_api(request):
    version_id = request.path_params["version_id"]
    if request.method in {"GET", "HEAD"}:
        actor = identity.browser_actor(request)
        result = await run_in_threadpool(review.read_notes, version_id, actor)
        return JSONResponse(dict(result, signInRequired=bool(ORIGIN and not actor)))
    actor = identity.browser_actor(request, required=True)
    body = await json_body(request)
    result = await run_in_threadpool(review.write_notes, version_id, body, actor)
    return JSONResponse(dict(result, signInRequired=False))


def error_response(status, message, headers=None):
    return JSONResponse({"error": message}, status_code=status, headers=headers)


async def request_error(request, error):
    return error_response(error.status, str(error))


async def database_error(request, error):
    logging.exception("Frame Review storage error")
    if "locked" in str(error).lower():
        return error_response(503, "Storage is busy. Try again.")
    return error_response(500, "SQLite storage is unavailable.")


class RequestPolicy:
    """Apply the same host and write policy to the editor and the MCP transport."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host = headers.get("host", "").lower()
        allowed_host = host == urlsplit(ORIGIN).netloc.lower() if ORIGIN else bool(LOCAL_HOST.fullmatch(host))
        origin = headers.get("origin")
        # The consent form's no-referrer policy can suppress its Origin. FastMCP
        # verifies the form against a short-lived transaction and an HttpOnly cookie.
        oauth_consent = (scope["path"] == "/consent" and scope["method"] == "POST" and origin == "null"
                         and headers.get("sec-fetch-site") in {None, "same-origin"})
        sandbox_asset = (origin == "null" and scope["method"] in {"GET", "HEAD"}
                         and re.fullmatch(r"/api/versions/[a-z0-9.-]+/live/.+", scope["path"]))
        if not allowed_host or (origin and origin != (ORIGIN or f"http://{host}") and not (oauth_consent or sandbox_asset)):
            await error_response(403, "Use the configured Frame Review origin.")(scope, receive, send)
            return
        async def send_response(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"cache-control", b"no-store"),
                                      (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]
            await send(message)

        await self.app(scope, receive, send_response)


@asynccontextmanager
async def lifespan(app):
    review.initialize()
    async with mcp_http.lifespan(mcp_http):
        yield


mcp_http = mcp.http_app(path="/mcp", json_response=True, stateless_http=True,
                        max_request_body_size=review.MAX_DRAFT_BODY)
middleware = [Middleware(RequestPolicy), Middleware(GZipMiddleware, minimum_size=32_768, compresslevel=3)]
if ORIGIN:
    middleware.insert(1, Middleware(SessionMiddleware, secret_key=identity.SESSION_KEY, session_cookie="frame_review",
                                   https_only=True, max_age=7 * 24 * 60 * 60))

app = Starlette(lifespan=lifespan,
                middleware=middleware,
                routes=[Route("/", index), Route("/bits", index), Route("/connect", connect_agent), Route("/frame-review.html", editor),
                        Route("/sign-in", identity.browser_sign_in), Route(identity.BROWSER_CALLBACK, identity.browser_callback),
                        Route("/signed-in", identity.browser_signed_in),
                        Route("/healthz", health), Route("/bits/{project_id}", editor),
                        Route("/bits/{project_id}/revisions/{version_id}", editor),
                        Route("/api/bits", projects_api, methods=["GET", "POST"]),
                        Route("/api/bits/{project_id}", revisions_api),
                        Route("/api/bits/{project_id}/revisions", revisions_api, methods=["POST"]),
                        Route("/api/versions", revisions_api, methods=["GET", "POST"]),
                        Route("/api/uploads/{token}", upload_api, methods=["POST"]),
                        Route("/api/versions/{version_id}/animation", animation),
                        Route("/api/versions/{version_id}/capture.mp4", capture),
                        Route("/api/versions/{version_id}/companion.json", live_companion),
                        Route("/api/versions/{version_id}/live/{path:path}", live_bundle),
                        Route("/api/versions/{version_id}/notes", notes_api, methods=["GET", "POST"]),
                        Mount("/", app=mcp_http)],
                exception_handlers={RequestError: request_error, sqlite3.OperationalError: database_error,
                                    ClientDisconnect: lambda request, error: Response(status_code=400)})
