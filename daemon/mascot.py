"""The Claude mascot, drawn procedurally as flat SVG rectangles.

A Python port of the mascot in nokzon/touchbar-claude (MIT): the same 1-unit
grid (body x 11..96, feet on the ground at y = 86), the same poses per mood and
the same timings. Every frame is rebuilt from (mood, seconds since the mood
started), so the renderer stays stateless.

The SVG coordinate system is y-down like the flipped AppKit view the original
draws into, and SVG transform lists compose in the same order as successive
CGContext calls, so the transforms translate one to one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .layout import Rect

MOODS = ("idle", "working", "waiting", "done")

# --- geometry ----------------------------------------------------------------

BODY = (11.0, 0.0, 85.0, 60.0)
L_ARM = (0.0, 22.0, 22.0, 22.0)
R_ARM = (85.0, 22.0, 22.0, 22.0)
L_PIVOT = (11.0, 33.0)
R_PIVOT = (96.0, 33.0)
EYE_X = (20.0, 76.0)
EYE_Y = 12.0
EYE_SIZE = 11.0
LEG_X = (11.0, 32.0, 64.0, 85.0)
LEG_W = 11.0
HIP = 60.0
GROUND = 86.0
BODY_PIVOT = (53.5, 60.0)
BODY_MID_X = BODY[0] + BODY[2] / 2
VIEW_TOP = -21.0
VIEW_UNITS = 110.0

# --- colours -----------------------------------------------------------------

CLAY = "#d97757"
EYE = "#2a1b16"
WOOD = "#8a5a3b"
STEEL = "#a7afb8"
STEEL_DARK = "#7d858f"
BRICK = "#c9b8a6"
BRICK_NEW = "#f0dcc4"
GOLD = "#f2c14e"
PAPER = "#f4f1ea"
FLAG_DARK = "#4a4a4a"
CONFETTI = ("#d97757", "#c46686", "#6a9bcc")


@dataclass
class Colors:
    """Mascot colours. `paper`/`flag_dark`/`pole` follow the theme so the flag
    stays visible on light themes as well as on the usual dark strip."""

    clay: str = CLAY
    eye: str = EYE
    paper: str = PAPER
    flag_dark: str = FLAG_DARK
    pole: str = "#ffffff"


def eye_for(body: str) -> str:
    """Dark eyes on a light body, light eyes on a dark one."""
    try:
        v = body.strip().lstrip("#")
        r, g, b = (int(v[i : i + 2], 16) / 255 for i in (0, 2, 4))
    except (ValueError, IndexError):
        return EYE
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return EYE if lum > 0.3 else PAPER


# --- easing ------------------------------------------------------------------


def _clamp01(x: float) -> float:
    return min(1.0, max(0.0, x))


def _seg(t: float, a: float, b: float) -> float:
    return _clamp01((t - a) / (b - a))


def _p2out(x: float) -> float:
    return 1 - (1 - x) * (1 - x)


def _p2inout(x: float) -> float:
    return 2 * x * x if x < 0.5 else 1 - (-2 * x + 2) ** 2 / 2


def _p3in(x: float) -> float:
    return x * x * x


def _sine_out(x: float) -> float:
    return math.sin(x * math.pi / 2)


def _p1inout(x: float) -> float:
    return _p2inout(x) * 0.5 + x * 0.5


def _lerp(a: float, b: float, k: float) -> float:
    return a + (b - a) * k


def _fmod(a: float, b: float) -> float:
    r = math.fmod(a, b)
    return r + b if r < 0 else r


class _LCG:
    """Tiny deterministic RNG: sparks look random but stay stable per strike."""

    M = (1 << 64) - 1

    def __init__(self, seed: int) -> None:
        self.s = ((seed * 2654435761 + 1013904223) & self.M) | 1

    def next(self) -> float:
        self.s = (self.s * 6364136223846793005 + 1442695040888963407) & self.M
        return ((self.s >> 33) & 0xFFFFFF) / 0xFFFFFF


# --- poses -------------------------------------------------------------------


@dataclass
class Arm:
    dx: float = 0.0
    dy: float = 0.0
    rot: float = 0.0


@dataclass
class Pose:
    gx: float = 0.0
    gy: float = 0.0
    body_dx: float = 0.0
    body_dy: float = 0.0
    body_rot: float = 0.0
    body_sy: float = 1.0
    eye_dx: float = 0.0
    eye_dy: float = 0.0
    blink: float = 1.0
    eyes: str = "normal"  # normal | happy
    l_arm: Arm = field(default_factory=Arm)
    r_arm: Arm = field(default_factory=Arm)
    leg_rot: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    leg_sy: list = field(default_factory=lambda: [1.0, 1.0, 1.0, 1.0])
    leg_lift: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    r_arm_hidden: bool = False
    r_arm_reach: float = 0.0
    leg_upper_dx: float = 0.0
    leg_hip_pivot: bool = False


def _breathe(p: Pose, t: float) -> None:
    b = math.sin(t * 2 * math.pi / 2.8)
    p.body_sy = 1 + 0.02 * b
    p.l_arm.dy -= 0.7 * b
    p.r_arm.dy -= 0.7 * b


def _blink(p: Pose, t: float) -> None:
    bt = _fmod(t, 3.7)
    if bt > 3.56 or (int(t / 3.7) % 3 == 2 and 3.30 < bt < 3.42):
        p.blink = 0.15


def _lean(p: Pose, k: float) -> None:
    a = abs(k)
    s = -1.0 if k < 0 else 1.0
    p.eye_dx += 3 * s * a
    p.body_rot += 3 * s * a
    p.body_dx += 3 * s * a
    p.body_dy -= 5 * a
    rot = (-7, -8, -8, -9) if k < 0 else (9, 8, 8, 7)
    sy = (0.35, 0.3, 0.2, 0.15) if k < 0 else (0.15, 0.2, 0.3, 0.35)
    for i in range(4):
        p.leg_rot[i] += rot[i] * a
        p.leg_sy[i] += sy[i] * a


# Idle: look around, hop, scuttle right; then the same back to the left.
WALK_DISTANCE = 70.0
LOOK_DURATION = 3.4
WALK_DURATION = 1.5
REST_DURATION = 0.6
REST_AFTER_WALK = 1.8
IDLE_HALF = REST_DURATION + LOOK_DURATION + WALK_DURATION + REST_AFTER_WALK
IDLE_LOOP = IDLE_HALF * 2


def idle_pose(t: float) -> Pose:
    p = Pose()
    lt = _fmod(t, IDLE_LOOP)
    back = lt >= IDLE_HALF
    u = lt - IDLE_HALF if back else lt
    d = -1.0 if back else 1.0
    start_x = WALK_DISTANCE if back else 0.0
    p.gx = start_x

    if u < REST_DURATION:
        _breathe(p, u)
        _blink(p, t)
        return p
    v = u - REST_DURATION
    if v < LOOK_DURATION:
        if v < 1.0:
            k = -_p2out(_seg(v, 0, 0.35))
        elif v < 2.0:
            k = _lerp(-1, 1, _p2inout(_seg(v, 1.0, 1.35)))
        else:
            k = 1 - _p2out(_seg(v, 2.0, 2.3))
        _lean(p, k)
        if v < 2.3:
            _blink(p, t)
        if v >= 2.3:
            p.eye_dy = 4 * _p2out(_seg(v, 2.3, 2.45))
        if 2.55 <= v < 2.65:
            c = _p3in(_seg(v, 2.55, 2.65))
            p.body_dy = 8 * c
            p.l_arm.dy = 4 * c
            p.r_arm.dy = 4 * c
        elif 2.65 <= v < 3.15:
            h = _sine_out(_seg(v, 2.65, 2.9)) if v < 2.9 else 1 - _p3in(_seg(v, 2.9, 3.15))
            p.gy = -14 * h
            p.gx += d * 6 * _seg(v, 2.65, 3.15)
        elif v >= 3.15:
            c = _p2out(_seg(v, 3.15, 3.4))
            p.gx += d * 6
            p.body_dy = 9 * c
            p.l_arm.dy = -2 * c
            p.r_arm.dy = -2 * c
            p.leg_hip_pivot = True
            p.eye_dy = 4 * (1 - c)
            p.eye_dx = 4 * d * c
        return p
    w = v - LOOK_DURATION
    if w < WALK_DURATION:
        prog = _p1inout(_seg(w, 0, WALK_DURATION - 0.2))
        p.gx += d * (6 + (WALK_DISTANCE - 6) * prog)
        p.leg_hip_pivot = True
        phase = w / 0.26 * 2 * math.pi
        stand = _seg(w, WALK_DURATION - 0.2, WALK_DURATION)
        low = 9 * (1 - _p2out(stand))
        p.body_dy = low + 1.5 * abs(math.sin(phase)) * (1 - stand)
        p.eye_dx = 4 * d
        for i in range(4):
            s = math.sin(phase + (0 if i % 2 == 0 else math.pi)) * (1 - stand)
            p.leg_lift[i] = low + (7 if s > 0.15 else 0)
        p.l_arm.dy = -2 * (1 - stand)
        p.r_arm.dy = p.l_arm.dy
    else:
        p.gx = start_x + d * WALK_DISTANCE
        _breathe(p, w - WALK_DURATION)
        _blink(p, t)
    return p


HAMMER_PERIOD = 0.72
HAMMER_IMPACT = 0.58


def _hammer_angle(u: float) -> float:
    if u < 0.34:
        return _lerp(95, -35, _p2out(u / 0.34))
    if u < 0.48:
        return -35 - 5 * math.sin(math.pi * (u - 0.34) / 0.14)
    if u < HAMMER_IMPACT:
        return _lerp(-35, 95, _p3in((u - 0.48) / 0.10))
    return 95 - 10 * math.sin(math.pi * (u - HAMMER_IMPACT) / (HAMMER_PERIOD - HAMMER_IMPACT))


def working_pose(t: float) -> Pose:
    p = Pose()
    u = _fmod(t, HAMMER_PERIOD)
    ang = _hammer_angle(u)
    p.r_arm.rot = ang
    p.body_rot = (ang - 30) / 65 * 2.5
    p.body_dx = (ang - 30) / 65 * 1.5
    if u >= HAMMER_IMPACT:
        k = 1 - (u - HAMMER_IMPACT) / (HAMMER_PERIOD - HAMMER_IMPACT)
        p.body_sy = 1 - 0.05 * k
        p.l_arm.dy = 2 * k
    p.eye_dx = 3
    p.r_arm_reach = 11
    for i in range(4):
        p.leg_rot[i] = p.body_rot * 0.8
    return p


def waiting_pose(t: float) -> Pose:
    p = Pose()
    _breathe(p, t)
    _blink(p, t)
    p.eye_dy = -2
    u = _fmod(t, 1.6)
    lift = 0.0
    if u < 0.14:
        lift = _p2out(u / 0.14)
    elif u < 0.55:
        lift = 1
    elif u < 0.68:
        lift = _lerp(1, -0.45, _p3in(_seg(u, 0.55, 0.68)))
    elif u < 0.84:
        lift = _lerp(-0.45, 0.15, _p2out(_seg(u, 0.68, 0.84)))
    elif u < 0.96:
        lift = _lerp(0.15, 0, _p2inout(_seg(u, 0.84, 0.96)))
    p.l_arm.dx = -11
    p.r_arm.dx = 11
    p.l_arm.dy += 9 - 8 * lift
    p.r_arm.dy += 9 - 8 * lift
    p.body_dy -= 3 * max(0.0, lift)
    p.eye_dy -= 1 * max(0.0, lift)
    return p


CELEBRATE_DURATION = 3.0
STOMP_FRAME = 0.125

FLAG_FRAME = 0.08
# (shape, sway, hand, lhand)
FLAG_RISE = (("limp", 0, 0, 0), ("half", 0, 0, 0), ("edge", -2, -1, 0))
FLAG_LOOP = (
    ("right", -5, -3, 4),
    ("right", -5, -4, 4),
    ("edge", 0, 0, 0),
    ("edge", 0, 0, 0),
    ("left", 4, 3, 0),
    ("left", 4, 4, 0),
    ("leftHigh", 4, 5, 0),
    ("leftHigh", 0, 5, 0),
    ("edge", 0, 0, 0),
)


def _flag_key(tf: float) -> tuple:
    step = int(tf / FLAG_FRAME)
    if step < len(FLAG_RISE):
        return FLAG_RISE[step]
    return FLAG_LOOP[(step - len(FLAG_RISE)) % len(FLAG_LOOP)]


def flag_pose(tf: float) -> Pose:
    p = Pose()
    _, sway, _, lhand = _flag_key(tf)
    p.eyes = "happy"
    p.r_arm_hidden = True
    p.body_dx = sway
    p.leg_upper_dx = sway
    p.l_arm.dx = -11
    p.l_arm.dy = 10 + lhand
    return p


def _flag_cells(shape: str) -> list[tuple[int, int]]:
    cells: list[tuple[int, int]] = []

    def column(c: int, top: int, bottom: int, ragged: bool = False) -> None:
        for r in range(top, bottom + 1):
            if not (ragged and (r - top) % 2 == 1):
                cells.append((c, r))

    if shape == "limp":
        column(1, 0, 4)
        column(2, 1, 5, True)
    elif shape == "half":
        for c in range(1, 6):
            column(c, c // 2, c // 2 + 3, c == 5)
    elif shape == "edge":
        column(-1, 0, 3)
        for c in range(1, 5):
            column(c, c // 3, 5 - c // 2, c == 4)
    elif shape == "right":
        for c in range(1, 8):
            top = max(0, (c - 2) // 2)
            column(c, top, top + 3, c == 7)
    elif shape == "left":
        for c in range(1, 7):
            top = 0 if c <= 4 else c - 4
            bottom = 3 if c <= 3 else c
            column(-c, top, bottom, c == 6)
    elif shape == "leftHigh":
        for c in range(1, 8):
            column(-c, -1 if c >= 4 else 0, 4 if c <= 3 else 3, c == 7)
    return cells


def _view_top(mood: str, t: float) -> float:
    if mood != "done":
        return VIEW_TOP
    top = -80.0
    if t <= CELEBRATE_DURATION:
        return top
    return _lerp(top, -38, _p2inout(_seg(t - CELEBRATE_DURATION, 0, 0.35)))


# --- SVG primitives ----------------------------------------------------------


def _n(v: float) -> str:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _rect(x: float, y: float, w: float, h: float, fill: str) -> str:
    if w <= 0 or h <= 0:
        return ""
    return f'<rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" fill="{fill}"/>'


def _rects_path(rects: list[tuple[float, float, float, float]], fill: str) -> str:
    """Several rects as one path, so touching pieces have no anti-aliased seams."""
    d = "".join(
        f"M{_n(x)} {_n(y)}h{_n(w)}v{_n(h)}h{_n(-w)}Z" for x, y, w, h in rects if w > 0 and h > 0
    )
    return f'<path d="{d}" fill="{fill}"/>' if d else ""


def _g(transform: str, body: str, extra: str = "") -> str:
    if not body:
        return ""
    return f'<g transform="{transform}"{extra}>{body}</g>'


def _arm_tf(a: Arm, pivot: tuple[float, float]) -> str:
    px, py = pivot
    return (
        f"translate({_n(a.dx + px)} {_n(a.dy + py)}) rotate({_n(a.rot)}) "
        f"translate({_n(-px)} {_n(-py)})"
    )


# --- drawing -----------------------------------------------------------------


class Painter:
    def __init__(self, colors: Colors, ident: str) -> None:
        self.c = colors
        self.id = ident

    # The mascot --------------------------------------------------------------

    def mascot(self, p: Pose, prop: str = "", body_prop: str = "") -> str:
        c = self.c
        legs: list[str] = []
        full = GROUND - HIP + 6
        for i in range(4):
            cx = LEG_X[i] + LEG_W / 2
            if p.leg_hip_pivot:
                length = GROUND - HIP - p.leg_lift[i]
                legs.append(
                    _g(
                        f"translate({_n(cx)} {_n(HIP + p.body_dy)}) rotate({_n(p.leg_rot[i])})",
                        _rect(-LEG_W / 2, -6, LEG_W, length + 6, c.clay),
                    )
                )
                continue
            if p.leg_upper_dx:
                foot = 9.0
                body = _rect(-LEG_W / 2, -foot, LEG_W, foot, c.clay) + _rect(
                    -LEG_W / 2 + p.leg_upper_dx, -full, LEG_W, full - foot + 0.5, c.clay
                )
            else:
                body = _rect(-LEG_W / 2, -full, LEG_W, full - p.leg_lift[i], c.clay)
            legs.append(
                _g(
                    f"translate({_n(cx)} {_n(GROUND)}) rotate({_n(p.leg_rot[i])}) "
                    f"scale(1 {_n(p.leg_sy[i])})",
                    body,
                )
            )
        ground_clip = f"{self.id}-ground"
        out = [
            f'<clipPath id="{ground_clip}"><rect x="-60" y="-80" width="300" '
            f'height="{_n(80 + GROUND)}"/></clipPath>',
            f'<g clip-path="url(#{ground_clip})">{"".join(legs)}</g>',
        ]

        body_parts: list[str] = []
        arms = [(p.l_arm, L_ARM, L_PIVOT)]
        if not p.r_arm_hidden:
            x, y, w, h = R_ARM
            arms.append((p.r_arm, (x, y, w + p.r_arm_reach, h), R_PIVOT))
        for arm, (x, y, w, h), pivot in arms:
            body_parts.append(_g(_arm_tf(arm, pivot), _rect(x, y, w, h, c.clay)))
        body_parts.append(_rect(*BODY, c.clay))
        body_parts.append(self._eyes(p))
        body_parts.append(body_prop)
        if prop:
            body_parts.append(_g(_arm_tf(p.r_arm, R_PIVOT), prop))
        bx, by = BODY_PIVOT
        out.append(
            _g(
                f"translate({_n(p.body_dx + bx)} {_n(p.body_dy + by)}) rotate({_n(p.body_rot)}) "
                f"scale(1 {_n(p.body_sy)}) translate({_n(-bx)} {_n(-by)})",
                "".join(body_parts),
            )
        )
        return _g(f"translate({_n(p.gx)} {_n(p.gy)})", "".join(out))

    def _eyes(self, p: Pose) -> str:
        rects = []
        for ex in EYE_X:
            x, y = ex + p.eye_dx, EYE_Y + p.eye_dy
            if p.eyes == "happy":
                cx = (BODY_MID_X - 24 if ex < BODY_MID_X else BODY_MID_X + 24) + p.eye_dx
                hy = BODY[1] + 8.5 + p.eye_dy
                rects += [(cx - 6, hy, 12, 6), (cx - 12, hy + 6, 6, 6), (cx + 6, hy + 6, 6, 6)]
            else:
                h = EYE_SIZE * p.blink
                rects.append((x, y + (EYE_SIZE - h) / 2, EYE_SIZE, h))
        return _rects_path(rects, self.c.eye)

    # Props --------------------------------------------------------------------

    def hammer(self) -> str:
        x, y, w, h = R_ARM
        return (
            _rect(110, 4, 5, 30, WOOD)
            + _rect(101, -4, 23, 11, STEEL)
            + _rect(119, -4, 5, 11, STEEL_DARK)
            # The whole arm again on top, so it stays joined to the body.
            + _rect(x, y, w + 11, h, self.c.clay)
        )

    def flag(self, tf: float) -> str:
        shape, _, hand, _ = _flag_key(tf)
        g = 6.5
        hand_top = R_ARM[1]
        hx = R_ARM[0] + hand
        out = [_rect(hx, hand_top, R_ARM[2], R_ARM[3], self.c.clay)]
        pole_x = hx + 15
        shift = g if shape == "leftHigh" else 0.0
        pole_top = hand_top - 7 * g
        light, dark = [], []
        for col, row in _flag_cells(shape):
            cell = (pole_x + shift + col * g, pole_top + row * g, g, g)
            (light if (row + col) % 2 == 0 else dark).append(cell)
        out.append(_rects_path(light, self.c.paper))
        out.append(_rects_path(dark, self.c.flag_dark))
        pole = []
        y = pole_top
        while y < hand_top:
            lower = y >= hand_top - 3 * g
            pole.append((pole_x if lower else pole_x + shift, y, g, g + 0.3))
            y += g
        out.append(_rects_path(pole, self.c.pole))
        return "".join(out)

    # World effects ------------------------------------------------------------

    def wall(self, t: float) -> str:
        strikes = 0 if t < HAMMER_IMPACT else int((t - HAMMER_IMPACT) / HAMMER_PERIOD) + 1
        n = (strikes // 2) % 17
        old, new = [], []
        for i in range(n):
            row, col = divmod(i, 4)
            y = GROUND - (row + 1) * 8 + 1
            x = 135 + col * 13 + (6 if row % 2 == 1 else 0)
            target = old
            if i == n - 1:
                landed = HAMMER_IMPACT + (2 * n - 1) * HAMMER_PERIOD
                k = _clamp01((t - landed) / 0.16)
                y -= 14 * (1 - k) * (1 - k)
                if t - landed < 0.5:
                    target = new
            target.append((x, y, 12, 7))
        return _rects_path(old, BRICK) + _rects_path(new, BRICK_NEW)

    def sparks(self, t: float) -> str:
        if t < HAMMER_IMPACT:
            return ""
        k = int((t - HAMMER_IMPACT) / HAMMER_PERIOD)
        age = t - (HAMMER_IMPACT + k * HAMMER_PERIOD)
        if age >= 0.26:
            return ""
        rng = _LCG(k)
        gold, paper = [], []
        size = 4 if age < 0.15 else 3
        for i in range(6):
            ang = -math.pi * (0.15 + 0.7 * rng.next())
            v = 90 + 80 * rng.next()
            x = 133 + math.cos(ang) * v * age
            y = 52 + math.sin(ang) * v * age + 260 * age * age
            (gold if i % 2 == 0 else paper).append(
                (round(x / 2) * 2, round(y / 2) * 2, size, size)
            )
        return _rects_path(gold, GOLD) + _rects_path(paper, self.c.paper)

    def stomp(self, frame: int) -> str:
        P = LEG_W
        mirrored = frame >= 5
        f = frame - 4 if frame >= 4 else frame
        rects: list[tuple[float, float, float, float]] = []

        def px(x: float) -> float:
            return 8 - x if mirrored else x

        def cell(x0: float, y0: float, x1: float, y1: float, into: list) -> None:
            a, b = px(x0), px(x1)
            into.append((BODY[0] + min(a, b) * P, GROUND - y1 * P, abs(b - a) * P, (y1 - y0) * P))

        if f == 0:
            for lx in (0, 2, 5, 7):
                cell(lx, 0, lx + 1, 1.5, rects)
            cell(0, 1, 8, 6.75, rects)
            cell(-2, 1.75, 0, 3.75, rects)
            cell(8, 1.75, 10, 3.75, rects)
            eyes = [(0.9, 3.75), (5.9, 3.75)]
        else:
            high = f == 2
            lift = 0.3 if f in (2, 3) else 0.0
            drop = -0.25 if high else 0.0
            cell(0, 0, 1, 2.6, rects)
            cell(2, 0, 3, 2.6, rects)
            cell(5, lift, 6, 3.1, rects)
            cell(7, lift, 8, 3.1, rects)
            cell(0, 2.33 + drop, 2, 8.5 + drop, rects)
            cell(2, 2.33 + drop, 4, 9.0 + drop, rects)
            cell(4, 2.8 + drop, 8, 9.5 + drop, rects)
            if high:
                cell(7.5, 8.2, 8, 9.6, rects)
                cell(7.9, 8.25, 9.5, 10.45, rects)
                cell(8, 7.9, 9.0, 8.3, rects)
                cell(8, 7.6, 8.5, 7.95, rects)
            else:
                cell(7.75, 7.5, 9.75, 10.4, rects)
            if high:
                cell(-2, 2.9, 0, 4.9, rects)
            else:
                cell(-2, 4.25, 0, 6.3, rects)
            eyes = [(0.9, 6.45 + drop), (6.0, 7.5 + drop)]
        eye_rects: list = []
        for ex, ey in eyes:
            cell(ex, ey, ex + 1, ey + 1, eye_rects)
        return _rects_path(rects, self.c.clay) + _rects_path(eye_rects, self.c.eye)

    BURST_Y = (-65, -72, -76, -70, -58, -42, -22, 0)
    BURST_FRAMES = (
        ((43, 39, 0), (55, 39, 0), (103, 44, 1), (91, 56, 1), (18, 72, 2), (18, 84, 2),
         (56, 72, 1), (56, 84, 1), (103, 86, 0), (91, 98, 0), (30, 109, 2), (42, 121, 2),
         (113, 119, 2), (101, 131, 2)),
        ((67, 20, 0), (79, 20, 0), (135, 20, 1), (147, 20, 1), (67, 46, 1), (79, 58, 1),
         (19, 51, 2), (31, 63, 2), (114, 85, 0), (126, 85, 0), (54, 109, 2), (66, 109, 2),
         (149, 121, 2), (161, 133, 2)),
        ((81, 21, 0), (69, 33, 0), (149, 32, 1), (161, 44, 1), (69, 65, 1), (81, 65, 1),
         (12, 78, 2), (24, 78, 2), (116, 86, 0), (128, 98, 0), (55, 109, 2), (43, 121, 2),
         (163, 127, 2), (163, 139, 2)),
        ((73, 26, 0), (73, 38, 0), (204, 34, 1), (204, 46, 1), (67, 66, 1), (55, 78, 1),
         (17, 92, 2), (140, 92, 0), (152, 92, 0), (37, 119, 2), (37, 131, 2),
         (198, 136, 2), (186, 148, 2)),
        ((70, 56, 0), (82, 68, 0), (204, 88, 1), (70, 109, 1), (17, 120, 2), (157, 127, 0),
         (32, 154, 2), (198, 172, 2), (186, 184, 2)),
        ((59, 99, 0), (189, 127, 1), (17, 193, 2), (177, 222, 2)),
        ((17, 149, 0), (147, 176, 1)),
        ((17, 203, 1),),
    )

    def confetti(self, t: float) -> str:
        cycle = 8 * STOMP_FRAME
        k = 0.42
        cell_w = 235 * k
        sq = 12 * k
        groups: list[list] = [[], [], []]
        for delay, mirrored in ((STOMP_FRAME, False), (6 * STOMP_FRAME, True)):
            if t < delay:
                continue
            n = math.floor((t - delay) / cycle)
            start = delay + n * cycle
            if start >= CELEBRATE_DURATION:
                continue
            frame = int((t - start) / STOMP_FRAME)
            if frame >= 8:
                continue
            cell_x = BODY_MID_X + 15 - cell_w if mirrored else BODY_MID_X - 15
            cell_y = -40 + self.BURST_Y[frame] * 0.6
            for x, y, col in self.BURST_FRAMES[frame]:
                lx = cell_w - x * k - sq if mirrored else x * k
                groups[col].append((cell_x + lx, cell_y + y * k, sq, sq))
        return "".join(_rects_path(g, CONFETTI[i]) for i, g in enumerate(groups))

    QUESTION = (".###.", "#...#", "....#", "..##.", "..#..", ".....", "..#..")

    def bubble(self, t: float) -> str:
        u = _fmod(t, 1.6)
        hop = tilt = 0.0
        if u < 0.16:
            hop = math.sin(u / 0.16 * math.pi / 2)
        elif u < 0.55:
            hop = 1
            tilt = 12 * math.sin((u - 0.16) / 0.39 * 2 * math.pi)
        elif u < 0.7:
            hop = 1 - _p3in(_seg(u, 0.55, 0.7)) * 1.25
        elif u < 0.86:
            hop = _lerp(-0.25, 0, _p2out(_seg(u, 0.7, 0.86)))
        px = 4.0
        w, h = px * 5, px * 7
        ox, oy = 114.0, -12 - hop * 5
        rects = [
            (col * px, r * px, px, px)
            for r, row in enumerate(self.QUESTION)
            for col, ch in enumerate(row)
            if ch == "#"
        ]
        return _g(
            f"translate({_n(ox + w / 2)} {_n(oy + h)}) rotate({_n(tilt)}) "
            f"translate({_n(-w / 2)} {_n(-h)})",
            _rects_path(rects, self.c.clay),
        )

    # Stage --------------------------------------------------------------------

    def stage(self, mood: str, t: float, compact: bool) -> str:
        if mood == "working":
            return (
                ("" if compact else self.wall(t))
                + self.mascot(working_pose(t), prop=self.hammer())
                + self.sparks(t)
            )
        if mood == "waiting":
            return self.mascot(waiting_pose(t)) + self.bubble(t)
        if mood == "done":
            out = self.confetti(t)
            if t < CELEBRATE_DURATION:
                return out + self.stomp(int(t / STOMP_FRAME) % 8)
            tf = t - CELEBRATE_DURATION
            return out + self.mascot(flag_pose(tf), body_prop=self.flag(tf))
        pose = idle_pose(t)
        if compact:
            pose.gx = 0.0
        return self.mascot(pose)


def stage_width(height: float) -> float:
    """Canvas width the full (non-compact) stage takes before the status text."""
    s0 = height / VIEW_UNITS
    return 8 + 22 * s0 + 206 * s0 + 10


def draw(
    bounds: Rect,
    mood: str,
    t: float,
    compact: bool,
    colors: Colors,
    ident: str,
) -> str:
    """The mascot scene scaled into `bounds` (canvas space), clipped to it.

    Compact mode centres the mascot in a narrow cell and leaves out the walk
    and the brick wall, like the original's control-strip tray item.
    """
    mood = mood if mood in MOODS else "idle"
    s0 = bounds.h / VIEW_UNITS
    top = _view_top(mood, t)
    s = bounds.h / (GROUND + 3 - top)
    if compact:
        x0 = bounds.cx - BODY_MID_X * s
    else:
        # Zooming out (the flag) keeps the mascot centred where it stood.
        x0 = bounds.x + 8 + 22 * s0 + BODY_MID_X * (s0 - s)
    painter = Painter(colors, ident)
    clip = f"{ident}-stage"
    return (
        f'<clipPath id="{clip}"><rect x="{_n(bounds.x)}" y="{_n(bounds.y)}" '
        f'width="{_n(bounds.w)}" height="{_n(bounds.h)}"/></clipPath>'
        f'<g clip-path="url(#{clip})">'
        + _g(
            f"translate({_n(x0)} {_n(bounds.y - top * s)}) scale({s:.4f})",
            painter.stage(mood, t, compact),
        )
        + "</g>"
    )


__all__ = ["Colors", "MOODS", "IDLE_LOOP", "draw", "eye_for", "stage_width"]
