"""Validation and packaging for revision-bound live walkthroughs."""

import base64
from hashlib import sha256
import json
from pathlib import Path
import re

SCHEMA = 1
RUNTIME = "_frame_review_v1.js"
COMPANION = "companion.json"
MAX_FRAMES = 7_200
MAX_FILES = 500
PATH_PART = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9._ -]{0,119}\Z")
MIME = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".json": "application/json",
    ".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
    ".gif": "image/gif", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".avif": "image/avif", ".ico": "image/x-icon", ".woff": "font/woff", ".woff2": "font/woff2",
    ".ttf": "font/ttf", ".otf": "font/otf", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg", ".mp4": "video/mp4", ".webm": "video/webm", ".wasm": "application/wasm",
}


def valid_path(path):
    return (isinstance(path, str) and len(path) <= 360 and path != RUNTIME
            and all(PATH_PART.fullmatch(part) for part in path.split("/")))


def source_digest(files):
    digest = sha256()
    for name, contents in sorted(files.items()):
        digest.update(name.encode())
        digest.update(b"\0")
        digest.update(sha256(contents).digest())
    return digest.hexdigest()


def read_bundle(root):
    def visit(folder):
        for entry in folder.iterdir():
            if entry.name.startswith("."):
                continue
            name = entry.relative_to(root).as_posix()
            if not valid_path(name) or entry.is_symlink():
                raise ValueError(f"Unsupported live draft path: {name}")
            if entry.is_dir():
                yield from visit(entry)
            elif entry.is_file():
                yield name, entry.read_bytes()
            else:
                raise ValueError(f"Stage ordinary files in the live draft: {name}")

    return dict(visit(root))


def short_text(value, limit=500):
    return isinstance(value, str) and 0 < len(value) <= limit


def valid_action(action, width, height):
    if not isinstance(action, dict):
        return False
    kind = action.get("type")
    if kind == "click":
        return short_text(action.get("selector"))
    if kind in ("keydown", "keyup"):
        return short_text(action.get("key"), 40)
    if kind not in ("pointerdown", "pointermove", "pointerup"):
        return False
    x, y = action.get("x"), action.get("y")
    return (type(x) in (int, float) and 0 <= x < width and type(y) in (int, float) and 0 <= y < height
            and (kind != "pointerdown" or short_text(action.get("selector"))))


def package_live(payload, manifest):
    """Return validated files, or raise ValueError with a message for the maker."""
    if not isinstance(payload, dict):
        raise ValueError("Send the live bundle and its walkthrough companion together.")
    encoded = payload.get("bundle")
    companion = payload.get("companion")
    if not isinstance(encoded, dict) or not 1 <= len(encoded) <= MAX_FILES:
        raise ValueError(f"A live draft needs 1 to {MAX_FILES} bundle files.")
    files = {}
    for path, content in encoded.items():
        if not valid_path(path) or not isinstance(content, str):
            raise ValueError("Use ordinary relative paths for the live bundle.")
        try:
            files[path] = base64.b64decode(content, validate=True)
        except ValueError:
            raise ValueError(f"Invalid encoding for {path}.") from None
    if any(prefix in files for name in files for prefix in parent_paths(name)):
        raise ValueError("A live bundle path cannot be both a file and a directory.")
    if not isinstance(companion, dict) or type(companion.get("schema")) is not int or companion["schema"] != SCHEMA:
        raise ValueError("Generate the companion with the version 1 live walkthrough recorder.")
    entry = manifest["sourcePath"]
    if entry not in files or Path(entry).suffix.lower() not in (".html", ".htm"):
        raise ValueError("The live walkthrough needs an HTML entry file in the bundle.")
    try:
        files[entry].decode("utf-8-sig")
    except UnicodeError:
        raise ValueError("Use UTF-8 for the live draft entry document.") from None
    if companion.get("sourceDigest") != source_digest(files):
        raise ValueError("The walkthrough was generated for a different bundle. Regenerate it from these exact draft files.")
    for key in ("sourcePath", "width", "height", "fps", "duration", "chapters"):
        if companion.get(key) != manifest[key]:
            raise ValueError("The live timeline must match its walkthrough companion.")
    probes = companion.get("probes")
    if not isinstance(probes, list) or not 1 <= len(probes) <= 40 or any(
        not isinstance(probe, dict) or not short_text(probe.get("selector"))
        or probe.get("read") not in ("text", "count", "visible") for probe in probes
    ):
        raise ValueError("Supply up to 40 live state probes with a selector and text, count, or visible reads.")
    duration, width, height = manifest["duration"], manifest["width"], manifest["height"]
    events = companion.get("events")
    checkpoints = companion.get("checkpoints")
    if not indexed(events, duration) or not indexed(checkpoints, duration) or not checkpoints or checkpoints[0][0] != 0:
        raise ValueError("Live events and checkpoints need increasing frames and a starting checkpoint.")
    for _, actions in events:
        if not isinstance(actions, list) or not 1 <= len(actions) <= 64 or not all(
            valid_action(action, width, height) for action in actions
        ):
            raise ValueError("Invalid input action in the live walkthrough.")
    if not all(short_text(state, 32_000) for _, state in checkpoints):
        raise ValueError("The live walkthrough contains an invalid or oversized state checkpoint.")
    return {**{f"bundle/{name}": content for name, content in files.items()},
            COMPANION: json.dumps(companion, sort_keys=True).encode()}


def parent_paths(path):
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def indexed(entries, duration):
    if not isinstance(entries, list) or len(entries) > duration:
        return False
    previous = -1
    for pair in entries:
        if not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int or not previous < pair[0] < duration:
            return False
        previous = pair[0]
    return True


def review_document(source, runtime_path):
    # Install the bridge before the bit's scripts, while preserving standards mode.
    text = source.decode("utf-8-sig")
    match = re.match(r"\s*<!doctype[^>]*>", text, re.I)
    offset = match.end() if match else 0
    head = re.match(r"\s*(?:<html\b[^>]*>\s*)?<head\b[^>]*>", text[offset:], re.I)
    if head:
        offset += head.end()
    bridge = f'<script src="{runtime_path}"></script>'
    return (text[:offset] + bridge + text[offset:]).encode()


def bundle_policy(url):
    return (f"sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline' {url}; "
            f"style-src 'unsafe-inline' {url}; img-src {url} data: blob:; font-src {url} data:; "
            f"media-src {url} data: blob:; connect-src {url}; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'self'")
