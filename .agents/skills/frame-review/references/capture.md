# Capture a browser walkthrough

Start from the working publish directory. Choose one continuous path a reviewer would actually want to scrub through. Use one chapter per meaningful transition or experiment. Record the real click or drag, the response, and enough of the resting state to inspect it. If a second path matters, give it its own chapter and reach it using the real controls.

A walkthrough is a local `.mjs` module with a default async function. Use these helpers from the recorder:

- `page` is the Playwright page running the local draft. Prefer role and text locators for buttons. For a canvas, inspect it at the capture viewport and use coordinates relative to its bounding box.
- `chapter(title, async () => { ... })` marks the next captured frame and includes the following steps in that chapter.
- `hold(seconds)` records time passing, including transitions, even without any input.
- `until(asyncCheck, description, timeoutSeconds = 5)` records while waiting for the expected visible result. The check should return a boolean promptly. Use `isVisible()` or a direct DOM state read.
- `drag(locator, [startX, startY], [endX, endY], seconds = 0.35)` records a mouse drag. Coordinates are fractions of the target from its top left.

Use the draft's usual local preview to inspect the controls and measure canvas gestures at the capture viewport. For a static bundle, serve it with `python3 -m http.server --bind 127.0.0.1 --directory /path/to/content 8000`, then open `http://127.0.0.1:8000` in a browser. Keep that viewport consistent across revisions. For canvas-only changes, check the rendered frames around the action and look for a nearby visible caption or selected control to use in the walkthrough's assertion.

For a branching science essay, a walkthrough might open the first experiment and wait for the diagram to settle, drag across the worm and wait for its regrowth caption, advance through the actual experiments, then show both the triangle and square magnets and the final pyramid flip. Capture enough of the transitions in between for the reviewer to step through them. The [runnable example](../../../../examples/capture-walkthrough.mjs) shows a smaller drag and visible-result check.

## Commands

Run these from a Frame Review checkout. Use absolute paths for a draft in a different workspace. The recorder needs Node.js 22 or newer and FFmpeg with libx264.

```sh
npm ci --prefix capture
npm exec --prefix capture -- playwright install chromium
node capture/record.mjs --content /path/to/content --walkthrough /path/to/review/walkthrough.mjs --out /path/to/review/take-1
```

The default viewport is 390×693 at 30 fps. Use `--width`, `--height`, and `--fps` when the draft calls for other values. The recorder creates the output directory. Choose a fresh directory each time. It writes `capture.mp4` and a `manifest.json` with the draft content digest, viewport, captured frame count, and chapter frames and thumbnails. The capture currently records visuals without sound and has a 16 MB upload limit including encoding overhead.

### Local review

In one terminal, run `uv sync --locked` and `uv run --locked python -m frame_review`. Use a fresh `FRAME_REVIEW_DATA` directory for disposable checks. From a second terminal in the checkout:

```sh
uv run --locked python -m frame_review.cli create-project my-bit "My bit"
uv run --locked python -m frame_review.cli push-capture /path/to/review/take-1 --project my-bit
```

For a server on another loopback port, set `FRAME_REVIEW_URL` in the CLI terminal. Keep the same project ID for later takes.

### Hosted review

Call MCP `create_project` for the first draft. After the recording is ready, call `start_upload` with that project ID and pass its single-use URL to the local CLI. The URL expires after ten minutes. Keep it out of shared notes and logs.

```sh
uv run --locked python -m frame_review.cli push-capture /path/to/review/take-1 --upload-url "$UPLOAD_URL"
```

Verify the returned revision link in a browser. Jump into a transition, step backward and forward, then open a pin and check that the same frame returns. The CLI returns both the revision URL and the latest project URL. Reuploading identical capture files to the same project reuses the revision. After edits, record to a fresh directory and upload it to the same project. Keep the bit's original publish directory as the input to the Differ publishing tool.
