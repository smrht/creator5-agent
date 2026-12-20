"""CPU-only trend monitoring. Heuristic signals are not diagnoses."""

import io
import time
from collections import Counter

import numpy as np
from PIL import Image

from .backends import notify, obico
from .config import PrinterError


def grayscale(jpeg):
    with Image.open(io.BytesIO(jpeg)) as image:
        return np.asarray(image.convert("L").resize((160, 120)), dtype=np.int16)


def visual_scores(base, frame):
    # Subtract global exposure drift. Reject scene cuts, e.g. a light toggle.
    delta = frame - base
    delta = delta - np.median(delta)
    change = np.abs(delta) > 42
    if change.mean() > 0.45:
        return {"scene_change": 1.0}
    # New thin, high-contrast ridges crossing the bed in either direction.
    strands = 0
    for axis in (0, 1):
        view = delta if axis == 0 else delta.T
        middle = view[2:-2]
        strands += np.count_nonzero(
            (np.abs(middle) > 42) & (np.abs(view[:-4]) < 30) & (np.abs(view[4:]) < 30)
        )
    # A translated object leaves two separated, opposing patches.
    lost, added = delta < -42, delta > 42
    shift = 0.0
    if lost.any() and added.any():
        distance = np.linalg.norm(np.argwhere(lost).mean(0) - np.argwhere(added).mean(0))
        shift = min(1.0, distance / 14) * min(lost.sum(), added.sum()) / 280
    # Compact accumulation in the central tool travel area. This is a fixed ROI.
    roi = change[20:80, 30:130]
    tiles = roi.reshape(6, 10, 10, 10).mean(axis=(1, 3))
    blob = (
        tiles.max() * min(1.0, roi.sum() / 180)
        if min(lost.sum(), added.sum()) < 0.2 * change.sum()
        else 0
    )
    return {
        "spaghetti": min(1.0, strands / 300),
        "detached": float(min(1.0, shift)),
        "nozzle_blob": float(blob),
    }


class Monitor:
    def __init__(self, printer, *, stall_seconds=600, sink=None, clock=time.monotonic):
        self.printer = printer
        self.config = printer.config
        self.clock = clock
        self.sink = sink or (lambda event: notify(self.config, event))
        self.stall_seconds = stall_seconds
        self.attempted = set()
        self.offline = False
        self.reset()

    def reset(self):
        self.job = None
        self.progress = None
        self.base = None
        self.previous_change = None
        self.clean = 0
        self.counts = Counter()
        self.alerted = set()
        self.high = 0

    def _progress(self, d):
        p, layer = d.get("printProgress"), d.get("printLayer")
        value = (
            p if type(p) in (float, int) and 0 <= p <= 1 else None,
            layer if type(layer) is int and layer >= 0 else None,
        )
        now = self.clock()
        if value == (None, None) or value != self.progress:
            self.progress = value
            self.changed = now
            return 0.0
        return min(1.0, (now - self.changed) / self.stall_seconds)

    def poll(self):
        try:
            d = self.printer.status()
        except PrinterError:
            self.reset()
            if not self.offline:
                self.sink({"event": "status_unavailable"})
            self.offline = True
            return {}
        self.offline = False
        if d["status"].lower() != "printing":
            self.reset()
            return {}
        job = d.get("printFileName") or ""
        if self.job != job:
            self.reset()
            self.job = job
        scores = {"stall": self._progress(d)}
        try:
            jpeg = self.printer.snapshot()
            frame = grayscale(jpeg)
        except (PrinterError, OSError):
            scores["camera_unavailable"] = 1.0
            self.base = None
            self.previous_change = None
        else:
            if self.base is not None:
                scores.update(visual_scores(self.base, frame))
                # Require changes to persist in roughly the same part of the frame.
                delta = frame - self.base
                change = np.abs(delta - np.median(delta)) > 42
                prior = self.previous_change
                if prior is not None and (change & prior).sum() < 0.5 * (change | prior).sum():
                    for signal in ("spaghetti", "nozzle_blob", "detached"):
                        self.counts.pop(signal, None)
                self.previous_change = change
            if (
                self.base is None
                or "scene_change" in scores
                or (
                    self.clean >= 6
                    and all(
                        scores.get(k, 0) < 0.75 for k in ("spaghetti", "nozzle_blob", "detached")
                    )
                )
            ):
                self.base = frame
                self.clean = 0
                self.previous_change = None
            if self.config.obico_port:
                try:
                    scores["obico"] = obico(self.config, jpeg)
                except PrinterError:
                    scores["model_unavailable"] = 1.0
        active = {k for k, v in scores.items() if v >= (1.0 if k == "stall" else 0.75)}
        self.clean = 0 if active - {"stall", "model_unavailable"} else self.clean + 1
        self.counts = Counter({k: self.counts[k] + 1 for k in active})
        self.high = self.high + 1 if scores.get("obico", 0) >= 0.9 else 0
        eligible = {
            k for k in active if k == "stall" or k.endswith("unavailable") or self.counts[k] >= 3
        }
        new = eligible - self.alerted
        self.alerted = eligible
        action = "notify"
        if self.config.auto_pause and self.high >= 3 and job and job not in self.attempted:
            # Latch before sending. A lost acknowledgement must never replay a pause.
            self.attempted.add(job)
            try:
                self.printer.control("pause", confirm=True, expected_job=job)
                action = "pause_confirmed"
            except PrinterError:
                action = "pause_unconfirmed"
        if new or action != "notify":
            self.sink(
                {
                    "event": "inspect_print",
                    "signals": sorted(eligible),
                    "scores": scores,
                    "action": action,
                }
            )
        return scores


def watch(printer, interval=10, stall_seconds=600):
    monitor = Monitor(printer, stall_seconds=stall_seconds)
    while True:
        monitor.poll()
        time.sleep(interval)
