# Camera failure detection on stock firmware

Run `creator5 watch` on a computer that can reach the printer. Stop with Ctrl+C. It checks status every ten seconds plus processing time, and only opens the MJPEG stream while the state is `printing`. It closes the stream after one complete JPEG because some firmware accepts one viewer at a time. No camera images are saved by the watcher.

**Start with notifications only.** A moving head, shadows, infill, a purge tower or normal model growth can look like a defect. The stock camera has blind spots. The scores are evidence for inspection, not calibrated failure probabilities. No real-world precision or recall has been measured.

## Why this design

| Option | Decision |
| --- | --- |
| Frame differences and printer telemetry | Default. Runs locally on a CPU with Pillow and NumPy. Works offline and exposes which signal fired. Geometry and lighting limit what it can infer. |
| [Obico ml_api](https://github.com/TheSpaghettiDetective/obico-server/tree/release/ml_api) | Optional separate CPU service. Obico publishes the server and model under [AGPL-3.0](https://github.com/TheSpaghettiDetective/obico-server/blob/release/LICENSE). This MIT package includes neither. Its HTTP response has one failure class, so it cannot identify the exact fault. |
| A small [ONNX Runtime](https://onnxruntime.ai/docs/execution-providers/) model | CPU execution is feasible. A runtime alone supplies no labeled data or usable detector. We have no validated, permissively licensed weights for this camera and all three defect types. |
| Vision model API | Excluded from v1. A key, image transfer, latency, operating costs and inconsistent scores are a poor default for a home camera. |

## Local signals

The first frame becomes a reference at 160 × 120 pixels. The watcher subtracts the median brightness shift. It resets the reference after large scene changes and refreshes the reference after quiet intervals. A new filename or leaving the printing state resets the history.

- **Spaghetti** counts narrow, high-contrast ridges that appear against the reference.
- **Detached part** looks for a disappearance and an appearance separated in the image. A head moving through the frame is a common confounder.
- **Possible nozzle blob** looks for a compact patch in the central tool travel area. This fixed region does not track the nozzle. Buildup outside it can be missed.
- **Stall** compares both progress and layer number. If neither changes for 600 seconds, it alerts. Missing telemetry alone cannot trigger a stall. Adjust `--stall-seconds` for very slow layers.

Visual alerts need three consecutive scores of at least 0.75. Local image changes must overlap by at least half their combined area between observations. A persistent signal sends one alert until it clears. Camera, status or model failure is reported separately. Camera loss leaves telemetry checks running.

## Deliver alerts

Standard output receives JSON events. Use `CREATOR5_WEBHOOK_URL` to also POST JSON, or set both `CREATOR5_HA_URL` (the Home Assistant base URL) and `CREATOR5_HA_TOKEN` for [persistent notifications](https://www.home-assistant.io/integrations/persistent_notification/). Prefer HTTPS. A delivery failure is reported locally. Events contain signal names, scores and action outcomes. They omit images, filenames and credentials.

For a custom sink, instantiate `creator5.watch.Monitor(printer, sink=callback)` and call `poll()` at a fixed interval. It returns the current scores and calls the sink on events. Treat gaps as unknown.

## Optional model and auto-pause

Run the upstream Obico CPU service separately in the **same network namespace** as the watcher. Keep it private. Set `CREATOR5_OBICO_PORT` to its local port (typically 3333) and `CREATOR5_OBICO_TOKEN` if it requires bearer authentication. Port 0 disables it. A container with only a published port has a different loopback interface and cannot fetch the frame.

The adapter opens a temporary loopback-only URL with a random path for one frame. It calls Obico's `GET /p/?img=…`, closes the listener and uses the highest valid failure score. Obico may log the temporary URL. Run only a trusted service. The alert policy here is independent of Obico's own long-term smoothing.

Leave `auto_pause` false while evaluating the detector. To authorize automatic pauses set `"auto_pause": true` in the watcher's private configuration and enable Obico. This is independent of MCP permissions. Only three consecutive model scores of at least 0.90 can trigger a pause. The client rechecks that the same named file is still printing. It attempts one pause per filename per watcher process, including when confirmation is lost. Restarting clears that memory. Heuristics or stalled progress alone never pause. The watcher never starts, resumes or cancels a job.

Tests use generated JPEG patterns and a mock HTTP detector that fetches the actual in-memory frame. They cover alert timing, loss of telemetry, network failures, job changes and pause policy. Evaluate under supervision on your own printer before relying on alerts.
