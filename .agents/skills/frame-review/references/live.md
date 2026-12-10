# Review a live draft

Use a live walkthrough when the reviewer should be able to open a pin and interact with the bit in the restored state. Use the bit's existing browser entry point and keep the publish bundle read-only. Put the walkthrough script and generated companion in a sibling `review/` directory.

## Work through a complete example

From a Frame Review checkout with Node.js 22 or newer and Python 3.13 or newer:

```sh
npm ci --prefix capture
npm exec --prefix capture -- playwright install chromium
uv sync --locked
uv run --locked python -m frame_review
```

In a second terminal in the checkout, generate and upload the companion for the existing moon demo.

```sh
node capture/record-live.mjs --content examples/capture-demo --walkthrough examples/live-walkthrough.mjs --out review/moon/companion.json
uv run --locked python -m frame_review.cli create-project live-moon "Move the moon"
uv run --locked python -m frame_review.cli push-live examples/capture-demo review/moon/companion.json --project live-moon
```

Open the returned `reviewUrl`. Scrub to the end of **Drag the moon across the sky** and check that the moon is on the right and the status reads **Moon moved**. Use **Pin a note**, click the stage, and save a note. Scrub backward into **Moon at rest**, then step forward and backward using the arrow buttons. Reload the revision and click the note. Verify **Moon moved** and the moon's position return. Drag the moon again using the bit's own controls, then reopen the pin and verify the scripted state returns.

A companion goes with one immutable revision. The upload checks the paths and bytes of every bundled file. After an edit, generate a companion at a fresh path and upload both to the same project. The previous revision and its pins keep their original bundle and companion.

## Script the interaction

The [moon walkthrough](../../../../examples/live-walkthrough.mjs) exports `probes` and one default async function. Start by opening your bit at the usual review viewport. Pick a path whose intermediate and final results you can verify.

- `chapter(title, async () => { … })` groups recorded frames on the timeline. Start with a short hold to show the initial state.
- `click(selector)` activates one visible control. `drag(selector, from, to, seconds)` and `gesture(selector, points, seconds)` replay a pointer path using fractional coordinates within one element. Use `gesture` for a freehand circle or another path with bends.
- `keyDown(key)` and `keyUp(key)` send scripted key events. Use `hold(seconds)` between them for a held key.
- `hold(seconds)` advances the timeline. `until(check, description, timeoutSeconds = 5)` advances one frame at a time until a read-only check passes. Use the Playwright `frame` for those checks, and drive changes through the recorded input helpers.
- Each probe has a CSS `selector` and a `read` of `text`, `count`, or `visible`. Choose probes that distinguish the states a reviewer will pin. For a wishlist, check its count and whether the particular item's control is pressed. For an inventory, check for the open bag and the list of item names. The recorder also compares the draft's private local and session storage contents during replay.

By default the recorder uses `index.html` at 390×693 and 30 frames per second. Use `--entry`, `--width`, `--height`, or `--fps` for a different entry point or viewport. Both the recorder and Frame Review isolate the draft from other pages and use fresh browser storage for each mount. Local assets load from the bundle. The walkthrough stays in one browser document and uses replayable inputs, a seeded random sequence, and a shared timeline for script timers and animation callbacks. Remote services, transitions between documents, and controls that require a trusted browser gesture are outside the scripted replay. Use [a recorded walkthrough](capture.md) for paths that depend on those features.

During review, opening a pin restores its scripted time and enables the bit's controls. Interacting starts exploration. Select **Return to walkthrough**, scrub, or open a pin to resume the script. Once you see **Replay failed**, read the frame and error shown on the preview. Repeat the maker's checks for that part of the path and record again if selectors or state probes have drifted.

## Send a hosted revision

Call MCP `create_project` for a new project. After generation, call `start_upload` and use the single-use link within ten minutes.

```sh
uv run --locked python -m frame_review.cli push-live /path/to/content /path/to/review/companion.json --upload-url "$UPLOAD_URL"
```

The bundle and companion share the 16 MB JSON upload limit. Open the exact revision URL in the reviewer's browser and verify a pin after reload. Keep the stable project URL for subsequent drafts.
