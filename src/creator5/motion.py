import math
import re

BED = (256, 256)

MIN_MARGIN = 10
AREA = math.pi * (1.75 / 2) ** 2
LAYER = re.compile(r"^;\s*(?:LAYER_CHANGE|CHANGE_LAYER|LAYER:\s*\d+)\s*$", re.IGNORECASE)
WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


class Bounds:
    def __init__(self):
        self.xmin = self.ymin = math.inf
        self.xmax = self.ymax = -math.inf

    def add(self, x, y):
        self.xmin = min(self.xmin, x)
        self.xmax = max(self.xmax, x)
        self.ymin = min(self.ymin, y)
        self.ymax = max(self.ymax, y)

    def arc(self, x, y, u, v, p, direction):
        # Include cardinal extrema along the swept arc, not just its endpoints.
        if "R" in p:
            dx, dy = u - x, v - y
            length = math.hypot(dx, dy)
            r = p["R"]
            if not length or length > 2 * abs(r):
                raise ValueError("Invalid or incomplete toolpath")
            factor = direction * math.copysign(math.sqrt(r * r - length * length / 4), r) / length
            cx, cy = (x + u) / 2 - dy * factor, (y + v) / 2 + dx * factor
        elif "I" in p or "J" in p:
            cx, cy = x + p.get("I", 0), y + p.get("J", 0)
        else:
            raise ValueError("Invalid or incomplete toolpath")
        radius = math.hypot(x - cx, y - cy)
        if radius <= 0 or abs(radius - math.hypot(u - cx, v - cy)) > 0.1:
            raise ValueError
        begin = math.atan2(y - cy, x - cx)
        end = math.atan2(v - cy, u - cx)
        angle = (direction * (end - begin)) % math.tau
        for i, (a, b) in enumerate(((1, 0), (0, 1), (-1, 0), (0, -1))):
            if (x, y) == (u, v) or (direction * (i * math.pi / 2 - begin)) % math.tau <= angle:
                self.add(cx + a * radius, cy + b * radius)
        return radius * (math.tau if (x, y) == (u, v) else angle)

    def margins(self):
        if self.xmin == math.inf:
            raise ValueError("Invalid or incomplete toolpath")
        return (self.xmin, BED[0] - self.xmax, self.ymin, BED[1] - self.ymax)


class Motion:
    def __init__(self):
        self.purge, self.model = Bounds(), Bounds()
        self.started = False
        self.x = self.y = None
        self.z = 0.0
        self.dx = self.dy = 0
        self.f = None
        self.max_flow = 0.0
        self.unknown_flow = False
        self.rel_xy = self.rel_e = False
        self.slots = set()
        self.tool = None
        self.segment = None

    def read(self, line):
        self.segment = None
        if line.lstrip().startswith(";"):
            if not self.started and LAYER.fullmatch(line.strip()):
                self.started = True
            return
        code = line.partition(";")[0].strip().upper()
        if not code:
            return
        # Flash Studio emits these two non-motion settings. Match the entire
        # command so an unknown macro or a second instruction still fails closed.
        if re.fullmatch(r"SET_VELOCITY_LIMIT ACCEL=(?:[1-9]\d{0,3}|10000)", code) or re.fullmatch(
            r"SET_PRESSURE_ADVANCE ADVANCE=0(?:\.\d{1,6})?", code
        ):
            return
        if code[0] not in "GMTN" or "\x00" in code:
            raise ValueError
        words = WORD.findall(code)
        if words and words[0][0] == "N":
            words.pop(0)
        if not words:
            raise ValueError
        letter, number = words[0]
        cmd = letter + (number.lstrip("0") or "0")
        if cmd == "M83":
            self.rel_e = True
        elif cmd in ("G90", "G91"):
            self.rel_xy = cmd == "G91"
        elif cmd in ("T0", "T1", "T2", "T3"):
            self.tool = int(number) + 1
            self.slots.add(self.tool)
        elif letter == "T" or cmd in {"G20", "G18", "G19", "G90.1", "M200", "M82"}:
            raise ValueError
        elif cmd in ("G0", "G1", "G2", "G3", "G92"):
            p = {k: float(w) for k, w in words[1:] if k in "XYZEIJRF"}
            if (
                WORD.sub("", code).strip()
                or len(p) != len(words) - 1
                or not all(map(math.isfinite, p.values()))
            ):
                raise ValueError("Invalid or incomplete toolpath")
            if cmd == "G92":
                if "Z" in p:
                    raise ValueError
                # G92 changes coordinates without moving the physical tool.
                if "X" in p:
                    if self.x is None:
                        raise ValueError("Invalid or incomplete toolpath")
                    self.dx = self.x - p["X"]
                if "Y" in p:
                    if self.y is None:
                        raise ValueError("Invalid or incomplete toolpath")
                    self.dy = self.y - p["Y"]
                return
            self.f = p.get("F", self.f)
            if "Z" in p:
                self.z = p["Z"] + (self.z if self.rel_xy else 0)
                if not 0 <= self.z <= 256:
                    raise ValueError
            x, y = self.x, self.y
            if self.rel_xy:
                if x is None or y is None:
                    raise ValueError("Invalid or incomplete toolpath")
                self.x, self.y = x + p.get("X", 0), y + p.get("Y", 0)
            else:
                self.x = p["X"] + self.dx if "X" in p else x
                self.y = p["Y"] + self.dy if "Y" in p else y
            delta = p.get("E", 0)
            if delta <= 0 or not p.keys() & {"X", "Y", "I", "J", "R"}:
                return
            if self.x is None or self.y is None:
                raise ValueError("Invalid or incomplete toolpath")
            bounds = self.model if self.started else self.purge
            if x is not None and y is not None:
                bounds.add(x, y)
            bounds.add(self.x, self.y)
            if cmd in ("G2", "G3"):
                if x is None or y is None:
                    raise ValueError("Invalid or incomplete toolpath")
                length = bounds.arc(x, y, self.x, self.y, p, -1 if cmd == "G2" else 1)
            elif x is None or y is None:
                raise ValueError
            else:
                length = math.hypot(self.x - x, self.y - y)
            if self.started:
                if not self.rel_e or self.tool is None:
                    raise ValueError
                self.segment = (x, y, self.x, self.y, delta)
            if length >= 0.5:
                if self.f is None or self.f <= 0:
                    self.unknown_flow = True
                else:
                    self.max_flow = max(self.max_flow, delta * AREA / length * self.f / 60)

    def margins(self):
        if not self.started:
            raise ValueError("Invalid or incomplete toolpath")
        return self.model.margins()
