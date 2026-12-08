# Frame Review

Review browser animations on a timeline. Scrub to a frame, pin feedback on the canvas, and let an agent read the notes and upload the next revision. A bit's link opens its latest revision. Each revision has a permanent link and its own comments.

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

A draft is an HTML document that defines `window.renderReviewFrame(seconds)`. Its review manifest provides the frame rate and duration in frames. Companion images, fonts, and audio can be referenced by plain filename or `assets/filename`.

## Host it

Build with `docker build -t frame-review .`. Mount a persistent directory at `/data` and publish port `8080` behind HTTPS. Keep the database, revision assets, and encrypted OAuth state together when making backups.

Create a Google OAuth web application and register the deployment's `/auth/callback` and `/sign-in/google/callback` URLs. Configure the following environment variables in your deployment's secret store or private environment file.

| Variable | Value |
| --- | --- |
| `FRAME_REVIEW_ORIGIN` | Your public HTTPS origin |
| `FRAME_REVIEW_GOOGLE_CLIENT_ID` | Google OAuth client ID |
| `FRAME_REVIEW_GOOGLE_CLIENT_SECRET` | Google OAuth client secret |
| `FRAME_REVIEW_GOOGLE_DOMAIN` | Google Workspace domain allowed to sign in |
| `FRAME_REVIEW_SESSION_KEY` | A long random value for signing browser sessions |

Hosted review links are public. Signed-in teammates can post notes, note authors can edit their notes, and bit owners can publish revisions.

## Contribute

Run `uv run --locked python -m unittest discover -s tests` before opening a pull request. To report a bug, include the steps, your browser, and a small example you can share publicly. The sample animation is a good starting point for reproductions.

[MIT License](LICENSE)
