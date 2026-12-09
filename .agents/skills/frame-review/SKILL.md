---
name: frame-review
description: Prepare a seekable Frame Review revision of a local browser animation or interactive bit, share the review link, and iterate from pinned notes.
---

# Send a draft to Frame Review

Keep the bit's normal publish directory, usually `content/`, as the source of truth. Keep browser walkthroughs and their generated recordings in a sibling `review/` directory. Send a revision to Frame Review when asked. Publishing the bit to Differ is a separate action.

- **Interactive draft:** Read [Capture a browser walkthrough](references/capture.md). Use the actual controls and verify the visible results. Run the recorder and check that the resulting Frame Review timeline seeks both ways and can open a pin.
- **Existing seekable draft:** Use `push_draft` with the existing `window.renderReviewFrame(seconds)` renderer, fps, duration in frames, and optional chapters and viewport. Given a timestamp, it must produce the same result regardless of the previous seek. [The orbit example](../../../examples/orbit.html) computes its moon position directly from time. The [Tavern review](https://frame-review.exe.xyz/bits/tavern/revisions/tavern-interactive-v25) shows how a purpose-built walkthrough can coexist with the interactive build. For a large local HTML draft, use `start_upload` and the CLI `push-draft --upload-url`.

Reuse the same Frame Review project when iterating. The project URL follows the latest revision. Give the reviewer its permanent revision URL as well, so their feedback stays tied to the reviewed build. Read pins with `get_notes` or the CLI `get-notes` using that revision ID. Update the original draft, run the same walkthrough again, and upload the next revision to the existing project.

Hosted projects require a connected account for uploads. Use Frame Review's **Connect your agent** instructions when the MCP tools are unavailable. You can verify a capture on a loopback server using the local CLI.
