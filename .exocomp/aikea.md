# Frame Review deployment

The lock builds and tests a Docker image from `main`. Its executable launcher refers to the built image by ID. The service starts that image under systemd and checks its local health endpoint before activation succeeds.

Provision Docker, curl, and the persistent data directory on the target host. Give the service user access to Docker and write access to its data directory. Supply `FRAME_REVIEW_DATA_DIR` and the variables from the [hosting guide](../README.md#host-it) in the service environment. For HTTPS hosts, set `FRAME_REVIEW_HEALTH_HOST` to the public hostname. Adjust `FRAME_REVIEW_HOST_PORT` when running on another port.

`art.launcher` verifies the executable produced by `deploy/build`. If it fails, check the Docker build output and the application tests. Runtime credentials are supplied when the launcher starts the application.

For an existing capture that needs less bandwidth, place a smaller `playback.mp4` next to the stored `capture.mp4`. Keep the frame count, timestamps and encoded dimensions identical so the timeline and pinned notes still match. Stage the file in the revision directory and rename it into place after validation. The editor uses this optional copy for playback and the original capture stays available at its existing media URL.
