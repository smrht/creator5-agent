# Calibrate a Creator 5 Pro

A temperature reading tells you how hot a nozzle was. It cannot tell you whether the layers bonded. The passport separates those readings from settings you tested on a specific head, plate and spool.

## Start with the machine

1. Configure the printer as described in the [README](../README.md). Run `creator5 onboard`. The first run collects two status readings at least ten seconds apart. Further runs reuse a reading less than ten seconds old. Use `--samples 6` for a short series. Run once at idle and again during a normal print to capture both chamber ranges.
2. Read `next.question` and `next.fields`. Copy the keys from `next.observation`, add a `values` object and save the answer with `creator5 onboard --record`. Pass `-` to read JSON from standard input. Partial answers work. Run `creator5 onboard` again to continue.
3. Confirm the nozzle on **each** head. Slots and heads 1, 2, 3, 4 correspond to T0, T1, T2, T3. Check labels against the physical spools. A presence sensor cannot distinguish colours, grades or remaining weight.
4. When a calibration step comes up, open its local models or use the corresponding slicer test. Save only results you can support with a measurement or inspection. Never treat model generation as permission to print.

Here are example answers to show the format. Replace the values with your own observations. Repeat the head and material entries for each occupied slot. Record an empty slot with just `"loaded":false` in its values.

```sh
creator5 onboard --record '{"section":"hardware","values":{"plate":"textured PEI","enclosure":"stock","door":"open for PLA","lid":"removed for PLA","camera":true}}'
creator5 onboard --record '{"section":"nozzles","head":2,"values":{"size_mm":0.4,"metal":"hardened steel"}}'
creator5 onboard --record '{"section":"environment","values":{"room_c":21,"humidity_pct":48,"draft":"none","location":"workbench","pla_ventilation":"door open, lid off","petg_enclosure":"door closed","asa_enclosure":"closed with exhaust"}}'
creator5 onboard --record '{"section":"materials","head":2,"values":{"loaded":true,"brand":"Example","type":"PETG-CF","colour":"black","diameter_mm":1.75,"opened":"2026-03-15","dried":null,"remaining_g":410,"abrasive":true}}'
creator5 onboard --record '{"section":"materials","head":3,"values":{"loaded":false}}'
creator5 onboard --show
```

Record dates as YYYY-MM-DD. Use `null` for unknown dates, humidity or remaining weight. Weigh short spools before printing. If the device omits the model or firmware, the hardware step asks for them. A reported nozzle model or camera flag cannot verify installed metal, bore or image quality.

For automatic humidity, set `ha_humidity_entity` to a sensor such as `sensor.workshop_humidity` in private config with `ha_url` and `ha_token`. The client reads only that entity via GET and accepts 0–100 with a % unit. Check the timestamp before relying on a previous reading. Keep secrets out of observations.

## Prepare a job

`creator5 calibrate TEST` also works offline. Replace TEST with a name below. Files appear under `state_dir/calibration/`. Regenerating a test replaces its STL files. Copy them elsewhere before editing. The models use millimetres. An STL contains geometry only. It cannot vary temperature, speed, fan or pressure advance.

- Start with a trusted Flash Studio Creator 5 Pro preset matching the nozzle, plate and material. Keep the model at 100%, flat and centred on the 256 × 256 mm bed. Use fixed layers and check the actual first-layer height. Use no supports for the diagnostic spans. Inspect every slicer warning.
- For a sweep, prefer the built-in tests described in the [OrcaSlicer calibration guide](https://github.com/OrcaSlicer/OrcaSlicer/wiki/calibration_guide) when available in a compatible slicer. Check the actual parameter changes and tool in the preview and exported file. Otherwise repeat a coupon at one constant setting per job. Change one variable at a time. Never send a generic Orca project or unverified firmware commands. Use plain Flash Studio G-code.
- Stay within the spool, machine and plate instructions. Check for moisture first. Verify nozzle wear resistance, minimum bore and feed compatibility before abrasive or CF materials. Set up PLA ventilation before starting. Check the PETG grade's enclosure needs. Use a suitable enclosure and ventilation for ASA. Never defeat a door or lid interlock.
- Run `creator5 check trial.gcode` on **each** export. Inspect the preview for accidental extra tools and disconnected parts. Include the tower and brim in the 10 mm edge margin. Stay below the [PR-1, PR-2, PR-3 and PR-7 limits](safety.md). Keep PLA at or below 12 mm³/s when planning a sweep. Stop on any warning. Every start requires a separate human decision. Watch the first layers.

## Score the nine tests

Use the test name as the observation section. Include the head, material, values and a short evidence note with job ID, preset and the observation that decided it. The numbers below describe the models. They do not predict your settings.

| Test | How to slice and inspect | Record |
| --- | --- | --- |
| `first-layer` | Slice the 60 mm square as one 0.20 mm layer. Verify layer count. After cooling, look for joined lines across the sheet. Gaps suggest too little contact. Ridges or scraping call for inspection. Check plate cleanliness and levelling first. | Tested `bed_c` and the actual signed `z_offset_mm` from the machine or profile. Never derive a correction from a photograph. |
| `health` | Inspect the 24, 16 and 8 mm steps for shifts, skips, lifted corners and uneven extrusion. Measure the cooled base in X and Y above the first layer. Compare with 24 mm and your required tolerance. | `health_ok` as a boolean. Include both measurements and defects in the evidence. A failure prompts inspection. |
| `temperature` | Use a temperature tower or five 6 mm bands above the 2 mm base. Set changes at 2, 8, 14, 20 and 26 mm. Check the temperature actually settles. Compare stringing, bridge sag and bond strength after cooling. | `nozzle_c` of the clean band that retains adequate bonding. |
| `pressure` | Prefer the built-in line or pattern test after verifying firmware support. Alternatively repeat the 32 mm square tower with two walls, no top or infill, fixed speed and acceleration. Compare corner bulges and gaps after corners. | `pressure_advance` and `advance_mode` together. Use `pressure` or `linear` according to the tested firmware. Never transfer coefficients between dialects. |
| `flow` | Prefer the slicer's flow ratio test. Alternatively repeat the 30 × 30 × 2 mm tile with solid top layers and ironing off. Inspect under side light. Pick a continuous surface without furrows or raised ridges. | Final `flow_ratio`. For a percentage modifier, multiply the old ratio by (1 + modifier / 100). A direct ratio or additive modifier uses its own slicer's formula. |
| `retraction` | Use the built-in test or repeat the twin posts. Confirm travels cross the gap. Hold speed, temperature and travel strategy constant. Pick the shortest distance that clears strings without gaps on restart. | `retraction_mm` and `retraction_mm_s`. |
| `volumetric` | Prefer a volumetric speed sweep. Alternatively use the 120 mm wall with no top or infill and fixed line width and layer height. Verify achieved flow in preview. Stop at thinning, weak bonding or skips. Confirm a lower clean rate on a repeat. | `max_flow_mm3_s` for that nozzle and temperature. If no failure was reached, note that this is a tested working limit. |
| `cooling` | Compare the 45° slope and 20 mm bridge at fixed speed and temperature. Change the part fan first, then bridge cooling. Compare underside sag, edge curl and bond strength. Check slicer fan overrides. | Tested `fan_pct` and `bridge_fan_pct` from the slicer. |
| `alignment` | Use the four parts together as described below. Check every restart against the preview for gaps, droplets and colour carryover. | Signed `x_error_mm`, `y_error_mm` versus T0 and `prime_ok` per head. T0 takes only `prime_ok`. |

A fixed camera snapshot can document lifting, gross shifts and strings. Compare the same angle and lighting. Measure the cooled part with calipers for offsets. Inspect every affected tool after a detachment or extrusion fault before retrying.

### Measure three heads against T0 in one print

Import `alignment-T0.stl` through `alignment-T3.stl` together as **one multipart assembly**. Preserve shared coordinates and orientation. Assign each file to the matching tool. Use four compatible spools of the same type with contrasting colours. Keep the prime tower enabled and check filament requirements per tool.

T0 makes three 32 mm square frames with 3 mm walls. From left to right, T1, T2 and T3 each make a 20 mm square inside a 26 mm opening. The nominal gap is 3 mm on every side. Verify the layout in preview. Do not let the slicer arrange the inserts separately.

Measure opposite gaps near the middle of each edge before removing the pieces. With +X right and +Y toward the back, X error is (left gap − right gap) / 2 and Y error is (front gap − back gap) / 2. A 3.2 mm left gap and 2.8 mm right gap give +0.2 mm X error. Record the observed displacement. Firmware correction signs can differ. Repeat before changing an offset. Do not score a shifted or lifted insert.

Use the same job ID for all four observations from that print. Check the first extrusion after each tool switch, including the return to T0. If a direction fails, include the previous and incoming tool in the evidence. Revisit prime volume and wipe behaviour before retesting.

## Use the evidence

These examples show the input format for a scored test, a job log and a lookup. Keep photos outside the repository. The log stores paths only and never opens them.

```sh
creator5 onboard --record '{"section":"temperature","head":2,"material":"PETG-CF","values":{"nozzle_c":242},"evidence":"tower B, band 3, clean bridge and sound bond"}'
creator5 onboard --record '{"section":"history","values":{"job":"tower B","settings":{"head":2,"material":"PETG-CF","layer_mm":0.2},"outcome":"completed","defects":["strings on band 1"],"photos":["inspection/tower.jpg"]}}'
creator5 advise --material PETG-CF --head 2
```

The lookup is offline. Refresh onboarding and confirm the spool before relying on it. A measured value includes its source, UTC timestamp, test and evidence. The `unknown` map names the missing tests. For an unavailable setting, submit `null` with the reason in `evidence`. This lets you continue with other tests. Deferred results keep onboarding incomplete. Never invent a health or priming pass.

Measurements are keyed by head, material label, brand, colour, diameter, abrasive flag, opening date, nozzle size and metal, plate, model and firmware. Alignment also depends on the four-tool setup. Repeat after maintenance, a new lot, drying or significant environmental changes. The software cannot detect an identical replacement nozzle or spool. Record changed conditions and retest dependent settings after a change in temperature, speed or flow.

## Agent and private storage

The MCP server asks clients to call `onboarding_status` first. Use `onboarding_next_step` to finish initial sampling and prepare the next question or job. Pass the same JSON as above under the `observation` key to `record_observation`. Use `get_profile` and its `current_settings` view for matching measurements. Instructions guide clients. Physical controls retain the separate approval checks in [safety.md](safety.md).

The JSON source and generated Markdown live in `state_dir/passport-<device hash>/profile.json` and `profile.md`. Format version 1 records device, human, calibration and inferred sources. Keep the directory private. MCP clients can read notes, file paths and history. Use one writer at a time. If a crash leaves a `.writing` lock, verify no writer is running and back up the directory before clearing the stale lock.

On stock firmware, two samples during printing exposed these fields from `/detail`. Other firmware may omit fields.

- Four readings each in `nozzleTemps` and `nozzleTargetTemps`. Bed and chamber use `platTemp`, `platTargetTemp`, `chamberTemp` and `chamberTargetTemp`. The separate `leftTemp`, `leftTargetTemp`, `rightTemp` and `rightTargetTemp` fields have no verified four-head mapping.
- `coolingFanSpeed`, `chamberFanSpeed`, `internalFanStatus` and `externalFanStatus` are device readings. Neither per-head fan duty nor conversion to slicer percentages was established.
- `model`, `firmwareVersion`, `nozzleCnt`, `nozzleModel`, `camera`, `doorStatus`, `status` and `matlStationInfo.slotInfos` supply context. Chamber ranges are inferred separately from idle/ready and printing samples. The last 120 readings are kept. Missing states stay unknown until observed.

Offline verification with Flash Studio 1.7.9 and a PLA preset produced nine plain G-code files from twelve STLs. All nine passed preflight, including a four-tool job with 16 mm minimum margin. This tested geometry and parser compatibility. Physical quality, sweep changes and settings still need a supervised test for your setup.
