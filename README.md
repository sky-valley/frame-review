# Frame Review

Review browser animations on a timeline. Scrub to a frame, pin feedback on the canvas or drag a box around the area you mean, and let an agent read the notes and upload the next revision. A bit's link opens its latest revision. Each revision has a permanent link and its own comments.

## Try it locally

Use Python 3.13 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv sync --locked
uv run --locked python -m frame_review
```

Open [Frame Review](http://127.0.0.1:8080). In another terminal, load the example.

```sh
uv run --locked python -m frame_review.cli create-project orbit Orbit
uv run --locked python -m frame_review.cli push-draft examples/orbit.html examples/orbit.json --project orbit
```

The local app stores SQLite and revision files in `.frame-review/`. Set `FRAME_REVIEW_DATA` to put them elsewhere. The local server listens on loopback and does not ask you to sign in.

## Connect an agent

Open **Connect your agent** from the app. It has setup steps for Codex, Claude web, Claude Desktop, and Claude Code. The Streamable HTTP endpoint is `/mcp`.

Try asking, “Create a bit for this draft, upload it to Frame Review, and give me the review link.” After you pin notes, ask the agent to read them and upload a revision to the same bit.

A draft is an HTML document that defines `window.renderReviewFrame(seconds)`. Its review manifest provides the frame rate and duration in frames, and can set `width` and `height` to the design size in pixels, such as 390 and 693. The preview is drawn at that size and scaled to fit, so text keeps its proportions. Smaller numbers such as 9 and 16 only set the shape, and the preview is 2 by 3 without them. Companion images, fonts, and audio can be referenced by plain filename or `assets/filename`.

A draft that is too large to pass as a tool argument can be uploaded from disk. The agent calls `start_upload` for a single-use link that lasts ten minutes, then posts the files to it.

```sh
uv run --locked python -m frame_review.cli push-draft draft.html draft.json --upload-url "$UPLOAD_URL"
```

## Review a live draft

Upload the original bit bundle with a separate, revision-bound walkthrough companion. The timeline replays the bit's inputs at the recorded viewport. Open a pin to restore its state, then use the draft's controls directly. Scrubbing or reopening a pin returns to the scripted walkthrough.

```sh
npm ci --prefix capture
npm exec --prefix capture -- playwright install chromium
node capture/record-live.mjs --content examples/capture-demo --walkthrough examples/live-walkthrough.mjs --out review/moon/companion.json
uv run --locked python -m frame_review.cli create-project live-moon "Move the moon"
uv run --locked python -m frame_review.cli push-live examples/capture-demo review/moon/companion.json --project live-moon
```

For hosted review, call `start_upload` and pass its URL as `--upload-url`. The [live walkthrough guide](.agents/skills/frame-review/references/live.md) shows how to script gestures, check state, and verify pins after a reload.

## Record an interactive draft

Ask your coding agent to send the draft to Frame Review and have it follow the [Frame Review skill](.agents/skills/frame-review/SKILL.md). The recorder uses the draft's existing browser controls. Keep the walkthrough and generated capture alongside the bit's publish folder.

With Node.js 22 or newer and FFmpeg with libx264, try the sample from a Frame Review checkout:

```sh
npm ci --prefix capture
npm exec --prefix capture -- playwright install chromium
node capture/record.mjs --content examples/capture-demo --walkthrough examples/capture-walkthrough.mjs --out review/take-1
uv run --locked python -m frame_review.cli create-project moon "Move the moon"
uv run --locked python -m frame_review.cli push-capture review/take-1 --project moon
```

For hosted review, call `start_upload` after recording and use `push-capture review/take-1 --upload-url "$UPLOAD_URL"`. Open the returned revision to scrub the real walkthrough and pin notes. Record a new take for each draft update and keep using the same project. The [capture guide](.agents/skills/frame-review/references/capture.md) covers the walkthrough helpers and revision workflow.

## Host it

Build with `docker build -t frame-review .`. Mount a persistent directory at `/data` and publish port `8080` behind HTTPS. Keep the database, revision assets, and encrypted OAuth state together when making backups.

Create a Google OAuth web client for the browser and register the deployment's `/sign-in/google/callback` URL. Create an agentic web client for MCP and register `/auth/callback`. Set the Google Auth Platform audience to External to accept users outside your organization. Configure the following environment variables in your deployment's secret store or private environment file.

| Variable | Value |
| --- | --- |
| `FRAME_REVIEW_ORIGIN` | Your public HTTPS origin |
| `FRAME_REVIEW_GOOGLE_CLIENT_ID` | Browser Google OAuth client ID |
| `FRAME_REVIEW_GOOGLE_CLIENT_SECRET` | Browser Google OAuth client secret |
| `FRAME_REVIEW_MCP_GOOGLE_CLIENT_ID` | MCP Google OAuth client ID |
| `FRAME_REVIEW_MCP_GOOGLE_CLIENT_SECRET` | MCP Google OAuth client secret |
| `FRAME_REVIEW_GOOGLE_DOMAIN` | Optional Google Workspace domain restriction. Omit to accept any verified Google account. |
| `FRAME_REVIEW_SESSION_KEY` | A long random value for signing browser sessions |

Existing deployments that share an OAuth client can leave both MCP variables unset and keep both callbacks on that client.

Hosted review links are public. Signed-in users can post notes, note authors can edit their notes, and bit owners can publish revisions.

## Contribute

See [Contributing](CONTRIBUTING.md) for local checks and how to open a pull request. The sample animation is a good starting point for bug reports.

[MIT License](LICENSE)
