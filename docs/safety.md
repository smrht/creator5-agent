# How preflight decides

A detached part can turn into loose filament, then foul a cooling fan or nozzle. An extrusion fault may be a consequence. Inspect the part, tool and slice before blaming the hardware or resuming.

## What the gate measures

Run `creator5 check part.gcode` offline. Exit 0 means the supported checks passed. Exit 2 means a warning or an unverifiable file. The same parser runs on the bytes sent by upload and again at start.

| Rule | Blocking condition |
| --- | --- |
| PR-1 | Estimated height is at least 50 mm and at least four times the narrowest base dimension, or the same height threshold with under 15% estimated base coverage. |
| PR-2 | A hazard in a G-code comment or a warning in the optional slicer result. Inspect the reported lines in the original file. |
| PR-3 | Any extrusion path from the first layer onward comes within 10 mm of the edge of the 256 mm bed. Includes support, skirt, brim, wipe tower and arc extrema. Excludes the pre-layer purge. |
| PR-7 | PLA or unknown material exceeds 12.5 mm³/s on a segment at least 0.5 mm long. Aim for 12 mm³/s or less for PLA. |

These thresholds are conservative working rules. They are not manufacturer limits. The parser assumes 1.75 mm filament, relative extrusion (M83), millimetres and fixed layer height. It estimates contact from first-layer model extrusion volume divided by first-layer height. It measures the aggregate footprint, so several independent objects or thin upright walls can fool it. It cannot certify arbitrary G-code, detect every unsafe command or predict adhesion.

Use plain `.gcode` with explicit T0 through T3 selection, a layer height, layer markers, first-layer height and typed model paths. Export from Flash Studio. Archives, missing measurements, impossible geometry, absolute extrusion and inconsistent tool changes are refused. For multi-tool prints the gate checks tower transitions and priming. It does not reproduce slicer profile validation. No slicer is bundled.

If you have Flash Studio's result JSON, put it beside the job as `part.gcode.result.json`. The client checks nested plates even when the top-level result says success. A failed return code or unreadable result blocks the job. The client cannot recover warnings left only in slicer logs or a dialog.

## Human decisions

Fix the slice first. For a reviewed warning a human can pass `--override-risk "PR-3 inspected the brim and measured clearance"` on the CLI. Include every flagged rule ID and a reason on **each** operation. The Python methods accept the equivalent `override` string. Structural errors have no override. Starting also requires `--confirm`. A previous upload never grants permission to start.

A local SHA-256 receipt binds the checked file and any result JSON to the printer address, port, serial and filename. Receipts live in `state_dir` (default `~/.local/state/creator5`). A pending receipt reserves the name if a write goes unanswered. Never reuse names. The LAN listing does not prove remote byte identity. If another client can replace a file, inspect it and upload under a new name. Use one controller at a time.

## Physical checks still matter

- Check the bed is empty and clean, confirm every material by hand and weigh short spools. Slot 1 is T0. A presence sensor cannot measure remaining grams.
- For PLA, plan ventilation before starting. If the required lid or door position prevents LAN start, use the touchscreen. Never defeat a sensor or change the enclosure mid-print.
- With a new head, material or profile, try a small test piece and observe the first layers.
- After loose filament, a detached part or an extrusion fault, inspect all affected tools and cooling fans according to the manufacturer's instructions before attempting another job. Do not rely on remote pause for physical safety.
