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
