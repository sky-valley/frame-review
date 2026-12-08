# Contributing to Frame Review

1. Fork the repository and make a branch from `main`.
2. Run `uv sync --locked`, then start the app with `uv run --locked python -m frame_review`. The README shows how to load the sample animation.
3. Run `uv run --locked python -m unittest discover -s tests`, then open a pull request. Describe what changed and how you checked it.

For an editor change, check playback, scrubbing, and at least one pinned comment. For an upload or storage change, check that an old revision still opens with its own notes after a new upload.

Use the sample animation or a small fixture you can share publicly. Put reproducible steps in issues and pull requests, and keep private drafts, review notes, and credentials in your local data directory or secret store.
